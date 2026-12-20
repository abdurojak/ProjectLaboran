import 'dart:async';

import 'package:firebase_core/firebase_core.dart';
import 'package:firebase_messaging/firebase_messaging.dart';

import '../providers/chat_notification_provider.dart';
import 'api_service.dart';
import 'chat_notifications.dart';

class ChatPushService {
  ChatPushService(this.api, this.preferences, this.openChat);

  final ApiService api;
  final ChatNotificationProvider preferences;
  final void Function() openChat;
  StreamSubscription<RemoteMessage>? foreground;
  StreamSubscription<RemoteMessage>? opened;
  StreamSubscription<String>? refreshed;
  String? token;
  bool _disposed = false;

  static bool get configured => Firebase.apps.isNotEmpty;

  Future<void> start() async {
    if (!configured) return;
    await ChatNotifications.configureChannels();
    final messaging = FirebaseMessaging.instance;
    await messaging.requestPermission();
    if (_disposed) return;
    token = await messaging.getToken();
    if (_disposed) return;
    if (token != null) await _register(token!);
    if (_disposed) return;
    preferences.addListener(_updateSound);
    refreshed = messaging.onTokenRefresh.listen((value) {
      token = value;
      _register(value);
    });
    foreground = FirebaseMessaging.onMessage.listen((message) {
      if (message.data['type'] != 'chat') return;
      ChatNotifications.showMessage(
        id: int.tryParse(message.data['message_id'] ?? '') ?? message.hashCode,
        sender:
            message.notification?.title?.replaceFirst('Pesan dari ', '') ??
            'pengguna',
        sound: preferences.sound,
      );
    });
    opened = FirebaseMessaging.onMessageOpenedApp.listen((message) {
      if (message.data['type'] == 'chat') openChat();
    });
    final initial = await messaging.getInitialMessage();
    if (!_disposed && initial?.data['type'] == 'chat') openChat();
  }

  Future<void> _register(String value) async {
    try {
      await api.registerPushDevice(
        value,
        preferences.sound.name.replaceFirst('defaultSound', 'default'),
      );
    } catch (_) {
      // Login and chat remain usable if FCM or network registration is unavailable.
    }
  }

  void _updateSound() {
    if (token != null) _register(token!);
  }

  void dispose() {
    _disposed = true;
    preferences.removeListener(_updateSound);
    foreground?.cancel();
    opened?.cancel();
    refreshed?.cancel();
  }
}
