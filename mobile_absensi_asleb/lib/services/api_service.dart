import 'dart:convert';
import 'dart:io';

import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart' show kDebugMode;
import 'package:image_picker/image_picker.dart';

import '../models/attendance.dart';
import '../models/inventory_item.dart';
import '../models/loan_item.dart';
import '../models/schedule.dart';
import '../models/user_profile.dart';
import '../utils/constants.dart';
import 'api_exception.dart';
import 'token_storage.dart';

class ApiService {
  ApiService(this.storage)
    : dio = Dio(
        BaseOptions(
          baseUrl: AppConstants.apiBaseUrl,
          followRedirects: false,
          connectTimeout: const Duration(seconds: 15),
          receiveTimeout: const Duration(seconds: 25),
          headers: {'Accept': 'application/json'},
        ),
      ) {
    dio.interceptors.add(
      InterceptorsWrapper(
        onRequest: (options, handler) async {
          if (!_isApiUrl(options.uri)) {
            return handler.reject(DioException(requestOptions: options));
          }
          if (_isAuthenticationPath(options.path)) {
            options.headers.remove('Authorization');
            return handler.next(options);
          }
          final generation = _sessionGeneration;
          options.extra['generation'] = generation;
          var token = await storage.accessToken;
          if (token != null && _isTokenExpiring(token)) {
            token = await _refreshAccessToken();
          }
          if (generation != _sessionGeneration || token == null) {
            return handler.reject(
              DioException(
                requestOptions: options,
                response: Response(
                  requestOptions: options,
                  statusCode: 401,
                  data: const {
                    'detail':
                        'Sesi Anda sudah berakhir. Silakan login kembali.',
                  },
                ),
              ),
            );
          }
          options.headers['Authorization'] = 'Bearer $token';
          handler.next(options);
        },
        onError: (error, handler) async {
          final request = error.requestOptions;
          if (error.response?.statusCode != 401 ||
              _isAuthenticationPath(request.path) ||
              request.extra['retried'] == true ||
              request.extra['generation'] != _sessionGeneration) {
            return handler.next(error);
          }
          // A parallel request may already have rotated this session.
          final current = await storage.accessToken;
          if (current == null ||
              request.extra['generation'] != _sessionGeneration) {
            return handler.next(error);
          }
          if (request.headers['Authorization'] == 'Bearer $current' &&
              await _refreshAccessToken() == null) {
            return handler.next(error);
          }
          if (request.extra['generation'] != _sessionGeneration) {
            return handler.next(error);
          }
          request.extra['retried'] = true;
          if (request.data is FormData) {
            request.data = (request.data as FormData).clone();
          }
          try {
            return handler.resolve(await dio.fetch(request));
          } on DioException catch (retryError) {
            return handler.next(retryError);
          }
        },
      ),
    );
  }

  final Dio dio;
  final TokenStorage storage;
  void Function()? onSessionExpired;
  Future<String?>? _activeRefresh;
  int _sessionGeneration = 0;
  static final _base = Uri.parse(AppConstants.apiBaseUrl);

  bool _isApiUrl(Uri target) =>
      target.hasAuthority &&
      target.userInfo.isEmpty &&
      (target.scheme == 'https' || (kDebugMode && target.scheme == 'http')) &&
      target.origin == _base.origin &&
      target.path.startsWith(_base.path);

  bool _isAuthenticationPath(String path) =>
      path.endsWith('auth/login/') ||
      path.endsWith('auth/refresh/') ||
      path.endsWith('app/version/');

  Future<Map<String, dynamic>> appVersion() async {
    try {
      final response = await dio.get('app/version/');
      return Map<String, dynamic>.from(response.data as Map);
    } on DioException catch (error) {
      throw ApiException.fromDio(error);
    }
  }

  bool _isTokenExpiring(String token) {
    try {
      final parts = token.split('.');
      if (parts.length != 3) return true;
      final payload = jsonDecode(
        utf8.decode(base64Url.decode(base64Url.normalize(parts[1]))),
      );
      final expiresAt = DateTime.fromMillisecondsSinceEpoch(
        (payload['exp'] as num).toInt() * 1000,
        isUtc: true,
      );
      return expiresAt.isBefore(
        DateTime.now().toUtc().add(const Duration(seconds: 45)),
      );
    } catch (_) {
      return true;
    }
  }

  Future<String?> _refreshAccessToken() {
    final activeRefresh = _activeRefresh;
    if (activeRefresh != null) return activeRefresh;

    final refresh = _performTokenRefresh(_sessionGeneration);
    _activeRefresh = refresh;
    return refresh.whenComplete(() {
      if (identical(_activeRefresh, refresh)) _activeRefresh = null;
    });
  }

  Future<String?> _performTokenRefresh(int generation) async {
    final refresh = await storage.refreshToken;
    if (generation != _sessionGeneration) return null;
    if (refresh == null) {
      await storage.clear();
      onSessionExpired?.call();
      return null;
    }

    try {
      final response = await dio.post(
        'auth/refresh/',
        data: {'refresh': refresh},
      );
      if (generation != _sessionGeneration) return null;
      final tokens = Map<String, dynamic>.from(response.data['tokens'] as Map);
      await storage.saveTokens(tokens);
      return tokens['access'] as String;
    } catch (_) {
      if (generation != _sessionGeneration) return null;
      await storage.clear();
      onSessionExpired?.call();
      return null;
    }
  }

  Future<Map<String, String>> authenticatedMediaHeaders(String url) async {
    final target = Uri.tryParse(url);
    if (target == null ||
        !_isApiUrl(target) ||
        !target.path.startsWith(_base.resolve('media/').path)) {
      return const {};
    }
    final generation = _sessionGeneration;
    var token = await storage.accessToken;
    if (token != null && _isTokenExpiring(token)) {
      token = await _refreshAccessToken();
    }
    if (token == null || generation != _sessionGeneration) return const {};
    return {'Authorization': 'Bearer $token'};
  }

  Future<UserProfile> login(String identifier, String password) async {
    try {
      final response = await dio.post(
        'auth/login/',
        data: {'identifier': identifier, 'password': password},
      );
      _sessionGeneration++;
      _activeRefresh = null;
      await storage.saveTokens(
        Map<String, dynamic>.from(response.data['tokens'] as Map),
      );
      return UserProfile.fromJson(
        Map<String, dynamic>.from(response.data['user'] as Map),
      );
    } on DioException catch (error) {
      throw ApiException.fromDio(error);
    }
  }

  Future<void> logout() async {
    try {
      await dio.post('auth/logout/');
    } catch (_) {
      // Token lokal tetap wajib dibersihkan saat server tidak terjangkau.
    } finally {
      _sessionGeneration++;
      _activeRefresh = null;
      await storage.clear();
    }
  }

  Future<Map<String, dynamic>> profile() => _getMap('profile/');

  Future<void> registerPushDevice(String token, String sound) async {
    await dio.post('push/device/', data: {'token': token, 'sound': sound});
  }

  Future<void> unregisterPushDevice() async {
    await dio.delete('push/device/');
  }

  Future<Map<String, dynamic>> studentQr() => _getMap('mahasiswa/qr/');
  Future<Map<String, dynamic>> aslabQrModules() => _getMap('aslab/qr/modules/');

  Future<Map<String, dynamic>> aslabQrScan(
    int courseId,
    int moduleId,
    String action,
    String token,
  ) async {
    try {
      final response = await dio.post(
        'aslab/qr/$courseId/$moduleId/$action/',
        data: {'token': token},
      );
      return Map<String, dynamic>.from(response.data as Map);
    } on DioException catch (error) {
      throw ApiException.fromDio(error);
    }
  }

  Future<Map<String, dynamic>> dashboard() => _getMap('dashboard/');
  Future<Map<String, dynamic>> laboranDashboard() =>
      _getMap('laboran/dashboard/');
  Future<Map<String, dynamic>> locationConfig() => _getMap('config/location/');

  Future<List<PraktikumSchedule>> schedules() async {
    final data = await _getMap('schedules/');
    return (data['results'] as List)
        .map(
          (item) => PraktikumSchedule.fromJson(
            Map<String, dynamic>.from(item as Map),
          ),
        )
        .toList();
  }

  Future<Map<String, dynamic>> scheduleDetail(int id) =>
      _getMap('schedules/$id/');

  Future<String> askChatbot(String message) async {
    try {
      final response = await dio.post('chatbot/', data: {'message': message});
      final data = Map<String, dynamic>.from(response.data as Map);
      return data['answer'] as String? ?? 'Maaf, bot belum memberi jawaban.';
    } on DioException catch (error) {
      throw ApiException.fromDio(error);
    }
  }

  Future<Map<String, dynamic>> adminChat() => _getMap('chat-admin/');

  Future<Map<String, dynamic>> peerChatStatus() => _getMap('chat/status/');

  Future<Map<String, dynamic>> peerChatUsers() => _getMap('chat/users/');

  Future<Map<String, dynamic>> peerChatThread(int userId, {int? before}) =>
      _getMap('chat/$userId/${before == null ? '' : '?before=$before'}');

  Future<void> sendPeerChatMessage(int userId, String message) async {
    try {
      await dio.post('chat/$userId/', data: {'message': message});
    } on DioException catch (error) {
      throw ApiException.fromDio(error);
    }
  }

  Future<Map<String, dynamic>> startAdminChat() async {
    try {
      final response = await dio.post('chat-admin/', data: {'action': 'start'});
      return Map<String, dynamic>.from(response.data as Map);
    } on DioException catch (error) {
      throw ApiException.fromDio(error);
    }
  }

  Future<Map<String, dynamic>> sendAdminMessage(String message) async {
    try {
      final response = await dio.post(
        'chat-admin/',
        data: {'message': message},
      );
      return Map<String, dynamic>.from(response.data as Map);
    } on DioException catch (error) {
      throw ApiException.fromDio(error);
    }
  }

  Future<List<Map<String, dynamic>>> laboranLocations() async {
    final data = await _getMap('laboran/locations/');
    return (data['results'] as List)
        .map((item) => Map<String, dynamic>.from(item as Map))
        .toList();
  }

  Future<List<InventoryItem>> laboranInventory() async {
    final data = await _getMap('laboran/inventory/');
    return (data['results'] as List)
        .map(
          (item) =>
              InventoryItem.fromJson(Map<String, dynamic>.from(item as Map)),
        )
        .toList();
  }

  Future<InventoryItem> laboranInventoryDetail(int id) async {
    final data = await _getMap('laboran/inventory/$id/');
    return InventoryItem.fromJson(data);
  }

  Future<void> deleteLaboranInventory(int id) async {
    try {
      await dio.delete('laboran/inventory/$id/');
    } on DioException catch (error) {
      throw ApiException.fromDio(error);
    }
  }

  Future<InventoryItem> updateLaboranInventory({
    required int id,
    required String name,
    required String category,
    required int quantity,
    required int locationId,
    required String description,
  }) async {
    try {
      final response = await dio.patch(
        'laboran/inventory/$id/',
        data: {
          'nama': name,
          'kategori': category,
          'jumlah': quantity,
          'lokasi_id': locationId,
          'keterangan': description,
        },
      );
      return InventoryItem.fromJson(
        Map<String, dynamic>.from(response.data as Map),
      );
    } on DioException catch (error) {
      throw ApiException.fromDio(error);
    }
  }

  Future<InventoryItem> createLaboranInventory({
    required String name,
    required String category,
    required int quantity,
    required int locationId,
    required String description,
    required List<XFile> photos,
  }) async {
    try {
      final data = FormData();
      data.fields.addAll([
        MapEntry('nama', name),
        MapEntry('kategori', category),
        MapEntry('jumlah', '$quantity'),
        MapEntry('lokasi_id', '$locationId'),
        MapEntry('keterangan', description),
      ]);
      for (var index = 0; index < photos.length; index++) {
        final photo = photos[index];
        final extension = photo.name.toLowerCase().split('.').last;
        final subtype = switch (extension) {
          'png' => 'png',
          'webp' => 'webp',
          _ => 'jpeg',
        };
        data.files.add(
          MapEntry(
            index == 0 ? 'foto' : 'foto_galeri',
            await MultipartFile.fromFile(
              photo.path,
              filename: photo.name,
              contentType: DioMediaType('image', subtype),
            ),
          ),
        );
      }
      final response = await dio.post('laboran/inventory/', data: data);
      final item = InventoryItem.fromJson(
        Map<String, dynamic>.from(response.data as Map),
      );
      if (item.photoUrls.length != photos.length) {
        throw ApiException(
          'Barang tersimpan, tetapi sebagian foto tidak tercatat. Periksa detail barang sebelum mengulang.',
        );
      }
      return item;
    } on FileSystemException {
      throw const ApiException(
        'Foto yang dipilih tidak dapat dibaca. Pilih ulang foto lalu coba lagi.',
      );
    } on DioException catch (error) {
      throw ApiException.fromDio(error);
    }
  }

  Future<List<LoanItem>> laboranLoans() async {
    final data = await _getMap('laboran/loans/');
    return (data['results'] as List)
        .map(
          (item) => LoanItem.fromJson(Map<String, dynamic>.from(item as Map)),
        )
        .toList();
  }

  Future<String> createLaboranLostItem({
    required String name,
    required String type,
    required int quantity,
    required String location,
    required String foundDate,
    required String ownerName,
    required String ownerNim,
    XFile? photo,
  }) async {
    try {
      final data = FormData.fromMap({
        'nama_barang': name,
        'jenis_barang': type,
        'jumlah_barang': quantity,
        'lokasi_ditemukan': location,
        'tanggal_ditemukan': foundDate,
        'nama_pemilik': ownerName,
        'nim_pemilik': ownerNim,
        if (photo != null)
          'foto': await MultipartFile.fromFile(
            photo.path,
            filename: photo.name,
            contentType: DioMediaType(
              'image',
              photo.name.toLowerCase().endsWith('.png') ? 'png' : 'jpeg',
            ),
          ),
      });
      final response = await dio.post('laboran/lost-items/', data: data);
      return Map<String, dynamic>.from(response.data as Map)['kode'] as String;
    } on DioException catch (error) {
      throw ApiException.fromDio(error);
    }
  }

  Future<List<LoanItem>> mahasiswaLoans() async {
    final data = await _getMap('mahasiswa/loans/');
    return (data['results'] as List)
        .map(
          (item) => LoanItem.fromJson(Map<String, dynamic>.from(item as Map)),
        )
        .toList();
  }

  Future<LoanItem> updateLaboranLoanStatus(
    int id,
    String status, {
    int? penalty,
  }) async {
    try {
      final response = await dio.post(
        'laboran/loans/$id/status/',
        data: {'status': status, if (penalty != null) 'potongan_skor': penalty},
      );
      return LoanItem.fromJson(Map<String, dynamic>.from(response.data as Map));
    } on DioException catch (error) {
      throw ApiException.fromDio(error);
    }
  }

  Future<List<AttendanceRecord>> history() async {
    final data = await _getMap('attendance/history/');
    return (data['results'] as List)
        .map(
          (item) =>
              AttendanceRecord.fromJson(Map<String, dynamic>.from(item as Map)),
        )
        .toList();
  }

  Future<AttendanceRecord> checkIn({
    required int scheduleId,
    required int moduleId,
    required XFile photo,
    XFile? video,
  }) async {
    try {
      final photoType = photo.name.toLowerCase().endsWith('.png')
          ? DioMediaType('image', 'png')
          : DioMediaType('image', 'jpeg');
      final data = <String, dynamic>{
        'jadwal_id': scheduleId,
        'modul_praktikum_id': moduleId,
        'foto_absensi': await MultipartFile.fromFile(
          photo.path,
          filename: photo.name,
          contentType: photoType,
        ),
      };
      if (video != null) {
        final videoType = video.name.toLowerCase().endsWith('.mov')
            ? DioMediaType('video', 'quicktime')
            : DioMediaType('video', 'mp4');
        data['video_absensi'] = await MultipartFile.fromFile(
          video.path,
          filename: video.name,
          contentType: videoType,
        );
      }
      final response = await dio.post(
        'attendance/check-in/',
        data: FormData.fromMap(data),
      );
      return AttendanceRecord.fromJson(
        Map<String, dynamic>.from(response.data as Map),
      );
    } on DioException catch (error) {
      throw ApiException.fromDio(error);
    }
  }

  Future<Map<String, dynamic>> _getMap(String path) async {
    try {
      final response = await dio.get(path);
      return Map<String, dynamic>.from(response.data as Map);
    } on DioException catch (error) {
      throw ApiException.fromDio(error);
    }
  }
}
