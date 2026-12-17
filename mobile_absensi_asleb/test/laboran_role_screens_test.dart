import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_absensi_asleb/models/loan_item.dart';
import 'package:mobile_absensi_asleb/models/user_profile.dart';
import 'package:mobile_absensi_asleb/providers/auth_provider.dart';
import 'package:mobile_absensi_asleb/providers/laboran_provider.dart';
import 'package:mobile_absensi_asleb/screens/laboran_dashboard_screen.dart';
import 'package:mobile_absensi_asleb/screens/laboran_loans_screen.dart';
import 'package:mobile_absensi_asleb/screens/laboran_lost_item_screen.dart';
import 'package:mobile_absensi_asleb/services/api_service.dart';
import 'package:mobile_absensi_asleb/services/token_storage.dart';
import 'package:mobile_absensi_asleb/utils/app_theme.dart';
import 'package:provider/provider.dart';

class _LaboranFixtureProvider extends LaboranProvider {
  _LaboranFixtureProvider(super.api) {
    summary = {
      'total_barang': 95,
      'menunggu_persetujuan': 4,
      'sedang_dipinjam': 25,
      'lokasi': 12,
    };
    loans = const [
      LoanItem(
        id: 1,
        kode: 'PJM-001',
        barang: 'Perangkat praktikum dengan nama yang cukup panjang',
        kodeBarang: 'LAB-0001',
        peminjam: 'Mahasiswa Praktikum',
        nim: '0641000001',
        tanggalPinjam: null,
        tanggalKembali: null,
        status: 'diajukan',
        statusDisplay: 'Diajukan',
        potonganSkor: 0,
        catatan: '',
      ),
    ];
  }

  @override
  Future<void> loadDashboard() async {}

  @override
  Future<void> loadLoans() async {}
}

void main() {
  for (final width in [320.0, 390.0]) {
    for (final mode in [ThemeMode.light, ThemeMode.dark]) {
      for (final screen in ['beranda', 'peminjaman', 'barang tertinggal']) {
        testWidgets('$screen laboran rapi pada $width px ($mode)', (
          tester,
        ) async {
          tester.view.physicalSize = Size(width, 760);
          tester.view.devicePixelRatio = 1;
          addTearDown(() {
            tester.view.resetPhysicalSize();
            tester.view.resetDevicePixelRatio();
          });

          final storage = TokenStorage();
          final api = ApiService(storage);
          final laboran = _LaboranFixtureProvider(api);
          final auth = AuthProvider(api, storage)
            ..user = const UserProfile(
              id: 1,
              nama: 'Laboran Demo',
              identitas: 'LAB-001',
              email: 'laboran@example.com',
              role: 'laboran',
              programStudi: 'Informatika',
            );
          addTearDown(laboran.dispose);
          addTearDown(auth.dispose);
          final home = switch (screen) {
            'beranda' => const LaboranDashboardScreen(),
            'peminjaman' => const LaboranLoansScreen(),
            _ => const LaboranLostItemScreen(),
          };

          await tester.pumpWidget(
            MultiProvider(
              providers: [
                ChangeNotifierProvider<LaboranProvider>.value(value: laboran),
                ChangeNotifierProvider<AuthProvider>.value(value: auth),
              ],
              child: MaterialApp(
                theme: AppTheme.light,
                darkTheme: AppTheme.dark,
                themeMode: mode,
                home: home,
              ),
            ),
          );
          await tester.pumpAndSettle();

          expect(tester.takeException(), isNull);
          if (screen == 'beranda') {
            expect(find.text('Halo, Laboran Demo'), findsOneWidget);
            expect(find.text('Barang Tertinggal'), findsOneWidget);
          } else if (screen == 'peminjaman') {
            expect(find.text('1 peminjaman'), findsOneWidget);
            expect(find.text('Perbarui status'), findsOneWidget);
          } else {
            expect(find.text('Catat Barang Tertinggal'), findsOneWidget);
            expect(find.text('Informasi barang'), findsOneWidget);
          }
        });
      }
    }
  }
}
