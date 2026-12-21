import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_absensi_asleb/providers/auth_provider.dart';
import 'package:mobile_absensi_asleb/services/api_exception.dart';
import 'package:mobile_absensi_asleb/services/api_service.dart';
import 'package:mobile_absensi_asleb/services/token_storage.dart';
import 'package:mobile_absensi_asleb/utils/constants.dart';

class _Adapter implements HttpClientAdapter {
  _Adapter(this.respond);
  final ResponseBody Function(RequestOptions) respond;

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? stream,
    Future<void>? cancelFuture,
  ) async => respond(options);

  @override
  void close({bool force = false}) {}
}

ResponseBody _json(int status, Map<String, dynamic> body) =>
    ResponseBody.fromString(
      jsonEncode(body),
      status,
      headers: {
        Headers.contentTypeHeader: [Headers.jsonContentType],
      },
    );

String _access(int minutes) {
  final exp =
      DateTime.now().add(Duration(minutes: minutes)).millisecondsSinceEpoch ~/
      1000;
  final payload = base64Url.encode(utf8.encode(jsonEncode({'exp': exp})));
  return 'test.$payload.mock';
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  late TokenStorage storage;
  late ApiService api;

  setUp(() {
    FlutterSecureStorage.setMockInitialValues({});
    storage = TokenStorage();
    api = ApiService(storage);
  });

  tearDown(() => api.dio.close(force: true));

  test(
    'pemulihan sesi menghapus sandi lama dan hanya mengingat identitas',
    () async {
      FlutterSecureStorage.setMockInitialValues({
        'labhub_login_password': 'legacy-test',
        'labhub_login_identifier': 'student',
        'labhub_remember_credentials': 'true',
      });
      final auth = AuthProvider(api, storage);
      await auth.restoreSession();
      expect(await storage.getSavedIdentifier(), 'student');
      await storage.rememberIdentifier('  laboran  ');
      expect(await storage.getSavedIdentifier(), 'laboran');
      const secure = FlutterSecureStorage();
      expect(await secure.containsKey(key: 'labhub_login_password'), isFalse);
      await storage.rememberIdentifier(null);
      expect(await storage.getSavedIdentifier(), isNull);
      auth.dispose();
    },
  );

  test(
    'login ditolak dan cek versi tidak menggunakan sesi akun sebelumnya',
    () async {
      await storage.saveTokens({'access': _access(20), 'refresh': 'existing'});
      final paths = <String>[];
      api.dio.httpClientAdapter = _Adapter((request) {
        paths.add(request.path);
        expect(request.headers.containsKey('Authorization'), isFalse);
        expect(request.followRedirects, isFalse);
        return request.path == 'app/version/'
            ? _json(200, {'minimum_build': 1})
            : _json(401, {'detail': 'Login ditolak'});
      });
      await api.appVersion();
      await expectLater(
        api.login('student', 'test'),
        throwsA(isA<ApiException>()),
      );
      expect(paths, ['app/version/', 'auth/login/']);
      expect(await storage.refreshToken, 'existing');
    },
  );

  test('header media terbatas ke jalur media API LabHub', () async {
    final token = _access(20);
    await storage.saveTokens({'access': token, 'refresh': 'test'});
    final base = Uri.parse(AppConstants.apiBaseUrl);
    final photo = base.resolve('media/pengguna/photo.jpg/');
    expect(await api.authenticatedMediaHeaders(photo.toString()), {
      'Authorization': 'Bearer $token',
    });
    for (final url in [
      photo.replace(host: 'other.invalid'),
      photo.replace(scheme: 'http'),
      base.resolve('profile/'),
      base.resolve('/other/'),
    ]) {
      expect(await api.authenticatedMediaHeaders(url.toString()), isEmpty);
    }
    await expectLater(
      api.dio.get('https://other.invalid/'),
      throwsA(isA<DioException>()),
    );
  });

  test('dua permintaan paralel berbagi satu pembaruan sesi', () async {
    await storage.saveTokens({'access': _access(-1), 'refresh': 'first'});
    final token = _access(20);
    var refreshes = 0;
    api.dio.httpClientAdapter = _Adapter((request) {
      if (request.path == 'auth/refresh/') {
        refreshes++;
        expect(request.headers.containsKey('Authorization'), isFalse);
        return _json(200, {
          'tokens': {'access': token, 'refresh': 'second'},
        });
      }
      expect(request.headers['Authorization'], 'Bearer $token');
      return _json(200, {'ok': true});
    });
    await Future.wait([api.profile(), api.dashboard()]);
    expect(refreshes, 1);
    expect(await storage.refreshToken, 'second');
  });

  test(
    'sesi ditolak dua kali selesai tanpa pengulangan terus menerus',
    () async {
      await storage.saveTokens({'access': _access(15), 'refresh': 'first'});
      final paths = <String>[];
      api.dio.httpClientAdapter = _Adapter((request) {
        paths.add(request.path);
        if (request.path == 'auth/refresh/') {
          return _json(200, {
            'tokens': {'access': _access(30), 'refresh': 'second'},
          });
        }
        return _json(401, {'detail': 'Sesi berakhir'});
      });
      await expectLater(api.profile(), throwsA(isA<ApiException>()));
      expect(paths, ['profile/', 'auth/refresh/', 'profile/']);
    },
  );
}
