"""AI 建議每日次數上限，以及只有入座在線椅子時才能使用（POST /api/agent/jobs、POST /api/agent）。"""

from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from api.models import AgentJob, Chair, ChairSession, User


def seat(user, online=True):
    chair = Chair.objects.create(device_id=f'chair_q_{user.username}', online=online)
    ChairSession.objects.create(user=user, chair=chair)
    return chair


@override_settings(AGENT_DAILY_LIMIT=2, AGENT_DAILY_LIMIT_EXEMPT=['eval_bot'])
class AgentDailyLimitTests(TestCase):

    def client_for(self, username, seated=True):
        user = User.objects.create_user(username, password='pw-123456')
        if seated:
            seat(user)
        client = APIClient()
        client.force_authenticate(user)
        return user, client

    def post(self, client):
        # 每次問不同的問題（相同問題 5 分鐘內會沿用同一筆任務，見 AgentRequiresSeatedTests）
        self.n = getattr(self, 'n', 0) + 1
        return client.post('/api/agent/jobs', {'posture': 'left', 'user_message': f'問題{self.n}'}, format='json')

    def test_third_request_is_rejected(self):
        _, client = self.client_for('alice')
        self.assertEqual(self.post(client).status_code, 202)
        self.assertEqual(self.post(client).status_code, 202)
        res = self.post(client)
        self.assertEqual(res.status_code, 429)
        self.assertEqual(res.data['error_code'], 'AGENT_DAILY_LIMIT')

    def test_failed_jobs_do_not_count(self):
        user, client = self.client_for('bob')
        for _ in range(2):
            AgentJob.objects.create(user=user, posture='left', status=AgentJob.STATUS_FAILED)
        self.assertEqual(self.post(client).status_code, 202)

    def test_limit_is_per_user(self):
        _, a = self.client_for('carol')
        _, b = self.client_for('dave')
        self.post(a), self.post(a)
        self.assertEqual(self.post(a).status_code, 429)
        self.assertEqual(self.post(b).status_code, 202)

    def test_exempt_user_is_not_limited(self):
        _, client = self.client_for('eval_bot', seated=False)   # 評測帳號也不需要入座
        for _ in range(3):
            self.assertEqual(self.post(client).status_code, 202)

    def test_exempt_user_same_question_not_reused(self):
        user, client = self.client_for('eval_bot', seated=False)   # 評測會重複同一題量一致性
        for _ in range(3):
            client.post('/api/agent/jobs', {'posture': 'left'}, format='json')
        self.assertEqual(AgentJob.objects.filter(user=user).count(), 3)


@override_settings(AGENT_DAILY_LIMIT=20, AGENT_DAILY_LIMIT_EXEMPT=['eval_bot'])
class AgentRequiresSeatedTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user('seat_user', password='pw-123456')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def post(self, posture='left', url='/api/agent/jobs'):
        return self.client.post(url, {'posture': posture}, format='json')

    def assert_not_seated(self, res):
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.data['error'], '請先入座，等椅子偵測到坐姿後再取得 AI 建議。')
        self.assertFalse(AgentJob.objects.exists())

    def test_not_seated_rejected_before_creating_job(self):
        self.assert_not_seated(self.post())

    def test_offline_chair_rejected(self):
        seat(self.user, online=False)
        self.assert_not_seated(self.post())

    def test_seated_on_online_chair_accepted(self):
        seat(self.user)
        self.assertEqual(self.post().status_code, 202)

    def test_seated_but_no_real_posture_rejected(self):
        seat(self.user)
        for posture in ('empty', 'occupied', ''):
            self.assertEqual(self.post(posture).status_code, 400, posture)
        self.assertFalse(AgentJob.objects.exists())

    def test_old_sync_endpoint_also_requires_seat(self):
        with mock.patch('api.views.get_advice') as advice:
            self.assert_not_seated(self.post(url='/api/agent'))
            advice.assert_not_called()

    def post_msg(self, posture='left', message=''):
        return self.client.post('/api/agent/jobs', {'posture': posture, 'user_message': message}, format='json')

    def test_repeat_request_reuses_job(self):
        seat(self.user)
        first = self.post_msg(message='脖子很痠')
        again = self.post_msg(message='  脖子很痠 ')        # 前後空白不同也算同一個問題
        self.assertEqual(again.status_code, 202)
        self.assertEqual(again.data['job_id'], first.data['job_id'])
        self.assertFalse(first.data['reused'])
        self.assertTrue(again.data['reused'])
        self.assertEqual(AgentJob.objects.count(), 1)

    def test_done_job_is_reused_failed_is_not(self):
        seat(self.user)
        first = self.post_msg()
        AgentJob.objects.update(status=AgentJob.STATUS_DONE)
        self.assertEqual(self.post_msg().data['job_id'], first.data['job_id'])
        AgentJob.objects.update(status=AgentJob.STATUS_FAILED)
        self.assertNotEqual(self.post_msg().data['job_id'], first.data['job_id'])

    def test_different_question_or_posture_or_old_job_creates_new(self):
        seat(self.user)
        first = self.post_msg(message='脖子很痠')
        self.assertNotEqual(self.post_msg(message='腰很痠').data['job_id'], first.data['job_id'])
        self.assertNotEqual(self.post_msg(posture='right', message='脖子很痠').data['job_id'], first.data['job_id'])
        AgentJob.objects.update(created_at=timezone.now() - timedelta(minutes=6))
        self.assertNotEqual(self.post_msg(message='脖子很痠').data['job_id'], first.data['job_id'])
        self.assertEqual(AgentJob.objects.count(), 4)

    @override_settings(AGENT_DAILY_LIMIT=1)
    def test_reuse_not_blocked_by_daily_limit(self):
        seat(self.user)
        first = self.post_msg()
        self.assertEqual(self.post_msg().data['job_id'], first.data['job_id'])   # 已達上限，但重複提問仍回原任務
        self.assertEqual(self.post_msg(message='別的問題').status_code, 429)

    def test_other_users_job_not_reused(self):
        seat(self.user)
        other = User.objects.create_user('other_u', password='pw-123456')
        seat(other)
        AgentJob.objects.create(user=other, posture='left')
        self.post_msg()
        self.assertEqual(AgentJob.objects.filter(user=self.user).count(), 1)

    def test_staff_not_required_to_sit(self):
        self.user.is_staff = True
        self.user.save()
        self.assertEqual(self.post().status_code, 202)
