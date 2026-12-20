import 'package:flutter/material.dart';
import 'package:intl/intl.dart';
import 'package:provider/provider.dart';

import '../models/loan_item.dart';
import '../widgets/home_header.dart';
import '../widgets/state_views.dart';
import '../services/api_exception.dart';
import '../services/api_service.dart';

class MahasiswaHomeScreen extends StatefulWidget {
  const MahasiswaHomeScreen({super.key, this.onOpenQr});
  final VoidCallback? onOpenQr;

  @override
  State<MahasiswaHomeScreen> createState() => _MahasiswaHomeScreenState();
}

class _MahasiswaHomeScreenState extends State<MahasiswaHomeScreen> {
  List<LoanItem> loans = [];
  final search = TextEditingController();
  String? status;
  bool loading = true;

  @override
  void dispose() {
    search.dispose();
    super.dispose();
  }

  String? error;

  @override
  void initState() {
    super.initState();
    Future.microtask(_loadLoans);
  }

  Future<void> _loadLoans() async {
    setState(() {
      loading = true;
      error = null;
    });
    try {
      final result = await context.read<ApiService>().mahasiswaLoans();
      if (mounted) {
        setState(() {
          loans = result;
          if (!loans.any((loan) => loan.statusDisplay == status)) status = null;
        });
      }
    } on ApiException catch (exception) {
      if (mounted) setState(() => error = exception.message);
    } finally {
      if (mounted) setState(() => loading = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final colors = Theme.of(context).colorScheme;
    final query = search.text.trim().toLowerCase();
    final items = loans
        .where(
          (loan) =>
              (status == null || status == loan.statusDisplay) &&
              [
                loan.kode,
                loan.kodeBarang,
                loan.barang,
              ].any((s) => s.toLowerCase().contains(query)),
        )
        .toList();
    return Scaffold(
      body: SafeArea(
        child: RefreshIndicator(
          onRefresh: _loadLoans,
          child: CustomScrollView(
            physics: const AlwaysScrollableScrollPhysics(),
            slivers: [
              SliverPadding(
                padding: const EdgeInsets.fromLTRB(16, 20, 16, 0),
                sliver: SliverList.list(
                  children: [
                    HomeHeader(
                      role: 'Mahasiswa',
                      action: FilledButton.icon(
                        icon: const Icon(Icons.qr_code_2),
                        label: const Text('Tampilkan QR absensi'),
                        onPressed: widget.onOpenQr,
                      ),
                    ),
                    const Text(
                      'Peminjaman Anda',
                      style: TextStyle(
                        fontSize: 18,
                        fontWeight: FontWeight.w800,
                      ),
                    ),
                    const SizedBox(height: 12),
                    if (loans.isNotEmpty) ...[
                      TextField(
                        controller: search,
                        onChanged: (_) => setState(() {}),
                        textInputAction: TextInputAction.search,
                        decoration: InputDecoration(
                          hintText: 'Cari barang atau kode',
                          prefixIcon: const Icon(Icons.search),
                          suffixIcon: search.text.isEmpty
                              ? null
                              : IconButton(
                                  tooltip: 'Hapus pencarian',
                                  icon: const Icon(Icons.close),
                                  onPressed: () => setState(search.clear),
                                ),
                        ),
                      ),
                      const SizedBox(height: 8),
                      Wrap(
                        spacing: 6,
                        children: [
                          for (final option in <String?>{
                            null,
                            ...loans.map((l) => l.statusDisplay),
                          })
                            ChoiceChip(
                              label: Text(option ?? 'Semua'),
                              selected: status == option,
                              onSelected: (_) =>
                                  setState(() => status = option),
                            ),
                        ],
                      ),
                      const SizedBox(height: 10),
                    ],
                    if (loading && loans.isEmpty)
                      const Center(child: CircularProgressIndicator())
                    else if (error != null)
                      LoadError(message: error!, onRetry: _loadLoans)
                    else if (items.isEmpty)
                      EmptyState(
                        title: loans.isEmpty
                            ? 'Belum ada peminjaman'
                            : 'Barang tidak ditemukan',
                        message: loans.isEmpty
                            ? 'Riwayat peminjaman Anda masih kosong.'
                            : 'Coba kata kunci atau status lain.',
                        icon: Icons.inventory_2_outlined,
                      ),
                  ],
                ),
              ),
              SliverPadding(
                padding: const EdgeInsets.fromLTRB(16, 0, 16, 24),
                sliver: SliverList.builder(
                  itemCount: items.length,
                  itemBuilder: (context, index) {
                    final loan = items[index];
                    return Padding(
                      padding: const EdgeInsets.only(bottom: 10),
                      child: Card(
                        child: Padding(
                          padding: const EdgeInsets.all(16),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Wrap(
                                spacing: 12,
                                runSpacing: 4,
                                children: [
                                  Text(
                                    loan.kode,
                                    style: TextStyle(
                                      color: colors.onSurfaceVariant,
                                      fontSize: 13,
                                    ),
                                  ),
                                  Text(
                                    loan.statusDisplay,
                                    style: TextStyle(
                                      color: colors.primary,
                                      fontWeight: FontWeight.w700,
                                    ),
                                  ),
                                ],
                              ),
                              const SizedBox(height: 6),
                              Text(
                                loan.barang,
                                style: const TextStyle(
                                  fontWeight: FontWeight.w700,
                                  fontSize: 16,
                                ),
                              ),
                              if (loan.tanggalPinjam != null)
                                Text(
                                  'Dipinjam: ${DateFormat('d MMM yyyy', 'id_ID').format(loan.tanggalPinjam!)}',
                                ),
                              if (loan.tanggalKembali != null)
                                Text(
                                  'Kembali: ${DateFormat('d MMM yyyy', 'id_ID').format(loan.tanggalKembali!)}',
                                ),
                              if (loan.potonganSkor > 0)
                                Text(
                                  'Potongan skor: ${loan.potonganSkor}',
                                  style: TextStyle(color: colors.error),
                                ),
                            ],
                          ),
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
