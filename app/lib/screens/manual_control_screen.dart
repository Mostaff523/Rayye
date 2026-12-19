import 'package:flutter/material.dart';
import 'package:flutter/scheduler.dart';
import 'package:provider/provider.dart';

import '../models/actuator.dart';
import '../services/irrigation/irrigation_service.dart';
import '../theme/app_theme.dart';
import '../widgets/status_banner.dart';

/// Manual control: switch one valve (SV1-SV4) or the well pump (P2) on for a
/// chosen time, stop a running output early, or stop everything.
///
/// Each "Switch on" sends a timed `set_actuator`. The Pi decides - it refuses
/// anything its interlocks forbid (e.g. SV1 and SV2 together, a zone run in
/// progress, a lockout) and says so in its ACK, shown under the row as
/// Running… (done) or a warning (rejected / failed / expired).
///
/// The time is one of the presets or a typed number of seconds (1-600, what
/// the cloud and the Pi accept); only one of the two is active at a time.
///
/// A tile shows Stop while the Pi reports that output on. Stop sends
/// `set_actuator` off when this app started the run, and `stop_all` otherwise
/// (see [IrrigationService.stopActuator]); the button says which.
///
/// P1 (main pump) and MV1 (main valve) are not offered: the Pi refuses them,
/// they only run inside a zone run.
class ManualControlScreen extends StatefulWidget {
  const ManualControlScreen({Key? key}) : super(key: key);

  @override
  State<ManualControlScreen> createState() => _ManualControlScreenState();
}

class _ManualControlScreenState extends State<ManualControlScreen>
    with SingleTickerProviderStateMixin {
  /// The selected preset, or `null` while the custom field is the active one.
  int? _preset = 30;
  final _custom = TextEditingController();

  /// Redraws once a second while a countdown is on screen.
  late final Ticker _ticker;
  int _lastSecond = -1;

  static const _names = {
    'SV1': 'Water tank valve',
    'SV2': 'Fertiliser tank valve',
    'SV3': 'Zone 1 valve',
    'SV4': 'Zone 2 valve',
    'P2': 'Well pump (refills tank)',
  };

  @override
  void initState() {
    super.initState();
    _ticker = createTicker((elapsed) {
      if (elapsed.inSeconds != _lastSecond) {
        _lastSecond = elapsed.inSeconds;
        if (mounted) setState(() {});
      }
    });
  }

  @override
  void dispose() {
    _ticker.dispose();
    _custom.dispose();
    super.dispose();
  }

  String _fmt(int s) => s < 60 ? '$s s' : '${s ~/ 60} min';

  /// Seconds to send: the preset, or the valid typed value; `null` = none.
  int? get _seconds => _preset ?? ManualDuration.parse(_custom.text).seconds;

  String? get _customError =>
      _preset == null ? ManualDuration.parse(_custom.text).error : null;

  String _left(Duration d) {
    final s = d.inSeconds;
    return '${s ~/ 60}:${(s % 60).toString().padLeft(2, '0')} left';
  }

  @override
  Widget build(BuildContext context) {
    final svc = context.watch<IrrigationService>();
    final stop = svc.stopStatus;
    final byId = {for (final a in svc.actuators) a.id: a};
    final runs = {
      for (final id in IrrigationService.manualActuators)
        id: svc.actuatorRun(id)
    };

    // Tick only while a countdown is showing.
    final counting = runs.values.any((r) => r.running && r.remaining != null);
    if (counting && !_ticker.isActive) {
      _lastSecond = -1;
      _ticker.start();
    } else if (!counting && _ticker.isActive) {
      _ticker.stop();
    }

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
              selected: _preset == s,
              onSelected: (_) => setState(() {
                _preset = s;
                _custom.clear();
              }),
            ),
        ]),
        const SizedBox(height: 12),
        TextField(
          key: const Key('manual-custom-field'),
          controller: _custom,
          keyboardType: TextInputType.number,
          decoration: InputDecoration(
            labelText: 'Or type a time in seconds',
            helperText: '${IrrigationService.minManualSeconds}-'
                '${IrrigationService.maxManualSeconds} s',
            errorText: _customError,
            isDense: true,
            filled: true,
            fillColor: Colors.white,
            border: const OutlineInputBorder(),
          ),
          // Typing makes the custom value the active one; a preset tap clears it.
          onChanged: (_) => setState(() => _preset = null),
        ),
        const SizedBox(height: 16),
        for (final id in IrrigationService.manualActuators)
          _ActuatorRow(
            id: id,
            name: _names[id] ?? id,
            actuator: byId[id],
            status: svc.actuatorStatus(id),
            run: runs[id]!,
            left: _left,
            stopping: stop.busy,
            canStart: _seconds != null,
            onRun: () {
              final s = _seconds;
              if (s != null) svc.setActuator(id, durationS: s);
            },
            onStop: () => svc.stopActuator(id),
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
  final ActuatorRun run;
  final String Function(Duration) left;
  final bool stopping;
  final bool canStart;
  final VoidCallback onRun;
  final VoidCallback onStop;

  const _ActuatorRow({
    required this.id,
    required this.name,
    required this.actuator,
    required this.status,
    required this.run,
    required this.left,
    required this.stopping,
    required this.canStart,
    required this.onRun,
    required this.onStop,
  });

  @override
  Widget build(BuildContext context) {
    final enabled = actuator?.enabled ?? true;
    final on = actuator?.isOn;
    // "Running…" is replaced by the countdown line below.
    final showBanner =
        status.label != null && !(run.running && status.label == 'Running…');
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
          if (run.running)
            ElevatedButton(
              key: Key('manual-stop-$id'),
              style: ElevatedButton.styleFrom(
                  backgroundColor: Colors.red.shade700,
                  foregroundColor: Colors.white),
              onPressed: (run.stopping || stopping) ? null : onStop,
              // Honest label: without a known start from this app the Pi gets
              // `stop_all`, which ends every output, not just this one.
              child: Text(run.stopsOnlyThis ? 'Stop' : 'Stop all'),
            )
          else
            ElevatedButton(
              key: Key('manual-run-$id'),
              onPressed: (!enabled || !canStart || status.busy || stopping)
                  ? null
                  : onRun,
              child: const Text('Switch on'),
            ),
        ]),
        if (!enabled)
          const Padding(
            padding: EdgeInsets.only(top: 6),
            child: Text('Disabled in the system',
                style: TextStyle(fontSize: 12, color: AppTheme.bark)),
          ),
        if (run.running)
          Padding(
            padding: const EdgeInsets.only(top: 8),
            child: Text(
              key: Key('running-$id'),
              run.remaining == null
                  ? 'Running (time left unknown)'
                  : 'Running · ${left(run.remaining!)}',
              style: const TextStyle(
                  fontWeight: FontWeight.w600, color: AppTheme.water),
            ),
          ),
        if (run.running && !run.stopsOnlyThis)
          const Padding(
            padding: EdgeInsets.only(top: 4),
            child: Text(
                'Not started from this app session: Stop sends Stop all, '
                'which ends every output.',
                style: TextStyle(fontSize: 12, color: AppTheme.bark)),
          ),
        if (showBanner)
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
