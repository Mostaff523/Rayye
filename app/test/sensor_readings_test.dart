import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:provider/provider.dart';
import 'package:rayye/models/plant_zone.dart';
import 'package:rayye/models/sensor_reading.dart';
import 'package:rayye/screens/zone_detail_screen.dart';
import 'package:rayye/services/irrigation/api_irrigation_service.dart';
import 'package:rayye/services/irrigation/irrigation_service.dart';
import 'package:rayye/services/irrigation/simulated_irrigation_service.dart';
import 'package:rayye/widgets/sensor_readings_card.dart';

final _t0 = DateTime.utc(2026, 12, 24, 12);
double _epoch(DateTime t) => t.millisecondsSinceEpoch / 1000;

Map<String, dynamic> _row(String sensor, double value, DateTime at) =>
    {'sensor_id': sensor, 'moisture': value, 'received_at': _epoch(at)};

/// Serves whatever [rows] holds; counts the calls.
class _FakeService extends SimulatedIrrigationService {
  List<Map<String, dynamic>> rows = [];
  String? error;
  int loads = 0;

  @override
  Future<SensorReadingsResult> loadSensorReadings(String zoneId,
      {bool full = false}) async {
    loads++;
    if (error != null) return SensorReadingsResult.failed(error!);
    return SensorReadingsResult.ok(SensorReading.newestPerSensor(rows,
        expected: SensorReading.expectedFor(zoneId)));
  }
}

void main() {
  group('newest reading per sensor', () {
    test('keeps the newest of each sensor, whatever the row order', () {
      final r = SensorReading.newestPerSensor([
        _row('SM1B', 20, _t0.subtract(const Duration(minutes: 2))),
        _row('SM1A', 41, _t0),
        _row('SM1A', 39, _t0.subtract(const Duration(minutes: 5))),
        _row('SM1B', 25, _t0.subtract(const Duration(minutes: 1))),
      ]);
      expect([for (final s in r) s.sensorId], ['SM1A', 'SM1B']);
      expect([for (final s in r) s.moisture], [41, 25]);
      expect(r.first.at!.isAtSameMomentAs(_t0), isTrue);
    });

    test('an expected sensor without a row is missing; bad rows are skipped',
        () {
      final r = SensorReading.newestPerSensor([
        _row('SM1A', 41, _t0),
        {'sensor_id': 'SM1B', 'moisture': null, 'received_at': _epoch(_t0)},
        'nonsense',
      ], expected: SensorReading.expectedFor('1'));
      expect(r[1].sensorId, 'SM1B');
      expect(r[1].isMissing, isTrue);
      expect(r[1].isStale(_t0), isFalse);
    });

    test('stale only when older than 11 minutes; future times are age 0', () {
      final r = SensorReading('SM1A', moisture: 40, at: _t0);
      expect(r.isStale(_t0.add(const Duration(minutes: 11))), isFalse);
      expect(r.isStale(_t0.add(const Duration(minutes: 11, seconds: 1))),
          isTrue);
      expect(r.age(_t0.subtract(const Duration(seconds: 9))), Duration.zero);
    });
  });

  group('services', () {
    test('API: GET telemetry, long history only for the first load', () async {
      final seen = <http.Request>[];
      var status = 200;
      final svc = ApiIrrigationService(
        baseUrl: 'http://cloud',
        tokenProvider: ({bool forceRefresh = false}) async => 'id-token',
        client: MockClient((req) async {
          seen.add(req);
          return status == 200
              ? http.Response(jsonEncode([_row('SM2A', 33, _t0)]), 200)
              : http.Response('{"detail":"Unknown zone"}', status);
        }),
      );
      final r = await svc.loadSensorReadings('2', full: true);
      await svc.loadSensorReadings('2');
      expect([for (final q in seen) q.method], ['GET', 'GET']);
      expect([for (final q in seen) q.url.toString()], [
        'http://cloud/zones/2/telemetry?limit=1000',
        'http://cloud/zones/2/telemetry?limit=100',
      ]);
      expect([for (final s in r.readings!) s.sensorId], ['SM2A', 'SM2B']);
      expect(r.readings![1].isMissing, isTrue);

      status = 404;
      expect((await svc.loadSensorReadings('2')).error, 'Unknown zone');
      svc.dispose();
    });

    test('simulated mode has sample readings for each sensor', () async {
      final svc = SimulatedIrrigationService()
        ..setZones([
          PlantZone(
              id: 'abc',
              name: 'Bed',
              plantType: 'Basil',
              soilType: 'Loamy',
              sensorType: 'Capacitive',
              icon: '🌿',
              moisture: 40,
              threshold: 30),
        ]);
      final r = (await svc.loadSensorReadings('abc')).readings!;
      expect([for (final s in r) s.sensorId], ['SM1A', 'SM1B']);
      expect([for (final s in r) s.moisture], [41.5, 38.5]);
      expect(r.every((s) => !s.isStale(DateTime.now())), isTrue);
      svc.dispose();
    });
  });

  testWidgets('no fresh cloud value: "No reading", never the old value',
      (tester) async {
    Object? moisture = 41.5;
    final svc = ApiIrrigationService(
      baseUrl: 'http://cloud',
      tokenProvider: ({bool forceRefresh = false}) async => 'id-token',
      client: MockClient((req) async => http.Response(
          jsonEncode(switch (req.url.path) {
            '/dashboard' => {
                'zones': [
                  {'id': 1, 'name': 'Field A', 'moisture': moisture}
                ],
                'water_levels': []
              },
            '/reports/summary' => {
                'watering_sessions': 0,
                'estimated_liters': 0
              },
            _ => [],
          }),
          200)),
    );
    await svc.refresh();
    await tester.pumpWidget(ChangeNotifierProvider<IrrigationService>.value(
        value: svc, child: const MaterialApp(home: ZoneDetailScreen(zoneId: '1'))));
    await tester.pumpAndSettle();
    expect(find.text('41.5%'), findsOneWidget);
    expect(find.text('No reading'), findsNothing);

    moisture = null;
    await svc.refresh();
    await tester.pumpAndSettle();
    expect(svc.zones.single.hasReading, isFalse);
    expect(find.text('41.5%'), findsNothing);
    expect(find.text('42%'), findsNothing);
    // The gauge and the "Moisture" row.
    expect(find.text('No reading'), findsNWidgets(2));
    await tester.pumpWidget(const SizedBox());
    svc.dispose();
  });

  group('sensor card', () {
    late _FakeService svc;
    late DateTime now;

    setUp(() {
      svc = _FakeService();
      now = _t0;
    });

    Future<void> open(WidgetTester tester) async {
      await tester.pumpWidget(ChangeNotifierProvider<IrrigationService>(
        create: (_) => svc,
        child: MaterialApp(
          home: Scaffold(
              body: SensorReadingsCard(zoneId: '1', clock: () => now)),
        ),
      ));
      await tester.pump();
    }

    Future<void> wait(WidgetTester tester, Duration d) async {
      now = now.add(d);
      await tester.pump(SensorReadingsCard.tick);
      await tester.pump();
    }

    Finder inRow(String sensor, String text) => find.descendant(
        of: find.byKey(Key('sensor-$sensor')), matching: find.text(text));

    bool buttonEnabled(WidgetTester tester) =>
        tester
            .widget<ButtonStyleButton>(find.byKey(const Key('check-moisture')))
            .onPressed !=
        null;

    Future<void> press(WidgetTester tester) async {
      await tester.tap(find.byKey(const Key('check-moisture')));
      await tester.pump();
    }

    testWidgets('each sensor with value and age; stale and missing marked',
        (tester) async {
      svc.rows = [_row('SM1A', 41, _t0.subtract(const Duration(seconds: 20)))];
      await open(tester);
      expect(inRow('SM1A', '41.0%'), findsOneWidget);
      expect(inRow('SM1A', '20 s ago'), findsOneWidget);
      expect(inRow('SM1B', 'No recent reading'), findsOneWidget);
      expect(inRow('SM1B', '—'), findsOneWidget);

      // The same reading, left on screen, turns old.
      await wait(tester, const Duration(minutes: 11));
      expect(inRow('SM1A', 'Old reading, 11 min ago'), findsOneWidget);
      final value = tester.widget<Text>(inRow('SM1A', '41.0%'));
      expect(value.style!.decoration, TextDecoration.lineThrough);
    });

    testWidgets('waits, keeps the last readings, then reports a newer one',
        (tester) async {
      svc.rows = [_row('SM1A', 41, _t0.subtract(const Duration(minutes: 3)))];
      await open(tester);
      await press(tester);
      expect(find.text('Waiting for the next reading…'), findsOneWidget);
      expect(inRow('SM1A', '41.0%'), findsOneWidget);
      expect(inRow('SM1A', '3 min ago'), findsOneWidget);
      expect(buttonEnabled(tester), isFalse);

      // The same reading again is not an answer.
      final before = svc.loads;
      await wait(tester, const Duration(seconds: 5));
      expect(svc.loads, greaterThan(before));
      expect(find.text('Waiting for the next reading…'), findsOneWidget);

      svc.rows = [_row('SM1A', 44, now)];
      await wait(tester, const Duration(seconds: 5));
      expect(find.text('New reading received.'), findsOneWidget);
      expect(inRow('SM1A', '44.0%'), findsOneWidget);
      expect(buttonEnabled(tester), isTrue);
    });

    testWidgets('says none arrived after 6 minutes, also while offline',
        (tester) async {
      svc.rows = [_row('SM1A', 41, _t0)];
      await open(tester);
      await press(tester);
      svc.error = 'Cannot reach the server';
      await wait(tester, const Duration(minutes: 5, seconds: 55));
      expect(find.text('Waiting for the next reading…'), findsOneWidget);
      expect(find.text('Could not reload: Cannot reach the server'),
          findsOneWidget);
      expect(inRow('SM1A', '41.0%'), findsOneWidget);

      await wait(tester, const Duration(seconds: 5));
      expect(find.text('No new reading arrived in 6 minutes.'), findsOneWidget);
      expect(buttonEnabled(tester), isTrue);
    });

    testWidgets('pressed before anything loaded: old data is not an answer',
        (tester) async {
      svc.error = 'Cannot reach the server';
      await open(tester);
      await press(tester);
      svc
        ..error = null
        ..rows = [_row('SM1A', 41, _t0.subtract(const Duration(hours: 1)))];
      await wait(tester, const Duration(seconds: 5));
      await wait(tester, const Duration(seconds: 5));
      expect(find.text('Waiting for the next reading…'), findsOneWidget);
    });
  });
}
