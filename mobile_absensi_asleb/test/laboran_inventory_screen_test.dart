import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_absensi_asleb/models/inventory_item.dart';
import 'package:mobile_absensi_asleb/providers/laboran_provider.dart';
import 'package:mobile_absensi_asleb/screens/laboran_inventory_screen.dart';
import 'package:mobile_absensi_asleb/services/api_service.dart';
import 'package:mobile_absensi_asleb/services/token_storage.dart';
import 'package:mobile_absensi_asleb/utils/app_theme.dart';
import 'package:provider/provider.dart';

class _InventoryFixtureProvider extends LaboranProvider {
  _InventoryFixtureProvider() : super(ApiService(TokenStorage())) {
    inventory = const [
      InventoryItem(
        id: 1,
        kode: 'LAB-0001',
        nama: 'Sensor suhu dan kelembapan dengan nama panjang',
        category: 'sensor',
        categoryLabel: 'Sensor',
        jumlah: 8,
        dipinjam: 3,
        tersedia: 5,
        keterangan: '',
        photoUrls: [],
        locations: [],
      ),
    ];
    locations = [
      {'id': 1, 'nama': 'Rak A'},
    ];
  }

  @override
  Future<void> loadInventory() async {}
}

void main() {
  for (final width in [320.0, 390.0]) {
    for (final mode in [ThemeMode.light, ThemeMode.dark]) {
      testWidgets('inventaris laboran rapi pada $width px ($mode)', (
        tester,
      ) async {
        tester.view.physicalSize = Size(width, 760);
        tester.view.devicePixelRatio = 1;
        addTearDown(() {
          tester.view.resetPhysicalSize();
          tester.view.resetDevicePixelRatio();
        });

        final provider = _InventoryFixtureProvider();
        addTearDown(provider.dispose);
        await tester.pumpWidget(
          ChangeNotifierProvider<LaboranProvider>.value(
            value: provider,
            child: MaterialApp(
              theme: AppTheme.light,
              darkTheme: AppTheme.dark,
              themeMode: mode,
              home: const LaboranInventoryScreen(),
            ),
          ),
        );
        await tester.pumpAndSettle();

        expect(tester.takeException(), isNull);
        expect(find.text('5 tersedia'), findsOneWidget);
        expect(find.text('3 dipinjam'), findsOneWidget);
        expect(find.text('Tambah Barang'), findsOneWidget);
        final addButton = find.widgetWithText(FilledButton, 'Tambah Barang');
        expect(
          tester.getBottomLeft(addButton).dy,
          lessThan(tester.getTopLeft(find.byType(Card).first).dy),
        );
      });
    }
  }
}
