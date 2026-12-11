import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:provider/provider.dart';
import 'package:rayye/models/plant_zone.dart';
import 'package:rayye/models/zone_advice.dart';
import 'package:rayye/services/irrigation/api_irrigation_service.dart';
import 'package:rayye/services/irrigation/irrigation_service.dart';
import 'package:rayye/widgets/advice_card.dart';

// ── Fake JSON fixtures (test data only: these are not agronomic values) ──

Map<String, dynamic> _base() => {
      'zone_id': 1,
      'name': 'Zone 1',
      'advisory_only': true,
      'note': 'Advice only.',
      'validated_data_available': false,
      'missing': ["no validated knowledge for soil 'Test soil'"],
      'unknown_future_field': {'x': 1},
      'thresholds': {
        'effective': {'low': 11, 'high': 22, 'unit': 'sensor %', 'source': 'zone'},
        'recommended': null,
      },
      'comparison': {
        'effective': {'status': 'in_range', 'low': 11, 'high': 22, 'current': 17.5},
        'recommended': null,
      },
      'forecast': {
        'to_effective_low': {
          'status': 'not_enough_data',
          'hours_to_target': null,
          'confidence': 'none'
        },
        'to_recommended_low': null,
      },
      'fertigation': {
        'status': 'no_validated_guidance',
        'basis': 'schedule only',
        'last_run_at': null,
        'items': []
      },
      'data_used': {
        'current_mean_pct': 17.5,
        'zone_mean_points': 3,
        'zone_valves': ['SVx']
      },
      'assumptions': [],
      'source_rows': [],
    };

/// (a) no validated data.
Map<String, dynamic> noValidated() => _base();

/// (b) validated, sensor not calibrated; (e) with placeholder margin.
Map<String, dynamic> uncalibrated() => _base()
  ..['validated_data_available'] = true
  ..['missing'] = []
  ..['thresholds'] = {
    'effective': {'low': 11, 'high': 22, 'unit': 'sensor %'},
    'recommended': {
      'volumetric': {'computed': true, 'unit': 'm3/m3', 'low': 0.123, 'high': 0.234},
      'sensor_pct': {
        'convertible': false,
        'low': null,
        'high': null,
        'note': 'not convertible until calibrated'
      }
    }
  }
  ..['comparison'] = {
    'effective': {'status': 'drying', 'current': 17.5, 'hours_to_low': 5},
    'recommended': {'status': 'not_comparable_uncalibrated'}
  }
  ..['assumptions'] = ['high uses a placeholder margin: confirm with the expert']
  ..['source_rows'] = [
    {'table': 'kb_soils', 'id': 7, 'source': 'Test source A', 'status': 'validated'}
  ];

/// Validated and calibrated, margin confirmed (no assumptions), forecast ok.
Map<String, dynamic> calibrated() => uncalibrated()
  ..['assumptions'] = []
  ..['thresholds'] = {
    'effective': {'low': 11, 'high': 22, 'unit': 'sensor %'},
    'recommended': {
      'volumetric': {'unit': 'm3/m3', 'low': 0.123, 'high': 0.234},
      'sensor_pct': {'convertible': true, 'low': 12.5, 'high': 23.5}
    }
  }
  ..['forecast'] = {
    'to_effective_low': {'status': 'ok', 'hours_to_target': 4.5, 'confidence': 'medium'}
  }
  ..['fertigation'] = {
    'status': 'not_due',
    'basis': 'schedule only',
    'items': [
      {'nutrient': 'NutrientX', 'status': 'not_due', 'days_until_due': 2.5}
    ]
  };

// ── Fake service that records every write attempt ──

class _Svc extends IrrigationService {
  Object? response; // Map -> ok, null -> unavailable, Exception -> thrown
  int loads = 0;
  final writes = <String>[];

  @override
  Future<AdviceResult> loadAdvice(String zoneId) async {
    loads++;
    final r = response;
    if (r is Exception) throw r;
    if (r is Map<String, dynamic>) return AdviceResult.ok(ZoneAdvice.fromJson(r));
    return const AdviceResult.unavailable();
  }

  void ping() => notifyListeners();

  @override
  Future<void> refillTank({int durationS = 60}) async => writes.add('refill');
  @override
  Future<void> stopAll() async => writes.add('stopAll');
  @override
  Future<void> setActuator(String a, {int durationS = 30}) async =>
      writes.add('actuator');
  @override
  void togglePump(String zoneId) => writes.add('pump');
  @override
  void setThreshold(String zoneId, double value) => writes.add('threshold');
  @override
  void setAutoMode(bool value) => writes.add('auto');
  @override
  void addZone(PlantZone zone) => writes.add('addZone');
  @override
  void removeZone(String zoneId) => writes.add('removeZone');
  @override
  void setZones(List<PlantZone> zones) => writes.add('setZones');
  @override
  void clearNotifications() => writes.add('clear');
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

void main() {
  group('ZoneAdvice.fromJson', () {
    test('parses the reply and ignores unknown fields', () {
      final a = ZoneAdvice.fromJson(calibrated());
      expect(a.validatedDataAvailable, isTrue);
      expect(a.effectiveLow, 11);
      expect(a.recommendedHigh, 0.234);
      expect(a.sensorConvertible, isTrue);
      expect(a.status, 'drying');
      expect(a.currentMean, 17.5);
      expect(a.forecastEffective!.hoursToTarget, 4.5);
      expect(a.hasPlaceholderMargin, isFalse);
      expect(a.sourceRows.single, contains('kb_soils'));
    });

    test('empty object and wrong types do not throw', () {
      final a = ZoneAdvice.fromJson({});
      expect(a.validatedDataAvailable, isNull);
      expect(a.status, isNull);
      expect(a.effectiveLow, isNull);
      final b = ZoneAdvice.fromJson({
        'thresholds': 'oops',
        'comparison': [1],
        'forecast': 5,
        'fertigation': 'x',
        'data_used': 3,
        'source_rows': {'a': 1},
        'missing': 'x',
        'assumptions': [1, 2],
      });
      expect(b.hasRecommendation, isFalse);
      expect(b.missing, isEmpty);
      expect(b.assumptions, isEmpty);
    });

    test('placeholder flag comes from assumptions', () {
      expect(ZoneAdvice.fromJson(uncalibrated()).hasPlaceholderMargin, isTrue);
      expect(ZoneAdvice.fromJson(noValidated()).hasPlaceholderMargin, isFalse);
    });
  });

  group('ApiIrrigationService.loadAdvice', () {
    final seen = <http.Request>[];
    ApiIrrigationService make(Future<http.Response> Function(http.Request) h,
            {Duration timeout = const Duration(seconds: 10)}) =>
        ApiIrrigationService(
          baseUrl: 'http://x/',
          tokenProvider: ({bool forceRefresh = false}) async => 't',
          client: MockClient((r) {
            seen.add(r);
            return h(r);
          }),
          requestTimeout: timeout,
        );
    setUp(seen.clear);

    test('GET with bearer token, parsed', () async {
      final svc = make((r) async => http.Response(jsonEncode(calibrated()), 200));
      final r = await svc.loadAdvice('1');
      expect(r.isAvailable, isTrue);
      expect(seen.single.method, 'GET');
      expect(seen.single.url.path, '/zones/1/recommendation');
      expect(seen.single.headers['Authorization'], 'Bearer t');
      svc.dispose();
    });

    test('404 (older backend) -> unavailable, no throw', () async {
      final svc = make((r) async => http.Response('{"detail":"Not Found"}', 404));
      expect((await svc.loadAdvice('1')).isAvailable, isFalse);
      svc.dispose();
    });

    test('network error and timeout -> unavailable', () async {
      final a = make((r) async => throw Exception('down'));
      expect((await a.loadAdvice('1')).isAvailable, isFalse);
      a.dispose();
      final b = make((r) => Completer<http.Response>().future,
          timeout: const Duration(milliseconds: 20));
      expect((await b.loadAdvice('1')).isAvailable, isFalse);
      b.dispose();
    });

    test('non-object reply -> unavailable', () async {
      final svc = make((r) async => http.Response('[1,2]', 200));
      expect((await svc.loadAdvice('1')).isAvailable, isFalse);
      svc.dispose();
    });
  });

  group('AdviceCard', () {
    late _Svc svc;
    setUp(() => svc = _Svc());

    Future<void> show(WidgetTester t,
        {Duration minReload = const Duration(seconds: 60)}) async {
      await t.pumpWidget(ChangeNotifierProvider<IrrigationService>.value(
        value: svc,
        child: MaterialApp(
            home: Scaffold(
                body: SingleChildScrollView(
                    child: AdviceCard(zoneId: '1', minReload: minReload)))),
      ));
      await t.pump();
      await t.pump();
    }

    testWidgets('a) no validated data: neutral state, no recommendation',
        (t) async {
      svc.response = noValidated();
      await show(t);
      expect(find.text('No validated agronomic data yet'), findsOneWidget);
      expect(find.textContaining('Recommended'), findsNothing);
      expect(find.text('not available'), findsOneWidget);
      expect(find.textContaining('In range'), findsOneWidget);
      expect(find.textContaining('17.5'), findsOneWidget);
    });

    testWidgets('b) validated but uncalibrated: volumetric + note', (t) async {
      svc.response = uncalibrated();
      await show(t);
      expect(find.textContaining('0.123 - 0.234 m3/m3'), findsOneWidget);
      expect(find.textContaining('Not convertible to sensor % until calibrated'),
          findsOneWidget);
      expect(find.text('No validated agronomic data yet'), findsNothing);
      expect(find.text('available'), findsOneWidget);
    });

    testWidgets('calibrated: sensor % shown, no placeholder flag', (t) async {
      svc.response = calibrated();
      await show(t);
      expect(find.textContaining('12.5 - 23.5 %'), findsOneWidget);
      expect(find.byKey(const Key('advice-uncalibrated')), findsNothing);
      expect(find.byKey(const Key('advice-placeholder')), findsNothing);
      expect(find.textContaining('About 4.5 h until low'), findsOneWidget);
    });

    testWidgets('c) forecast not enough data: plain text, no time', (t) async {
      svc.response = noValidated();
      await show(t);
      expect(find.text('Not enough data to forecast'), findsOneWidget);
      expect(find.textContaining(' h until'), findsNothing);
    });

    testWidgets('d) fertigation labelled schedule-based', (t) async {
      svc.response = calibrated();
      await show(t);
      expect(find.text('Schedule-based, no fertigation sensor'), findsOneWidget);
      expect(find.textContaining('NutrientX'), findsOneWidget);
    });

    testWidgets('e) placeholder margin flag is visible', (t) async {
      svc.response = uncalibrated();
      await show(t);
      expect(find.byKey(const Key('advice-placeholder')), findsOneWidget);
      expect(find.textContaining('Placeholder margin'), findsOneWidget);
    });

    testWidgets('f) unavailable: quiet state; throwing service too', (t) async {
      svc.response = null;
      await show(t);
      expect(find.text('Advice unavailable'), findsOneWidget);
      expect(t.takeException(), isNull);

      svc.response = Exception('boom');
      await t.tap(find.byKey(const Key('advice-refresh')));
      await t.pump();
      await t.pump();
      expect(find.text('Advice unavailable'), findsOneWidget);
      expect(t.takeException(), isNull);
    });

    testWidgets('Why section lists data used and source rows', (t) async {
      svc.response = uncalibrated();
      await show(t);
      expect(find.textContaining('kb_soils'), findsNothing); // collapsed
      await t.tap(find.text('Why'));
      await t.pumpAndSettle();
      expect(find.textContaining('kb_soils #7 Test source A'), findsOneWidget);
      expect(find.textContaining('zone mean points: 3'), findsOneWidget);
    });

    testWidgets('read-only: no apply button, opening sends no write',
        (t) async {
      svc.response = calibrated();
      await show(t);
      expect(find.byType(ElevatedButton), findsNothing);
      expect(find.byType(FilledButton), findsNothing);
      expect(find.textContaining('Apply'), findsNothing);
      expect(find.text('Review thresholds - you decide'), findsOneWidget);
      expect(svc.writes, isEmpty);
      expect(svc.loads, 1);
    });

    testWidgets('refresh is throttled to minReload', (t) async {
      svc.response = noValidated();
      await show(t);
      expect(svc.loads, 1);
      for (var i = 0; i < 5; i++) {
        svc.ping(); // the 5 s poll of the zone screen
        await t.pump();
      }
      expect(svc.loads, 1);
    });

    testWidgets('reloads on service refresh once minReload has passed',
        (t) async {
      svc.response = noValidated();
      await show(t, minReload: Duration.zero);
      svc.ping();
      await t.pump();
      await t.pump();
      expect(svc.loads, 2);
    });
  });

  test('only GET is sent to the recommendation route', () async {
    final methods = <String>[];
    final svc = ApiIrrigationService(
      baseUrl: 'http://x',
      tokenProvider: ({bool forceRefresh = false}) async => 't',
      client: MockClient((r) async {
        methods.add('${r.method} ${r.url.path}');
        return http.Response(jsonEncode(uncalibrated()), 200);
      }),
    );
    await svc.loadAdvice('1');
    expect(methods, ['GET /zones/1/recommendation']);
    svc.dispose();
  });
}
