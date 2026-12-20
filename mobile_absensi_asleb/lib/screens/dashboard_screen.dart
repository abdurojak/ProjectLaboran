import 'package:flutter/material.dart';
import 'package:intl/intl.dart';
import 'package:provider/provider.dart';

import '../providers/attendance_provider.dart';
import '../widgets/home_header.dart';
import '../widgets/labhub_loading.dart';
import '../widgets/schedule_card.dart';
import '../widgets/state_views.dart';
import 'schedule_detail_screen.dart';
import 'aslab_qr_scanner_screen.dart';

class DashboardScreen extends StatefulWidget {
  const DashboardScreen({super.key});

  @override
  State<DashboardScreen> createState() => _DashboardScreenState();
}

class _DashboardScreenState extends State<DashboardScreen> {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback(
      (_) => context.read<AttendanceProvider>().loadDashboard(),
    );
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AttendanceProvider>();
    final status = state.dashboardState;
    return Scaffold(
      body: SafeArea(
        child: RefreshIndicator(
          onRefresh: state.loadDashboard,
          child: ListView(
            physics: const AlwaysScrollableScrollPhysics(),
            padding: const EdgeInsets.fromLTRB(16, 20, 16, 28),
            children: [
              HomeHeader(
                role: 'Asisten Lab',
                action: FilledButton.icon(
                  onPressed: () => Navigator.push(
                    context,
                    MaterialPageRoute(
                      builder: (_) => const AslabQrScannerScreen(),
                    ),
                  ),
                  icon: const Icon(Icons.qr_code_scanner),
                  label: const Text('Pindai QR Mahasiswa'),
                ),
              ),
              Text(
                'Jadwal hari ini',
                style: TextStyle(
                  fontSize: 20,
                  fontWeight: FontWeight.w900,
                  color: Theme.of(context).colorScheme.onSurface,
                ),
              ),
              const SizedBox(height: 12),
              if (status.loading && state.todaySchedules.isEmpty)
                const Padding(
                  padding: EdgeInsets.all(40),
                  child: Center(
                    child: LabHubLoading(
                      label: 'Menyiapkan jadwal hari ini...',
                    ),
                  ),
                )
              else if (status.error != null)
                LoadError(message: status.error!, onRetry: state.loadDashboard)
              else if (state.todaySchedules.isEmpty)
                const Card(
                  child: ListTile(
                    leading: Icon(Icons.event_available_outlined),
                    title: Text('Tidak ada jadwal hari ini'),
                  ),
                )
              else
                ...state.todaySchedules.map(
                  (schedule) => Padding(
                    padding: const EdgeInsets.only(bottom: 12),
                    child: ScheduleCard(
                      schedule: schedule,
                      onTap: () => Navigator.push(
                        context,
                        MaterialPageRoute(
                          builder: (_) =>
                              ScheduleDetailScreen(schedule: schedule),
                        ),
                      ),
                    ),
                  ),
                ),
              if (state.honor?['bulan_ini'] != null) ...[
                const SizedBox(height: 22),
                _HonorSummaryCard(honor: state.honor),
              ],
            ],
          ),
        ),
      ),
    );
  }
}

class _HonorSummaryCard extends StatelessWidget {
  const _HonorSummaryCard({required this.honor});
  final Map<String, dynamic>? honor;

  String _rupiah(dynamic value) {
    final number = num.tryParse('${value ?? 0}') ?? 0;
    final formatter = NumberFormat.currency(
      locale: 'id_ID',
      symbol: 'Rp ',
      decimalDigits: 0,
    );
    return formatter.format(number);
  }

  @override
  Widget build(BuildContext context) {
    final monthHonor = Map<String, dynamic>.from(
      honor?['bulan_ini'] as Map? ?? {},
    );
    final amount = monthHonor['jumlah'] ?? 0;
    final monthLabel = DateFormat('MMMM yyyy', 'id_ID').format(DateTime.now());

    final colors = Theme.of(context).colorScheme;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Icon(
                  Icons.account_balance_wallet_outlined,
                  color: colors.primary,
                ),
                const SizedBox(width: 10),
                const Expanded(
                  child: Text(
                    'Honor yang akan ditransfer',
                    style: TextStyle(fontWeight: FontWeight.w700),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 8),
            Text(
              _rupiah(amount),
              style: TextStyle(
                color: colors.primary,
                fontSize: 25,
                fontWeight: FontWeight.w800,
              ),
            ),
            const Divider(height: 24),
            for (final (label, key) in [
              (monthLabel, 'honor_bulan_berjalan'),
              ('Tambahan sebelumnya', 'tambahan_bulan_sebelumnya'),
              ('Sudah diterima', 'sudah_diterima'),
            ])
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 4),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Expanded(
                      child: Text(
                        label,
                        style: TextStyle(color: colors.onSurfaceVariant),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Flexible(
                      child: Text(
                        _rupiah(monthHonor[key]),
                        textAlign: TextAlign.end,
                        style: const TextStyle(fontWeight: FontWeight.w700),
                      ),
                    ),
                  ],
                ),
              ),
          ],
        ),
      ),
    );
  }
}
