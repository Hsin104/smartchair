"""12/07 正式環境實測發現的三個問題（不呼叫 OpenAI）：
1. 「請把久坐提醒改成 25 分鐘」被範疇判斷擋掉 → 範疇判斷提示詞要把調整椅子提醒設定列為可回答
2. 拒答時仍附伸展影片 → 拒答與範疇判斷失敗的保守訊息不附動作卡片
3. get_posture_history 顯示 UTC 時間（20:08 顯示成 12:08）→ 轉成台北時間
"""

import asyncio
from datetime import datetime, timezone as dt_timezone
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase

from api import physio_agent as pa
from api.management.commands import agent_worker
from api.mcp_server import _get_posture_history_sync
from api.models import AgentJob, PostureRecord


class ScopePromptTests(TestCase):
    def test_chair_setting_requests_are_in_scope(self):
        in_part = pa._SCOPE_PROMPT.split('scope = "in"')[1]
        self.assertIn('提醒設定', in_part)
        self.assertIn('久坐提醒', in_part)


class SettingRequestTests(TestCase):
    """明確的調整設定請求由程式判斷為可回答，不交給範疇判斷 LLM（12/07 正式環境 LLM 兩次判 out）。"""

    def test_setting_requests(self):
        for msg in ['請把久坐提醒改成 25 分鐘', '把提醒恢復預設', '震動靈敏度調低一點', '壞坐姿 20 秒再震動提醒我']:
            self.assertTrue(pa._is_setting_request(msg), msg)

    def test_not_setting_requests(self):
        for msg in ['我脖子很痠，該怎麼辦？', '推薦我買哪個牌子的人體工學椅？',
                    '久坐提醒改成 25 分鐘，另外我該吃止痛藥嗎', '震動很煩',
                    '我最近每天坐十個小時，肩膀很痠也常常頭痛，請問久坐提醒可以改成二十分鐘嗎？順便告訴我怎麼伸展']:
            self.assertFalse(pa._is_setting_request(msg), msg)

    def _answer(self, msg):
        calls = {}

        async def fake_react(question, api_key, usage, user_id=0, allow_profile=False):
            calls['allow_profile'] = allow_profile
            return '已調整', []
        with mock.patch.object(pa, '_classify_scope', side_effect=AssertionError('不應呼叫 LLM 分類')) as scope, \
                mock.patch.object(pa, '_run_react', side_effect=fake_react):
            output, steps = asyncio.run(pa._answer('q', msg, 'k', {}, 1))
        return output, steps, calls, scope

    def test_setting_request_skips_llm_scope(self):
        output, steps, calls, scope = self._answer('請把久坐提醒改成 25 分鐘')
        scope.assert_not_called()
        self.assertEqual(output, '已調整')
        self.assertTrue(steps[0]['observation'].startswith('in｜設定請求｜規則判斷'))
        self.assertTrue(calls['allow_profile'])

    def test_other_question_still_uses_llm_scope(self):
        async def fake_scope(*a, **k):
            return {'scope': 'out', 'category': '品牌', 'reason': 'x'}
        with mock.patch.object(pa, '_classify_scope', side_effect=fake_scope) as scope:
            output, steps = asyncio.run(pa._answer('q', '推薦我買哪個牌子的人體工學椅？', 'k', {}, 1))
        scope.assert_called_once()
        self.assertEqual(output, pa.REFUSAL_SENTENCE)


class SettingsOnlyReplyTests(TestCase):
    """純設定操作的回覆由程式用工具結果組成（12/07 正式環境 LLM 自行補了 3 個無出處動作與參考資料）。"""

    OBS = ("[{'type': 'text', 'text': '已調整。調整前：久坐 30 分鐘提醒、壞坐姿持續 10 秒震動、靈敏度預設。"
           "調整後：久坐 25 分鐘提醒、壞坐姿持續 10 秒震動、靈敏度預設。已送到使用者正在坐的椅子。'}]")
    DRAFT = ('✅ 立即改善\n1. 頸部伸展：維持 15 秒\n2. 肩膀放鬆：10 次\n\n'
             '⏰ 提醒\n已將久坐提醒調整為 25 分鐘\n\n📚 參考資料：OSHA')

    def _run(self, steps):
        async def fake_answer(*a, **k):
            return self.DRAFT, list(steps)
        with mock.patch.object(pa, '_answer', side_effect=fake_answer), \
                mock.patch.object(settings, 'OPENAI_API_KEY', 'k', create=True):
            return asyncio.run(pa.get_advice_async(posture='forward', user_id=1, user_message='請把久坐提醒改成 25 分鐘'))

    def test_settings_only_uses_tool_result(self):
        reply, steps = self._run([{'step': 1, 'action': 'update_chair_profile', 'observation': self.OBS}])
        self.assertTrue(reply.startswith(pa.SETTINGS_REPLY_HEAD))
        self.assertIn('調整後：久坐 25 分鐘提醒', reply)
        self.assertIn('已送到您正在坐的椅子。', reply)
        for bad in ('立即改善', '⚠️', 'OSHA', '頸部伸展', '參考'):
            self.assertNotIn(bad, reply)
        self.assertNotIn('action_check', [s.get('action') for s in steps])
        draft_step = next(s for s in steps if s.get('action') == 'settings_reply')
        self.assertIn('頸部伸展', draft_step['action_input']['llm_draft'])
        self.assertEqual(pa.exercises_for_reply('forward', reply), [])

    def test_not_seated_message(self):
        obs = '已調整。調整前：A。調整後：B。使用者目前未入座，下次入座時送到椅子。'
        reply, _ = self._run([{'step': 1, 'action': 'update_chair_profile', 'observation': obs}])
        self.assertIn('您目前未入座，下次入座時送到椅子。', reply)

    def test_with_knowledge_search_keeps_llm_answer(self):
        steps = [{'step': 1, 'action': 'update_chair_profile', 'observation': self.OBS},
                 {'step': 2, 'action': 'search_knowledge_base', 'observation': '[]'}]
        reply, _ = self._run(steps)
        self.assertIn('立即改善', reply)
        self.assertFalse(reply.startswith(pa.SETTINGS_REPLY_HEAD))

    def test_failed_adjust_keeps_llm_answer(self):
        reply, _ = self._run([{'step': 1, 'action': 'update_chair_profile', 'observation': '錯誤：超出範圍，未調整'}])
        self.assertFalse(reply.startswith(pa.SETTINGS_REPLY_HEAD))


class ExercisesForReplyTests(TestCase):
    def test_refusal_has_no_exercises(self):
        self.assertEqual(pa.exercises_for_reply('forward', pa.REFUSAL_SENTENCE), [])

    def test_scope_unavailable_has_no_exercises(self):
        self.assertEqual(pa.exercises_for_reply('forward', pa.SCOPE_UNAVAILABLE), [])

    def test_normal_advice_keeps_exercises(self):
        self.assertTrue(pa.exercises_for_reply('forward', '✅ 立即改善\n1. 頸部旋轉'))

    def test_worker_saves_empty_exercises_for_refusal(self):
        user = get_user_model().objects.create_user(username='u_refuse', password='x')
        job = AgentJob.objects.create(user=user, posture='forward', user_message='推薦椅子品牌')
        with mock.patch.object(agent_worker, 'close_old_connections'):   # TestCase 交易內不可關連線
            agent_worker._finish(job, advice=pa.REFUSAL_SENTENCE, steps=[])
        job.refresh_from_db()
        self.assertEqual(job.status, AgentJob.STATUS_DONE)
        self.assertEqual(job.result['recommended_exercises'], [])

    def test_worker_keeps_exercises_for_answer(self):
        user = get_user_model().objects.create_user(username='u_answer', password='x')
        job = AgentJob.objects.create(user=user, posture='forward', user_message='脖子痠')
        with mock.patch.object(agent_worker, 'close_old_connections'):   # TestCase 交易內不可關連線
            agent_worker._finish(job, advice='✅ 立即改善\n1. 頸部旋轉', steps=[])
        job.refresh_from_db()
        self.assertTrue(job.result['recommended_exercises'])


class PostureHistoryTimeTests(TestCase):
    def test_recent_records_use_taipei_time(self):
        user = get_user_model().objects.create_user(username='u_time', password='x')
        rec = PostureRecord.objects.create(user=user, posture='forward')
        utc = datetime(2026, 12, 7, 12, 8, tzinfo=dt_timezone.utc)      # 台北 12/07 20:08
        PostureRecord.objects.filter(id=rec.id).update(timestamp=utc)
        text = _get_posture_history_sync(user.id)
        self.assertIn('12/07 20:08 → forward', text)
        self.assertNotIn('12:08', text)
