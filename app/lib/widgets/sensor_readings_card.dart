import 'dart:async';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../models/sensor_reading.dart';
import '../services/irrigation/irrigation_service.dart';
import '../theme/app_theme.dart';

enum _Check { idle, waiting, received, timedOut }

/// Each soil sensor of a zone with its moisture and age, and the "Check
/// moisture" button. The button sends nothing to the Pi: it only reloads until
/// a newer reading arrives.
class SensorReadingsCard extends StatefulWidget {
  final String zoneId;

  /// For tests.
  final DateTime Function() clock;

  const SensorReadingsCard(
      {Key? key, required this.zoneId, this.clock = DateTime.now})
      : super(key: key);

  /// How often the ages on screen are redrawn (and, while waiting, reloaded).
  static const Duration tick = Duration(seconds: 5);
  static const Duration reloadEvery = Duration(seconds: 30);
  static const Duration checkTimeout = Duration(minutes: 6);

  @override
  State<SensorReadingsCard> createState() => _SensorReadingsCardState();
}

class _SensorReadingsCardState extends State<SensorReadingsCard> {
  List<SensorReading> _readings = const [];
  bool _loaded = false;
  bool _loading = false;
  String? _error;
  DateTime? _lastLoad;
  Timer? _timer;

  _Check _check = _Check.idle;
  DateTime? _askedAt;

  /// A reading counts as new when it is later than this (the newest one on
  /// screen when the button was pressed, on the server's time scale).
  DateTime? _baseline;

  /// Pressed before the first load finished: that load sets [_baseline].
  bool _needBaseline = false;

  @override
  void initState() {
    super.initState();
    _timer = Timer.periodic(SensorReadingsCard.tick, (_) => _onTick());
    _load();
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  void _onTick() {
    final now = widget.clock();
    setState(() {
      if (_check == _Check.waiting &&
          now.difference(_askedAt!) >= SensorReadingsCard.checkTimeout) {
        _check = _Check.timedOut;
      }
    });
    if (_check == _Check.waiting ||
        _lastLoad == null ||
        now.difference(_lastLoad!) >= SensorReadingsCard.reloadEvery) {
      _load();
    }
  }

  Future<void> _load() async {
    if (_loading) return;
    _loading = true;
    _lastLoad = widget.clock();
    final res = await context
        .read<IrrigationService>()
        .loadSensorReadings(widget.zoneId, full: !_loaded);
    _loading = false;
    if (!mounted) return;
    setState(() {
      _error = res.error;
      final fresh = res.readings;
      if (fresh == null) return;
      _readings = SensorReading.merge(_readings, fresh);
      _loaded = true;
      final newest = SensorReading.newestAt(_readings);
      if (_needBaseline) {
        _needBaseline = false;
        _baseline = newest;
      } else if (_check == _Check.waiting &&
          newest != null &&
          (_baseline == null || newest.isAfter(_baseline!))) {
        _check = _Check.received;
      }
    });
  }

  void _checkMoisture() {
    setState(() {
      _check = _Check.waiting;
      _askedAt = widget.clock();
      _baseline = SensorReading.newestAt(_readings);
      _needBaseline = !_loaded;
    });
    _load();
  }

  static String _ago(Duration d) {
    if (d.inSeconds < 60) return '${d.inSeconds} s ago';
    if (d.inMinutes < 60) return '${d.inMinutes} min ago';
    if (d.inHours < 24) return '${d.inHours} h ago';
    return '${d.inDays} d ago';
  }

  Widget _row(SensorReading r, DateTime now) {
    final missing = r.isMissing;
    final stale = r.isStale(now);
    final bad = missing || stale;
    final note = missing
        ? 'No recent reading'
        : stale
            ? 'Old reading, ${_ago(r.age(now)!)}'
            : _ago(r.age(now)!);
    return Padding(
      key: Key('sensor-${r.sensorId}'),
      padding: const EdgeInsets.only(bottom: 10),
      child: Row(children: [
        Icon(bad ? Icons.warning_amber_rounded : Icons.sensors,
            size: 18, color: bad ? Colors.orange.shade800 : AppTheme.water),
        const SizedBox(width: 8),
        Text(r.sensorId,
            style: const TextStyle(
                fontWeight: FontWeight.w600, color: AppTheme.soil)),
        const SizedBox(width: 12),
        Expanded(
            child: Text(note,
                style: TextStyle(
                    fontSize: 12,
                    color: bad ? Colors.orange.shade800 : AppTheme.bark))),
        // An old value stays visible, greyed and struck through.
        Text(missing ? '—' : '${r.moisture!.toStringAsFixed(1)}%',
            style: TextStyle(
                fontSize: 16,
                fontWeight: FontWeight.w700,
                color: bad ? Colors.grey : AppTheme.water,
                decoration: stale ? TextDecoration.lineThrough : null)),
      ]),
    );
  }

  @override
  Widget build(BuildContext context) {
    final now = widget.clock();
    final waiting = _check == _Check.waiting;
    final message = switch (_check) {
      _Check.idle => null,
      _Check.waiting => 'Waiting for the next reading…',
      _Check.received => 'New reading received.',
      _Check.timedOut => 'No new reading arrived in '
          '${SensorReadingsCard.checkTimeout.inMinutes} minutes.',
    };
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
          color: Colors.white,
          borderRadius: BorderRadius.circular(16),
          border: Border.all(color: AppTheme.mist, width: 1.5)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        const Text('Soil Sensors',
            style: TextStyle(
                fontSize: 16,
                fontWeight: FontWeight.w600,
                color: AppTheme.soil)),
        const SizedBox(height: 12),
        for (final r in _readings) _row(r, now),
        if (_readings.isEmpty)
          Padding(
            padding: const EdgeInsets.only(bottom: 10),
            child: Text(_loaded
                ? 'No sensor readings for this zone.'
                : _error == null
                    ? 'Loading…'
                    : 'No readings loaded.'),
          ),
        if (_error != null)
          Padding(
            padding: const EdgeInsets.only(bottom: 8),
            child: Text('Could not reload: $_error',
                style: TextStyle(fontSize: 12, color: Colors.orange.shade800)),
          ),
        OutlinedButton.icon(
          key: const Key('check-moisture'),
          onPressed: waiting ? null : _checkMoisture,
          icon: const Icon(Icons.refresh),
          label: const Text('Check moisture'),
        ),
        if (message != null)
          Padding(
            padding: const EdgeInsets.only(top: 8),
            child: Text(message,
                key: const Key('check-status'),
                style: TextStyle(
                    fontSize: 13,
                    color: _check == _Check.timedOut
                        ? Colors.orange.shade800
                        : AppTheme.bark)),
          ),
      ]),
    );
  }
}
