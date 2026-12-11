/// Read-only advice for one zone (`GET /zones/{id}/recommendation`, backend
/// 0.4.0-alpha.7). Advisory only: nothing in here is ever sent back.
///
/// Parsing is defensive: every field is optional, wrong types become `null`
/// and unknown fields are ignored. The app never invents a number: whatever
/// is not in the reply stays `null` and the card says so.
class ZoneAdvice {
  /// A validated plant stage and soil exist on the server.
  final bool? validatedDataAvailable;

  /// Why advice is incomplete (e.g. no validated soil), from the server.
  final List<String> missing;

  /// The server's "advice only" note.
  final String? note;

  // thresholds.effective (what the Pi uses, sensor %)
  final double? effectiveLow;
  final double? effectiveHigh;
  final String effectiveUnit;

  // thresholds.recommended.volumetric (m3/m3)
  final bool hasRecommendation;
  final double? recommendedLow;
  final double? recommendedHigh;
  final String? recommendedUnit;

  // thresholds.recommended.sensor_pct
  /// `true` only when the server could convert to sensor % (calibrated).
  final bool? sensorConvertible;
  final double? sensorLow;
  final double? sensorHigh;
  final String? sensorNote;

  /// comparison.effective.status: below_low, above_high, drying, in_range,
  /// no_current_reading, no_band, or anything newer (shown as-is).
  final String? status;
  final double? currentMean;
  final double? hoursToLowFromStatus;

  /// comparison.recommended.status (e.g. `not_comparable_uncalibrated`).
  final String? recommendedStatus;

  final AdviceForecast? forecastEffective;
  final AdviceForecast? forecastRecommended;

  final AdviceFertigation? fertigation;

  /// Server assumptions, e.g. a placeholder margin the expert has not
  /// confirmed. Non-empty = the recommendation uses an unconfirmed default.
  final List<String> assumptions;

  /// `data_used` as label/value pairs for the "Why" section.
  final List<MapEntry<String, String>> dataUsed;

  /// `source_rows` as one readable line each.
  final List<String> sourceRows;

  const ZoneAdvice({
    this.validatedDataAvailable,
    this.missing = const [],
    this.note,
    this.effectiveLow,
    this.effectiveHigh,
    this.effectiveUnit = '',
    this.hasRecommendation = false,
    this.recommendedLow,
    this.recommendedHigh,
    this.recommendedUnit,
    this.sensorConvertible,
    this.sensorLow,
    this.sensorHigh,
    this.sensorNote,
    this.status,
    this.currentMean,
    this.hoursToLowFromStatus,
    this.recommendedStatus,
    this.forecastEffective,
    this.forecastRecommended,
    this.fertigation,
    this.assumptions = const [],
    this.dataUsed = const [],
    this.sourceRows = const [],
  });

  /// The recommended high rests on a default the expert has not confirmed.
  bool get hasPlaceholderMargin => assumptions.isNotEmpty;

  factory ZoneAdvice.fromJson(Map<String, dynamic> j) {
    final thr = _map(j['thresholds']);
    final eff = _map(thr['effective']);
    final rec = thr['recommended'] is Map ? _map(thr['recommended']) : null;
    final vol = rec == null ? <String, dynamic>{} : _map(rec['volumetric']);
    final sensor = rec == null ? <String, dynamic>{} : _map(rec['sensor_pct']);
    final cmp = _map(j['comparison']);
    final cmpEff = _map(cmp['effective']);
    final cmpRec = _map(cmp['recommended']);
    final fc = _map(j['forecast']);

    return ZoneAdvice(
      validatedDataAvailable: _bool(j['validated_data_available']),
      missing: _strings(j['missing']),
      note: _str(j['note']),
      effectiveLow: _num(eff['low']),
      effectiveHigh: _num(eff['high']),
      effectiveUnit: _str(eff['unit']) ?? '',
      hasRecommendation: rec != null,
      recommendedLow: _num(vol['low']),
      recommendedHigh: _num(vol['high']),
      recommendedUnit: _str(vol['unit']),
      sensorConvertible: rec == null ? null : _bool(sensor['convertible']),
      sensorLow: _num(sensor['low']),
      sensorHigh: _num(sensor['high']),
      sensorNote: _str(sensor['note']),
      status: _str(cmpEff['status']),
      currentMean: _num(cmpEff['current']),
      hoursToLowFromStatus: _num(cmpEff['hours_to_low']),
      recommendedStatus: _str(cmpRec['status']),
      forecastEffective: fc['to_effective_low'] is Map
          ? AdviceForecast.fromJson(_map(fc['to_effective_low']))
          : null,
      forecastRecommended: fc['to_recommended_low'] is Map
          ? AdviceForecast.fromJson(_map(fc['to_recommended_low']))
          : null,
      fertigation: j['fertigation'] is Map
          ? AdviceFertigation.fromJson(_map(j['fertigation']))
          : null,
      assumptions: _strings(j['assumptions']),
      dataUsed: [
        for (final e in _map(j['data_used']).entries)
          if (e.value != null && e.value is! Map && e.value is! List)
            MapEntry(e.key, '${e.value}')
          else if (e.value is List && (e.value as List).isNotEmpty)
            MapEntry(e.key, (e.value as List).join(', ')),
      ],
      sourceRows: [
        if (j['source_rows'] is List)
          for (final r in (j['source_rows'] as List))
            if (r is Map) _sourceLine(_map(r)),
      ],
    );
  }

  static String _sourceLine(Map<String, dynamic> r) {
    final parts = <String>[
      if (_str(r['table']) != null) _str(r['table'])!,
      if (r['id'] != null) '#${r['id']}',
      if (_str(r['source']) != null) _str(r['source'])!,
      if (_str(r['status']) != null) '(${_str(r['status'])})',
      if (_str(r['validated_by']) != null)
        'validated by ${_str(r['validated_by'])}',
    ];
    return parts.join(' ');
  }
}

/// One time-to-dry forecast (`forecast.to_*_low`).
class AdviceForecast {
  /// ok, not_enough_data, not_drying, poor_fit, beyond_horizon, no_target…
  final String? status;
  final double? hoursToTarget;
  final String? confidence;
  final double? slopePctPerHour;
  final double? pointsUsed;

  const AdviceForecast(
      {this.status,
      this.hoursToTarget,
      this.confidence,
      this.slopePctPerHour,
      this.pointsUsed});

  factory AdviceForecast.fromJson(Map<String, dynamic> j) => AdviceForecast(
        status: _str(j['status']),
        hoursToTarget: _num(j['hours_to_target']),
        confidence: _str(j['confidence']),
        slopePctPerHour: _num(j['slope_pct_per_h']),
        pointsUsed: _num(j['points_used']),
      );
}

/// Schedule-based fertigation estimate (no fertigation sensor exists).
class AdviceFertigation {
  /// due, not_due, no_run_recorded, no_validated_guidance, or newer.
  final String? status;
  final String? basis;
  final List<String> items;

  const AdviceFertigation({this.status, this.basis, this.items = const []});

  factory AdviceFertigation.fromJson(Map<String, dynamic> j) =>
      AdviceFertigation(
        status: _str(j['status']),
        basis: _str(j['basis']),
        items: [
          if (j['items'] is List)
            for (final i in (j['items'] as List))
              if (i is Map)
                [
                  if (_str(i['nutrient']) != null) _str(i['nutrient'])!,
                  if (_str(i['status']) != null) '- ${_str(i['status'])}',
                  if (_num(i['days_until_due']) != null)
                    '(due in ${_fmt(_num(i['days_until_due'])!)} d)',
                ].join(' '),
        ],
      );
}

/// Result of loading advice: [value] or [unavailable] (never an exception).
class AdviceResult {
  final ZoneAdvice? value;
  const AdviceResult.ok(ZoneAdvice this.value);
  const AdviceResult.unavailable() : value = null;
  bool get isAvailable => value != null;
}

/// Compact number text for display (no invented rounding beyond 1 decimal).
String _fmt(double v) =>
    v == v.roundToDouble() ? v.toStringAsFixed(0) : v.toStringAsFixed(1);

Map<String, dynamic> _map(Object? v) =>
    v is Map ? Map<String, dynamic>.from(v) : <String, dynamic>{};
double? _num(Object? v) => v is num ? v.toDouble() : null;
String? _str(Object? v) => v is String && v.isNotEmpty ? v : null;
bool? _bool(Object? v) => v is bool ? v : null;
List<String> _strings(Object? v) =>
    v is List ? [for (final e in v) if (e is String) e] : const [];
