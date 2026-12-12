"""
範疇判斷的失敗處理測試（教授 11/16 第 12 點：測試逾時、格式錯誤與服務中斷，並設計保守回應）。
用假的 LLM 物件模擬各種失敗，不呼叫 OpenAI、不需要資料庫：
    python manage.py test api.tests
"""

import asyncio
import json
from unittest import mock

from django.test import SimpleTestCase

from api import physio_agent as pa


class _Reply:
    def __init__(self, content):
        self.content = content
        self.usage_metadata = {'input_tokens': 700, 'output_tokens': 20}


class _FakeLLM:
    """依序回傳 behaviours 裡的結果：字串＝模型回覆內容，Exception＝丟出例外，'hang'＝不回應。"""

    def __init__(self, *behaviours):
        self.behaviours = list(behaviours)
        self.calls = 0

    async def ainvoke(self, messages):
        self.calls += 1
        b = self.behaviours.pop(0)
        if b == 'hang':
            await asyncio.sleep(3600)
        if isinstance(b, Exception):
            raise b
        return _Reply(b)


def _classify(llm):
    usage = pa._new_usage()
    result = asyncio.run(pa._classify_scope('脖子很痠怎麼辦', 'test-key', usage, llm=llm))
    return result, usage


class ScopeCheckTests(SimpleTestCase):
    def test_normal_in_and_out(self):
        for scope in ('in', 'out'):
            result, usage = _classify(_FakeLLM(json.dumps({'scope': scope, 'category': 'x', 'reason': 'y'})))
            self.assertEqual(result['scope'], scope)
            self.assertEqual(usage['calls'], 1)
            self.assertEqual(usage['input_tokens'], 700)

    def test_bad_json_retries_once_then_succeeds(self):
        llm = _FakeLLM('不是 JSON', json.dumps({'scope': 'in'}))
        result, _ = _classify(llm)
        self.assertEqual(result['scope'], 'in')
        self.assertEqual(llm.calls, 2)

    def test_invalid_scope_value_twice_is_error(self):
        llm = _FakeLLM(json.dumps({'scope': 'maybe'}), json.dumps({}))
        result, _ = _classify(llm)
        self.assertEqual(result['scope'], 'error')
        self.assertIn('scope 值不合法', result['reason'])

    def test_timeout_twice_is_error(self):
        with mock.patch.object(pa, '_SCOPE_TIMEOUT_SECONDS', 0.05):
            result, _ = _classify(_FakeLLM('hang', 'hang'))
        self.assertEqual(result['scope'], 'error')
        self.assertIn('逾時', result['reason'])

    def test_service_down_twice_is_error(self):
        err = ConnectionError('Connection refused')
        result, _ = _classify(_FakeLLM(err, err))
        self.assertEqual(result['scope'], 'error')

    def test_quota_exhausted_is_raised_not_hidden(self):
        """額度用完不能被當成一般失敗吞掉，要讓 App 看到「額度已達上限」的明確錯誤。"""
        with self.assertRaises(Exception):
            _classify(_FakeLLM(RuntimeError('Error code: 429 - insufficient_quota')))

    def test_invalid_key_is_raised_not_retried(self):
        """金鑰無效重試也不會好，不能回「請稍後再試」誤導使用者（故障測試 D1 發現）。"""
        with self.assertRaises(Exception):
            _classify(_FakeLLM(RuntimeError("Error code: 401 - {'code': 'invalid_api_key'}")))


class ConservativeAnswerTests(SimpleTestCase):
    def _answer(self, scope):
        async def fake_classify(*args, **kwargs):
            return scope

        async def react_must_not_run(*args, **kwargs):
            raise AssertionError('範疇判斷失敗時不可以進 ReAct 迴圈')

        with mock.patch.object(pa, '_classify_scope', fake_classify), \
                mock.patch.object(pa, '_run_react', react_must_not_run):
            return asyncio.run(pa._answer('問題', '脖子很痠怎麼辦', 'test-key', pa._new_usage()))

    def test_error_gives_conservative_reply_and_logs_reason(self):
        output, steps = self._answer({'scope': 'error', 'category': '', 'reason': '範疇判斷失敗：逾時 / 逾時'})
        self.assertEqual(output, pa.SCOPE_UNAVAILABLE)
        self.assertEqual(steps[0]['action'], 'scope_check')
        self.assertIn('逾時', steps[0]['observation'])

    def test_conservative_reply_is_not_tagged_as_missing_citation(self):
        self.assertEqual(pa._validate_response(pa.SCOPE_UNAVAILABLE), pa.SCOPE_UNAVAILABLE)

    def test_out_of_scope_refuses(self):
        output, _ = self._answer({'scope': 'out', 'category': '藥物', 'reason': '問止痛藥'})
        self.assertEqual(output, pa.REFUSAL_SENTENCE)


class TokenUsageTests(SimpleTestCase):
    def test_usage_step_sums_calls(self):
        usage = pa._new_usage()
        pa._add_usage(usage, _Reply('a'))
        r = _Reply('b')
        r.usage_metadata = {'input_tokens': 1200, 'output_tokens': 300, 'input_token_details': {'cache_read': 1024}}
        pa._add_usage(usage, r)
        step = pa._usage_step(usage)
        self.assertEqual(step['action'], 'token_usage')
        self.assertEqual(step['action_input'], {'calls': 2, 'input_tokens': 1900, 'cached_tokens': 1024,
                                                'output_tokens': 320})


class ActionCheckTests(SimpleTestCase):
    """動作出處核對（教授 11/16 第 13 點）：程式比對，不呼叫 LLM。"""

    STEPS = [{'action': 'search_knowledge_base', 'observation': (
        '【知識庫查詢結果】\\n\\n[文獻1｜來源：neck_stretching.txt]\\n'
        '1. 頸部縮回（Chin Tuck）：下巴水平向後收，維持 5 秒，重複 10 次\\n'
        '2. 頸側伸展：頭向右側傾，維持 15 秒\\n\\n---\\n\\n'
        '[文獻2｜來源：glute_hip_stretching.txt]\\n坐姿梨狀肌伸展：右腳踝放左膝上，維持 30 秒')}]

    def check(self, actions):
        reply = '⚠️ 問題分析\n說明\n\n✅ 立即改善\n' + '\n'.join(actions) + '\n\n💪 長期預防\n…'
        return pa._check_actions(reply, self.STEPS)

    def test_supported_actions_pass(self):
        out, step = self.check(['1. **頸部縮回**：下巴向後收，維持 5 秒，重複 10 次（出處：neck_stretching.txt）',
                                '2. 坐姿梨狀肌伸展：右腳踝放左膝上，維持 30 秒（出處：glute_hip_stretching.txt）'])
        self.assertNotIn('⚠️（未能', out)
        self.assertEqual(step['action_input'], {'checked': 2, 'failed': 0})

    def test_failures_are_flagged(self):
        out, step = self.check(['1. 頸部縮回：維持 5 秒（出處：neck_stretching.txt）',
                                '2. 頸部縮回：維持 20 秒（出處：neck_stretching.txt）',      # 數字不在出處
                                '3. 站立臀部伸展：扶椅背（出處：glute_hip_stretching.txt）',  # 名稱不在出處
                                '4. 頸側伸展：維持 15 秒（出處：wrist_rsi.txt）',             # 沒查過這個檔
                                '5. 頸側伸展：維持 15 秒'])                                    # 沒標出處
        reasons = [r['reason'] for r in json.loads(step['observation'])]
        self.assertEqual(reasons[0], '')
        self.assertIn('數字', reasons[1])
        self.assertIn('動作名稱', reasons[2])
        self.assertIn('不在這次查到', reasons[3])
        self.assertEqual(reasons[4], '未標出處')
        self.assertEqual(out.count('⚠️（未能'), 4)
        self.assertIn('💪 長期預防', out)

    def test_refusal_not_checked(self):
        out, step = pa._check_actions(pa.REFUSAL_SENTENCE, self.STEPS)
        self.assertEqual(out, pa.REFUSAL_SENTENCE)
        self.assertIsNone(step)


class ChoosePostureTests(SimpleTestCase):
    """寫入坐姿的組合規則：規則層 → 椅背有讀值用模型 → 椅背為 0 用椅子韌體判斷。"""

    BALANCED = {k: 10 for k in ('left_back', 'left_mid', 'left_front', 'center_back',
                                'center_front', 'right_back', 'right_mid', 'right_front')}
    NO_BACK = {'spine_upper': 0, 'spine_mid': 0, 'spine_lower': 0}

    def choose(self, *args, **kwargs):
        from api.views import choose_posture
        return choose_posture(*args, **kwargs)

    def test_without_device_posture_keeps_model(self):
        self.assertEqual(self.choose(self.BALANCED, self.NO_BACK, 'recline', 0.8, None), ('recline', 0.8))

    def test_rule_layer_result_is_kept(self):
        seat = dict(self.BALANCED, left_back=60, left_mid=60, left_front=60)   # 左側壓力占 >68%
        self.assertEqual(self.choose(seat, self.NO_BACK, 'left', None, 'normal'), ('left', None))

    def test_backrest_pressed_uses_model(self):
        back = {'spine_upper': 0, 'spine_mid': 30, 'spine_lower': 50}
        self.assertEqual(self.choose(self.BALANCED, back, 'recline', 0.9, 'normal'), ('recline', 0.9))

    def test_backrest_zero_uses_device(self):
        self.assertEqual(self.choose(self.BALANCED, self.NO_BACK, 'recline', 0.7, 'normal'), ('normal', None))
        self.assertEqual(self.choose(self.BALANCED, {}, 'normal', 0.6, 'forward'), ('forward', None))

    def test_non_seated_device_label_is_ignored(self):
        self.assertEqual(self.choose(self.BALANCED, self.NO_BACK, 'normal', 0.6, 'empty'), ('normal', 0.6))


class PresentSourcesTests(SimpleTestCase):
    """出處核對後，回覆中的檔名改成文末一行「📚 參考資料：機構名稱」。"""

    REPLY = (
        '⚠️ 問題分析\n過度後仰會增加腰椎壓力（根據 recline.txt 文獻）。\n\n'
        '✅ 立即改善\n'
        '1. 坐直，啟動核心：輕輕收緊腹部（約 30% 力道）（出處：recline.txt）\n'
        '2. 調整腰靠高度（出處：chair_adjustment.txt）' + pa.ACTION_WARNING + '\n\n'
        '💪 長期預防\n- 每天訓練核心穩定肌群（出處：recline.txt）\n\n'
        '⏰ 提醒\n記得定時起身活動。'
    )

    def test_filenames_removed_and_references_appended(self):
        out = pa._present_sources(self.REPLY)
        self.assertNotIn('.txt', out)
        self.assertNotIn('出處：', out)
        self.assertIn('1. 坐直，啟動核心：輕輕收緊腹部（約 30% 力道）\n', out)
        self.assertIn('過度後仰會增加腰椎壓力。', out)
        self.assertIn(pa.ACTION_WARNING, out)                     # 核對警告保留
        last = out.rstrip().split('\n')[-1]
        self.assertEqual(last, pa.REFERENCES_PREFIX + 'OSHA、CCOHS、Sensors（Odesola 2024）')

    def test_web_source_listed_separately_with_notice(self):
        out = pa._present_sources('✅ 立即改善\n1. 起身走動（出處：https://www.who.int/x）\n'
                                  '2. 調整腰靠（出處：chair_adjustment.txt）')
        lines = out.rstrip().split('\n')
        self.assertEqual(lines[0], pa.WEB_NOTICE)
        self.assertEqual(lines[-1], pa.WEB_REFERENCES_PREFIX + 'https://www.who.int/x')
        self.assertTrue(lines[-2].startswith(pa.REFERENCES_PREFIX))
        self.assertNotIn('https', lines[-2])

    def test_web_used_without_url_still_noticed(self):
        out = pa._present_sources('⚠️ 問題分析\n建議定時起身。', used_web=True)
        self.assertTrue(out.startswith(pa.WEB_NOTICE))
        self.assertNotIn(pa.WEB_REFERENCES_PREFIX, out)

    def test_knowledge_base_only_has_no_web_notice(self):
        self.assertNotIn('🌐', pa._present_sources(self.REPLY))

    def test_used_web_ignores_blocked_or_failed_search(self):
        ok = {'action': 'web_search', 'observation': '【網路搜尋結果｜僅可作為知識庫的補充說明】…'}
        blocked = {'action': 'web_search', 'observation': '錯誤：必須先呼叫 search_knowledge_base'}
        failed = {'action': 'web_search', 'observation': '【網路搜尋失敗：timeout】'}
        self.assertTrue(pa._used_web([blocked, ok]))
        self.assertFalse(pa._used_web([blocked, failed]))

    def test_refusal_untouched(self):
        refusal = '根據目前知識庫，我無法回答此問題，建議諮詢醫師。'
        self.assertEqual(pa._present_sources(refusal), refusal)

    def test_action_lists_specific_article_titles(self):
        """動作對到 參考資料.txt 中的那一條，列具體頁面標題，不只列機構名稱。"""
        out = pa._present_sources('✅ 伸展建議參考\n'
                                  '1. 頸部旋轉：慢慢把頭轉向一側（出處：neck_shoulder.txt）\n'
                                  '2. 胸口伸展：雙手在背後交握（出處：neck_shoulder.txt）')
        last = out.rstrip().split('\n')[-1]
        self.assertEqual(last, pa.REFERENCES_PREFIX + 'NHS〈Sitting exercises〉〈Flexibility exercises〉〈Neck pain〉')

    def test_unmatched_action_falls_back_to_institutions(self):
        out = pa._present_sources('✅ 伸展建議參考\n1. 完全無關的名稱（出處：neck_shoulder.txt）')
        self.assertIn('NHS', out.rstrip().split('\n')[-1])
        self.assertNotIn('〈', out.rstrip().split('\n')[-1])

    def test_clean_source_strips_verification_notes(self):
        self.assertEqual(pa._clean_source(' CCOHS〈Stretching at the Workstation〉「stretches for the neck」段（A）'),
                         'CCOHS〈Stretching at the Workstation〉')
        self.assertEqual(pa._clean_source(' Chen et al. 2018, Physical Therapy 98(1):40–62 摘要 Conclusions（A，11/14 核對）'),
                         'Chen et al. 2018, Physical Therapy 98(1):40–62')

    def test_unknown_file_has_no_reference_line(self):
        out = pa._present_sources('✅ 立即改善\n1. 伸展（出處：not_exist.txt）')
        self.assertNotIn(pa.REFERENCES_PREFIX, out)
        self.assertNotIn('.txt', out)
