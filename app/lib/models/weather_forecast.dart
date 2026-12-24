/// 3-day forecast (`GET /weather`, `docs/ARCHITECTURE.md` "Weather forecast").
/// Information only: nothing in here changes watering.
///
/// Parsing is defensive: a missing or wrong-typed value becomes `null`, and the
/// app never invents or recomputes one (`rain_expected` / `hot` are the
/// server's).
class WeatherForecast {
  final String? location;

  /// When the server fetched it from Open-Meteo (local time).
  final DateTime? fetchedAt;

  /// The server could not update it and served its last good copy.
  final bool stale;

  /// Today first (as of [fetchedAt]).
  final List<WeatherDay> days;

  const WeatherForecast(
      {this.location,
      this.fetchedAt,
      this.stale = false,
      this.days = const []});

  factory WeatherForecast.fromJson(Map<String, dynamic> j) => WeatherForecast(
        location: _str(j['location']),
        fetchedAt: _utc(j['fetched_at']),
        stale: j['stale'] == true,
        days: [
          if (j['days'] is List)
            for (final d in (j['days'] as List))
              if (d is Map) WeatherDay.fromJson(Map<String, dynamic>.from(d)),
        ],
      );
}

class WeatherDay {
  /// Calendar date at the bed's location (no time of day).
  final DateTime? date;

  /// WMO weather code.
  final int? weatherCode;
  final double? tempMaxC;
  final double? usualMaxC;
  final double? rainProbabilityPct;
  final double? rainMm;
  final bool rainExpected;
  final bool hot;

  const WeatherDay(
      {this.date,
      this.weatherCode,
      this.tempMaxC,
      this.usualMaxC,
      this.rainProbabilityPct,
      this.rainMm,
      this.rainExpected = false,
      this.hot = false});

  /// Degrees above the usual maximum, when both temperatures are known.
  double? get aboveUsualC => tempMaxC == null || usualMaxC == null
      ? null
      : tempMaxC! - usualMaxC!;

  factory WeatherDay.fromJson(Map<String, dynamic> j) => WeatherDay(
        date: DateTime.tryParse(_str(j['date']) ?? ''),
        weatherCode: _num(j['weather_code'])?.round(),
        tempMaxC: _num(j['temp_max_c']),
        usualMaxC: _num(j['usual_max_c']),
        rainProbabilityPct: _num(j['rain_probability_pct']),
        rainMm: _num(j['rain_mm']),
        rainExpected: j['rain_expected'] == true,
        hot: j['hot'] == true,
      );
}

/// Picture and words for a WMO weather code (as used by Open-Meteo).
({String icon, String label}) wmoWeather(int? code) => switch (code) {
      0 => (icon: '☀️', label: 'Clear'),
      1 => (icon: '🌤️', label: 'Mainly clear'),
      2 => (icon: '⛅', label: 'Partly cloudy'),
      3 => (icon: '☁️', label: 'Overcast'),
      45 || 48 => (icon: '🌫️', label: 'Fog'),
      51 || 53 || 55 => (icon: '🌦️', label: 'Drizzle'),
      56 || 57 => (icon: '🌧️', label: 'Freezing drizzle'),
      61 || 63 || 65 => (icon: '🌧️', label: 'Rain'),
      66 || 67 => (icon: '🌧️', label: 'Freezing rain'),
      71 || 73 || 75 || 77 => (icon: '🌨️', label: 'Snow'),
      80 || 81 || 82 => (icon: '🌦️', label: 'Rain showers'),
      85 || 86 => (icon: '🌨️', label: 'Snow showers'),
      95 || 96 || 99 => (icon: '⛈️', label: 'Thunderstorm'),
      _ => (icon: '❔', label: 'Weather type unknown'),
    };

/// Result of loading the forecast: [value], or [error] (never an exception).
class WeatherResult {
  final WeatherForecast? value;
  final String? error;
  const WeatherResult.ok(WeatherForecast this.value) : error = null;
  const WeatherResult.failed(String this.error) : value = null;
}

double? _num(Object? v) => v is num && v.isFinite ? v.toDouble() : null;
String? _str(Object? v) => v is String && v.isNotEmpty ? v : null;

/// `fetched_at` is UTC; a timestamp without a zone is read as UTC too.
DateTime? _utc(Object? v) {
  final t = DateTime.tryParse(_str(v) ?? '');
  if (t == null) return null;
  final utc = t.isUtc
      ? t
      : DateTime.utc(t.year, t.month, t.day, t.hour, t.minute, t.second);
  return utc.toLocal();
}
