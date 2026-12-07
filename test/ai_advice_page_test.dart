import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:smart_chair_app/screens/ai_advice_page.dart';
import 'package:smart_chair_app/state/chair_sync_controller.dart';
import 'package:smart_chair_app/state/wellness_controller.dart';

void main() {
  const reference = '📚 參考資料：OSHA、CCOHS、Sensors（Odesola 2024）';
  const limit = '今天的 AI 建議已達 20 次上限，請明天再試';
  const failed = 'AI 服務回應逾時，請稍後再試';
  final exercise = {
    'id': 1,
    'name': '側身伸展',
    'duration_sec': 30.0,
    'youtube_url': 'https://www.youtube.com/watch?v=example',
  };

  for (final scenario in ['normal', 'right', 'limit', 'failed', 'retry']) {
    testWidgets('AI advice handles $scenario', (tester) async {
      SharedPreferences.setMockInitialValues({'auth_token': 'test-token'});
      final posture = scenario == 'right' ? 'right' : 'normal';
      final chair = ChairSyncController()
        ..postureCode = posture
        ..postureLabel = '過度後仰';
      final wellness = WellnessController();
      addTearDown(chair.dispose);
      addTearDown(wellness.dispose);

      var submissions = 0;
      var statusQueries = 0;
      final client = MockClient((request) async {
        if (request.method == 'POST') {
          submissions++;
          expect(jsonDecode(request.body)['posture'], posture);
          return scenario == 'limit'
              ? _response(429, {
                  'error_code': 'AGENT_DAILY_LIMIT',
                  'message': 'Too many requests',
                  'error': limit,
                })
              : _response(202, {'job_id': '123'});
        }
        if (request.url.path.endsWith('/stretch-plan')) {
          return _response(200, {
            'exercises': [exercise],
          });
        }
        expect(request.url.path, endsWith('/agent/jobs/123'));
        statusQueries++;
        if (scenario == 'retry' && statusQueries == 1) {
          throw TimeoutException('Status request timed out');
        }
        if (scenario == 'retry' && statusQueries == 2) {
          throw http.ClientException('Connection interrupted');
        }
        if (scenario == 'failed') {
          return _response(200, {
            'status': 'failed',
            'message': 'Failed',
            'error': failed,
          });
        }
        return _response(200, {
          'status': 'done',
          'advice': '請維持良好坐姿。\n$reference',
          'steps': [
            {
              'action_input': {'duration': 30.0},
            },
          ],
          'recommended_exercises': scenario == 'right' ? [exercise] : [],
        });
      });

      await http.runWithClient(() async {
        await tester.pumpWidget(
          MaterialApp(
            home: AiAdvicePage(
              controller: chair,
              isLoggedIn: true,
              wellnessController: wellness,
            ),
          ),
        );
        final label = posture == 'right' ? '身體右傾' : '姿勢正常';
        expect(find.text('目前姿勢：$label'), findsOneWidget);
        final button = find.text('取得 AI 建議');
        await tester.ensureVisible(button);
        await tester.tap(button);
        await tester.pumpAndSettle();

        if (scenario == 'limit' || scenario == 'failed') {
          expect(
            find.text(scenario == 'limit' ? limit : failed),
            findsOneWidget,
          );
          return;
        }
        expect(find.text(reference, findRichText: true), findsOneWidget);
        if (scenario == 'retry') {
          expect(submissions, 1);
          expect(statusQueries, 3);
        }
        expect(
          find.text('推薦伸展影片'),
          scenario == 'right' ? findsOneWidget : findsNothing,
        );
        final prefs = await SharedPreferences.getInstance();
        expect(jsonDecode(prefs.getString('wellness_guest_dailyTasks')!), [
          exercise,
        ]);
      }, () => client);
    });
  }
}

http.Response _response(int status, Map<String, dynamic> body) {
  return http.Response(
    jsonEncode(body),
    status,
    headers: {'content-type': 'application/json; charset=utf-8'},
  );
}
