import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../models/refill_levels.dart';
import '../services/irrigation/irrigation_service.dart';
import '../theme/app_theme.dart';
import '../widgets/status_banner.dart';

/// Edit the water tank levels at which the Pi starts and stops the refill (P2).
///
/// Saving changes the stored configuration only. It starts and stops nothing:
/// the Pi reads the levels and decides (its own limits still apply).
class RefillLevelsScreen extends StatefulWidget {
  const RefillLevelsScreen({Key? key}) : super(key: key);

  @override
  State<RefillLevelsScreen> createState() => _RefillLevelsScreenState();
}

class _RefillLevelsScreenState extends State<RefillLevelsScreen> {
  RefillLevels? _loaded;
  double _start = RefillLevels.defaults.start;
  double _stop = RefillLevels.defaults.stop;
  bool _loading = true;
  bool _saving = false;
  String? _error; // load or save problem
  String? _saved; // last save succeeded

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _load());
  }

  Future<void> _load() async {
    final svc = context.read<IrrigationService>();
    setState(() {
      _loading = true;
      _error = null;
    });
    final r = await svc.loadRefillLevels();
    if (!mounted) return;
    setState(() {
      _loading = false;
      _loaded = r.value;
      _error = r.error;
      if (r.value != null) {
        _start = r.value!.start;
        _stop = r.value!.stop;
      }
    });
  }

  Future<void> _save() async {
    final svc = context.read<IrrigationService>();
    setState(() {
      _saving = true;
      _error = null;
      _saved = null;
    });
    final r = await svc.saveRefillLevels(_start, _stop);
    if (!mounted) return;
    setState(() {
      _saving = false;
      if (r.value != null) {
        _loaded = r.value;
        _start = r.value!.start;
        _stop = r.value!.stop;
        _saved = 'Saved: refill starts at ${_start.toStringAsFixed(0)} %, '
            'stops at ${_stop.toStringAsFixed(0)} %.';
      } else {
        _error = r.error;
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    final problem = RefillLevels.validate(_start, _stop);
    final changed = _loaded != null &&
        (_loaded!.start != _start || _loaded!.stop != _stop);
    return Scaffold(
      backgroundColor: AppTheme.sand,
      appBar: AppBar(
        title: const Text('Water tank refill'),
        backgroundColor: AppTheme.moss,
        foregroundColor: Colors.white,
      ),
      body: _loading
          ? const Center(child: CircularProgressIndicator())
          : ListView(padding: const EdgeInsets.all(20), children: [
              if (_error != null)
                StatusBanner(
                    key: const Key('refill-levels-error'),
                    label: _error!,
                    warning: true),
              if (_saved != null)
                StatusBanner(
                    key: const Key('refill-levels-saved'), label: _saved!),
              if (_loaded == null)
                OutlinedButton.icon(
                  key: const Key('refill-levels-retry'),
                  onPressed: _load,
                  icon: const Icon(Icons.refresh),
                  label: const Text('Try again'),
                )
              else ...[
                _slider(
                    'Start refill at',
                    _start,
                    RefillLevels.minStart,
                    RefillLevels.maxStart,
                    const Key('refill-start-slider'),
                    (v) => setState(() {
                          _start = v;
                          _saved = null;
                        })),
                _slider(
                    'Stop refill at',
                    _stop,
                    RefillLevels.minStop,
                    RefillLevels.maxStop,
                    const Key('refill-stop-slider'),
                    (v) => setState(() {
                          _stop = v;
                          _saved = null;
                        })),
                if (problem != null)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 12),
                    child: Text(problem,
                        key: const Key('refill-levels-invalid'),
                        style: TextStyle(color: Colors.red.shade700)),
                  ),
                ElevatedButton(
                  key: const Key('refill-levels-save'),
                  onPressed:
                      (_saving || problem != null || !changed) ? null : _save,
                  child: Text(_saving ? 'Saving…' : 'Save'),
                ),
                const SizedBox(height: 12),
                const Text(
                  'Saving only stores the levels. The Pi reads them about once '
                  'a minute and decides: if the tank is at or below the start '
                  'level it may then refill by itself. Its own safety limits '
                  'still apply.',
                  style: TextStyle(fontSize: 12, color: AppTheme.bark),
                ),
              ],
            ]),
    );
  }

  Widget _slider(String label, double value, double min, double max, Key key,
      ValueChanged<double> onChanged) {
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text('$label ${value.toStringAsFixed(0)} %',
          style: const TextStyle(
              fontWeight: FontWeight.w600, color: AppTheme.soil)),
      Slider(
          key: key,
          value: value.clamp(min, max).toDouble(),
          min: min,
          max: max,
          divisions: (max - min).round(),
          // Whole percents, whatever the slider's rounding gives.
          onChanged: _saving ? null : (v) => onChanged(v.roundToDouble())),
    ]);
  }
}
