import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../providers/auth_provider.dart';
import '../providers/laboran_provider.dart';
import '../widgets/labhub_loading.dart';
import '../utils/app_theme.dart';
import 'laboran_lost_item_screen.dart';

class LaboranDashboardScreen extends StatefulWidget {
  const LaboranDashboardScreen({super.key});

  @override
  State<LaboranDashboardScreen> createState() => _LaboranDashboardScreenState();
}

class _LaboranDashboardScreenState extends State<LaboranDashboardScreen> {
  @override
  void initState() {
    super.initState();
    Future.microtask(context.read<LaboranProvider>().loadDashboard);
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<LaboranProvider>();
    final user = context.watch<AuthProvider>().user;
    return Scaffold(
      body: SafeArea(
        child: RefreshIndicator(
          onRefresh: state.loadDashboard,
          child: ListView(
            physics: const AlwaysScrollableScrollPhysics(),
            padding: const EdgeInsets.fromLTRB(16, 20, 16, 28),
            children: [
              Text(
                'LABORAN',
                style: TextStyle(
                  color: Theme.of(context).colorScheme.primary,
                  fontSize: 12,
                  fontWeight: FontWeight.w900,
                ),
              ),
              const SizedBox(height: 5),
              Text(
                'Halo, ${user?.nama ?? 'Laboran'}',
                style: TextStyle(
                  color: Theme.of(context).colorScheme.onSurface,
                  fontSize: 25,
                  fontWeight: FontWeight.w900,
                ),
              ),
              const SizedBox(height: 5),
              Text(
                'Ringkasan operasional laboratorium',
                style: TextStyle(
                  color: Theme.of(context).colorScheme.onSurfaceVariant,
                ),
              ),
              const SizedBox(height: 22),
              if (state.loading && state.summary.isEmpty)
                const Padding(
                  padding: EdgeInsets.all(50),
                  child: Center(
                    child: LabHubLoading(label: 'Menyiapkan dashboard...'),
                  ),
                )
              else if (state.error != null)
                _Error(message: state.error!, retry: state.loadDashboard)
              else
                GridView.count(
                  crossAxisCount: 2,
                  shrinkWrap: true,
                  physics: const NeverScrollableScrollPhysics(),
                  mainAxisSpacing: 12,
                  crossAxisSpacing: 12,
                  mainAxisExtent: 152,
                  children: [
                    _Metric(
                      icon: Icons.inventory_2_outlined,
                      label: 'Total Barang',
                      value: state.summary['total_barang'] ?? 0,
                      color: AppTheme.teal,
                    ),
                    _Metric(
                      icon: Icons.hourglass_top_rounded,
                      label: 'Menunggu',
                      value: state.summary['menunggu_persetujuan'] ?? 0,
                      color: AppTheme.amber,
                    ),
                    _Metric(
                      icon: Icons.swap_horiz_rounded,
                      label: 'Dipinjam',
                      value: state.summary['sedang_dipinjam'] ?? 0,
                      color: const Color(0xFF2563EB),
                    ),
                    _Metric(
                      icon: Icons.location_on_outlined,
                      label: 'Lokasi',
                      value: state.summary['lokasi'] ?? 0,
                      color: const Color(0xFF7C3AED),
                    ),
                  ],
                ),
              const SizedBox(height: 24),
              Text(
                'Tindakan',
                style: TextStyle(
                  color: Theme.of(context).colorScheme.onSurface,
                  fontSize: 17,
                  fontWeight: FontWeight.w800,
                ),
              ),
              const SizedBox(height: 10),
              Card(
                child: ListTile(
                  contentPadding: const EdgeInsets.symmetric(
                    horizontal: 16,
                    vertical: 8,
                  ),
                  leading: Icon(
                    Icons.find_in_page_outlined,
                    color: Theme.of(context).colorScheme.primary,
                  ),
                  title: const Text(
                    'Barang Tertinggal',
                    style: TextStyle(fontWeight: FontWeight.w800),
                  ),
                  trailing: const Icon(Icons.chevron_right_rounded, size: 20),
                  onTap: () => Navigator.push(
                    context,
                    MaterialPageRoute(
                      builder: (_) => const LaboranLostItemScreen(),
                    ),
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _Metric extends StatelessWidget {
  const _Metric({
    required this.icon,
    required this.label,
    required this.value,
    required this.color,
  });
  final IconData icon;
  final String label;
  final dynamic value;
  final Color color;

  @override
  Widget build(BuildContext context) {
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final foreground = isDark ? Color.lerp(color, Colors.white, .6)! : color;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(17),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Icon(icon, color: foreground, size: 24),
            const Spacer(),
            Text(
              '$value',
              style: TextStyle(
                color: foreground,
                fontSize: 27,
                fontWeight: FontWeight.w900,
              ),
            ),
            Text(
              label,
              style: TextStyle(
                color: Theme.of(context).colorScheme.onSurface,
                fontWeight: FontWeight.w800,
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _Error extends StatelessWidget {
  const _Error({required this.message, required this.retry});
  final String message;
  final Future<void> Function() retry;
  @override
  Widget build(BuildContext context) => Card(
    child: Padding(
      padding: const EdgeInsets.all(20),
      child: Column(
        children: [
          Text(message),
          const SizedBox(height: 10),
          OutlinedButton.icon(
            onPressed: retry,
            icon: const Icon(Icons.refresh),
            label: const Text('Coba lagi'),
          ),
        ],
      ),
    ),
  );
}
