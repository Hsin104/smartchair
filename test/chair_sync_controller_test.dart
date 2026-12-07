import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:smart_chair_app/state/chair_sync_controller.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('sync keeps historical posture separate from current occupancy', () async {
    SharedPreferences.setMockInitialValues({'auth_token': 'test-token'});
    final controller = ChairSyncController();
    addTearDown(controller.dispose);
    Map<String, Object?>? status = {
      'online': true,
      'current': {'posture': 'normal'},
    };
    final client = MockClient((request) async {
      final body = switch (request.url.path) {
        '/api/chair/status' => status,
        '/api/posture/history' => [{'posture': 'left'}],
        '/api/notification/history' => [{'id': 'old-reminder', 'posture': 'left'}],
        _ => null,
      };
      return http.Response(jsonEncode(body), body == null ? 503 : 200);
    });

    await http.runWithClient(() async {
      await controller.refreshFromServer();
      expect(controller.postureCode, 'normal');
      expect(controller.sessionOpenedAt, isNotNull);

      status = {'online': true, 'occupied': true};
      await controller.refreshFromServer();
      expect(controller.postureLabel, '等待坐姿資料');

      status = {
        'online': true,
        'active': true,
        'mine': false,
        'posture': null,
      };
      await controller.refreshFromServer();
      expect(controller.postureCode, 'waiting_for_posture');
      expect(controller.postureLabel, '使用中');

      for (final nextStatus in <Map<String, Object>?>[
        {'online': false, 'posture': 'left'},
        {'online': true, 'occupied': false, 'latest': {'posture': 'left'}},
        {'online': true, 'status': 'online'},
        null,
      ]) {
        status = nextStatus;
        await controller.refreshFromServer();
        expect(controller.postureLabel, '無人就坐');
        expect(controller.sessionOpenedAt, isNull);
        expect(controller.postureHistory.single['code'], 'left');
        expect(controller.notifications.single['id'], 'old-reminder');
      }
    }, () => client);
  });
}
