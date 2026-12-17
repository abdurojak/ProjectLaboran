import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../providers/attendance_provider.dart';
import '../providers/auth_provider.dart';
import '../providers/chat_notification_provider.dart';
import '../providers/theme_provider.dart';
import '../services/chat_notifications.dart';
import '../widgets/authenticated_network_image.dart';

class ProfileScreen extends StatelessWidget {
  const ProfileScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final auth = context.watch<AuthProvider>();
    final attendance = context.watch<AttendanceProvider>();
    final user = auth.user;
    final isLaboran = user?.role == 'laboran';
    final colors = Theme.of(context).colorScheme;
    return Scaffold(
      appBar: AppBar(
        title: const Text(
          'Profil',
          style: TextStyle(fontWeight: FontWeight.w900),
        ),
      ),
      body: ListView(
        padding: const EdgeInsets.fromLTRB(18, 8, 18, 28),
        children: [
          Card(
            child: Padding(
              padding: const EdgeInsets.all(22),
              child: Column(
                children: [
                  AuthenticatedCircleAvatar(
                    radius: 48,
                    backgroundColor: colors.primaryContainer,
                    imageUrl: user?.fotoUrl,
                    fallback: Icon(
                      Icons.person_outline,
                      color: colors.onPrimaryContainer,
                      size: 44,
                    ),
                  ),
                  const SizedBox(height: 15),
                  Text(
                    user?.nama ?? '-',
                    textAlign: TextAlign.center,
                    style: TextStyle(
                      fontSize: 21,
                      fontWeight: FontWeight.w900,
                      color: Theme.of(context).colorScheme.onSurface,
                    ),
                  ),
                  const SizedBox(height: 5),
                  Text(
                    user?.identitas ?? '-',
                    style: TextStyle(
                      color: Theme.of(context).colorScheme.onSurfaceVariant,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                  const SizedBox(height: 10),
                  Container(
                    padding: const EdgeInsets.symmetric(
                      horizontal: 12,
                      vertical: 7,
                    ),
                    decoration: BoxDecoration(
                      color: colors.primaryContainer,
                      borderRadius: BorderRadius.circular(8),
                    ),
                    child: Text(
                      isLaboran
                          ? 'Laboran'
                          : user?.role == 'mahasiswa'
                          ? 'Mahasiswa'
                          : 'Asisten Laboratorium',
                      style: TextStyle(
                        color: colors.onPrimaryContainer,
                        fontWeight: FontWeight.w900,
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 16),
          Card(
            child: Padding(
              padding: const EdgeInsets.all(16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Text(
                    'Suara notifikasi chat',
                    style: TextStyle(fontWeight: FontWeight.w900),
                  ),
                  const SizedBox(height: 10),
                  Row(
                    children: [
                      Expanded(
                        child: DropdownButton<ChatNotificationSound>(
                          isExpanded: true,
                          value: context
                              .watch<ChatNotificationProvider>()
                              .sound,
                          items: ChatNotificationSound.values
                              .map(
                                (sound) => DropdownMenuItem(
                                  value: sound,
                                  child: Text(sound.label),
                                ),
                              )
                              .toList(),
                          onChanged: (value) {
                            if (value != null) {
                              context.read<ChatNotificationProvider>().setSound(
                                value,
                              );
                            }
                          },
                        ),
                      ),
                      IconButton(
                        tooltip: 'Dengarkan contoh',
                        icon: const Icon(Icons.play_arrow),
                        onPressed: () => ChatNotifications.showMessage(
                          id: 0,
                          sender: 'LabHub',
                          sound: context.read<ChatNotificationProvider>().sound,
                        ),
                      ),
                    ],
                  ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 16),
          Card(
            child: SwitchListTile.adaptive(
              value: context.watch<ThemeProvider>().isDark,
              onChanged: (value) =>
                  context.read<ThemeProvider>().setDark(value),
              secondary: Icon(Icons.dark_mode_outlined, color: colors.primary),
              title: const Text(
                'Mode Gelap',
                style: TextStyle(fontWeight: FontWeight.w900),
              ),
              subtitle: const Text(
                'Warna aplikasi tersimpan otomatis di perangkat ini.',
              ),
            ),
          ),
          const SizedBox(height: 16),
          Card(
            child: Padding(
              padding: const EdgeInsets.all(18),
              child: Column(
                children: [
                  _ProfileRow(
                    icon: Icons.email_outlined,
                    label: 'Email',
                    value: user?.email ?? '-',
                  ),
                  _ProfileRow(
                    icon: Icons.school_outlined,
                    label: 'Program Studi',
                    value: user?.programStudi ?? '-',
                  ),
                  if (user?.role == 'asisten_lab')
                    _ProfileRow(
                      icon: Icons.menu_book_outlined,
                      label: 'Mata Kuliah',
                      value: attendance.courses.isEmpty
                          ? '-'
                          : attendance.courses.join('\n'),
                    ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 22),
          OutlinedButton.icon(
            onPressed: auth.loading ? null : () => auth.logout(),
            style: OutlinedButton.styleFrom(
              foregroundColor: const Color(0xFFBE123C),
              minimumSize: const Size.fromHeight(52),
              side: const BorderSide(color: Color(0xFFFDA4AF)),
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(16),
              ),
            ),
            icon: const Icon(Icons.logout),
            label: const Text(
              'Keluar',
              style: TextStyle(fontWeight: FontWeight.w900),
            ),
          ),
        ],
      ),
    );
  }
}

class _ProfileRow extends StatelessWidget {
  const _ProfileRow({
    required this.icon,
    required this.label,
    required this.value,
  });
  final IconData icon;
  final String label;
  final String value;
  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 10),
    child: Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Icon(icon, color: Theme.of(context).colorScheme.primary, size: 21),
        const SizedBox(width: 12),
        SizedBox(
          width: 100,
          child: Text(
            label,
            style: TextStyle(
              color: Theme.of(context).colorScheme.onSurfaceVariant,
              fontWeight: FontWeight.w700,
            ),
          ),
        ),
        Expanded(
          child: Text(
            value,
            textAlign: TextAlign.right,
            style: const TextStyle(fontWeight: FontWeight.w800, height: 1.4),
          ),
        ),
      ],
    ),
  );
}
