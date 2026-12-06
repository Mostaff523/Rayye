import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../models/zone_thresholds.dart';
import '../services/irrigation/irrigation_service.dart';
import '../theme/app_theme.dart';
import '../widgets/status_banner.dart';

/// Edit a zone's watering thresholds: water below [low], wet at [high].
///
/// Saving changes the stored configuration only. It starts and stops nothing:
/// the Pi reads the thresholds and decides (its own limits still apply).
class ThresholdsScreen extends StatefulWidget {
  final String zoneId;
  const ThresholdsScreen({Key? key, required this.zoneId}) : super(key: key);

  @override
  State<ThresholdsScreen> createState() => _ThresholdsScreenState();
}

class _ThresholdsScreenState extends State<ThresholdsScreen> {
  ZoneThresholds? _loaded;
  double _low = 30;
  double _high = 55;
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
    final r = await svc.loadThresholds(widget.zoneId);
    if (!mounted) return;
    setState(() {
      _loading = false;
      _loaded = r.value;
      _error = r.error;
      if (r.value != null) {
        _low = r.value!.low;
        _high = r.value!.high;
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
    final r = await svc.saveThresholds(widget.zoneId, _low, _high);
    if (!mounted) return;
    setState(() {
      _saving = false;
      if (r.value != null) {
        _loaded = r.value;
        _low = r.value!.low;
        _high = r.value!.high;
        _saved = 'Saved: water below ${_low.toStringAsFixed(0)} %, '
            'wet at ${_high.toStringAsFixed(0)} %.';
      } else {
        _error = r.error;
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    final problem = ZoneThresholds.validate(_low, _high);
    final changed = _loaded != null && (_loaded!.low != _low || _loaded!.high != _high);
    final eff = _loaded;
    return Scaffold(
      backgroundColor: AppTheme.sand,
      appBar: AppBar(
        title: Text(_loaded?.name ?? 'Thresholds'),
        backgroundColor: AppTheme.moss,
        foregroundColor: Colors.white,
      ),
      body: _loading
          ? const Center(child: CircularProgressIndicator())
          : ListView(padding: const EdgeInsets.all(20), children: [
              if (_error != null)
                StatusBanner(
                    key: const Key('thresholds-error'),
                    label: _error!,
                    warning: true),
              if (_saved != null)
                StatusBanner(key: const Key('thresholds-saved'), label: _saved!),
              if (_loaded == null)
                OutlinedButton.icon(
                  key: const Key('thresholds-retry'),
                  onPressed: _load,
                  icon: const Icon(Icons.refresh),
                  label: const Text('Try again'),
                )
              else ...[
                _slider('Water below', _low, const Key('low-slider'),
                    (v) => setState(() {
                          _low = v;
                          _saved = null;
                        })),
                _slider('Wet at', _high, const Key('high-slider'),
                    (v) => setState(() {
                          _high = v;
                          _saved = null;
                        })),
                if (problem != null)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 12),
                    child: Text(problem,
                        key: const Key('thresholds-invalid'),
                        style: TextStyle(color: Colors.red.shade700)),
                  ),
                ElevatedButton(
                  key: const Key('thresholds-save'),
                  onPressed:
                      (_saving || problem != null || !changed) ? null : _save,
                  child: Text(_saving ? 'Saving…' : 'Save'),
                ),
                const SizedBox(height: 12),
                if (eff!.effectiveLow != null &&
                    (eff.effectiveLow != eff.low || eff.effectiveHigh != eff.high))
                  Text(
                      'The Pi uses ${eff.effectiveLow!.toStringAsFixed(0)} / '
                      '${eff.effectiveHigh!.toStringAsFixed(0)} % '
                      '(from the plant\'s growth stage).',
                      style:
                          const TextStyle(fontSize: 12, color: AppTheme.bark)),
                const Text(
                  'Saving only stores the values. It does not start or stop '
                  'watering: the Pi reads them and decides, and its own safety '
                  'limits still apply.',
                  style: TextStyle(fontSize: 12, color: AppTheme.bark),
                ),
              ],
            ]),
    );
  }

  Widget _slider(
      String label, double value, Key key, ValueChanged<double> onChanged) {
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text('$label ${value.toStringAsFixed(0)} %',
          style: const TextStyle(
              fontWeight: FontWeight.w600, color: AppTheme.soil)),
      Slider(
          key: key,
          value: value.clamp(0, 100).toDouble(),
          min: 0,
          max: 100,
          divisions: 100,
          onChanged: _saving ? null : onChanged),
    ]);
  }
}
