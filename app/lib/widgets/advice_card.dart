import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../models/zone_advice.dart';
import '../screens/thresholds_screen.dart';
import '../services/irrigation/irrigation_service.dart';
import '../theme/app_theme.dart';

/// Read-only "Advice" card for the zone screen.
///
/// Advisory only: it has no apply / change button and sends nothing but one
/// `GET /zones/{id}/recommendation` (via [IrrigationService.loadAdvice]).
/// Every number shown comes from the server reply; the card has none of its own.
///
/// Refresh: loads when opened and again when the zone screen's data refreshes
/// (the service notifies), but never more often than [minReload]. A failure
/// (404 on an older backend, offline, timeout) shows a quiet "Advice
/// unavailable" and never affects the rest of the screen.
class AdviceCard extends StatefulWidget {
  final String zoneId;
  final Duration minReload;
  const AdviceCard(
      {Key? key,
      required this.zoneId,
      this.minReload = const Duration(seconds: 60)})
      : super(key: key);

  @override
  State<AdviceCard> createState() => _AdviceCardState();
}

class _AdviceCardState extends State<AdviceCard> {
  late final IrrigationService _svc;
  AdviceResult? _result;
  bool _loading = false;
  bool _disposed = false;
  DateTime? _lastLoad;

  @override
  void initState() {
    super.initState();
    _svc = context.read<IrrigationService>();
    _svc.addListener(_onServiceRefresh);
    WidgetsBinding.instance.addPostFrameCallback((_) => _load());
  }

  @override
  void dispose() {
    _disposed = true;
    _svc.removeListener(_onServiceRefresh);
    super.dispose();
  }

  void _onServiceRefresh() {
    final last = _lastLoad;
    if (last != null && DateTime.now().difference(last) < widget.minReload) {
      return;
    }
    _load();
  }

  Future<void> _load() async {
    if (_loading || _disposed) return;
    _loading = true;
    _lastLoad = DateTime.now();
    if (mounted) setState(() {});
    AdviceResult r;
    try {
      r = await _svc.loadAdvice(widget.zoneId);
    } catch (_) {
      r = const AdviceResult.unavailable();
    }
    _loading = false;
    if (_disposed || !mounted) return;
    setState(() => _result = r);
  }

  @override
  Widget build(BuildContext context) {
    final advice = _result?.value;
    return Container(
      key: const Key('advice-card'),
      width: double.infinity,
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
          color: Colors.white,
          borderRadius: BorderRadius.circular(16),
          border: Border.all(color: AppTheme.mist, width: 1.5)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          const Expanded(
              child: Text('Advice',
                  style: TextStyle(
                      fontSize: 16,
                      fontWeight: FontWeight.w600,
                      color: AppTheme.soil))),
          if (_loading)
            const SizedBox(
                width: 16,
                height: 16,
                child: CircularProgressIndicator(strokeWidth: 2))
          else
            IconButton(
              key: const Key('advice-refresh'),
              visualDensity: VisualDensity.compact,
              tooltip: 'Refresh advice',
              icon: const Icon(Icons.refresh, size: 20),
              onPressed: _load,
            ),
        ]),
        const Text('Advice only. Nothing is changed for you.',
            style: TextStyle(fontSize: 12, color: AppTheme.bark)),
        const SizedBox(height: 10),
        if (_result == null)
          const Text('Loading advice…', key: Key('advice-loading'))
        else if (advice == null)
          const Text('Advice unavailable',
              key: Key('advice-unavailable'),
              style: TextStyle(color: AppTheme.bark))
        else
          _AdviceBody(advice: advice, zoneId: widget.zoneId),
      ]),
    );
  }
}

class _AdviceBody extends StatelessWidget {
  final ZoneAdvice advice;
  final String zoneId;
  const _AdviceBody({required this.advice, required this.zoneId});

  @override
  Widget build(BuildContext context) {
    final a = advice;
    final validated = a.validatedDataAvailable == true;
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      _statusRow(a),
      const SizedBox(height: 10),
      _line('Thresholds in use', _range(a.effectiveLow, a.effectiveHigh,
          a.effectiveUnit)),
      const SizedBox(height: 6),
      if (!validated) ...[
        const _Notice(
            key: Key('advice-no-validated'),
            icon: Icons.info_outline,
            text: 'No validated agronomic data yet',
            color: AppTheme.bark),
        for (final m in a.missing)
          Padding(
              padding: const EdgeInsets.only(top: 2, left: 4),
              child: Text(m, style: const TextStyle(fontSize: 12))),
      ] else ...[
        _line('Recommended (volumetric)',
            _range(a.recommendedLow, a.recommendedHigh, a.recommendedUnit ?? '')),
        const SizedBox(height: 4),
        if (a.sensorConvertible == true)
          _line('Recommended (sensor %)',
              _range(a.sensorLow, a.sensorHigh, '%'))
        else
          _Notice(
              key: const Key('advice-uncalibrated'),
              icon: Icons.straighten,
              text: 'Not convertible to sensor % until calibrated'
                  '${a.sensorNote == null ? '' : ' (${a.sensorNote})'}',
              color: AppTheme.bark),
        if (a.hasPlaceholderMargin) ...[
          const SizedBox(height: 6),
          const _Notice(
              key: Key('advice-placeholder'),
              icon: Icons.warning_amber_rounded,
              text: 'Placeholder margin: the recommended high uses a default '
                  'the expert has not confirmed.',
              color: AppTheme.amber),
        ],
      ],
      const SizedBox(height: 10),
      _forecastRow(a),
      const SizedBox(height: 6),
      _fertigationRow(a),
      const SizedBox(height: 6),
      _line('Validated data', validated ? 'available' : 'not available'),
      _why(a),
      Align(
        alignment: Alignment.centerLeft,
        child: TextButton(
          key: const Key('advice-open-thresholds'),
          onPressed: () => Navigator.push(
              context,
              MaterialPageRoute(
                  builder: (_) => ThresholdsScreen(zoneId: zoneId))),
          child: const Text('Review thresholds - you decide'),
        ),
      ),
    ]);
  }

  Widget _statusRow(ZoneAdvice a) {
    final s = a.status;
    final text = switch (s) {
      'in_range' => 'In range',
      'drying' => 'Drying',
      'below_low' => 'Below low',
      'above_high' => 'Above high',
      'no_current_reading' => 'No current reading',
      'no_band' => 'No thresholds to compare',
      null => 'Status unknown',
      _ => s.replaceAll('_', ' '),
    };
    final cur = a.currentMean == null
        ? ''
        : ' - current mean ${_n(a.currentMean!)} %';
    return Text('$text$cur',
        key: const Key('advice-status'),
        style: const TextStyle(
            fontSize: 15, fontWeight: FontWeight.w700, color: AppTheme.moss));
  }

  Widget _forecastRow(ZoneAdvice a) {
    final f = a.forecastEffective;
    String t;
    if (f == null) {
      t = 'No forecast in the reply';
    } else {
      switch (f.status) {
        case 'ok':
          t = f.hoursToTarget == null
              ? 'No forecast in the reply'
              : 'About ${_n(f.hoursToTarget!)} h until low'
                  '${f.confidence == null ? '' : ' (confidence: ${f.confidence})'}';
        case 'not_enough_data':
          t = 'Not enough data to forecast';
        case 'not_drying':
          t = 'Not drying';
        case 'poor_fit':
          t = 'Readings too irregular to forecast';
        case 'beyond_horizon':
          t = 'Low is further away than the forecast horizon';
        case null:
          t = 'No forecast in the reply';
        default:
          t = 'No forecast (${f.status!.replaceAll('_', ' ')})';
      }
    }
    return _line('Forecast', t, key: const Key('advice-forecast'));
  }

  Widget _fertigationRow(ZoneAdvice a) {
    final f = a.fertigation;
    final status = switch (f?.status) {
      'due' => 'due',
      'not_due' => 'not due',
      'no_run_recorded' => 'no run recorded',
      'no_validated_guidance' => 'no validated guidance',
      null => 'unknown',
      final s => s.replaceAll('_', ' '),
    };
    return Column(
        key: const Key('advice-fertigation'),
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          _line('Fertigation', status),
          const Text('Schedule-based, no fertigation sensor',
              style: TextStyle(fontSize: 11, color: AppTheme.bark)),
          for (final i in f?.items ?? const <String>[])
            Text(i, style: const TextStyle(fontSize: 12)),
        ]);
  }

  Widget _why(ZoneAdvice a) {
    return Theme(
      data: ThemeData(dividerColor: Colors.transparent),
      child: ExpansionTile(
        key: const Key('advice-why'),
        tilePadding: EdgeInsets.zero,
        childrenPadding: const EdgeInsets.only(bottom: 8),
        title: const Text('Why', style: TextStyle(fontSize: 14)),
        expandedCrossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text('Data the engine used',
              style: TextStyle(fontWeight: FontWeight.w600, fontSize: 12)),
          if (a.dataUsed.isEmpty) const Text('none in the reply'),
          for (final e in a.dataUsed)
            Text('${e.key.replaceAll('_', ' ')}: ${e.value}',
                style: const TextStyle(fontSize: 12)),
          const SizedBox(height: 6),
          const Text('Source rows',
              style: TextStyle(fontWeight: FontWeight.w600, fontSize: 12)),
          if (a.sourceRows.isEmpty) const Text('none in the reply'),
          for (final r in a.sourceRows)
            Text(r, style: const TextStyle(fontSize: 12)),
          for (final x in a.assumptions)
            Padding(
                padding: const EdgeInsets.only(top: 6),
                child: Text('Assumption: $x',
                    style: const TextStyle(fontSize: 12))),
        ],
      ),
    );
  }

  static Widget _line(String label, String value, {Key? key}) => Row(
      key: key,
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        SizedBox(
            width: 150,
            child: Text(label,
                style: const TextStyle(fontSize: 13, color: AppTheme.bark))),
        Expanded(
            child: Text(value,
                style: const TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w600,
                    color: AppTheme.soil))),
      ]);

  /// Up to 3 decimals, trailing zeros trimmed (volumetric values are < 1).
  static String _n(double v) {
    final s = v.toStringAsFixed(3);
    return s.contains('.')
        ? s.replaceFirst(RegExp(r'0+$'), '').replaceFirst(RegExp(r'\.$'), '')
        : s;
  }

  static String _range(double? low, double? high, String unit) {
    if (low == null && high == null) return 'not set';
    final u = unit.isEmpty ? '' : ' $unit';
    return '${low == null ? '?' : _n(low)} - ${high == null ? '?' : _n(high)}$u';
  }
}

class _Notice extends StatelessWidget {
  final IconData icon;
  final String text;
  final Color color;
  const _Notice(
      {Key? key, required this.icon, required this.text, required this.color})
      : super(key: key);

  @override
  Widget build(BuildContext context) => Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Icon(icon, size: 16, color: color),
            const SizedBox(width: 6),
            Expanded(
                child: Text(text, style: TextStyle(fontSize: 12, color: color))),
          ]);
}
