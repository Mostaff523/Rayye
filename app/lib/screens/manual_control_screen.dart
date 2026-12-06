import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../models/actuator.dart';
import '../services/irrigation/irrigation_service.dart';
import '../theme/app_theme.dart';
import '../widgets/status_banner.dart';

/// Manual control: switch one valve (SV1-SV4) or the well pump (P2) on for a
/// fixed time, or stop everything.
///
/// Each "Switch on" sends a timed `set_actuator`. The Pi decides - it refuses
/// anything its interlocks forbid (e.g. SV1 and SV2 together, a zone run in
/// progress, a lockout) and says so in its ACK, shown under the row as
/// Running… (done) or a warning (rejected / failed / expired).
///
/// P1 (main pump) and MV1 (main valve) are not offered: the Pi refuses them,
/// they only run inside a zone run. The API has no per-actuator stop, so
/// "Stop all" (`stop_all`) is the only way to end a run early.
class ManualControlScreen extends StatefulWidget {
  const ManualControlScreen({Key? key}) : super(key: key);

  @override
  State<ManualControlScreen> createState() => _ManualControlScreenState();
}

class _ManualControlScreenState extends State<ManualControlScreen> {
  int _seconds = 30;

  static const _names = {
    'SV1': 'Water tank valve',
    'SV2': 'Fertiliser tank valve',
    'SV3': 'Zone 1 valve',
    'SV4': 'Zone 2 valve',
    'P2': 'Well pump (refills tank)',
  };

  String _fmt(int s) => s < 60 ? '$s s' : '${s ~/ 60} min';

  @override
  Widget build(BuildContext context) {
    final svc = context.watch<IrrigationService>();
    final stop = svc.stopStatus;
    final byId = {for (final a in svc.actuators) a.id: a};

    return Scaffold(
      backgroundColor: AppTheme.sand,
      appBar: AppBar(
        title: const Text('Manual control'),
        backgroundColor: AppTheme.moss,
        foregroundColor: Colors.white,
      ),
      body: ListView(padding: const EdgeInsets.all(20), children: [
        ElevatedButton.icon(
          key: const Key('stop-all-button'),
          style: ElevatedButton.styleFrom(
              backgroundColor: Colors.red.shade700,
              foregroundColor: Colors.white),
          onPressed: stop.busy ? null : svc.stopAll,
          icon: const Icon(Icons.stop_circle_outlined),
          label: Text(stop.busy ? 'Stopping…' : 'Stop all'),
        ),
        const SizedBox(height: 8),
        const Text(
          'Stops every run, manual output and refill, in the safe order.',
          style: TextStyle(fontSize: 12, color: AppTheme.bark),
        ),
        const SizedBox(height: 12),
        if (stop.label != null && !stop.busy)
          StatusBanner(
              key: const Key('stop-status'),
              label: stop.label!,
              warning: stop.warning),
        const SizedBox(height: 8),
        const Text('Run for',
            style: TextStyle(fontWeight: FontWeight.w600, color: AppTheme.soil)),
        const SizedBox(height: 8),
        Wrap(spacing: 8, children: [
          for (final s in IrrigationService.manualChoices)
            ChoiceChip(
              key: Key('manual-$s'),
              label: Text(_fmt(s)),
              selected: _seconds == s,
              onSelected: (_) => setState(() => _seconds = s),
            ),
        ]),
        const SizedBox(height: 16),
        for (final id in IrrigationService.manualActuators)
          _ActuatorRow(
            id: id,
            name: _names[id] ?? id,
            actuator: byId[id],
            status: svc.actuatorStatus(id),
            stopping: stop.busy,
            onRun: () => svc.setActuator(id, durationS: _seconds),
          ),
        const SizedBox(height: 4),
        const Text(
          'P1 (main pump) and the main valve are not listed: the Pi only runs '
          'them inside a zone run. The Pi may refuse a request (lockout, zone '
          'run in progress, valve combination not allowed).',
          style: TextStyle(fontSize: 12, color: AppTheme.bark),
        ),
      ]),
    );
  }
}

class _ActuatorRow extends StatelessWidget {
  final String id;
  final String name;
  final ActuatorState? actuator;
  final CommandStatus status;
  final bool stopping;
  final VoidCallback onRun;

  const _ActuatorRow({
    required this.id,
    required this.name,
    required this.actuator,
    required this.status,
    required this.stopping,
    required this.onRun,
  });

  @override
  Widget build(BuildContext context) {
    final enabled = actuator?.enabled ?? true;
    final on = actuator?.isOn;
    return Container(
      margin: const EdgeInsets.only(bottom: 10),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: AppTheme.mist, width: 1.5),
      ),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Expanded(
              child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                Text(id,
                    style: const TextStyle(
                        fontWeight: FontWeight.w700, color: AppTheme.soil)),
                Text(name,
                    style:
                        const TextStyle(fontSize: 12, color: AppTheme.bark)),
              ])),
          Text(
              key: Key('state-$id'),
              on == null ? 'No report' : (on ? 'ON' : 'OFF'),
              style: TextStyle(
                  fontSize: 12,
                  fontWeight: FontWeight.w600,
                  color: on == true ? AppTheme.water : AppTheme.bark)),
          const SizedBox(width: 12),
          ElevatedButton(
            key: Key('manual-run-$id'),
            onPressed:
                (!enabled || status.busy || stopping) ? null : onRun,
            child: const Text('Switch on'),
          ),
        ]),
        if (!enabled)
          const Padding(
            padding: EdgeInsets.only(top: 6),
            child: Text('Disabled in the system',
                style: TextStyle(fontSize: 12, color: AppTheme.bark)),
          ),
        if (status.label != null)
          Padding(
            padding: const EdgeInsets.only(top: 8),
            child: StatusBanner(
                key: Key('manual-status-$id'),
                label: status.label!,
                warning: status.warning,
                margin: EdgeInsets.zero),
          ),
      ]),
    );
  }
}
