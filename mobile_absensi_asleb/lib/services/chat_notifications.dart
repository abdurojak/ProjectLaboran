import 'package:flutter_local_notifications/flutter_local_notifications.dart';

import '../providers/chat_notification_provider.dart';

class ChatNotifications {
  static final plugin = FlutterLocalNotificationsPlugin();
  static bool _initialized = false;
  static void Function()? onOpenChat;

  static Future<void> initialize() async {
    if (_initialized) return;
    await plugin.initialize(
      const InitializationSettings(
        android: AndroidInitializationSettings('@mipmap/ic_launcher'),
      ),
      onDidReceiveNotificationResponse: (_) => onOpenChat?.call(),
    );
    _initialized = true;
  }

  static Future<void> requestPermission() async {
    await initialize();
    await configureChannels();
    await plugin
        .resolvePlatformSpecificImplementation<
          AndroidFlutterLocalNotificationsPlugin
        >()
        ?.requestNotificationsPermission();
  }

  static Future<void> configureChannels() async {
    await initialize();
    final android = plugin.resolvePlatformSpecificImplementation<
        AndroidFlutterLocalNotificationsPlugin>();
    for (final sound in ChatNotificationSound.values) {
      final channel = switch (sound) {
        ChatNotificationSound.defaultSound => 'chat_default_v1',
        ChatNotificationSound.chime => 'chat_chime_v1',
        ChatNotificationSound.soft => 'chat_soft_v1',
        ChatNotificationSound.silent => 'chat_silent_v1',
      };
      await android?.createNotificationChannel(AndroidNotificationChannel(
        channel,
        'Chat - ${sound.label}',
        description: 'Pesan antar pengguna LabHub',
        importance: Importance.high,
        playSound: sound != ChatNotificationSound.silent,
        sound: switch (sound) {
          ChatNotificationSound.chime => const RawResourceAndroidNotificationSound('labhub_chime'),
          ChatNotificationSound.soft => const RawResourceAndroidNotificationSound('labhub_soft'),
          _ => null,
        },
      ));
    }
  }

  static Future<void> showMessage({
    required int id,
    required String sender,
    required ChatNotificationSound sound,
  }) async {
    await initialize();
    final channel = switch (sound) {
      ChatNotificationSound.defaultSound => 'chat_default_v1',
      ChatNotificationSound.chime => 'chat_chime_v1',
      ChatNotificationSound.soft => 'chat_soft_v1',
      ChatNotificationSound.silent => 'chat_silent_v1',
    };
    final customSound = switch (sound) {
      ChatNotificationSound.chime => const RawResourceAndroidNotificationSound(
        'labhub_chime',
      ),
      ChatNotificationSound.soft => const RawResourceAndroidNotificationSound(
        'labhub_soft',
      ),
      _ => null,
    };
    await plugin.show(
      id,
      'Pesan baru dari $sender',
      'Buka Chat untuk membaca pesan.',
      NotificationDetails(
        android: AndroidNotificationDetails(
          channel,
          'Chat - ${sound.label}',
          channelDescription: 'Pesan antar pengguna LabHub',
          importance: Importance.high,
          priority: Priority.high,
          playSound: sound != ChatNotificationSound.silent,
          sound: customSound,
        ),
      ),
      payload: 'chat',
    );
  }
}
