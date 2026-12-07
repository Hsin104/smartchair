import 'dart:async';
import 'package:flutter/material.dart';
import '../services/api_service.dart';
import '../services/browser_notification_stub.dart'
    if (dart.library.html) '../services/browser_notification_web.dart';

class ChairSyncController extends ChangeNotifier {
  ChairSyncController() : sessionOpenedAt = null;

  String postureLabel = '';
  String postureCode = '';
  int postureScore = 0;
  bool isGoodPosture = false;
  String latestAdvice = '等待後端資料同步';
  DateTime? sessionOpenedAt;
  DateTime updatedAt = DateTime.now();
  DateTime lastBackendSyncAt = DateTime.now();
  bool _lastPostureWasSedentary = false;
  ChairBattery? chairBattery;
  bool chairOnline = false;
  final Set<String> _knownNotificationIds = {};
  bool _notificationHistoryLoaded = false;

  Timer? _syncTimer;
  Timer? _todayTimer;
  int _syncGeneration = 0;
  double sittingMinutes = 0;
  List<Map<String, dynamic>> todayPostures = [];

  final List<Map<String, dynamic>> notifications = [];
  final List<Map<String, dynamic>> postureHistory = [];

  void updatePosture({
    required String code,
    required String label,
    required int score,
    required String advice,
    required bool isGood,
  }) {
    postureCode = code;
    postureLabel = label;
    postureScore = score;
    isGoodPosture = isGood;
    latestAdvice = _cleanAdviceText(advice);
    updatedAt = DateTime.now();

    addPostureHistory(label: label, score: score, isGood: isGood);

    notifyListeners();
  }

  void addPostureHistory({
    required String label,
    required int score,
    required bool isGood,
  }) {
    postureHistory.add({
      'label': label,
      'score': score,
      'isGood': isGood,
      'time': DateTime.now(),
    });
    if (postureHistory.length > 100) postureHistory.removeAt(0);
  }

  void clearNotifications() {
    notifications.clear();
    notifyListeners();
  }

  void clearPostureHistory() {
    postureHistory.clear();
    notifyListeners();
  }

  void startSession() {
    sessionOpenedAt ??= DateTime.now();
    notifyListeners();
  }

  void stopSession() {
    sessionOpenedAt = null;
    _lastPostureWasSedentary = false;
    chairBattery = null;
    chairOnline = false;
    notifyListeners();
  }

  @override
  void dispose() {
    stopAutoSync();
    super.dispose();
  }

  /// 定時同步最新姿勢與通知，並以較低頻率更新當日統計。
  void startAutoSync({Duration interval = const Duration(seconds: 5)}) {
    stopAutoSync();
    _syncTimer = Timer.periodic(interval, (_) async {
      await _pullFromServer();
    });
    _todayTimer = Timer.periodic(
      const Duration(seconds: 45),
      (_) async => _pullPostureToday(),
    );
    // 首次進入時立即取資料，畫面無須等到第一個同步週期。
    _pullFromServer();
    _pullPostureToday();
  }

  Future<void> refreshFromServer() async {
    await Future.wait([_pullFromServer(), _pullPostureToday()]);
  }

  void stopAutoSync() {
    // 取消計時器後，忽略已送出但尚未回來的同步結果。
    _syncGeneration++;
    _syncTimer?.cancel();
    _syncTimer = null;
    _todayTimer?.cancel();
    _todayTimer = null;
  }

  Future<void> _pullPostureToday() async {
    final generation = _syncGeneration;
    final data = await ApiService.getPostureToday();
    if (generation != _syncGeneration || data == null) return;
    final postures = data['postures'];
    sittingMinutes = (data['sitting_minutes'] as num?)?.toDouble() ?? 0;
    todayPostures = postures is List
        ? postures
              .whereType<Map>()
              .map((item) => item.cast<String, dynamic>())
              .where((item) => item['posture']?.toString() != 'empty')
              .toList()
        : [];
    notifyListeners();
  }

  Future<List<Map<String, dynamic>>> getRecentWeeklyReports() async {
    const count = 3;
    final response = await ApiService.getNotificationHistory(
      limit: count,
      kind: 'weekly',
    );
    var reports = response.where((item) => item['kind'] == 'weekly').toList();
    if (reports.length < count) {
      // Older backends may ignore the kind filter.
      final history = await ApiService.getNotificationHistory(limit: 200);
      final fallback = history
          .where((item) => item['kind'] == 'weekly')
          .toList();
      if (fallback.length > reports.length) {
        reports = fallback;
      }
    }
    final dates = {
      for (final report in reports)
        report: DateTime.tryParse(
          (report['timestamp'] ?? report['time'] ?? '').toString(),
        ),
    };
    if (dates.values.every((date) => date != null)) {
      reports.sort((a, b) => dates[b]!.compareTo(dates[a]!));
    }
    return reports.take(count).map(_notificationEntry).toList();
  }

  Future<void> _pullFromServer() async {
    final generation = _syncGeneration;
    try {
      // Pull latest posture history and notification history
      final history = await ApiService.getPostureHistory(limit: 1);
      final notificationHistory = await ApiService.getNotificationHistory(
        limit: 50,
      );
      final chairStatus = await ApiService.getChairStatus();
      if (generation != _syncGeneration) return;
      chairOnline = chairStatus?['online'] == true;
      if (chairStatus != null) {
        chairBattery = ChairBattery.fromJson(chairStatus['battery']);
      }

      // 目前入座狀態只看連線中的椅子，歷史坐姿只保留在紀錄清單。
      if (chairStatus == null || !chairOnline || _isExplicitlyEmpty(chairStatus)) {
        _applyPosturePayload(const {'posture': 'empty'});
      } else {
        _applyPosturePayload({...chairStatus, ..._postureSource(chairStatus)});
      }
      if (history.isNotEmpty) postureHistory.clear();
      for (final item in history) {
        final label =
            item['posture'] as String? ?? item['label'] as String? ?? '未知';
        final score = ApiService.toScore(label);
        final isGood = label == 'normal' || label == '姿勢正常';
        final parsedTime = DateTime.tryParse(
          item['timestamp']?.toString() ?? '',
        )?.toLocal();
        postureHistory.add({
          'code': label,
          'label':
              item['posture_display']?.toString() ??
              ApiService.toDisplayName(label),
          'score': score,
          'isGood': isGood,
          'time': parsedTime ?? DateTime.now(),
        });
      }

      lastBackendSyncAt = DateTime.now();

      // Update notifications from history list
      notifications.clear();
      for (final n in notificationHistory) {
        final notificationId = n['id']?.toString();
        final isNewAutoCheckout =
            _notificationHistoryLoaded &&
            n['kind']?.toString() == 'auto_checkout' &&
            notificationId != null &&
            !_knownNotificationIds.contains(notificationId);
        notifications.add(_notificationEntry(n));
        if (notificationId != null) {
          _knownNotificationIds.add(notificationId);
        }
        if (isNewAutoCheckout) {
          unawaited(
            showBrowserNotification(
              '智慧座椅自动离座',
              n['message']?.toString() ?? '请回到 App 重新入座。',
            ),
          );
        }
      }
      _notificationHistoryLoaded = true;

      notifyListeners();
    } catch (_) {
      // ignore network errors; keep current local state
    }
  }

  Map<String, dynamic> _notificationEntry(Map<String, dynamic> item) {
    final displayPosture = _notificationPostureLabel(item);
    final kind = item['kind']?.toString() ?? 'posture';
    final isWeekly = kind == 'weekly';
    final time = _notificationTime(item);
    return {
      'id': item['id']?.toString(),
      'title': isWeekly ? '週報' : displayPosture,
      'time': time.isNotEmpty ? time : _formatNow(),
      'message': _notificationMessage(item, displayPosture),
      'kind': kind,
      'icon': Icons.notifications_active_rounded,
      'color': isWeekly
          ? const Color(0xFF2563EB)
          : ApiService.postureColor(displayPosture),
    };
  }

  String _formatNow() {
    final now = TimeOfDay.now();
    return '${now.hour.toString().padLeft(2, '0')}:${now.minute.toString().padLeft(2, '0')}';
  }

  void _applyPosturePayload(Map<String, dynamic> source) {
    final code = _postureCodeFrom(source);
    final backendDisplay = source['posture_display']?.toString().trim();
    final displayName =
        code == ApiService.waitingForPosture && source['mine'] == false
        ? '使用中'
        : code == 'empty' || code == ApiService.waitingForPosture
        ? ApiService.toDisplayName(code)
        : backendDisplay?.isNotEmpty == true
        ? backendDisplay!
        : code.isEmpty
        ? '等待同步'
        : ApiService.toDisplayName(code);
    final score = ApiService.toScore(code);
    final isSedentary =
        code == 'sedentary' ||
        displayName.contains('久坐') ||
        displayName.contains('sedentary');
    final shouldResetTimer =
        _lastPostureWasSedentary && !isSedentary && code.isNotEmpty;

    postureCode = code;
    postureLabel = displayName;
    postureScore = score;
    isGoodPosture = code == 'normal' || displayName == '姿勢正常';
    latestAdvice = code == 'empty' || code == ApiService.waitingForPosture
        ? ''
        : _cleanAdviceText(
            source['physio_advice']?.toString() ??
                source['advice']?.toString() ??
                (isGoodPosture ? '目前姿勢良好，請繼續維持。' : '請依照後端建議調整姿勢。'),
          );

    if (code == 'empty') {
      sessionOpenedAt = null;
      _lastPostureWasSedentary = false;
    } else if (code.isNotEmpty) {
      if (sessionOpenedAt == null || shouldResetTimer) {
        sessionOpenedAt = DateTime.now();
      }
    }

    _lastPostureWasSedentary = isSedentary;
  }

  String _cleanAdviceText(String text) {
    return text.replaceAll('**', '').trim();
  }

  Map<String, dynamic> _postureSource(Map<String, dynamic> payload) {
    for (final key in ['latest', 'current', 'posture_data', 'data']) {
      final value = payload[key];
      if (value is Map) {
        return value.cast<String, dynamic>();
      }
    }
    return payload;
  }

  bool _isExplicitlyEmpty(Map<String, dynamic> payload) =>
      (payload['occupied'] ?? payload['is_occupied'] ?? payload['active']) == false;

  String _postureCodeFrom(Map<String, dynamic> payload) {
    final occupied =
        payload['occupied'] ?? payload['is_occupied'] ?? payload['active'];
    if (_isExplicitlyEmpty(payload)) {
      return 'empty';
    }

    for (final key in [
      'posture',
      'posture_code',
      'current_posture',
      'status',
      'state',
      'label',
    ]) {
      final value = payload[key]?.toString().trim();
      if (value != null && value.isNotEmpty) {
        if (occupied == true && value.toLowerCase() == 'no_data') {
          return ApiService.waitingForPosture;
        }
        final code = _normalizePostureCode(value);
        // 連線狀態本身無法代表是否有人入座。
        if ((key == 'status' || key == 'state') &&
            ApiService.toDisplayName(code) == code) {
          continue;
        }
        return code;
      }
    }

    return occupied == true ? ApiService.waitingForPosture : 'empty';
  }

  String _normalizePostureCode(String value) {
    switch (value.toLowerCase()) {
      case 'occupied':
      case 'seated':
      case 'sitting':
      case '有人入座':
        return ApiService.waitingForPosture;
      case 'unoccupied':
      case 'empty':
      case 'none':
      case 'no_data':
      case '無人就坐':
      case '無人入座':
        return 'empty';
      default:
        return value;
    }
  }

  String _notificationPostureLabel(Map<String, dynamic> item) {
    for (final key in ['posture', 'posture_code', 'posture_display', 'label']) {
      final raw = item[key]?.toString().trim();
      if (raw != null && raw.isNotEmpty) {
        final displayName = ApiService.toDisplayName(raw);
        if (displayName != '姿勢正常' &&
            displayName != 'normal' &&
            displayName != 'notification' &&
            displayName != 'alert') {
          return displayName;
        }
      }
    }

    final message =
        item['message']?.toString().trim() ??
        item['content']?.toString().trim() ??
        item['description']?.toString().trim() ??
        '';
    final parsed = RegExp(
      r'坐姿(?:提醒|通知)\s*[:：]\s*([^，。,.]+)',
    ).firstMatch(message);
    if (parsed != null) {
      return parsed.group(1)?.trim() ?? '姿勢提醒';
    }

    final quoted = RegExp(r'目前姿勢為[「"]([^」"]+)[」"]').firstMatch(message);
    if (quoted != null) {
      return quoted.group(1)?.trim() ?? '姿勢提醒';
    }

    return '姿勢提醒';
  }

  String _notificationMessage(Map<String, dynamic> item, String postureLabel) {
    final message =
        item['message']?.toString().trim() ??
        item['content']?.toString().trim() ??
        item['description']?.toString().trim();
    if (message != null && message.isNotEmpty) {
      final cleaned = message
          .replaceAll('通知', '提醒')
          .replaceAll(RegExp(r'^坐姿提醒\s*[:：]\s*'), '');
      return '坐姿提醒：$cleaned';
    }

    return '坐姿提醒：$postureLabel，請調整坐姿。';
  }

  String _notificationTime(Map<String, dynamic> item) {
    final raw = item['timestamp']?.toString() ?? item['time']?.toString() ?? '';
    if (raw.isEmpty) return '';

    final parsed = DateTime.tryParse(raw)?.toLocal();
    if (parsed == null) return raw;

    final now = DateTime.now();
    if (parsed.year == now.year &&
        parsed.month == now.month &&
        parsed.day == now.day) {
      return '${parsed.hour.toString().padLeft(2, '0')}:${parsed.minute.toString().padLeft(2, '0')}';
    }

    return '${parsed.month.toString().padLeft(2, '0')}-${parsed.day.toString().padLeft(2, '0')} ${parsed.hour.toString().padLeft(2, '0')}:${parsed.minute.toString().padLeft(2, '0')}';
  }
}
