/// Watering thresholds of one zone (`GET/PUT /zones/{id}/thresholds`).
///
/// [low] = the Pi starts watering below this moisture %, [high] = wet enough.
/// [effectiveLow]/[effectiveHigh] is what the Pi actually gets (`null` when
/// the zone follows a plant whose growth stage has no band yet).
class ZoneThresholds {
  final String zoneId;
  final String name;
  final double low;
  final double high;
  final double? effectiveLow;
  final double? effectiveHigh;

  /// `zone` (own values) or `plant_stage` (from the zone's plant).
  final String source;
  final DateTime? updatedAt;

  const ZoneThresholds({
    required this.zoneId,
    required this.name,
    required this.low,
    required this.high,
    this.effectiveLow,
    this.effectiveHigh,
    this.source = 'zone',
    this.updatedAt,
  });

  /// Smallest gap between low and high the cloud accepts (no start/stop on
  /// sensor noise).
  static const double minGap = 5;

  /// `null` when [low]/[high] are acceptable, else why not.
  static String? validate(double low, double high) {
    if (low < 0 || high > 100) return 'Values must be between 0 and 100 %.';
    if (high - low < minGap) {
      return 'High must be at least ${minGap.toInt()} % above low.';
    }
    return null;
  }

  factory ZoneThresholds.fromJson(Map<String, dynamic> j) {
    final eff = j['effective'];
    final at = j['updated_at'];
    return ZoneThresholds(
      zoneId: '${j['zone_id']}',
      name: (j['name'] as String?) ?? 'Zone ${j['zone_id']}',
      low: (j['low'] as num).toDouble(),
      high: (j['high'] as num).toDouble(),
      effectiveLow: eff is Map ? (eff['low'] as num?)?.toDouble() : null,
      effectiveHigh: eff is Map ? (eff['high'] as num?)?.toDouble() : null,
      source: (j['source'] as String?) ?? 'zone',
      updatedAt: at is num
          ? DateTime.fromMillisecondsSinceEpoch((at * 1000).round())
          : null,
    );
  }
}

/// Result of loading or saving thresholds: [value] on success, else [error]
/// (a message for the user). Never both.
class ThresholdsResult {
  final ZoneThresholds? value;
  final String? error;
  const ThresholdsResult.ok(ZoneThresholds this.value) : error = null;
  const ThresholdsResult.failed(String this.error) : value = null;
}
