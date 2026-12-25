import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../services/irrigation/irrigation_service.dart';
import '../theme/app_theme.dart';
import '../widgets/status_banner.dart';
import '../widgets/water_tank.dart';
import 'refill_levels_screen.dart';

/// Water and fertigation tank levels, and a manual refill of the water tank
/// (P2, the well pump). The fertigation tank has no refill.
///
/// "Refill tank" sends `refill_tank` with the chosen duration: one of the
/// presets or a typed number of seconds (1 to
/// [IrrigationService.maxRefillSeconds]; anything else shows an error and
/// disables the button). The Pi decides: "Refilling…" means
/// P2 started, not that the tank is full; it may stop early (tank full) or
/// refuse (e.g. during a zone run) - that is shown as a warning.
///
/// "Refill levels" opens [RefillLevelsScreen]: where the Pi's own refill starts
/// and stops.
///
/// While "Refilling…" is shown, "Stop refill" sends `stop_all` (the API has no
/// refill-only stop, so it stops everything) and shows the Pi's answer.
class TankScreen extends StatefulWidget {
  const TankScreen({Key? key}) : super(key: key);

  @override
  State<TankScreen> createState() => _TankScreenState();
}

class _TankScreenState extends State<TankScreen> {
  /// The selected preset, or `null` while the custom field is the active one.
  int? _preset = 60;
  final _custom = TextEditingController();

  @override
  void dispose() {
    _custom.dispose();
    super.dispose();
  }

  String _fmt(int s) => s < 60 || s % 60 != 0 ? '$s s' : '${s ~/ 60} min';

  ManualDuration get _typed => ManualDuration.parse(_custom.text,
      max: IrrigationService.maxRefillSeconds);

  @override
  Widget build(BuildContext context) {
    final svc = context.watch<IrrigationService>();
    final status = svc.systemStatus;
    final refill = svc.refillStatus;
    final stop = svc.stopStatus;
    // Seconds to send: the preset, or the valid typed value; `null` = none.
    final seconds = _preset ?? _typed.seconds;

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
              age: status.waterTankAge,
              height: 160,
              width: 70),
          WaterTank(
              key: const Key('tank-fert'),
              label: 'Fertigation',
              level: status.fertTankLevel,
              age: status.fertTankAge,
              height: 160,
              width: 70),
        ]),
        const SizedBox(height: 12),
        Row(mainAxisAlignment: MainAxisAlignment.spaceBetween, children: [
          const Flexible(
            child: Text('Water tank refill',
                style: TextStyle(
                    fontSize: 16,
                    fontWeight: FontWeight.w700,
                    color: AppTheme.soil)),
          ),
          TextButton.icon(
            key: const Key('open-refill-levels'),
            onPressed: () => Navigator.push(
                context,
                MaterialPageRoute(
                    builder: (_) => const RefillLevelsScreen())),
            icon: const Icon(Icons.tune),
            label: const Text('Refill levels'),
          ),
        ]),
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
              selected: _preset == s,
              onSelected: refill.busy
                  ? null
                  : (_) => setState(() {
                        _preset = s;
                        _custom.clear();
                      }),
            ),
        ]),
        const SizedBox(height: 12),
        TextField(
          key: const Key('refill-custom-field'),
          controller: _custom,
          enabled: !refill.busy,
          keyboardType: TextInputType.number,
          decoration: InputDecoration(
            labelText: 'Or type a time in seconds',
            helperText: '${IrrigationService.minManualSeconds}-'
                '${IrrigationService.maxRefillSeconds} s',
            errorText: _preset == null ? _typed.error : null,
            errorMaxLines: 2,
            isDense: true,
            filled: true,
            fillColor: Colors.white,
            border: const OutlineInputBorder(),
          ),
          // Typing makes the custom value the active one; a preset tap clears it.
          onChanged: (_) => setState(() => _preset = null),
        ),
        const SizedBox(height: 16),
        ElevatedButton.icon(
          key: const Key('refill-button'),
          onPressed: refill.busy || seconds == null
              ? null
              : () {
                  // Close the keyboard so the Pi's answer is not hidden.
                  FocusScope.of(context).unfocus();
                  svc.refillTank(durationS: seconds);
                },
          icon: const Icon(Icons.water),
          label: const Text('Refill tank'),
        ),
        const SizedBox(height: 12),
        Text(
          'Runs the well pump (P2) for '
          '${seconds == null ? 'the chosen time' : 'up to ${_fmt(seconds)}'} '
          '(max ${_fmt(IrrigationService.maxRefillSeconds)}). The Pi may stop '
          'it early when the tank is full, or refuse it during a zone run.',
          style: const TextStyle(fontSize: 12, color: AppTheme.bark),
        ),
      ]),
    );
  }
}
