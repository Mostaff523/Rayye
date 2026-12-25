/// Water tank refill levels (`GET/PUT /devices/{id}/refill-levels`).
///
/// The Pi starts P2 (the well pump) by itself at or below [start] % and stops
/// it at or above [stop] %.
class RefillLevels {
  final double start;
  final double stop;
  final DateTime? updatedAt;

  const RefillLevels({required this.start, required this.stop, this.updatedAt});

  /// Used until other levels are saved (same as the cloud and the Pi).
  static const defaults = RefillLevels(start: 20, stop: 80);

  // Same limits as the cloud and the Pi.
  static const double minStart = 15;
  static const double maxStart = 50;
  static const double minStop = 40;
  static const double maxStop = 95;
  static const double minGap = 20;

  /// `null` when the levels are acceptable, else why not.
  static String? validate(double start, double stop) {
    if (!(start >= minStart && start <= maxStart)) {
      return 'Start must be between ${minStart.toInt()} and '
          '${maxStart.toInt()} %.';
    }
    if (!(stop >= minStop && stop <= maxStop)) {
      return 'Stop must be between ${minStop.toInt()} and '
          '${maxStop.toInt()} %.';
    }
    if (stop - start < minGap) {
      return 'Stop must be at least ${minGap.toInt()} % above start.';
    }
    return null;
  }

  factory RefillLevels.fromJson(Map<String, dynamic> j) {
    final at = j['updated_at'];
    return RefillLevels(
      start: (j['start_pct'] as num).toDouble(),
      stop: (j['stop_pct'] as num).toDouble(),
      updatedAt: at is num
          ? DateTime.fromMillisecondsSinceEpoch((at * 1000).round())
          : null,
    );
  }
}

/// Result of loading or saving the levels: [value] on success, else [error]
/// (a message for the user). Never both.
class RefillLevelsResult {
  final RefillLevels? value;
  final String? error;
  const RefillLevelsResult.ok(RefillLevels this.value) : error = null;
  const RefillLevelsResult.failed(String this.error) : value = null;
}
