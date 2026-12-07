"""
韌體 2.0 配合項目（11/21）的測試（需要資料庫）：
    python manage.py test api.tests_chair
    - 電量：存最後一次 power、沒偵測到電池時不存數值、椅子狀態 API 回傳
    - 舊韌體 topic（chair/pressure/01 等）已移除
    - 綠環半徑 0.055（硬體建議）
"""

from unittest import mock

from django.test import TestCase
from rest_framework.test import APIClient

from api import calibration
from api.chairs import (
    battery_json, device_id_from_status_topic, device_id_from_topic, motor_topic, update_battery,
)
from datetime import timedelta

from django.utils import timezone

from api.models import Chair, ChairSession, MotorLog, PostureRecord, User
from api.views import OTHER_USER

SYNC = {'device_id': 'chair_TEST01', 'type': 'sync', 'norm': [0] * 11,
        'power': {'voltage_v': 7.567, 'battery_pct': 65, 'battery_present': True}}


class BatteryTests(TestCase):
    def setUp(self):
        self.chair = Chair.objects.create(device_id='chair_TEST01')

    def test_sync_payload_updates_battery(self):
        self.assertTrue(update_battery(self.chair, SYNC))
        self.chair.refresh_from_db()
        self.assertEqual((self.chair.battery_pct, self.chair.battery_voltage, self.chair.battery_present),
                         (65, 7.567, True))

    def test_change_payload_without_power_keeps_last_value(self):
        update_battery(self.chair, SYNC)
        self.assertFalse(update_battery(self.chair, {'type': 'change', 'norm': [0] * 11}))
        self.chair.refresh_from_db()
        self.assertEqual(self.chair.battery_pct, 65)

    def test_no_battery_detected_stores_no_numbers(self):
        update_battery(self.chair, {'power': {'voltage_v': 0.1, 'battery_pct': 0, 'battery_present': False}})
        self.chair.refresh_from_db()
        self.assertIs(self.chair.battery_present, False)
        self.assertIsNone(self.chair.battery_pct)
        self.assertIsNone(self.chair.battery_voltage)

    def test_status_api_returns_battery(self):
        client = APIClient()
        client.force_authenticate(User.objects.create_user('viewer', password='pw-123456'))
        res = client.get('/api/chair/status', {'device_id': 'chair_TEST01'})
        self.assertIsNone(res.data['battery'])          # 還沒收到過
        update_battery(self.chair, SYNC)
        res = client.get('/api/chair/status', {'device_id': 'chair_TEST01'})
        self.assertEqual(res.data['battery']['percent'], 65)
        self.assertTrue(res.data['battery']['present'])
        listed = next(c for c in client.get('/api/chairs').data['chairs'] if c['device_id'] == 'chair_TEST01')
        self.assertEqual(listed['battery']['voltage'], 7.567)

    def test_battery_json_none_before_first_report(self):
        self.assertIsNone(battery_json(self.chair))


class TopicTests(TestCase):
    def test_new_topics_still_parsed(self):
        self.assertEqual(device_id_from_topic('chair/chair_A1B2C3/pressure', {}), 'chair_A1B2C3')
        self.assertEqual(device_id_from_status_topic('chair/chair_A1B2C3/vibration/status'), 'chair_A1B2C3')
        self.assertEqual(motor_topic('chair_A1B2C3'), 'chair/chair_A1B2C3/vibration/cmd')

    def test_legacy_topics_removed(self):
        self.assertIsNone(device_id_from_topic('chair/pressure/01', {'device_id': 'chair_01'}))
        self.assertIsNone(device_id_from_status_topic('chair/vibration/01/status'))
        self.assertEqual(motor_topic('chair_01'), 'chair/chair_01/vibration/cmd')


class NeutralRadiusTests(TestCase):
    def test_pushed_neutral_uses_hardware_radius(self):
        chair = Chair.objects.create(device_id='chair_TEST02')
        with mock.patch('api.calibration.publish_json', return_value=True) as pub:
            calibration.push_neutral(chair)
        payload = pub.call_args[0][1]
        self.assertEqual(payload['normal_radius'], 0.055)
        self.assertEqual(calibration.STABILITY_LIMIT, 0.035)


class ChairPrivacyTests(TestCase):
    """12/07：椅子狀態不透露別人的帳號、沒入座不能觸發馬達、同一張椅子只能有一筆進行中入座。"""

    def setUp(self):
        self.chair = Chair.objects.create(device_id='chair_TEST03', online=True)
        self.alice = User.objects.create_user('alice', password='pw-123456')
        self.bob = User.objects.create_user('bob', password='pw-654321')
        ChairSession.objects.create(user=self.alice, chair=self.chair)

    def client_for(self, user=None):
        c = APIClient()
        if user:
            c.force_authenticate(user)
        return c

    def listed(self, client):
        return next(c for c in client.get('/api/chairs').data['chairs'] if c['device_id'] == 'chair_TEST03')

    def test_chair_list_anonymous_hides_username(self):
        row = self.listed(self.client_for())
        self.assertTrue(row['active'])
        self.assertFalse(row['mine'])
        self.assertEqual(row['username'], OTHER_USER)
        self.assertIsNone(row['since'])

    def test_chair_list_other_user_hides_username(self):
        row = self.listed(self.client_for(self.bob))
        self.assertEqual((row['username'], row['since'], row['mine']), (OTHER_USER, None, False))

    def test_chair_list_own_chair_shows_self(self):
        row = self.listed(self.client_for(self.alice))
        self.assertEqual((row['username'], row['mine']), ('alice', True))
        self.assertIsNotNone(row['since'])

    def status(self, user):
        return self.client_for(user).get('/api/chair/status', {'device_id': 'chair_TEST03'}).data

    def record(self, user, posture, seconds_ago=0):
        r = PostureRecord.objects.create(user=user, posture=posture, chair=self.chair)
        PostureRecord.objects.filter(pk=r.pk).update(timestamp=timezone.now() - timedelta(seconds=seconds_ago))

    def test_status_shows_own_current_posture(self):
        self.record(self.alice, 'normal', 30)
        self.record(self.alice, 'recline', 2)
        st = self.status(self.alice)
        self.assertEqual((st['posture'], st['posture_display']), ('recline', '過度後仰'))

    def test_status_hides_other_users_posture(self):
        self.record(self.alice, 'recline', 2)
        self.assertIsNone(self.status(self.bob)['posture'])

    def test_status_no_posture_when_stale_empty_or_offline(self):
        self.record(self.alice, 'recline', 90)
        self.assertIsNone(self.status(self.alice)['posture'])        # 超過 60 秒
        self.record(self.alice, 'empty', 1)
        self.assertIsNone(self.status(self.alice)['posture'])        # 最後一筆是無人就坐
        self.record(self.alice, 'left', 0)
        Chair.objects.filter(pk=self.chair.pk).update(online=False)
        self.assertIsNone(self.status(self.alice)['posture'])        # 椅子離線

    def test_chair_list_empty_chair(self):
        ChairSession.objects.update(is_active=False)
        row = self.listed(self.client_for())
        self.assertEqual((row['active'], row['username']), (False, None))

    def test_status_requires_login(self):
        res = self.client_for().get('/api/chair/status', {'device_id': 'chair_TEST03'})
        self.assertEqual(res.status_code, 401)

    def test_status_other_user_hidden(self):
        res = self.client_for(self.bob).get('/api/chair/status', {'device_id': 'chair_TEST03'})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.data['active'])
        self.assertEqual((res.data['username'], res.data['since'], res.data['calibrated']), (OTHER_USER, None, False))

    def test_status_own_chair(self):
        res = self.client_for(self.alice).get('/api/chair/status', {'device_id': 'chair_TEST03'})
        self.assertEqual((res.data['username'], res.data['mine']), ('alice', True))

    def test_motor_trigger_requires_checkin(self):
        with mock.patch('api.views.publish_motor_command') as pub:
            res = self.client_for(self.bob).post('/api/motor/trigger', {'posture': 'left'}, format='json')
        self.assertEqual(res.status_code, 409)
        pub.assert_not_called()
        self.assertFalse(MotorLog.objects.filter(user=self.bob).exists())

    def test_motor_trigger_goes_to_own_chair(self):
        with mock.patch('api.views.publish_motor_command', return_value=1) as pub:
            res = self.client_for(self.alice).post('/api/motor/trigger', {'posture': 'left'}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(pub.call_args.kwargs['topic'], 'chair/chair_TEST03/vibration/cmd')

    def test_checkin_replaces_previous_user(self):
        with mock.patch('api.calibration.publish_json', return_value=True):
            res = self.client_for(self.bob).post('/api/chair/checkin', {'device_id': 'chair_TEST03'}, format='json')
        self.assertEqual(res.status_code, 200)
        active = ChairSession.objects.filter(chair=self.chair, is_active=True)
        self.assertEqual([s.user.username for s in active], ['bob'])

    def test_db_rejects_second_active_session(self):
        from django.db import IntegrityError, transaction
        with self.assertRaises(IntegrityError), transaction.atomic():
            ChairSession.objects.create(user=self.bob, chair=self.chair)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ChairSession.objects.create(user=self.alice, chair=Chair.objects.create(device_id='chair_TEST04'))
