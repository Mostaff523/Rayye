import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:provider/provider.dart';
import 'package:rayye/models/plant_zone.dart';
import 'package:rayye/models/weather_forecast.dart';
import 'package:rayye/screens/dashboard_screen.dart';
import 'package:rayye/services/irrigation/api_irrigation_service.dart';
import 'package:rayye/services/irrigation/irrigation_service.dart';
import 'package:rayye/widgets/weather_card.dart';

// ── Fake replies (test data only) ──

Map<String, dynamic> _day(String date,
        {int? code = 0,
        num? temp = 20,
        num? usual = 19,
        num? prob = 10,
        num? mm = 0,
        bool rain = false,
        bool hot = false}) =>
    {
      'date': date,
      'weather_code': code,
      'temp_max_c': temp,
      'usual_max_c': usual,
      'rain_probability_pct': prob,
      'rain_mm': mm,
      'rain_expected': rain,
      'hot': hot,
    };

Map<String, dynamic> _reply({bool stale = false}) => {
      'location': 'Port Said',
      'fetched_at': '2026-12-24T09:30:00Z',
      'stale': stale,
      'days': [
        _day('2026-12-24', code: 0, temp: 21.4, usual: 19.0, prob: 5),
        _day('2026-12-25', code: 61, prob: 70, mm: 3.2, rain: true),
        _day('2026-12-26', code: 3, temp: 24.2, usual: 19.0, hot: true),
      ],
    };

Map<String, dynamic> _nulls() => {
      'location': null,
      'fetched_at': null,
      'stale': false,
      'days': [
        {
          'date': '2026-12-24',
          'weather_code': null,
          'temp_max_c': null,
          'usual_max_c': null,
          'rain_probability_pct': null,
          'rain_mm': null,
          'rain_expected': null,
          'hot': null,
        },
        _day('2026-12-25', usual: null, mm: null, rain: true, hot: true),
      ],
    };

DateTime _clock() => DateTime(2026, 12, 24, 12);

// ── Fake service ──

class _Svc extends IrrigationService {
  Object? response; // Map -> ok, String -> failed, Exception -> thrown
  Completer<WeatherResult>? pending;
  int loads = 0;

  @override
  Future<WeatherResult> loadWeather() async {
    loads++;
    if (pending != null) return pending!.future;
    final r = response;
    if (r is Exception) throw r;
    if (r is Map<String, dynamic>) {
      return WeatherResult.ok(WeatherForecast.fromJson(r));
    }
    return WeatherResult.failed(r as String? ?? 'Cannot reach the server');
  }

  void ping() => notifyListeners();

  @override
  Future<void> refillTank({int durationS = 60}) async {}
  @override
  void togglePump(String zoneId) {}
  @override
  void setThreshold(String zoneId, double value) {}
  @override
  void setAutoMode(bool value) {}
  @override
  void addZone(PlantZone zone) {}
  @override
  void removeZone(String zoneId) {}
  @override
  void setZones(List<PlantZone> zones) {}
  @override
  void clearNotifications() {}
  @override
  bool get autoMode => false;
  @override
  SystemStatus get systemStatus => const SystemStatus(
      connected: true,
      waterTankLevel: 50,
      totalIrrigationsToday: 0,
      waterUsedTodayLiters: 0);
  @override
  List<PlantZone> get zones => const [];
  @override
  List<Map<String, dynamic>> get notifications => const [];
}

ApiIrrigationService _api(Future<http.Response> Function(http.Request) h,
        {Duration timeout = const Duration(seconds: 10)}) =>
    ApiIrrigationService(
      baseUrl: 'http://x/',
      tokenProvider: ({bool forceRefresh = false}) async => 't',
      client: MockClient(h),
      requestTimeout: timeout,
    );

void main() {
  group('parsing', () {
    test('full reply', () {
      final f = WeatherForecast.fromJson(_reply());
      expect(f.location, 'Port Said');
      expect(f.stale, isFalse);
      expect(f.fetchedAt!.toUtc(), DateTime.utc(2026, 12, 24, 9, 30));
      expect(f.days, hasLength(3));
      expect(f.days[1].weatherCode, 61);
      expect(f.days[1].rainExpected, isTrue);
      expect(f.days[2].aboveUsualC, closeTo(5.2, 1e-9));
    });

    test('a timestamp without a zone is UTC', () {
      final f =
          WeatherForecast.fromJson({'fetched_at': '2026-12-24T09:30:00'});
      expect(f.fetchedAt!.toUtc(), DateTime.utc(2026, 12, 24, 9, 30));
    });

    test('nulls and wrong types stay unknown', () {
      final d = WeatherForecast.fromJson(_nulls()).days.first;
      expect(d.tempMaxC, isNull);
      expect(d.weatherCode, isNull);
      expect(d.aboveUsualC, isNull);
      expect(d.rainExpected, isFalse);
      expect(d.hot, isFalse);
      final f = WeatherForecast.fromJson({
        'location': 3,
        'fetched_at': 'soon',
        'stale': 'yes',
        'days': [
          1,
          {'date': 'x', 'temp_max_c': '20', 'hot': 'true'}
        ],
      });
      expect(f.location, isNull);
      expect(f.fetchedAt, isNull);
      expect(f.stale, isFalse);
      expect(f.days.single.date, isNull);
      expect(f.days.single.tempMaxC, isNull);
      expect(f.days.single.hot, isFalse);
    });

    test('WMO codes', () {
      expect(wmoWeather(0).label, 'Clear');
      expect(wmoWeather(61).label, 'Rain');
      expect(wmoWeather(95).label, 'Thunderstorm');
      expect(wmoWeather(null).label, 'Weather type unknown');
      expect(wmoWeather(800).label, 'Weather type unknown'); // not WMO
    });
  });

  group('ApiIrrigationService.loadWeather', () {
    test('GET /weather with bearer token', () async {
      final seen = <http.Request>[];
      final svc = _api((r) async {
        seen.add(r);
        return http.Response(jsonEncode(_reply()), 200);
      });
      final r = await svc.loadWeather();
      expect(r.value!.days, hasLength(3));
      expect(seen.single.method, 'GET');
      expect(seen.single.url.path, '/weather');
      expect(seen.single.headers['Authorization'], 'Bearer t');
      svc.dispose();
    });

    Future<String?> errorFor(
        Future<http.Response> Function(http.Request) h) async {
      final svc = _api(h, timeout: const Duration(milliseconds: 20));
      final r = await svc.loadWeather();
      expect(r.value, isNull);
      expect(svc.lastError, isNull); // the dashboard's state is untouched
      svc.dispose();
      return r.error;
    }

    test('503, 404, offline, timeout and odd replies fail quietly', () async {
      expect(await errorFor((r) async => http.Response('{"detail":"x"}', 503)),
          'The server has no forecast right now');
      expect(await errorFor((r) async => http.Response('{}', 404)),
          'This server does not provide weather yet');
      expect(await errorFor((r) async => throw Exception('down')),
          'Cannot reach the server');
      expect(await errorFor((r) => Completer<http.Response>().future),
          'Server did not answer in time');
      expect(await errorFor((r) async => http.Response('[1]', 200)),
          'Unexpected reply from the server');
      expect(await errorFor((r) async => http.Response('<html>', 200)),
          'Unexpected reply from the server');
      expect(await errorFor((r) async => http.Response('{"days":[]}', 200)),
          'The server sent no forecast');
    });
  });

  group('WeatherCard', () {
    late _Svc svc;
    setUp(() => svc = _Svc());

    Future<void> show(WidgetTester t,
        {Duration minReload = const Duration(minutes: 10),
        DateTime Function() clock = _clock}) async {
      await t.pumpWidget(ChangeNotifierProvider<IrrigationService>.value(
        value: svc,
        child: MaterialApp(
            home: Scaffold(
                body: SingleChildScrollView(
                    child:
                        WeatherCard(minReload: minReload, clock: clock)))),
      ));
      await t.pump();
      await t.pump();
    }

    Finder inDay(int i, String text) => find.descendant(
        of: find.byKey(Key('weather-day-$i')),
        matching: find.textContaining(text));

    testWidgets('loading', (t) async {
      svc.pending = Completer<WeatherResult>();
      await show(t);
      expect(find.byKey(const Key('weather-loading')), findsOneWidget);
      expect(find.byType(CircularProgressIndicator), findsOneWidget);
      svc.pending!.complete(const WeatherResult.failed('x'));
      await t.pump();
      expect(find.byKey(const Key('weather-loading')), findsNothing);
    });

    testWidgets('three days, marks and credit', (t) async {
      svc.response = _reply();
      await show(t);
      expect(inDay(0, 'Today'), findsOneWidget);
      expect(inDay(0, 'Max 21°C'), findsOneWidget);
      expect(inDay(0, 'Rain 5%'), findsOneWidget);
      expect(inDay(0, '☀️'), findsOneWidget);
      expect(inDay(1, 'Tomorrow'), findsOneWidget);
      expect(inDay(1, 'Rain 70%'), findsOneWidget);
      expect(inDay(1, 'Rain expected, 3.2 mm'), findsOneWidget);
      expect(inDay(2, 'Sat 26 Dec'), findsOneWidget);
      expect(inDay(2, 'Hot: 5.2°C above usual'), findsOneWidget);
      expect(find.byKey(const Key('weather-rain-0')), findsNothing);
      expect(find.byKey(const Key('weather-hot-0')), findsNothing);
      expect(find.byKey(const Key('weather-stale')), findsNothing);
      expect(find.textContaining('Fetched 24 Dec'), findsOneWidget);
      expect(find.text('Weather data by Open-Meteo.com'), findsOneWidget);
    });

    testWidgets('stale: warning and fetch time', (t) async {
      svc.response = _reply(stale: true);
      await show(t, clock: () => DateTime(2026, 12, 25, 8));
      expect(find.byKey(const Key('weather-stale')), findsOneWidget);
      expect(find.textContaining('Fetched 24 Dec'), findsOneWidget);
      expect(inDay(0, 'Yesterday'), findsOneWidget);
      expect(inDay(1, 'Today'), findsOneWidget);
    });

    testWidgets('null values: dashes, nothing invented', (t) async {
      svc.response = _nulls();
      await show(t);
      expect(inDay(0, 'Max –'), findsOneWidget);
      expect(inDay(0, 'Rain –'), findsOneWidget);
      expect(inDay(0, 'Weather type unknown'), findsOneWidget);
      expect(find.byKey(const Key('weather-hot-0')), findsNothing);
      expect(inDay(1, 'Hotter than usual'), findsOneWidget);
      expect(inDay(1, 'Rain expected'), findsOneWidget);
      expect(find.text('Fetch time unknown'), findsOneWidget);
      expect(t.takeException(), isNull);
    });

    testWidgets('unavailable, throwing service, then recovery', (t) async {
      svc.response = 'The server has no forecast right now';
      await show(t);
      expect(find.textContaining('Weather unavailable. The server has no'),
          findsOneWidget);
      expect(find.text('Weather data by Open-Meteo.com'), findsOneWidget);

      svc.response = Exception('boom');
      await t.tap(find.byKey(const Key('weather-refresh')));
      await t.pump();
      expect(find.byKey(const Key('weather-unavailable')), findsOneWidget);
      expect(t.takeException(), isNull);

      svc.response = _reply();
      await t.tap(find.byKey(const Key('weather-refresh')));
      await t.pump();
      expect(find.byKey(const Key('weather-unavailable')), findsNothing);
      expect(find.byKey(const Key('weather-day-2')), findsOneWidget);
    });

    testWidgets('a failed reload keeps the last forecast', (t) async {
      svc.response = _reply();
      await show(t);
      svc.response = 'Cannot reach the server';
      await t.tap(find.byKey(const Key('weather-refresh')));
      await t.pump();
      expect(find.byKey(const Key('weather-not-refreshed')), findsOneWidget);
      expect(find.byKey(const Key('weather-day-0')), findsOneWidget);
      expect(find.textContaining('Fetched 24 Dec'), findsOneWidget);
    });

    testWidgets('reloads: throttled after success, sooner after failure',
        (t) async {
      var now = _clock();
      svc.response = _reply();
      await show(t, clock: () => now);
      Future<void> pingAfter(Duration d) async {
        now = now.add(d);
        svc.ping();
        await t.pump();
      }

      await pingAfter(const Duration(minutes: 9));
      expect(svc.loads, 1);
      svc.response = 'Cannot reach the server';
      await pingAfter(const Duration(minutes: 2));
      expect(svc.loads, 2);
      await pingAfter(const Duration(seconds: 30));
      expect(svc.loads, 2);
      await pingAfter(const Duration(seconds: 31));
      expect(svc.loads, 3);
    });

    testWidgets('fits a 360 px phone', (t) async {
      t.view.physicalSize = const Size(360, 640);
      t.view.devicePixelRatio = 1;
      addTearDown(t.view.reset);
      svc.response = _reply(stale: true);
      await show(t);
      expect(t.takeException(), isNull);
    });
  });

  testWidgets('a weather failure leaves the dashboard working', (t) async {
    final svc = _Svc()..response = Exception('boom');
    await t.pumpWidget(ChangeNotifierProvider<IrrigationService>.value(
      value: svc,
      child: const MaterialApp(home: DashboardScreen()),
    ));
    await t.pump();
    await t.pump();
    expect(find.text('Online'), findsOneWidget);
    expect(find.text('Manual control'), findsOneWidget);
    await t.scrollUntilVisible(find.text('No zones yet'), 200,
        scrollable: find.byType(Scrollable).first);
    expect(find.byKey(const Key('weather-unavailable')), findsOneWidget);
    expect(t.takeException(), isNull);
  });
}
