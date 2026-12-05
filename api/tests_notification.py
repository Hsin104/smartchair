"""
通知歷史 GET /api/notification/history 的測試（需要資料庫）：
    python manage.py test api.tests_notification
"""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from api.models import Notification, User


class NotificationHistoryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('reader', password='pw-123456')
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {Token.objects.create(user=self.user).key}')
        self.now = timezone.now()

    def add(self, minutes_ago, kind, user=None, message=''):
        n = Notification.objects.create(user=user or self.user, kind=kind, message=message or kind)
        Notification.objects.filter(pk=n.pk).update(timestamp=self.now - timedelta(minutes=minutes_ago))

    def get(self, **params):
        return self.client.get('/api/notification/history', params)

    def test_weekly_not_pushed_out_by_many_reminders(self):
        for week in range(5):                                    # 5 份週報，每週一份
            self.add(week * 7 * 24 * 60 + 1, 'weekly', message=f'week-{week}')
        for i in range(300):                                     # 之後累積 300 筆坐姿提醒
            self.add(i, 'posture')
        res = self.get(kind='weekly', limit=3)
        self.assertEqual(res.status_code, 200)
        self.assertEqual([n['message'] for n in res.data['notifications']], ['week-0', 'week-1', 'week-2'])
        self.assertEqual(res.data['count'], 3)

    def test_only_own_notifications(self):
        self.add(1, 'weekly', user=User.objects.create_user('someone'))
        self.add(2, 'weekly', message='mine')
        res = self.get(kind='weekly')
        self.assertEqual([n['message'] for n in res.data['notifications']], ['mine'])

    def test_without_kind_unchanged(self):
        self.add(1, 'posture')
        self.add(2, 'weekly')
        self.add(3, 'auto_checkout')
        res = self.get()
        self.assertEqual([n['kind'] for n in res.data['notifications']], ['posture', 'weekly', 'auto_checkout'])

    def test_invalid_params_return_400(self):
        for params in ({'kind': 'daily'}, {'limit': 'abc'}, {'limit': 0}, {'limit': 201}):
            self.assertEqual(self.get(**params).status_code, 400, params)
        self.assertEqual(self.get(limit=200).status_code, 200)

    def test_requires_login(self):
        self.assertEqual(APIClient().get('/api/notification/history').status_code, 401)
