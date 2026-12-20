import 'dart:io';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';
import 'package:provider/provider.dart';

import '../models/inventory_item.dart';
import '../providers/laboran_provider.dart';
import '../widgets/state_views.dart';
import '../utils/app_theme.dart';
import '../widgets/labhub_loading.dart';
import '../widgets/authenticated_network_image.dart';

class LaboranInventoryScreen extends StatefulWidget {
  const LaboranInventoryScreen({super.key});
  @override
  State<LaboranInventoryScreen> createState() => _LaboranInventoryScreenState();
}

class _LaboranInventoryScreenState extends State<LaboranInventoryScreen> {
  final searchController = TextEditingController();
  String query = '';
  String categoryFilter = '';
  @override
  void initState() {
    super.initState();
    Future.microtask(context.read<LaboranProvider>().loadInventory);
  }

  @override
  void dispose() {
    searchController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<LaboranProvider>();
    final items = state.inventory
        .where(
          (item) =>
              (categoryFilter.isEmpty || item.category == categoryFilter) &&
              '${item.nama} ${item.kode} ${item.categoryLabel} ${item.locations.map((location) => location['nama']).join(' ')}'
                  .toLowerCase()
                  .contains(query.toLowerCase()),
        )
        .toList();
    return Scaffold(
      appBar: AppBar(
        title: const Text(
          'Inventaris',
          style: TextStyle(fontWeight: FontWeight.w900),
        ),
      ),
      body: RefreshIndicator(
        onRefresh: state.loadInventory,
        child: ListView.separated(
          key: const PageStorageKey('laboran-inventory-list'),
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.fromLTRB(16, 8, 16, 24),
          itemCount: items.isEmpty ? 2 : items.length + 1,
          separatorBuilder: (_, index) =>
              SizedBox(height: index == 0 ? 16 : 10),
          itemBuilder: (context, index) {
            if (index == 0) {
              return Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  TextField(
                    controller: searchController,
                    onChanged: (value) => setState(() => query = value),
                    decoration: InputDecoration(
                      hintText: 'Cari nama atau kode barang',
                      prefixIcon: const Icon(Icons.search_rounded),
                      suffixIcon: query.isEmpty
                          ? null
                          : IconButton(
                              tooltip: 'Hapus pencarian',
                              onPressed: () {
                                searchController.clear();
                                setState(() => query = '');
                              },
                              icon: const Icon(Icons.close_rounded),
                            ),
                    ),
                  ),
                  const SizedBox(height: 10),
                  DropdownButtonFormField<String>(
                    initialValue: categoryFilter,
                    isExpanded: true,
                    decoration: const InputDecoration(
                      labelText: 'Kategori',
                      prefixIcon: Icon(Icons.category_outlined),
                    ),
                    items: [
                      const DropdownMenuItem(
                        value: '',
                        child: Text('Semua kategori'),
                      ),
                      ...InventoryItem.categoryOptions.entries.map(
                        (entry) => DropdownMenuItem(
                          value: entry.key,
                          child: Text(
                            entry.value,
                            overflow: TextOverflow.ellipsis,
                          ),
                        ),
                      ),
                    ],
                    onChanged: (value) =>
                        setState(() => categoryFilter = value ?? ''),
                  ),
                  const SizedBox(height: 14),
                  Row(
                    children: [
                      Expanded(
                        child: Text(
                          '${items.length} barang',
                          style: TextStyle(
                            color: Theme.of(
                              context,
                            ).colorScheme.onSurfaceVariant,
                            fontSize: 13,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                      ),
                      FilledButton.icon(
                        style: FilledButton.styleFrom(
                          minimumSize: const Size(0, 44),
                          padding: const EdgeInsets.symmetric(horizontal: 14),
                        ),
                        onPressed: state.locations.isEmpty
                            ? null
                            : () => Navigator.push(
                                context,
                                MaterialPageRoute(
                                  builder: (_) => const _AddInventoryScreen(),
                                ),
                              ),
                        icon: const Icon(Icons.add_rounded, size: 18),
                        label: const Text('Tambah Barang'),
                      ),
                    ],
                  ),
                ],
              );
            }
            if (state.inventoryState.loading && state.inventory.isEmpty) {
              return const Padding(
                padding: EdgeInsets.all(50),
                child: Center(
                  child: LabHubLoading(label: 'Memuat inventaris...'),
                ),
              );
            }
            if (state.inventoryState.error != null) {
              return Center(
                child: SingleChildScrollView(
                  child: LoadError(
                    message: state.inventoryState.error!,
                    onRetry: state.loadInventory,
                  ),
                ),
              );
            }
            if (items.isEmpty) {
              return const Padding(
                padding: EdgeInsets.all(40),
                child: Center(child: Text('Belum ada barang yang sesuai.')),
              );
            }
            return _InventoryCard(item: items[index - 1]);
          },
        ),
      ),
    );
  }
}

class _InventoryCard extends StatelessWidget {
  const _InventoryCard({required this.item});
  final InventoryItem item;
  @override
  Widget build(BuildContext context) {
    final colors = Theme.of(context).colorScheme;
    return Card(
      clipBehavior: Clip.antiAlias,
      child: InkWell(
        onTap: () => Navigator.push(
          context,
          MaterialPageRoute(
            builder: (_) => _InventoryDetailScreen(initialItem: item),
          ),
        ),
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.center,
            children: [
              ClipRRect(
                borderRadius: BorderRadius.circular(12),
                child: SizedBox(
                  width: 96,
                  height: 104,
                  child: item.photoUrl == null
                      ? ColoredBox(
                          color: colors.surfaceContainerHigh,
                          child: Icon(
                            Icons.inventory_2_outlined,
                            color: colors.primary,
                            size: 34,
                          ),
                        )
                      : AuthenticatedNetworkImage(
                          item.photoUrl!,
                          fit: BoxFit.cover,
                          errorBuilder: (_, _, _) => Icon(
                            Icons.broken_image_outlined,
                            color: colors.onSurfaceVariant,
                          ),
                        ),
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Row(
                      children: [
                        Expanded(
                          child: Text(
                            item.nama,
                            maxLines: 2,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(
                              fontSize: 16,
                              height: 1.2,
                              fontWeight: FontWeight.w800,
                              color: colors.onSurface,
                            ),
                          ),
                        ),
                        Icon(
                          Icons.chevron_right_rounded,
                          size: 20,
                          color: colors.onSurfaceVariant,
                        ),
                      ],
                    ),
                    const SizedBox(height: 3),
                    Text(
                      item.kode,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        color: colors.onSurfaceVariant,
                        fontSize: 12,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                    const SizedBox(height: 5),
                    Text(
                      item.categoryLabel,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        color: colors.onSurfaceVariant,
                        fontSize: 11,
                      ),
                    ),
                    const SizedBox(height: 9),
                    Wrap(
                      spacing: 6,
                      runSpacing: 6,
                      children: [
                        _Chip('${item.tersedia} tersedia', AppTheme.teal),
                        _Chip('${item.dipinjam} dipinjam', AppTheme.amber),
                      ],
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _InventoryDetailScreen extends StatefulWidget {
  const _InventoryDetailScreen({required this.initialItem});
  final InventoryItem initialItem;

  @override
  State<_InventoryDetailScreen> createState() => _InventoryDetailScreenState();
}

class _InventoryDetailScreenState extends State<_InventoryDetailScreen> {
  late Future<InventoryItem> detail;

  @override
  void initState() {
    super.initState();
    detail = context.read<LaboranProvider>().loadInventoryDetail(
      widget.initialItem.id,
    );
  }

  Future<void> deleteItem(InventoryItem item) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        icon: const Icon(
          Icons.delete_outline_rounded,
          color: Color(0xFFDC2626),
        ),
        title: const Text('Hapus barang inventaris?'),
        content: Text(
          '${item.nama} akan dihapus beserta data unit dan fotonya. '
          'Barang yang memiliki riwayat peminjaman tidak dapat dihapus.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(dialogContext, false),
            child: const Text('Batal'),
          ),
          FilledButton.icon(
            style: FilledButton.styleFrom(
              backgroundColor: const Color(0xFFDC2626),
            ),
            onPressed: () => Navigator.pop(dialogContext, true),
            icon: const Icon(Icons.delete_outline_rounded),
            label: const Text('Ya, hapus'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;

    final provider = context.read<LaboranProvider>();
    final success = await provider.deleteInventory(item.id);
    if (!mounted) return;
    if (success) {
      Navigator.pop(context);
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Barang inventaris berhasil dihapus.')),
      );
    } else {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(provider.error ?? 'Barang gagal dihapus.')),
      );
    }
  }

  Future<void> editItem(InventoryItem item) async {
    final updated = await Navigator.push<InventoryItem>(
      context,
      MaterialPageRoute(builder: (_) => _EditInventoryScreen(item: item)),
    );
    if (updated == null || !mounted) return;
    setState(() => detail = Future.value(updated));
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(
        'Detail Barang',
        style: TextStyle(fontWeight: FontWeight.w900),
      ),
    ),
    body: FutureBuilder<InventoryItem>(
      future: detail,
      initialData: widget.initialItem,
      builder: (context, snapshot) {
        final item = snapshot.data;
        if (item == null) {
          if (snapshot.hasError) {
            return Center(
              child: Padding(
                padding: const EdgeInsets.all(28),
                child: Text('Detail barang gagal dimuat: ${snapshot.error}'),
              ),
            );
          }
          return const Center(
            child: LabHubLoading(label: 'Memuat detail barang...'),
          );
        }
        return ListView(
          padding: const EdgeInsets.fromLTRB(18, 8, 18, 30),
          children: [
            _InventoryGallery(item: item),
            const SizedBox(height: 18),
            Text(
              item.nama,
              style: const TextStyle(fontSize: 25, fontWeight: FontWeight.w900),
            ),
            const SizedBox(height: 5),
            Text(
              item.kode,
              style: TextStyle(
                color: Theme.of(context).colorScheme.onSurfaceVariant,
                fontWeight: FontWeight.w800,
              ),
            ),
            const SizedBox(height: 18),
            Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [
                _Chip('${item.jumlah} total unit', const Color(0xFF2563EB)),
                _Chip('${item.tersedia} tersedia', AppTheme.teal),
                _Chip('${item.dipinjam} dipinjam', AppTheme.amber),
                _Chip(item.categoryLabel, const Color(0xFF2563EB)),
              ],
            ),
            const SizedBox(height: 22),
            _DetailSection(
              icon: Icons.location_on_outlined,
              title: 'Lokasi penyimpanan',
              value: item.locations.isEmpty
                  ? 'Belum ditentukan'
                  : item.locations
                        .map((location) => location['nama'])
                        .join(', '),
            ),
            ...item.locations
                .where((location) => location['foto_url'] != null)
                .map(
                  (location) => Padding(
                    padding: const EdgeInsets.only(top: 12),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          'Foto lokasi: ${location['nama']}',
                          style: const TextStyle(fontWeight: FontWeight.w800),
                        ),
                        const SizedBox(height: 8),
                        ClipRRect(
                          borderRadius: BorderRadius.circular(8),
                          child: AuthenticatedNetworkImage(
                            location['foto_url'] as String,
                            fit: BoxFit.cover,
                            height: 180,
                            width: double.infinity,
                          ),
                        ),
                        if ((location['petunjuk'] as String? ?? '').isNotEmpty)
                          Text(location['petunjuk'] as String),
                      ],
                    ),
                  ),
                ),
            const SizedBox(height: 12),
            _DetailSection(
              icon: Icons.notes_rounded,
              title: 'Keterangan',
              value: item.keterangan.trim().isEmpty
                  ? 'Tidak ada keterangan.'
                  : item.keterangan,
            ),
            const SizedBox(height: 24),
            FilledButton.icon(
              onPressed: context.watch<LaboranProvider>().submitting
                  ? null
                  : () => editItem(item),
              icon: const Icon(Icons.edit_outlined),
              label: const Text('Edit Barang'),
            ),
            const SizedBox(height: 10),
            OutlinedButton.icon(
              style: OutlinedButton.styleFrom(
                foregroundColor: const Color(0xFFDC2626),
                side: const BorderSide(color: Color(0xFFFCA5A5)),
              ),
              onPressed: context.watch<LaboranProvider>().submitting
                  ? null
                  : () => deleteItem(item),
              icon: const Icon(Icons.delete_outline_rounded),
              label: const Text('Hapus Barang'),
            ),
          ],
        );
      },
    ),
  );
}

class _EditInventoryScreen extends StatefulWidget {
  const _EditInventoryScreen({required this.item});

  final InventoryItem item;

  @override
  State<_EditInventoryScreen> createState() => _EditInventoryScreenState();
}

class _EditInventoryScreenState extends State<_EditInventoryScreen> {
  final formKey = GlobalKey<FormState>();
  late final TextEditingController name;
  late final TextEditingController quantity;
  late final TextEditingController description;
  int? locationId;
  late String category;

  @override
  void initState() {
    super.initState();
    name = TextEditingController(text: widget.item.nama);
    quantity = TextEditingController(text: '${widget.item.jumlah}');
    description = TextEditingController(text: widget.item.keterangan);
    locationId = widget.item.locations.isEmpty
        ? null
        : widget.item.locations.first['id'] as int?;
    category = widget.item.category;
  }

  @override
  void dispose() {
    name.dispose();
    quantity.dispose();
    description.dispose();
    super.dispose();
  }

  Future<void> submit() async {
    if (!formKey.currentState!.validate()) return;
    final provider = context.read<LaboranProvider>();
    final updated = await provider.updateInventory(
      id: widget.item.id,
      name: name.text.trim(),
      category: category,
      quantity: int.parse(quantity.text),
      locationId: locationId!,
      description: description.text.trim(),
    );
    if (!mounted) return;
    if (updated != null) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Inventaris berhasil diperbarui.')),
      );
      Navigator.pop(context, updated);
    } else {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(provider.error ?? 'Inventaris gagal diperbarui.'),
        ),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final provider = context.watch<LaboranProvider>();
    return Scaffold(
      appBar: AppBar(
        title: const Text(
          'Edit Inventaris',
          style: TextStyle(fontWeight: FontWeight.w900),
        ),
      ),
      body: Stack(
        children: [
          Form(
            key: formKey,
            child: ListView(
              padding: const EdgeInsets.all(18),
              children: [
                TextFormField(
                  controller: name,
                  decoration: const InputDecoration(labelText: 'Nama barang'),
                  validator: (value) => value == null || value.trim().isEmpty
                      ? 'Nama barang wajib diisi.'
                      : null,
                ),
                const SizedBox(height: 14),
                DropdownButtonFormField<String>(
                  initialValue: category,
                  decoration: const InputDecoration(labelText: 'Kategori'),
                  items: InventoryItem.categoryOptions.entries
                      .map(
                        (entry) => DropdownMenuItem(
                          value: entry.key,
                          child: Text(entry.value),
                        ),
                      )
                      .toList(),
                  onChanged: (value) =>
                      setState(() => category = value ?? 'lainnya'),
                ),
                const SizedBox(height: 14),
                TextFormField(
                  controller: quantity,
                  keyboardType: TextInputType.number,
                  decoration: const InputDecoration(labelText: 'Jumlah stok'),
                  validator: (value) => (int.tryParse(value ?? '') ?? 0) < 1
                      ? 'Jumlah stok minimal 1.'
                      : null,
                ),
                const SizedBox(height: 14),
                DropdownButtonFormField<int>(
                  initialValue: locationId,
                  decoration: const InputDecoration(
                    labelText: 'Lokasi penyimpanan',
                  ),
                  items: provider.locations
                      .map(
                        (location) => DropdownMenuItem<int>(
                          value: location['id'] as int,
                          child: Text(location['nama'] as String),
                        ),
                      )
                      .toList(),
                  onChanged: provider.submitting
                      ? null
                      : (value) => setState(() => locationId = value),
                  validator: (value) =>
                      value == null ? 'Pilih lokasi penyimpanan.' : null,
                ),
                const SizedBox(height: 14),
                TextFormField(
                  controller: description,
                  minLines: 3,
                  maxLines: 6,
                  decoration: const InputDecoration(
                    labelText: 'Keterangan (opsional)',
                  ),
                ),
                const SizedBox(height: 12),
                Text(
                  'Stok hanya dapat dikurangi dari unit yang belum memiliki '
                  'riwayat peminjaman.',
                  style: TextStyle(
                    color: Theme.of(context).colorScheme.onSurfaceVariant,
                    fontSize: 12,
                    height: 1.4,
                  ),
                ),
                const SizedBox(height: 24),
                FilledButton.icon(
                  onPressed: provider.submitting ? null : submit,
                  icon: provider.submitting
                      ? const SizedBox(
                          width: 20,
                          height: 20,
                          child: CircularProgressIndicator(strokeWidth: 2),
                        )
                      : const Icon(Icons.save_outlined),
                  label: Text(
                    provider.submitting
                        ? 'Menyimpan perubahan...'
                        : 'Simpan Perubahan',
                  ),
                ),
              ],
            ),
          ),
          if (provider.submitting)
            const Positioned(
              left: 0,
              right: 0,
              top: 0,
              child: LinearProgressIndicator(minHeight: 3),
            ),
        ],
      ),
    );
  }
}

class _InventoryGallery extends StatelessWidget {
  const _InventoryGallery({required this.item});
  final InventoryItem item;

  @override
  Widget build(BuildContext context) {
    if (item.photoUrls.isEmpty) {
      return Container(
        height: 250,
        decoration: BoxDecoration(
          color: const Color(0xFFE4F2F1),
          borderRadius: BorderRadius.circular(26),
        ),
        child: const Icon(
          Icons.inventory_2_outlined,
          size: 70,
          color: AppTheme.teal,
        ),
      );
    }
    return SizedBox(
      height: 280,
      child: PageView.builder(
        itemCount: item.photoUrls.length,
        itemBuilder: (context, index) => Padding(
          padding: const EdgeInsets.only(right: 8),
          child: ClipRRect(
            borderRadius: BorderRadius.circular(26),
            child: Stack(
              fit: StackFit.expand,
              children: [
                AuthenticatedNetworkImage(
                  item.photoUrls[index],
                  fit: BoxFit.cover,
                ),
                Positioned(
                  right: 12,
                  bottom: 12,
                  child: _Chip(
                    '${index + 1}/${item.photoUrls.length}',
                    AppTheme.navy,
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

class _DetailSection extends StatelessWidget {
  const _DetailSection({
    required this.icon,
    required this.title,
    required this.value,
  });
  final IconData icon;
  final String title;
  final String value;

  @override
  Widget build(BuildContext context) => Container(
    padding: const EdgeInsets.all(17),
    decoration: BoxDecoration(
      color: Theme.of(context).colorScheme.surfaceContainerLow,
      borderRadius: BorderRadius.circular(20),
    ),
    child: Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Icon(icon, color: AppTheme.teal),
        const SizedBox(width: 13),
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(title, style: const TextStyle(fontWeight: FontWeight.w900)),
              const SizedBox(height: 4),
              Text(value, style: const TextStyle(height: 1.45)),
            ],
          ),
        ),
      ],
    ),
  );
}

class _Chip extends StatelessWidget {
  const _Chip(this.label, this.color);
  final String label;
  final Color color;
  @override
  Widget build(BuildContext context) {
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final foreground = isDark ? Color.lerp(color, Colors.white, .62)! : color;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 5),
      decoration: BoxDecoration(
        color: foreground.withValues(alpha: isDark ? .14 : .1),
        borderRadius: BorderRadius.circular(8),
      ),
      child: Text(
        label,
        style: TextStyle(
          color: foreground,
          fontSize: 11,
          fontWeight: FontWeight.w800,
        ),
      ),
    );
  }
}

class _AddInventoryScreen extends StatefulWidget {
  const _AddInventoryScreen();
  @override
  State<_AddInventoryScreen> createState() => _AddInventoryScreenState();
}

class _AddInventoryScreenState extends State<_AddInventoryScreen> {
  final formKey = GlobalKey<FormState>();
  String? category;
  final name = TextEditingController();
  final quantity = TextEditingController(text: '1');
  final description = TextEditingController();
  final picker = ImagePicker();
  List<XFile> photos = [];
  int? locationId;

  @override
  void dispose() {
    name.dispose();
    quantity.dispose();
    description.dispose();
    super.dispose();
  }

  void appendPhotos(Iterable<XFile> selected) {
    setState(() => photos = [...photos, ...selected].take(9).toList());
  }

  Future<void> pickFromCamera() async {
    final selected = await picker.pickImage(
      source: ImageSource.camera,
      imageQuality: 82,
    );
    if (selected != null) appendPhotos([selected]);
  }

  Future<void> pickFromGallery() async {
    final selected = await picker.pickMultiImage(imageQuality: 82);
    if (selected.isNotEmpty) appendPhotos(selected);
  }

  Future<void> pickFromDocuments() async {
    final result = await FilePicker.platform.pickFiles(
      allowMultiple: true,
      type: FileType.custom,
      allowedExtensions: const ['jpg', 'jpeg', 'png', 'webp'],
    );
    if (result == null) return;
    appendPhotos(
      result.files
          .where((file) => file.path != null)
          .map((file) => XFile(file.path!, name: file.name)),
    );
  }

  Future<void> pickPhotos() async {
    await showModalBottomSheet<void>(
      context: context,
      showDragHandle: true,
      builder: (sheetContext) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(18, 4, 18, 18),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const Text(
                'Tambahkan foto barang',
                style: TextStyle(fontSize: 19, fontWeight: FontWeight.w900),
              ),
              const SizedBox(height: 6),
              const Text(
                'Ambil foto langsung atau pilih gambar yang sudah tersimpan.',
              ),
              const SizedBox(height: 18),
              FilledButton.icon(
                onPressed: () {
                  Navigator.pop(sheetContext);
                  pickFromCamera();
                },
                icon: const Icon(Icons.camera_alt_outlined),
                label: const Text('Buka Kamera'),
              ),
              const SizedBox(height: 9),
              OutlinedButton.icon(
                onPressed: () {
                  Navigator.pop(sheetContext);
                  pickFromGallery();
                },
                icon: const Icon(Icons.photo_library_outlined),
                label: const Text('Pilih dari Galeri'),
              ),
              const SizedBox(height: 9),
              OutlinedButton.icon(
                onPressed: () {
                  Navigator.pop(sheetContext);
                  pickFromDocuments();
                },
                icon: const Icon(Icons.folder_open_outlined),
                label: const Text('Pilih dari Dokumen'),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Future<void> submit() async {
    if (!formKey.currentState!.validate()) return;
    if (photos.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Pilih minimal satu foto barang.')),
      );
      return;
    }
    final state = context.read<LaboranProvider>();
    final success = await state.createInventory(
      name: name.text.trim(),
      category: category!,
      quantity: int.parse(quantity.text),
      locationId: locationId!,
      description: description.text.trim(),
      photos: photos,
    );
    if (!mounted) return;
    if (success) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Inventaris berhasil ditambahkan.')),
      );
      Navigator.pop(context);
    } else {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(state.error ?? 'Gagal menambah inventaris.')),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<LaboranProvider>();
    return Scaffold(
      appBar: AppBar(
        title: const Text(
          'Tambah Inventaris',
          style: TextStyle(fontWeight: FontWeight.w900),
        ),
      ),
      body: Form(
        key: formKey,
        child: ListView(
          padding: const EdgeInsets.all(18),
          children: [
            TextFormField(
              controller: name,
              decoration: const InputDecoration(labelText: 'Nama barang'),
              validator: (v) => v == null || v.trim().isEmpty
                  ? 'Nama barang wajib diisi.'
                  : null,
            ),
            const SizedBox(height: 14),
            DropdownButtonFormField<String>(
              initialValue: category,
              decoration: const InputDecoration(labelText: 'Kategori barang'),
              items: InventoryItem.categoryOptions.entries
                  .map(
                    (entry) => DropdownMenuItem(
                      value: entry.key,
                      child: Text(entry.value),
                    ),
                  )
                  .toList(),
              onChanged: (value) => setState(() => category = value),
              validator: (value) =>
                  value == null ? 'Pilih kategori barang.' : null,
            ),
            const SizedBox(height: 14),
            TextFormField(
              controller: quantity,
              keyboardType: TextInputType.number,
              decoration: const InputDecoration(labelText: 'Jumlah stok'),
              validator: (v) =>
                  (int.tryParse(v ?? '') ?? 0) < 1 ? 'Jumlah minimal 1.' : null,
            ),
            const SizedBox(height: 14),
            DropdownButtonFormField<int>(
              initialValue: locationId,
              decoration: const InputDecoration(
                labelText: 'Lokasi penyimpanan',
              ),
              items: state.locations
                  .map(
                    (item) => DropdownMenuItem(
                      value: item['id'] as int,
                      child: Text(item['nama'] as String),
                    ),
                  )
                  .toList(),
              onChanged: (value) => setState(() => locationId = value),
              validator: (value) =>
                  value == null ? 'Pilih lokasi penyimpanan.' : null,
            ),
            const SizedBox(height: 14),
            TextFormField(
              controller: description,
              minLines: 3,
              maxLines: 5,
              decoration: const InputDecoration(
                labelText: 'Keterangan (opsional)',
              ),
            ),
            const SizedBox(height: 18),
            OutlinedButton.icon(
              onPressed: pickPhotos,
              icon: const Icon(Icons.add_photo_alternate_outlined),
              label: Text(
                photos.isEmpty
                    ? 'Pilih beberapa foto'
                    : '${photos.length} foto dipilih',
              ),
            ),
            const SizedBox(height: 8),
            if (photos.isNotEmpty) ...[
              SizedBox(
                height: 92,
                child: ListView.separated(
                  scrollDirection: Axis.horizontal,
                  itemCount: photos.length,
                  separatorBuilder: (_, _) => const SizedBox(width: 8),
                  itemBuilder: (context, index) => Stack(
                    children: [
                      ClipRRect(
                        borderRadius: BorderRadius.circular(14),
                        child: Image.file(
                          File(photos[index].path),
                          width: 92,
                          height: 92,
                          fit: BoxFit.cover,
                        ),
                      ),
                      Positioned(
                        right: 4,
                        top: 4,
                        child: InkWell(
                          onTap: () => setState(() => photos.removeAt(index)),
                          child: Container(
                            padding: const EdgeInsets.all(4),
                            decoration: BoxDecoration(
                              color: Colors.black.withValues(alpha: .66),
                              shape: BoxShape.circle,
                            ),
                            child: const Icon(
                              Icons.close,
                              size: 15,
                              color: Colors.white,
                            ),
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
              ),
              const SizedBox(height: 10),
            ],
            Text(
              'Foto pertama menjadi sampul. Maksimal 9 foto, masing-masing 5 MB.',
              style: TextStyle(
                color: Theme.of(context).colorScheme.onSurfaceVariant,
                fontSize: 12,
              ),
            ),
            const SizedBox(height: 24),
            FilledButton.icon(
              onPressed: state.submitting ? null : submit,
              icon: state.submitting
                  ? const SizedBox(
                      width: 18,
                      height: 18,
                      child: CircularProgressIndicator(
                        strokeWidth: 2,
                        color: Colors.white,
                      ),
                    )
                  : const Icon(Icons.save_outlined),
              label: Text(
                state.submitting ? 'Menyimpan...' : 'Simpan Inventaris',
              ),
            ),
          ],
        ),
      ),
    );
  }
}
