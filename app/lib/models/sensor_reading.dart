/// One soil sensor's newest reading, as the zone screen shows it.
class SensorReading {
  final String sensorId;

  /// Moisture %; `null` together with [at] = no reading.
  final double? moisture;

  /// The reading's time as the cloud stores it. The Pi sets it when it queues
  /// the value for upload, which is not always when the sensor measured it.
  final DateTime? at;

  const SensorReading(this.sensorId, {this.moisture, this.at});

  /// Older than this is not current: the soil node wakes every 5 minutes, so
  /// one missed wake is fine and two are not.
  static const Duration staleAfter = Duration(minutes: 11);

  /// "14 min ago" for an age.
  static String agoText(Duration d) {
    if (d.inSeconds < 60) return '${d.inSeconds} s ago';
    if (d.inMinutes < 60) return '${d.inMinutes} min ago';
    if (d.inHours < 24) return '${d.inHours} h ago';
    return '${d.inDays} d ago';
  }

  bool get isMissing => at == null || moisture == null;

  /// Time since the reading; never negative (the phone and Pi clocks differ a
  /// little). `null` when there is no reading.
  Duration? age(DateTime now) {
    if (at == null) return null;
    final d = now.difference(at!);
    return d.isNegative ? Duration.zero : d;
  }

  bool isStale(DateTime now) => !isMissing && age(now)! > staleAfter;

  /// The sensors wired to each zone (HARDWARE.md). The API has no sensor list,
  /// so this is how a sensor that never reported can still be shown.
  static List<String> expectedFor(String zoneId) => switch (zoneId) {
        '1' => const ['SM1A', 'SM1B'],
        '2' => const ['SM2A', 'SM2B'],
        _ => const [],
      };

  /// The newest reading per `sensor_id` in rows of
  /// `GET /zones/{id}/telemetry`, plus an empty entry for every [expected]
  /// sensor that has none. Sorted by sensor id.
  static List<SensorReading> newestPerSensor(List<dynamic> rows,
      {List<String> expected = const []}) {
    var out = [for (final id in expected) SensorReading(id)];
    for (final r in rows) {
      if (r is! Map) continue;
      final id = r['sensor_id'], value = r['moisture'], at = r['received_at'];
      if (id is! String || value is! num || at is! num) continue;
      out = merge(out, [
        SensorReading(id,
            moisture: value.toDouble(),
            at: DateTime.fromMillisecondsSinceEpoch((at * 1000).round()))
      ]);
    }
    return merge(out, const []);
  }

  /// Both lists combined, keeping the newer reading of each sensor.
  static List<SensorReading> merge(
      List<SensorReading> a, List<SensorReading> b) {
    final best = <String, SensorReading>{};
    for (final r in [...a, ...b]) {
      final old = best[r.sensorId];
      if (old == null ||
          old.at == null ||
          (r.at != null && r.at!.isAfter(old.at!))) {
        best[r.sensorId] = r;
      }
    }
    return best.values.toList()
      ..sort((x, y) => x.sensorId.compareTo(y.sensorId));
  }

  /// Time of the newest reading in [readings], `null` when none has one.
  static DateTime? newestAt(List<SensorReading> readings) {
    DateTime? newest;
    for (final r in readings) {
      if (r.at != null && (newest == null || r.at!.isAfter(newest))) {
        newest = r.at;
      }
    }
    return newest;
  }
}

/// Outcome of loading a zone's sensor readings.
class SensorReadingsResult {
  final List<SensorReading>? readings;
  final String? error;
  const SensorReadingsResult.ok(List<SensorReading> this.readings)
      : error = null;
  const SensorReadingsResult.failed(String this.error) : readings = null;
}
