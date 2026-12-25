import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../models/plant_zone.dart';
import '../services/irrigation/irrigation_service.dart';
import '../theme/app_theme.dart';

/// Starts a fertigation run for one zone, after a confirmation. Disabled while
/// the zone runs (the pump button stops it) or a command is in flight.
class FertigateButton extends StatelessWidget {
  final PlantZone zone;
  const FertigateButton({Key? key, required this.zone}) : super(key: key);

  Future<void> _confirm(BuildContext context) async {
    final svc = context.read<IrrigationService>();
    final seconds = svc.zoneRunSeconds;
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Start fertigation?'),
        content: Text('Zone: ${zone.name}\n'
            'Tank: fertigation (not the water tank)\n'
            'Duration: $seconds seconds'),
        actions: [
          TextButton(
              key: const Key('fertigate-cancel'),
              onPressed: () => Navigator.pop(ctx, false),
              child: const Text('Cancel')),
          FilledButton(
              key: const Key('fertigate-confirm'),
              style: FilledButton.styleFrom(backgroundColor: AppTheme.fert),
              onPressed: () => Navigator.pop(ctx, true),
              child: const Text('Start fertigation')),
        ],
      ),
    );
    if (ok == true) await svc.fertigateZone(zone.id);
  }

  @override
  Widget build(BuildContext context) {
    final svc = context.watch<IrrigationService>();
    final blocked = zone.pumpActive || svc.zoneCommandPending(zone.id);
    return OutlinedButton.icon(
      key: Key('fertigate-${zone.id}'),
      style: OutlinedButton.styleFrom(
          foregroundColor: AppTheme.fert,
          side: BorderSide(
              color: blocked ? AppTheme.mist : AppTheme.fert, width: 1.5),
          visualDensity: VisualDensity.compact),
      onPressed: blocked ? null : () => _confirm(context),
      icon: const Icon(Icons.science_outlined, size: 18),
      label: const Text('Fertigate'),
    );
  }
}
