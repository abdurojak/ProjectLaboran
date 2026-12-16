import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';

enum ChatNotificationSound { defaultSound, chime, soft, silent }

extension ChatNotificationSoundLabel on ChatNotificationSound {
  String get label => switch (this) {
    ChatNotificationSound.defaultSound => 'Bawaan perangkat',
    ChatNotificationSound.chime => 'Nada LabHub',
    ChatNotificationSound.soft => 'Nada lembut',
    ChatNotificationSound.silent => 'Senyap',
  };
}

class ChatNotificationProvider extends ChangeNotifier {
  static const _storage = FlutterSecureStorage();
  static const _key = 'labhub_chat_notification_sound';
  ChatNotificationSound sound = ChatNotificationSound.defaultSound;

  Future<void> load() async {
    final saved = await _storage.read(key: _key);
    sound = ChatNotificationSound.values.firstWhere(
      (value) => value.name == saved,
      orElse: () => ChatNotificationSound.defaultSound,
    );
    notifyListeners();
  }

  Future<void> setSound(ChatNotificationSound value) async {
    await _storage.write(key: _key, value: value.name);
    sound = value;
    notifyListeners();
  }
}
