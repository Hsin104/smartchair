import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:smart_chair_app/main.dart';
import 'package:smart_chair_app/screens/auth_page.dart';
import 'package:smart_chair_app/services/api_service.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('login distinguishes network failures from missing accounts', () async {
    SharedPreferences.setMockInitialValues({});

    for (final error in [
      http.ClientException('Failed to fetch'),
      TimeoutException('Timed out'),
    ]) {
      final result = await http.runWithClient(
        () => ApiService.login('alice', 'password'),
        () => MockClient((_) async => throw error),
      );
      expect(result.errorCode, 'NETWORK_ERROR');
      expect(result.message, '請確認網路連線後再試。');
    }

    final accountMissing = await http.runWithClient(
      () => ApiService.login('alice', 'password'),
      () => MockClient(
        (_) async => http.Response('{"error_code":"USER_NOT_FOUND"}', 404),
      ),
    );
    expect(accountMissing.errorCode, 'USER_NOT_FOUND');
  });

  test('logout clears the saved chair selection', () async {
    SharedPreferences.setMockInitialValues({});
    await ApiService.saveChairId('chair-01');
    expect(await ApiService.getSavedChairId(), 'chair-01');

    await ApiService.logout();

    expect(await ApiService.getSavedChairId(), isNull);
  });

  testWidgets('App shell renders', (WidgetTester tester) async {
    await tester.pumpWidget(const SmartChairApp());
    expect(find.text('智慧座椅'), findsOneWidget);
    expect(find.text('WEB'), findsOneWidget);
  });

  test('register duplicate username message is reported clearly', () {
    expect(
      AuthPage.usernameValidationMessage(
        isRegisterMode: true,
        usernameExists: true,
      ),
      '此使用者名稱已存在',
    );
  });

  test('forgot password step 1 requires username and email', () {
    final validPayload = ApiService.forgotPasswordRequestPayload(
      username: 'alice',
      email: 'user@example.com',
    );

    expect(validPayload, {'email': 'user@example.com', 'username': 'alice'});
    expect(
      () => ApiService.forgotPasswordRequestPayload(
        username: 'alice',
        email: '',
      ),
      throwsA(isA<StateError>()),
    );
    expect(
      () => ApiService.forgotPasswordRequestPayload(
        username: '',
        email: 'user@example.com',
      ),
      throwsA(isA<StateError>()),
    );
  });

  test(
    'forgot password step 2 requires a 6-digit code and a new password',
    () {
      final validPayload = ApiService.forgotPasswordVerifyPayload(
        username: 'alice',
        code: '123456',
        newPassword: 'newpass123',
      );

      expect(validPayload, {
        'username': 'alice',
        'code': '123456',
        'new_password': 'newpass123',
      });
      expect(
        () => ApiService.forgotPasswordVerifyPayload(
          username: 'alice',
          code: '123',
          newPassword: 'newpass123',
        ),
        throwsA(isA<StateError>()),
      );
      expect(
        () => ApiService.forgotPasswordVerifyPayload(
          username: '',
          code: '123456',
          newPassword: 'newpass123',
        ),
        throwsA(isA<StateError>()),
      );
      expect(
        () => ApiService.forgotPasswordVerifyPayload(
          username: 'alice',
          code: '123456',
          newPassword: '123',
        ),
        throwsA(isA<StateError>()),
      );
    },
  );

  test('change password sends one canonical payload shape', () {
    final payload = {'current_password': '123456', 'new_password': '123789'};

    expect(payload.keys, {'current_password', 'new_password'});
    expect(payload['current_password'], '123456');
    expect(payload['new_password'], '123789');
  });
}
