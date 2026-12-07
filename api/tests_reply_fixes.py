"""12/07 正式環境實測發現的三個問題（不呼叫 OpenAI）：
1. 「請把久坐提醒改成 25 分鐘」被範疇判斷擋掉 → 範疇判斷提示詞要把調整椅子提醒設定列為可回答
2. 拒答時仍附伸展影片 → 拒答與範疇判斷失敗的保守訊息不附動作卡片
3. get_posture_history 顯示 UTC 時間（20:08 顯示成 12:08）→ 轉成台北時間
"""

from datetime import datetime, timezone as dt_timezone
from unittest import mock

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
