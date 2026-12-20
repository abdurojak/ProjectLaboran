import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../widgets/home_header.dart';
import '../widgets/state_views.dart';
import '../providers/laboran_provider.dart';
import '../widgets/labhub_loading.dart';
import '../utils/app_theme.dart';
import 'laboran_lost_item_screen.dart';

class LaboranDashboardScreen extends StatefulWidget {
  const LaboranDashboardScreen({super.key, this.onInventory, this.onLoans});
  final VoidCallback? onInventory;
  final VoidCallback? onLoans;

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
    final status = state.dashboardState;
    return Scaffold(
      body: SafeArea(
        child: RefreshIndicator(
          onRefresh: state.loadDashboard,
          child: ListView(
            physics: const AlwaysScrollableScrollPhysics(),
            padding: const EdgeInsets.fromLTRB(16, 20, 16, 28),
            children: [
              const HomeHeader(role: 'Laboran'),
              const Text(
                'Operasional lab',
                style: TextStyle(fontSize: 18, fontWeight: FontWeight.w800),
              ),
              const SizedBox(height: 12),
              if (status.loading && state.summary.isEmpty)
                const Padding(
                  padding: EdgeInsets.all(50),
                  child: Center(
                    child: LabHubLoading(label: 'Menyiapkan dashboard...'),
                  ),
                )
              else if (status.error != null)
                LoadError(message: status.error!, onRetry: state.loadDashboard)
              else
                LayoutBuilder(
                  builder: (context, constraints) {
                    final columns = constraints.maxWidth >= 660 ? 4 : 2;
                    return Wrap(
                      spacing: 12,
                      runSpacing: 12,
                      children: [
                        for (final tile in [
                          _Metric(
                            icon: Icons.inventory_2_outlined,
                            label: 'Total Barang',
                            onTap: widget.onInventory,
                            value: state.summary['total_barang'] ?? 0,
                            color: AppTheme.teal,
                          ),
                          _Metric(
                            icon: Icons.hourglass_top_rounded,
                            label: 'Menunggu',
                            onTap: widget.onLoans,
                            value: state.summary['menunggu_persetujuan'] ?? 0,
                            color: AppTheme.amber,
                          ),
                          _Metric(
                            icon: Icons.swap_horiz_rounded,
                            label: 'Dipinjam',
                            onTap: widget.onLoans,
                            value: state.summary['sedang_dipinjam'] ?? 0,
                            color: const Color(0xFF2563EB),
                          ),
                          _Metric(
                            icon: Icons.location_on_outlined,
                            label: 'Lokasi',
                            value: state.summary['lokasi'] ?? 0,
                            color: const Color(0xFF7C3AED),
                          ),
                        ])
                          SizedBox(
                            width:
                                (constraints.maxWidth - (columns - 1) * 12) /
                                columns,
                            child: tile,
                          ),
                      ],
                    );
                  },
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
    this.onTap,
  });
  final IconData icon;
  final String label;
  final dynamic value;
  final Color color;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final foreground = isDark ? Color.lerp(color, Colors.white, .6)! : color;
    return Card(
      clipBehavior: Clip.antiAlias,
      child: InkWell(
        onTap: onTap,
        child: Padding(
          padding: const EdgeInsets.all(14),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  Icon(icon, color: foreground, size: 22),
                  const Spacer(),
                  if (onTap != null)
                    const Icon(Icons.arrow_forward_ios_rounded, size: 13),
                ],
              ),
              const SizedBox(height: 10),
              Text(
                '$value',
                style: TextStyle(
                  color: Theme.of(context).colorScheme.onSurface,
                  fontSize: 26,
                  fontWeight: FontWeight.w900,
                ),
              ),
              Text(
                label,
                style: TextStyle(
                  color: Theme.of(context).colorScheme.onSurface,
                  fontWeight: FontWeight.w600,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
