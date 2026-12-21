import 'package:flutter_secure_storage/flutter_secure_storage.dart';

class TokenStorage {
  static const _storage = FlutterSecureStorage();
  static const _accessKey = 'labhub_access_token';
  static const _refreshKey = 'labhub_refresh_token';
  static const _rememberCredentialsKey = 'labhub_remember_credentials';
  static const _identifierKey = 'labhub_login_identifier';
  static const _legacyPasswordKey = 'labhub_login_password';

  Future<String?> get accessToken => _storage.read(key: _accessKey);
  Future<String?> get refreshToken => _storage.read(key: _refreshKey);

  Future<void> saveTokens(Map<String, dynamic> tokens) async {
    await _storage.write(key: _accessKey, value: tokens['access'] as String);
    await _storage.write(key: _refreshKey, value: tokens['refresh'] as String);
  }

  Future<void> clear() async {
    await _storage.delete(key: _accessKey);
    await _storage.delete(key: _refreshKey);
  }

  Future<void> removeLegacyPassword() =>
      _storage.delete(key: _legacyPasswordKey);

  Future<String?> getSavedIdentifier() async {
    if (await _storage.read(key: _rememberCredentialsKey) != 'true') {
      return null;
    }
    return _storage.read(key: _identifierKey);
  }

  Future<void> rememberIdentifier(String? identifier) async {
    if (identifier == null) {
      await _storage.delete(key: _rememberCredentialsKey);
      await _storage.delete(key: _identifierKey);
      return;
    }
    await _storage.write(key: _identifierKey, value: identifier.trim());
    await _storage.write(key: _rememberCredentialsKey, value: 'true');
  }
}
