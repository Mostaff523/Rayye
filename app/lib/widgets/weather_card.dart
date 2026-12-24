import 'package:flutter/material.dart';
import 'package:intl/intl.dart';
import 'package:provider/provider.dart';

import '../models/weather_forecast.dart';
import '../services/irrigation/irrigation_service.dart';
import '../theme/app_theme.dart';

/// Dashboard card: today and the next 2 days. Information only.
///
/// Refresh: loads when opened, then when the dashboard's data refreshes (the
/// service notifies) but not more often than [minReload] ([retryAfter] after a
/// failure). A failed reload keeps the last forecast and says so; a failure
/// never affects the rest of the dashboard.
class WeatherCard extends StatefulWidget {
  final Duration minReload;
  final Duration retryAfter;
  final DateTime Function()? clock;
  const WeatherCard(
      {Key? key,
      this.minReload = const Duration(minutes: 10),
      this.retryAfter = const Duration(minutes: 1),
      this.clock})
      : super(key: key);

  @override
  State<WeatherCard> createState() => _WeatherCardState();
}

class _WeatherCardState extends State<WeatherCard> {
  late final IrrigationService _svc;

  /// The last forecast that arrived; kept when a later load fails.
  WeatherForecast? _forecast;

  /// Why the last load failed, or `null` when it worked.
  String? _error;
  bool _loading = false;
  DateTime? _lastLoad;

  DateTime _now() => (widget.clock ?? DateTime.now)();

  @override
  void initState() {
    super.initState();
    _svc = context.read<IrrigationService>();
    _svc.addListener(_onServiceRefresh);
    WidgetsBinding.instance.addPostFrameCallback((_) => _load());
  }

  @override
  void dispose() {
    _svc.removeListener(_onServiceRefresh);
    super.dispose();
  }

  void _onServiceRefresh() {
    final last = _lastLoad;
    final wait = _error == null ? widget.minReload : widget.retryAfter;
    if (last != null && _now().difference(last) < wait) return;
    _load();
  }

  Future<void> _load() async {
    if (_loading || !mounted) return;
    _lastLoad = _now();
    setState(() => _loading = true);
    WeatherResult r;
    try {
      r = await _svc.loadWeather();
    } catch (_) {
      r = const WeatherResult.failed('Unexpected error');
    }
    if (!mounted) return;
    setState(() {
      _loading = false;
      _forecast = r.value ?? _forecast;
      _error = r.error;
    });
  }

  @override
  Widget build(BuildContext context) {
    final f = _forecast;
    final location = f?.location;
    return Container(
      key: const Key('weather-card'),
      width: double.infinity,
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
          color: Colors.white,
          borderRadius: BorderRadius.circular(16),
          border: Border.all(color: AppTheme.mist, width: 1.5)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Expanded(
              child: Text(
                  location == null ? 'Weather' : 'Weather - $location',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(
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
              key: const Key('weather-refresh'),
              visualDensity: VisualDensity.compact,
              tooltip: 'Refresh forecast',
              icon: const Icon(Icons.refresh, size: 20),
              onPressed: _load,
            ),
        ]),
        ..._body(f),
        const SizedBox(height: 8),
        const Text('Weather data by Open-Meteo.com',
            style: TextStyle(fontSize: 10, color: AppTheme.bark)),
      ]),
    );
  }

  List<Widget> _body(WeatherForecast? f) {
    if (f == null) {
      if (_error == null) {
        return const [
          Text('Loading forecast…', key: Key('weather-loading'))
        ];
      }
      return [
        Text('Weather unavailable. $_error.',
            key: const Key('weather-unavailable'),
            style: const TextStyle(fontSize: 13, color: AppTheme.bark)),
      ];
    }
    final at = f.fetchedAt;
    return [
      Text(
          at == null
              ? 'Fetch time unknown'
              : 'Fetched ${DateFormat('d MMM, HH:mm').format(at)}',
          key: const Key('weather-fetched'),
          style: const TextStyle(fontSize: 11, color: AppTheme.bark)),
      if (_error != null)
        _warning(const Key('weather-not-refreshed'),
            'Could not refresh: $_error. Showing the last forecast.')
      else if (f.stale)
        _warning(const Key('weather-stale'),
            'Old forecast: the server could not update it.'),
      for (var i = 0; i < f.days.length && i < 3; i++) _day(i, f.days[i]),
    ];
  }

  Widget _warning(Key key, String text) => Padding(
        key: key,
        padding: const EdgeInsets.only(top: 4),
        child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          const Icon(Icons.warning_amber_rounded,
              size: 16, color: AppTheme.amber),
          const SizedBox(width: 6),
          Expanded(
              child: Text(text,
                  style:
                      const TextStyle(fontSize: 12, color: AppTheme.amber))),
        ]),
      );

  /// "Today" / "Tomorrow" by the phone's date, so an old forecast never calls
  /// yesterday "Today".
  String _dayName(DateTime? d) {
    if (d == null) return 'Unknown day';
    final n = _now();
    // In UTC, so a clock change cannot make a day 23 hours long.
    final diff = DateTime.utc(d.year, d.month, d.day)
        .difference(DateTime.utc(n.year, n.month, n.day))
        .inDays;
    return switch (diff) {
      0 => 'Today',
      1 => 'Tomorrow',
      -1 => 'Yesterday',
      _ => DateFormat('EEE d MMM').format(d),
    };
  }

  Widget _day(int i, WeatherDay d) {
    final look = wmoWeather(d.weatherCode);
    final temp = d.tempMaxC;
    final rain = d.rainProbabilityPct;
    final above = d.aboveUsualC;
    return Padding(
      key: Key('weather-day-$i'),
      padding: const EdgeInsets.only(top: 10),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          SizedBox(
              width: 34,
              child: Text(look.icon,
                  semanticsLabel: look.label,
                  style: const TextStyle(fontSize: 22))),
          const SizedBox(width: 6),
          Expanded(
              child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                Text(_dayName(d.date),
                    style: const TextStyle(
                        fontSize: 13,
                        fontWeight: FontWeight.w600,
                        color: AppTheme.soil)),
                Text(look.label,
                    style:
                        const TextStyle(fontSize: 11, color: AppTheme.bark)),
              ])),
          Column(crossAxisAlignment: CrossAxisAlignment.end, children: [
            Text(temp == null ? 'Max –' : 'Max ${temp.toStringAsFixed(0)}°C',
                style: const TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w700,
                    color: AppTheme.soil)),
            Text(rain == null ? 'Rain –' : 'Rain ${rain.toStringAsFixed(0)}%',
                style: const TextStyle(fontSize: 11, color: AppTheme.bark)),
          ]),
        ]),
        if (d.rainExpected || d.hot)
          Padding(
            padding: const EdgeInsets.only(top: 4, left: 40),
            child: Wrap(spacing: 6, runSpacing: 4, children: [
              if (d.rainExpected)
                _mark(
                    Key('weather-rain-$i'),
                    Icons.umbrella,
                    d.rainMm == null
                        ? 'Rain expected'
                        : 'Rain expected, ${d.rainMm!.toStringAsFixed(1)} mm',
                    AppTheme.water),
              if (d.hot)
                _mark(
                    Key('weather-hot-$i'),
                    Icons.thermostat,
                    above == null
                        ? 'Hotter than usual'
                        : 'Hot: ${above.toStringAsFixed(1)}°C above usual',
                    Colors.deepOrange),
            ]),
          ),
      ]),
    );
  }

  Widget _mark(Key key, IconData icon, String text, Color color) => Container(
        key: key,
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
        decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(20),
            border: Border.all(color: color)),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          Icon(icon, size: 14, color: color),
          const SizedBox(width: 4),
          Flexible(
              child: Text(text,
                  style: TextStyle(
                      fontSize: 11,
                      fontWeight: FontWeight.w600,
                      color: color))),
        ]),
      );
}
