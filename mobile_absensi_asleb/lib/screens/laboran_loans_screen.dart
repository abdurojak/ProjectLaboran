import 'package:flutter/material.dart';
import 'package:intl/intl.dart';
import 'package:provider/provider.dart';

import '../models/loan_item.dart';
import '../providers/laboran_provider.dart';
import '../widgets/state_views.dart';
import '../widgets/labhub_loading.dart';
import '../utils/app_theme.dart';

class LaboranLoansScreen extends StatefulWidget {
  const LaboranLoansScreen({super.key});

  @override
  State<LaboranLoansScreen> createState() => _LaboranLoansScreenState();
}

class _LaboranLoansScreenState extends State<LaboranLoansScreen> {
  String filter = 'aktif';

  @override
  void initState() {
    super.initState();
    Future.microtask(context.read<LaboranProvider>().loadLoans);
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<LaboranProvider>();
    final visible = state.loans.where((loan) {
      if (filter == 'semua') return true;
      if (filter == 'selesai') {
        return {'dikembalikan', 'digantikan'}.contains(loan.status);
      }
      return {'diajukan', 'dipinjam', 'hilang', 'rusak'}.contains(loan.status);
    }).toList();
    return Scaffold(
      appBar: AppBar(
        title: const Text(
          'Peminjaman',
          style: TextStyle(fontWeight: FontWeight.w900),
        ),
      ),
      body: RefreshIndicator(
        onRefresh: state.loadLoans,
        child: ListView.separated(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.fromLTRB(16, 8, 16, 28),
          itemCount: visible.isEmpty ? 2 : visible.length + 1,
          separatorBuilder: (_, index) =>
              SizedBox(height: index == 0 ? 16 : 10),
          itemBuilder: (context, index) {
            if (index == 0) {
              return Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  SizedBox(
                    width: double.infinity,
                    child: SegmentedButton<String>(
                      segments: const [
                        ButtonSegment(value: 'aktif', label: Text('Aktif')),
                        ButtonSegment(value: 'selesai', label: Text('Selesai')),
                        ButtonSegment(value: 'semua', label: Text('Semua')),
                      ],
                      selected: {filter},
                      onSelectionChanged: (value) =>
                          setState(() => filter = value.first),
                    ),
                  ),
                  const SizedBox(height: 14),
                  Text(
                    '${visible.length} peminjaman',
                    style: TextStyle(
                      color: Theme.of(context).colorScheme.onSurfaceVariant,
                      fontSize: 13,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ],
              );
            }
            if (state.loansState.loading && state.loans.isEmpty) {
              return const Padding(
                padding: EdgeInsets.all(50),
                child: Center(
                  child: LabHubLoading(label: 'Memuat peminjaman...'),
                ),
              );
            }
            if (state.loansState.error != null) {
              return Center(
                child: SingleChildScrollView(
                  child: LoadError(
                    message: state.loansState.error!,
                    onRetry: state.loadLoans,
                  ),
                ),
              );
            }
            if (visible.isEmpty) {
              return const Padding(
                padding: EdgeInsets.all(40),
                child: Center(
                  child: Text('Tidak ada peminjaman pada kategori ini.'),
                ),
              );
            }
            return _LoanCard(loan: visible[index - 1]);
          },
        ),
      ),
    );
  }
}

class _LoanCard extends StatelessWidget {
  const _LoanCard({required this.loan});
  final LoanItem loan;

  Color get color => switch (loan.status) {
    'diajukan' => AppTheme.amber,
    'dipinjam' => const Color(0xFF2563EB),
    'dikembalikan' || 'digantikan' => AppTheme.teal,
    _ => const Color(0xFFE11D48),
  };

  List<(String, String)> get actions => switch (loan.status) {
    'diajukan' => [('dipinjam', 'Setujui peminjaman')],
    'dipinjam' => [
      ('dikembalikan', 'Barang dikembalikan'),
      ('rusak', 'Tandai rusak'),
      ('hilang', 'Tandai hilang'),
    ],
    'rusak' || 'hilang' => [('digantikan', 'Konfirmasi penggantian')],
    _ => [],
  };

  String date(DateTime? value) =>
      value == null ? '-' : DateFormat('dd MMM yyyy', 'id_ID').format(value);

  @override
  Widget build(BuildContext context) {
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final statusColor = isDark ? Color.lerp(color, Colors.white, .58)! : color;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        loan.barang,
                        style: TextStyle(
                          fontSize: 17,
                          fontWeight: FontWeight.w900,
                          color: Theme.of(context).colorScheme.onSurface,
                        ),
                      ),
                      const SizedBox(height: 3),
                      Text(
                        '${loan.kode} • ${loan.kodeBarang}',
                        style: TextStyle(
                          color: Theme.of(context).colorScheme.onSurfaceVariant,
                          fontSize: 12,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                    ],
                  ),
                ),
                Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 10,
                    vertical: 6,
                  ),
                  decoration: BoxDecoration(
                    color: statusColor.withValues(alpha: .13),
                    borderRadius: BorderRadius.circular(8),
                  ),
                  child: Text(
                    loan.statusDisplay,
                    style: TextStyle(
                      color: statusColor,
                      fontSize: 11,
                      fontWeight: FontWeight.w900,
                    ),
                  ),
                ),
              ],
            ),
            const Divider(height: 24),
            Text(
              loan.peminjam,
              style: const TextStyle(fontWeight: FontWeight.w900),
            ),
            Text(
              loan.nim,
              style: TextStyle(
                color: Theme.of(context).colorScheme.onSurfaceVariant,
              ),
            ),
            if (loan.potonganSkor > 0) ...[
              const SizedBox(height: 6),
              Text(
                'Skor kredit -${loan.potonganSkor} poin',
                style: TextStyle(
                  color: isDark
                      ? const Color(0xFFFDA4AF)
                      : const Color(0xFFBE123C),
                  fontWeight: FontWeight.w700,
                ),
              ),
            ],
            const SizedBox(height: 10),
            Row(
              children: [
                Icon(Icons.date_range_outlined, size: 18, color: statusColor),
                const SizedBox(width: 7),
                Expanded(
                  child: Text(
                    'Dipinjam ${date(loan.tanggalPinjam)}',
                    style: const TextStyle(
                      fontSize: 12,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ),
              ],
            ),
            if (actions.isNotEmpty) ...[
              const SizedBox(height: 12),
              SizedBox(
                width: double.infinity,
                child: FilledButton.tonalIcon(
                  onPressed: () => _showActions(context),
                  icon: const Icon(Icons.task_alt_outlined),
                  label: const Text('Perbarui status'),
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }

  void _showActions(BuildContext context) {
    showModalBottomSheet<void>(
      context: context,
      showDragHandle: true,
      builder: (sheetContext) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(18, 4, 18, 20),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                'Perbarui status barang',
                style: TextStyle(fontSize: 20, fontWeight: FontWeight.w900),
              ),
              const SizedBox(height: 6),
              Text(
                '${loan.barang} • ${loan.peminjam}',
                style: TextStyle(
                  color: Theme.of(context).colorScheme.onSurfaceVariant,
                ),
              ),
              const SizedBox(height: 16),
              ...actions.map(
                (action) => ListTile(
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(14),
                  ),
                  leading: const Icon(Icons.arrow_forward_rounded),
                  title: Text(
                    action.$2,
                    style: const TextStyle(fontWeight: FontWeight.w800),
                  ),
                  onTap: () async {
                    Navigator.pop(sheetContext);
                    final isIncident = {'hilang', 'rusak'}.contains(action.$1);
                    final penaltyController = TextEditingController();
                    String? penaltyError;
                    final confirmed = await showDialog<int?>(
                      context: context,
                      builder: (dialogContext) => StatefulBuilder(
                        builder: (dialogContext, setDialogState) => AlertDialog(
                          title: const Text('Konfirmasi perubahan'),
                          content: Column(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Text(
                                'Yakin ingin mengubah status menjadi “${action.$2}”?',
                              ),
                              if (isIncident) ...[
                                const SizedBox(height: 16),
                                TextField(
                                  controller: penaltyController,
                                  keyboardType: TextInputType.number,
                                  decoration: InputDecoration(
                                    labelText: 'Potongan skor kredit',
                                    helperText:
                                        'Tentukan 1-100 poin untuk barang ini.',
                                    errorText: penaltyError,
                                  ),
                                ),
                              ],
                            ],
                          ),
                          actions: [
                            TextButton(
                              onPressed: () => Navigator.pop(dialogContext),
                              child: const Text('Batal'),
                            ),
                            FilledButton(
                              onPressed: () {
                                final points = int.tryParse(
                                  penaltyController.text,
                                );
                                if (isIncident &&
                                    (points == null ||
                                        points < 1 ||
                                        points > 100)) {
                                  setDialogState(
                                    () =>
                                        penaltyError = 'Isi 1 sampai 100 poin.',
                                  );
                                  return;
                                }
                                Navigator.pop(
                                  dialogContext,
                                  isIncident ? points : 0,
                                );
                              },
                              child: const Text('Ya, lanjutkan'),
                            ),
                          ],
                        ),
                      ),
                    );
                    penaltyController.dispose();
                    if (confirmed == null || !context.mounted) return;
                    final state = context.read<LaboranProvider>();
                    final success = await state.updateLoanStatus(
                      loan,
                      action.$1,
                      penalty: isIncident ? confirmed : null,
                    );
                    if (!context.mounted) return;
                    ScaffoldMessenger.of(context).showSnackBar(
                      SnackBar(
                        content: Text(
                          success
                              ? 'Status peminjaman berhasil diperbarui.'
                              : state.error ?? 'Status gagal diperbarui.',
                        ),
                      ),
                    );
                  },
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
