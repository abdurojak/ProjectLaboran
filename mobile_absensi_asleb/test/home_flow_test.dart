import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:intl/date_symbol_data_local.dart';
import 'package:mobile_absensi_asleb/models/loan_item.dart';
import 'package:mobile_absensi_asleb/models/user_profile.dart';
import 'package:mobile_absensi_asleb/providers/attendance_provider.dart';
import 'package:mobile_absensi_asleb/providers/auth_provider.dart';
import 'package:mobile_absensi_asleb/providers/laboran_provider.dart';
import 'package:mobile_absensi_asleb/screens/dashboard_screen.dart';
import 'package:mobile_absensi_asleb/screens/mahasiswa_home_screen.dart';
import 'package:mobile_absensi_asleb/screens/student_qr_screen.dart';
import 'package:mobile_absensi_asleb/services/api_exception.dart';
import 'package:mobile_absensi_asleb/services/api_service.dart';
import 'package:mobile_absensi_asleb/services/token_storage.dart';
import 'package:mobile_absensi_asleb/utils/app_theme.dart';
import 'package:provider/provider.dart';
import 'package:qr_flutter/qr_flutter.dart';

class _Api extends ApiService {
  _Api() : super(TokenStorage());
  final summary = Completer<Map<String, dynamic>>();
  int qrCalls = 0;

  @override
  Future<Map<String, dynamic>> laboranDashboard() => summary.future;

  @override
  Future<List<LoanItem>> laboranLoans() async =>
      throw const ApiException('Gagal memuat pinjaman');

  @override
  Future<Map<String, dynamic>> dashboard() async => {
    'profile': {'id': 1},
    'mata_kuliah': [],
    'jadwal_hari_ini': [],
    'honor': {
      'bulan_ini': {'jumlah': 250000, 'honor_bulan_berjalan': 250000},
    },
  };

  @override
  Future<Map<String, dynamic>> studentQr() async => {
    'token': 'qr-${++qrCalls}',
    'expires_in': 30,
    'refresh_after': 15,
  };

  @override
  Future<List<LoanItem>> mahasiswaLoans() async => [
    LoanItem.fromJson({
      'id': 1,
      'barang': 'Sensor suhu',
      'kode_barang': 'LAB-01',
      'status_display': 'Dipinjam',
    }),
    LoanItem.fromJson({
      'id': 2,
      'barang': 'Kamera',
      'kode_barang': 'LAB-02',
      'status_display': 'Diajukan',
    }),
  ];
}

void main() {
  setUpAll(() => initializeDateFormatting('id_ID'));
  test('status peminjaman terpisah dari pemuatan dashboard', () async {
    final api = _Api();
    final state = LaboranProvider(api);
    addTearDown(state.dispose);
    final dashboard = state.loadDashboard();
    await state.loadLoans();
    expect(state.dashboardState.loading, isTrue);
    expect(state.loansState.loading, isFalse);
    expect(state.dashboardState.error, isNull);
    api.summary.complete({
      'summary': {'total_barang': 14},
    });
    await dashboard;
    expect(state.summary['total_barang'], 14);
    expect(state.loansState.error, 'Gagal memuat pinjaman');
  });

  Future<_Api> showScreen(
    WidgetTester tester,
    Widget screen, {
    bool dark = false,
    Size size = const Size(320, 800),
  }) async {
    tester.view.physicalSize = size;
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final api = _Api();
    await tester.pumpWidget(
      MultiProvider(
        providers: [
          Provider<ApiService>.value(value: api),
          ChangeNotifierProvider(create: (_) => AttendanceProvider(api)),
          ChangeNotifierProvider(
            create: (_) =>
                AuthProvider(api, api.storage)
                  ..user = UserProfile.fromJson({
                    'id': 1,
                    'nama': 'Pengguna dengan nama lengkap yang panjang',
                    'identitas': '064102400000',
                  }),
          ),
        ],
        child: MaterialApp(
          theme: dark ? AppTheme.dark : AppTheme.light,
          home: screen,
        ),
      ),
    );
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 300));
    return api;
  }

  for (final dark in [false, true]) {
    testWidgets(
      'mahasiswa mencari pinjaman dan menyaring status (gelap: $dark)',
      (tester) async {
        var opened = false;
        final api = await showScreen(
          tester,
          MahasiswaHomeScreen(onOpenQr: () => opened = true),
          dark: dark,
        );
        expect(api.qrCalls, 0);
        await tester.tap(find.text('Tampilkan QR absensi'));
        expect(opened, isTrue);
        await tester.tap(find.text('Diajukan').first);
        await tester.pumpAndSettle();
        expect(find.text('Sensor suhu'), findsNothing);
        expect(find.text('Kamera'), findsOneWidget);
        await tester.tap(find.text('Semua'));
        await tester.enterText(find.byType(TextField), 'lab-01');
        await tester.pumpAndSettle();
        expect(find.text('Sensor suhu'), findsOneWidget);
        expect(find.text('Kamera'), findsNothing);
        expect(tester.takeException(), isNull);
      },
    );

    testWidgets('asisten dapat melihat jadwal dan honor (gelap: $dark)', (
      tester,
    ) async {
      await showScreen(tester, const DashboardScreen(), dark: dark);
      expect(find.text('Pindai QR Mahasiswa'), findsOneWidget);
      expect(find.text('Tidak ada jadwal hari ini'), findsOneWidget);
      expect(find.textContaining('250.000'), findsWidgets);
      expect(tester.takeException(), isNull);
    });
  }

  testWidgets(
    'QR muat di layar mendatar dan tidak diperbarui saat aplikasi dijeda',
    (tester) async {
      final api = await showScreen(
        tester,
        const StudentQrScreen(),
        size: const Size(568, 320),
      );
      expect(find.byType(QrImageView), findsOneWidget);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
      await tester.pump(const Duration(seconds: 20));
      expect(api.qrCalls, 1);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await tester.pump();
      expect(api.qrCalls, 2);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
    },
  );
}
