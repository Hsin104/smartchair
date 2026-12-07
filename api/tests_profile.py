"""
個人化提醒設定（Agent → 椅子）的測試，不呼叫 OpenAI、不連 MCP、不送真的 MQTT：
    python manage.py test api.tests_profile
    - 範圍檢查：超出範圍一律拒絕，不寫入、不送給椅子
    - 入座時的 retained 設定訊息帶 profile；沒設定過、離座（reset_neutral）時是預設值
    - MCP 工具：入座中立即送出、未入座只存起來；回傳調整前後
    - 後端久坐判斷用個人的分鐘數
    - ReAct 迴圈：user_id 由程式帶入（LLM 填別人的編號無效）、每次回答最多調整一次
"""

import asyncio
from datetime import timedelta
from unittest import mock

from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from langchain_core.messages import AIMessage
import langchain_mcp_adapters.tools  # noqa: F401  先匯入，之後替換 mcp.ClientSession 才不會影響它的型別標註

from api import calibration, chair_profile
from api import physio_agent as pa
from api.mcp_server import _reset_chair_profile_sync, _update_chair_profile_sync
from api.models import Chair, ChairProfile, ChairSession, PostureRecord, User

DEFAULT_PROFILE = {'sitting_limit_min': 30, 'alert_delay_sec': 10,
                   'radius_scale': {'forward': 1.1, 'recline': 0.65, 'side': 0.8}}


class ValidateTests(SimpleTestCase):
    def test_boundaries_accepted(self):
        values, errors = chair_profile.validate(20, 30, -30)
        self.assertEqual((values, errors), ({'sitting_limit_min': 20, 'alert_delay_sec': 30, 'sensitivity_pct': -30}, []))
        self.assertEqual(chair_profile.validate(60, 5, 30)[1], [])

    def test_out_of_range_or_not_integer_rejected(self):
        for args in ((19, None, None), (61, None, None), (None, 4, None), (None, 31, None),
                     (None, None, 31), (None, None, -31), (25.5, None, None), ('abc', None, None)):
            self.assertTrue(chair_profile.validate(*args)[1], args)

    def test_sensitivity_scales_radius(self):
        p = chair_profile.payload({'sitting_limit_min': 25, 'alert_delay_sec': 8, 'sensitivity_pct': 20})
        self.assertEqual(p, {'sitting_limit_min': 25, 'alert_delay_sec': 8,
                             'radius_scale': {'forward': 0.88, 'recline': 0.52, 'side': 0.64}})


class ProfileToolTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('p_user', password='x')
        self.chair = Chair.objects.create(device_id='chair_P01')
        patcher = mock.patch('api.calibration.publish_json', return_value=True)
        self.publish = patcher.start()
        self.addCleanup(patcher.stop)

    def _sent_profile(self):
        topic, payload = self.publish.call_args.args[:2]
        self.assertEqual(topic, calibration.config_topic('chair_P01'))
        self.assertTrue(self.publish.call_args.kwargs.get('retain'))
        return payload['cmd'], payload['profile']

    def test_reset_neutral_carries_default_profile(self):
        calibration.push_neutral(self.chair, None)
        self.assertEqual(self._sent_profile(), ('reset_neutral', DEFAULT_PROFILE))

    def test_out_of_range_rejected_without_saving_or_sending(self):
        ChairSession.objects.create(user=self.user, chair=self.chair)
        out = _update_chair_profile_sync(self.user.id, '久坐偏多', 10, None, None)
        self.assertTrue(out.startswith('錯誤'))
        self.assertFalse(ChairProfile.objects.exists())
        self.publish.assert_not_called()

    def test_reason_required(self):
        out = _update_chair_profile_sync(self.user.id, '  ', 25, None, None)
        self.assertTrue(out.startswith('錯誤'))
        self.assertFalse(ChairProfile.objects.exists())

    def test_seated_user_gets_profile_sent_immediately(self):
        ChairSession.objects.create(user=self.user, chair=self.chair)
        out = _update_chair_profile_sync(self.user.id, '近 7 天久坐未動佔 40%', 25, 8, 20)
        self.assertIn('調整前：久坐 30 分鐘提醒、壞坐姿持續 10 秒震動、靈敏度預設', out)
        self.assertIn('已送到使用者正在坐的椅子', out)
        cmd, profile = self._sent_profile()
        self.assertEqual(profile['sitting_limit_min'], 25)
        self.assertEqual(profile['radius_scale']['forward'], 0.88)
        saved = ChairProfile.objects.get(user=self.user)
        self.assertEqual(saved.previous, chair_profile.defaults())
        self.assertEqual(saved.reason, '近 7 天久坐未動佔 40%')

    def test_partial_update_keeps_other_values(self):
        _update_chair_profile_sync(self.user.id, '理由', 25, 8, None)
        _update_chair_profile_sync(self.user.id, '理由', None, None, 10)
        self.assertEqual(chair_profile.current(self.user),
                         {'sitting_limit_min': 25, 'alert_delay_sec': 8, 'sensitivity_pct': 10})

    def test_not_seated_saved_and_sent_on_next_checkin(self):
        out = _update_chair_profile_sync(self.user.id, '使用者要求', 40, None, None)
        self.assertIn('下次入座時送到椅子', out)
        self.publish.assert_not_called()
        ChairSession.objects.create(user=self.user, chair=self.chair)
        calibration.push_neutral(self.chair, self.user)
        self.assertEqual(self._sent_profile()[1]['sitting_limit_min'], 40)

    def test_reset_restores_defaults(self):
        _update_chair_profile_sync(self.user.id, '理由', 25, 8, 20)
        out = _reset_chair_profile_sync(self.user.id)
        self.assertIn('調整後：久坐 30 分鐘提醒', out)
        self.assertEqual(chair_profile.current(self.user), chair_profile.defaults())

    def test_backend_sedentary_uses_personal_limit(self):
        from api.views import _check_sedentary
        now = timezone.now()
        for minutes, posture in ((27, 'empty'), (26, 'normal'), (1, 'normal')):
            r = PostureRecord.objects.create(user=self.user, posture=posture)
            PostureRecord.objects.filter(pk=r.pk).update(timestamp=now - timedelta(minutes=minutes))
        self.assertEqual(_check_sedentary(self.user, 'normal'), 'normal')       # 預設 30 分鐘：才坐 27 分鐘
        ChairProfile.objects.create(user=self.user, sitting_limit_min=25)
        self.assertEqual(_check_sedentary(self.user, 'normal'), 'sedentary')    # 個人設定 25 分鐘


class _FakeTool:
    def __init__(self, name, reply):
        self.name, self.reply, self.calls = name, reply, []

    async def ainvoke(self, args):
        self.calls.append(dict(args))
        return self.reply


class _FakeLLM:
    """依序回傳預先寫好的回覆，代替 OpenAI。"""
    def __init__(self, replies):
        self.replies = list(replies)

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        return self.replies.pop(0)


class _Ctx:
    def __init__(self, value):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *exc):
        return False


class _FakeSession(_Ctx):
    async def initialize(self):
        pass


def _call(name, args, i):
    return {'name': name, 'args': args, 'id': f'call_{i}', 'type': 'tool_call'}


class ReactBindingTests(SimpleTestCase):
    def _run(self, replies, tools, user_id=7, allow_profile=True):
        session = _FakeSession(None)
        session.value = session
        with mock.patch('mcp.client.streamable_http.streamablehttp_client', lambda url: _Ctx((None, None, None))), \
                mock.patch('mcp.ClientSession', lambda r, w: session), \
                mock.patch('langchain_mcp_adapters.tools.load_mcp_tools', mock.AsyncMock(return_value=tools)), \
                mock.patch.object(pa, 'ChatOpenAI', lambda **kw: _FakeLLM(replies)):
            return asyncio.run(pa._run_react('問題', 'test-key', pa._new_usage(), user_id, allow_profile))

    def test_user_id_bound_and_profile_changed_once(self):
        history = _FakeTool('get_posture_history', '近 7 天久坐未動 40%')
        update = _FakeTool('update_chair_profile', '已調整。調整前：…。調整後：…。')
        replies = [
            AIMessage(content='', tool_calls=[_call('get_posture_history', {'user_id': 999}, 1)]),
            AIMessage(content='', tool_calls=[
                _call('update_chair_profile', {'user_id': 999, 'reason': '久坐偏多', 'sitting_limit_min': 25}, 2),
                _call('update_chair_profile', {'user_id': 7, 'reason': '再改', 'sitting_limit_min': 20}, 3)]),
            AIMessage(content='完成'),
        ]
        output, steps = self._run(replies, [history, update])
        self.assertEqual(output, '完成')
        self.assertEqual(history.calls, [{'user_id': 7}])
        self.assertEqual(len(update.calls), 1)                       # 第二次被擋下，沒有送到工具
        self.assertEqual(update.calls[0]['user_id'], 7)
        self.assertEqual(steps[2]['observation'], '錯誤：這次回答已經調整過提醒設定，未再調整')

    def test_rejected_update_can_retry(self):
        update = _FakeTool('update_chair_profile', '錯誤：久坐提醒分鐘數必須在 20～60 之間（收到 10）。未調整任何設定')
        replies = [
            AIMessage(content='', tool_calls=[_call('update_chair_profile', {'user_id': 7, 'reason': 'r', 'sitting_limit_min': 10}, 1)]),
            AIMessage(content='', tool_calls=[_call('update_chair_profile', {'user_id': 7, 'reason': 'r', 'sitting_limit_min': 20}, 2)]),
            AIMessage(content='完成'),
        ]
        self._run(replies, [update])
        self.assertEqual(len(update.calls), 2)

    def test_no_user_id_blocks_profile_tools(self):
        update = _FakeTool('update_chair_profile', '已調整。')
        replies = [
            AIMessage(content='', tool_calls=[_call('update_chair_profile', {'user_id': 3, 'reason': 'r', 'sitting_limit_min': 25}, 1)]),
            AIMessage(content='完成'),
        ]
        _, steps = self._run(replies, [update], user_id=0)
        self.assertEqual(update.calls, [])
        self.assertTrue(steps[0]['observation'].startswith('錯誤'))


class ProfileRequestTests(ReactBindingTests):
    def test_blocked_when_user_did_not_ask(self):
        update = _FakeTool('update_chair_profile', '已調整。')
        replies = [
            AIMessage(content='', tool_calls=[_call('update_chair_profile', {'user_id': 7, 'reason': '後仰偏多', 'sensitivity_pct': 10}, 1)]),
            AIMessage(content='完成'),
        ]
        _, steps = self._run(replies, [update], allow_profile=False)
        self.assertEqual(update.calls, [])
        self.assertEqual(steps[0]['observation'], '錯誤：使用者沒有要求調整提醒設定，未調整')

    def test_only_explicit_requests_open_profile_tools(self):
        from api.management.commands.weekly_advice import _WEEKLY_PROMPT
        self.assertTrue(pa._asks_profile('久坐提醒太久了，幫我改成 25 分鐘'))
        self.assertTrue(pa._asks_profile('幫我把設定恢復預設'))
        for msg in ('', '脖子很痠怎麼辦', '久坐後腰很痠，有什麼伸展可以做？', _WEEKLY_PROMPT):
            self.assertFalse(pa._asks_profile(msg), msg)


class SettingsOnlyReplyTests(SimpleTestCase):
    STEP = {'action': 'update_chair_profile', 'observation': "[{'type': 'text', 'text': '已調整。調整前：…'}]"}

    def test_settings_only_reply_has_no_citation_warning(self):
        steps = [{'action': 'get_posture_history', 'observation': '…'}, self.STEP]
        self.assertTrue(pa._settings_only(steps))
        out = pa._validate_response('已將久坐提醒調整為 25 分鐘。\n\n📚 參考來源\n（無相關知識庫文獻）', True)
        self.assertEqual(out, '已將久坐提醒調整為 25 分鐘。')

    def test_warning_kept_when_knowledge_searched_or_not_changed(self):
        self.assertFalse(pa._settings_only([self.STEP, {'action': 'search_knowledge_base', 'observation': '…'}]))
        self.assertFalse(pa._settings_only([{'action': 'update_chair_profile', 'observation': '錯誤：…未調整'}]))
        self.assertIn('系統提示', pa._validate_response('建議多起身。', False))
