import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../services/irrigation/irrigation_service.dart';
import '../theme/app_theme.dart';
import '../widgets/status_banner.dart';
import '../widgets/water_tank.dart';

/// Water and fertigation tank levels, and a manual refill of the water tank
/// (P2, the well pump). The fertigation tank has no refill.
///
/// "Refill tank" sends `refill_tank` with the chosen duration (capped at
/// [IrrigationService.maxRefillSeconds]). The Pi decides: "Refilling…" means
/// P2 started, not that the tank is full; it may stop early (tank full) or
/// refuse (e.g. during a zone run) - that is shown as a warning.
///
/// While "Refilling…" is shown, "Stop refill" sends `stop_all` (the API has no
/// refill-only stop, so it stops everything) and shows the Pi's answer.
class TankScreen extends StatefulWidget {
  const TankScreen({Key? key}) : super(key: key);

  @override
  State<TankScreen> createState() => _TankScreenState();
}

class _TankScreenState extends State<TankScreen> {
  int _seconds = 60;

  String _fmt(int s) => s < 60 ? '$s s' : '${s ~/ 60} min';

  @override
  Widget build(BuildContext context) {
    final svc = context.watch<IrrigationService>();
    final status = svc.systemStatus;
    final refill = svc.refillStatus;
    final stop = svc.stopStatus;

    return Scaffold(
      backgroundColor: AppTheme.sand,
      appBar: AppBar(
        title: const Text('Tanks'),
        backgroundColor: AppTheme.moss,
        foregroundColor: Colors.white,
      ),
      body: ListView(padding: const EdgeInsets.all(20), children: [
        Row(mainAxisAlignment: MainAxisAlignment.spaceEvenly, children: [
          WaterTank(
              key: const Key('tank-water'),
              label: 'Water',
              level: status.waterTankLevel,
              height: 160,
              width: 70),
          WaterTank(
              key: const Key('tank-fert'),
              label: 'Fertigation',
              level: status.fertTankLevel,
              height: 160,
              width: 70),
        ]),
        const SizedBox(height: 24),
        const Text('Water tank refill',
            style: TextStyle(
                fontSize: 16,
                fontWeight: FontWeight.w700,
                color: AppTheme.soil)),
        const SizedBox(height: 12),
        if (refill.label != null)
          StatusBanner(
              key: const Key('refill-status'),
              label: refill.label!,
              warning: refill.warning),
        // Stop refill: only while the Pi is refilling. stop_all stops
        // everything (there is no refill-only stop).
        if (refill.running)
          Padding(
            padding: const EdgeInsets.only(bottom: 16),
            child: OutlinedButton.icon(
              key: const Key('stop-refill-button'),
              onPressed: stop.busy ? null : svc.stopAll,
              icon: const Icon(Icons.stop_circle_outlined),
              label: Text(stop.busy ? 'Stopping…' : 'Stop refill'),
            ),
          ),
        if (stop.label != null && !stop.busy)
          StatusBanner(
              key: const Key('stop-status'),
              label: stop.label!,
              warning: stop.warning),
        const Text('Refill duration',
            style: TextStyle(fontWeight: FontWeight.w600, color: AppTheme.soil)),
        const SizedBox(height: 8),
        Wrap(spacing: 8, children: [
          for (final s in IrrigationService.refillChoices)
            ChoiceChip(
              key: Key('refill-$s'),
              label: Text(_fmt(s)),
              selected: _seconds == s,
              onSelected: refill.busy
                  ? null
                  : (_) => setState(() => _seconds = s),
            ),
        ]),
        const SizedBox(height: 20),
        ElevatedButton.icon(
          key: const Key('refill-button'),
          onPressed: refill.busy
              ? null
              : () => svc.refillTank(durationS: _seconds),
          icon: const Icon(Icons.water),
          label: const Text('Refill tank'),
        ),
        const SizedBox(height: 12),
        Text(
          'Runs the well pump (P2) for up to ${_fmt(_seconds)} '
          '(max ${_fmt(IrrigationService.maxRefillSeconds)}). The Pi may stop '
          'it early when the tank is full, or refuse it during a zone run.',
          style: const TextStyle(fontSize: 12, color: AppTheme.bark),
        ),
      ]),
    );
  }
}
