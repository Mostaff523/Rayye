import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:provider/provider.dart';
import 'package:rayye/models/plant_zone.dart';
import 'package:rayye/screens/dashboard_screen.dart';
import 'package:rayye/screens/zone_detail_screen.dart';
import 'package:rayye/services/irrigation/api_irrigation_service.dart';
import 'package:rayye/services/irrigation/irrigation_service.dart';
import 'package:rayye/services/irrigation/simulated_irrigation_service.dart';

/// Answers every command at once (no polling), with [status] / [detail].
class _Api {
  String status = 'done';
  String detail = 'run started';
  final commands = <Map<String, dynamic>>[];

  /// Actuator id -> reported state.
  final Map<String, String> states = {};

  Future<http.Response> handle(http.Request r) async {
    http.Response ok(Object body, [int code = 200]) =>
        http.Response(jsonEncode(body), code);
    switch (r.url.path) {
      case '/dashboard':
        return ok({
          'zones': [
            {'id': 1, 'name': 'Field A', 'moisture': 41.5, 'low': 30}
          ],
          'water_levels': [],
        });
      case '/actuators':
        return ok([
          for (final id in ['SV1', 'SV2', 'SV3'])
            {
              'id': id,
              'kind': 'solenoid',
              'zone_id': id == 'SV3' ? 1 : null,
              'enabled': true,
              'state': states[id],
              'state_at': null,
            }
        ]);
      case '/devices':
      case '/notifications':
        return ok([]);
      case '/commands':
        commands.add(jsonDecode(r.body) as Map<String, dynamic>);
        return ok({'id': 1, 'status': status, 'result_detail': detail}, 201);
    }
    return http.Response('not found', 404);
  }

  ApiIrrigationService service() => ApiIrrigationService(
        baseUrl: 'http://x',
        tokenProvider: ({bool forceRefresh = false}) async => 't',
        client: MockClient(handle),
      );
}

PlantZone _zone(String id, {double moisture = 90}) => PlantZone(
      id: id,
      name: 'Zone $id',
      plantType: '—',
      soilType: '—',
      sensorType: 'Soil sensor',
      icon: '🌱',
      moisture: moisture,
      threshold: 30,
    );

Future<void> _show(
    WidgetTester tester, IrrigationService svc, Widget screen) async {
  tester.view.physicalSize = const Size(600, 2400);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.reset);
  await tester.pumpWidget(ChangeNotifierProvider<IrrigationService>.value(
      value: svc, child: MaterialApp(home: screen)));
  await tester.pump();
}

Future<void> _tap(WidgetTester tester, String key) async {
  await tester.tap(find.byKey(Key(key)));
  // The pulse animation never settles, so pump fixed steps.
  for (var i = 0; i < 4; i++) {
    await tester.pump(const Duration(milliseconds: 300));
  }
}

void main() {
  for (final (name, screen) in [
    ('zone screen', const ZoneDetailScreen(zoneId: '1')),
    ('dashboard', const DashboardScreen()),
  ]) {
    testWidgets('$name: water sends "water", Fertigate sends "fert" after '
        'confirmation', (tester) async {
      final api = _Api();
      final svc = api.service();
      await tester.runAsync(svc.refresh);
      await _show(tester, svc, screen);

      // Cancel sends nothing.
      await _tap(tester, 'fertigate-1');
      expect(find.textContaining('Zone: Field A'), findsOneWidget);
      expect(find.textContaining('Tank: fertigation'), findsOneWidget);
      expect(find.textContaining('60 seconds'), findsOneWidget);
      await _tap(tester, 'fertigate-cancel');
      expect(api.commands, isEmpty);

      await _tap(tester, 'fertigate-1');
      await _tap(tester, 'fertigate-confirm');
      expect(api.commands.single['type'], 'water_zone');
      expect(api.commands.single['args'],
          {'zone_id': 1, 'duration_s': 60, 'source': 'fert'});
      expect(find.textContaining('Fertigating…'), findsOneWidget);
      expect(find.textContaining('Watering'), findsNothing);
      expect(
          tester
              .widget<OutlinedButton>(find.byKey(const Key('fertigate-1')))
              .onPressed,
          isNull);

      // The pump button stops it, as for watering.
      await _tap(tester, 'water-1');
      expect(api.commands.last['type'], 'stop_all');
      expect(find.textContaining('Fertigating…'), findsNothing);

      // Now idle: the pump button waters.
      await _tap(tester, 'water-1');
      expect(api.commands.last['args'],
          {'zone_id': 1, 'duration_s': 60, 'source': 'water'});
      expect(find.textContaining('Watering…'), findsOneWidget);

      await tester.pumpWidget(const SizedBox());
      svc.dispose();
    });

    testWidgets('$name: a rejected fertigation shows the Pi reason',
        (tester) async {
      final api = _Api()
        ..status = 'rejected'
        ..detail = 'fert tank: no level reading for 60 s';
      final svc = api.service();
      await tester.runAsync(svc.refresh);
      await _show(tester, svc, screen);

      await _tap(tester, 'fertigate-1');
      await _tap(tester, 'fertigate-confirm');
      expect(
          find.textContaining(
              'Rejected: fert tank: no level reading for 60 s'),
          findsOneWidget);
      expect(find.textContaining('Fertigating'), findsNothing);
      expect(svc.notifications.first['title'], 'Fertigation did not start');

      await tester.pumpWidget(const SizedBox());
      svc.dispose();
    });
  }

  group('API: which tank a running zone is on', () {
    test('a run started elsewhere is named by the open source valve', () async {
      final api = _Api()..states.addAll({'SV3': 'on', 'SV2': 'on'});
      final svc = api.service();
      await svc.refresh();
      expect(svc.zoneFertigating('1'), isTrue);
      expect(svc.zoneStatusLabel('1'), 'Fertigating…');

      api.states
        ..['SV2'] = 'off'
        ..['SV1'] = 'on';
      await svc.refresh();
      expect(svc.zoneFertigating('1'), isFalse);
      expect(svc.zoneStatusLabel('1'), 'Watering…');
      svc.dispose();
    });

    test('a fertigation run does not count as "Last watered"', () async {
      final api = _Api();
      final svc = api.service();
      await svc.refresh();
      await svc.fertigateZone('1');
      expect(svc.zones.single.pumpActive, isTrue);
      expect(svc.zones.single.lastIrrigated, isNull);
      svc.dispose();
    });
  });

  group('simulator', () {
    var now = DateTime(2026, 12, 25, 12);

    test('runs the full time on wet soil, then ends', () async {
      final svc = SimulatedIrrigationService(clock: () => now)
        ..setZones([_zone('1')]);
      await svc.fertigateZone('1');
      expect(svc.zoneStatusLabel('1'), 'Fertigating…');
      expect(svc.zones.single.lastIrrigated, isNull);

      now = now.add(const Duration(seconds: 59));
      svc.tick();
      expect(svc.zones.single.pumpActive, isTrue);
      now = now.add(const Duration(seconds: 1));
      svc.tick();
      expect(svc.zones.single.pumpActive, isFalse);
      expect(svc.zoneFertigating('1'), isFalse);
      svc.dispose();
    });

    test('stop ends it, by the pump button or stopAll', () async {
      final svc = SimulatedIrrigationService(clock: () => now)
        ..setZones([_zone('1')]);
      await svc.fertigateZone('1');
      svc.togglePump('1');
      expect(svc.zones.single.pumpActive, isFalse);
      expect(svc.zoneFertigating('1'), isFalse);

      await svc.fertigateZone('1');
      await svc.stopAll();
      expect(svc.zones.single.pumpActive, isFalse);
      expect(svc.zoneFertigating('1'), isFalse);
      svc.dispose();
    });

    test('rejects with a reason: empty tank, or another run', () async {
      final empty =
          SimulatedIrrigationService(clock: () => now, fertTankLevel: 9)
            ..setZones([_zone('1')]);
      await empty.fertigateZone('1');
      expect(empty.zoneStatusLabel('1'),
          'Rejected: fert tank empty (9% < 15%)');
      expect(empty.zones.single.pumpActive, isFalse);
      empty.dispose();

      final busy = SimulatedIrrigationService(clock: () => now)
        ..setZones([_zone('1'), _zone('2')]);
      await busy.fertigateZone('1');
      await busy.fertigateZone('2');
      expect(busy.zoneStatusLabel('2'),
          'Rejected: a run is already in progress');
      expect(busy.zoneFertigating('2'), isFalse);
      busy.dispose();
    });
  });
}
