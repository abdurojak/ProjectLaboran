import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../providers/auth_provider.dart';
import 'authenticated_network_image.dart';

class HomeHeader extends StatelessWidget {
  const HomeHeader({super.key, required this.role, this.action});
  final String role;
  final Widget? action;

  @override
  Widget build(BuildContext context) {
    final user = context.watch<AuthProvider>().user;
    final colors = Theme.of(context).colorScheme;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    'LabHub  /  $role',
                    style: TextStyle(
                      color: colors.primary,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                  const SizedBox(height: 6),
                  Text(
                    'Halo, ${user?.nama ?? role}',
                    style: Theme.of(context).textTheme.headlineSmall?.copyWith(
                      fontWeight: FontWeight.w800,
                    ),
                  ),
                  if (user != null && user.identitas.isNotEmpty) ...[
                    const SizedBox(height: 4),
                    Text(
                      user.identitas,
                      style: TextStyle(color: colors.onSurfaceVariant),
                    ),
                  ],
                ],
              ),
            ),
            const SizedBox(width: 12),
            AuthenticatedCircleAvatar(
              backgroundColor: colors.primaryContainer,
              imageUrl: user?.fotoUrl,
              fallback: Icon(
                Icons.person_outline,
                color: colors.onPrimaryContainer,
              ),
            ),
          ],
        ),
        if (action != null) ...[const SizedBox(height: 18), action!],
        const SizedBox(height: 22),
      ],
    );
  }
}
