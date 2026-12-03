"""AI 建議每日次數上限（POST /api/agent/jobs）。"""

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.models import AgentJob, User


@override_settings(AGENT_DAILY_LIMIT=2, AGENT_DAILY_LIMIT_EXEMPT=['eval_bot'])
class AgentDailyLimitTests(TestCase):

    def client_for(self, username):
        user = User.objects.create_user(username, password='pw-123456')
        client = APIClient()
        client.force_authenticate(user)
        return user, client

    def post(self, client):
        return client.post('/api/agent/jobs', {'posture': 'left'}, format='json')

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
        _, client = self.client_for('eval_bot')
        for _ in range(3):
            self.assertEqual(self.post(client).status_code, 202)
