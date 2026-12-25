import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:provider/provider.dart';
import 'package:rayye/models/plant_zone.dart';
import 'package:rayye/models/refill_levels.dart';
import 'package:rayye/screens/refill_levels_screen.dart';
import 'package:rayye/screens/tank_screen.dart';
import 'package:rayye/services/irrigation/api_irrigation_service.dart';
import 'package:rayye/services/irrigation/irrigation_service.dart';
import 'package:rayye/services/irrigation/simulated_irrigation_service.dart';

/// Only what the two screens use; anything else fails the test.
class _FakeService extends IrrigationService {
  RefillLevelsResult loadResult =
      const RefillLevelsResult.ok(RefillLevels.defaults);
  RefillLevelsResult? saveResult;
  final saved = <(double, double)>[];
  int refills = 0;

  @override
  Future<RefillLevelsResult> loadRefillLevels() async => loadResult;

  @override
  Future<RefillLevelsResult> saveRefillLevels(double start, double stop) async {
    saved.add((start, stop));
    return saveResult ??
        RefillLevelsResult.ok(RefillLevels(start: start, stop: stop));
  }

  @override
  Future<void> refillTank({int durationS = 60}) async => refills++;

  @override
  SystemStatus get systemStatus => const SystemStatus(
      connected: true,
      waterTankLevel: 50,
      totalIrrigationsToday: 0,
      waterUsedTodayLiters: 0);

  @override
  dynamic noSuchMethod(Invocation i) => super.noSuchMethod(i);
}

void main() {
  test('validate: 15-50, 40-95 and at least 20 apart', () {
    for (final (start, stop) in [(15, 40), (50, 95), (50, 70), (20, 80)]) {
      expect(RefillLevels.validate(start.toDouble(), stop.toDouble()), isNull);
    }
    expect(RefillLevels.validate(14.9, 80), contains('15'));
    expect(RefillLevels.validate(50.1, 80), contains('50'));
    expect(RefillLevels.validate(15, 39.9), contains('40'));
    expect(RefillLevels.validate(20, 95.1), contains('95'));
    expect(RefillLevels.validate(40, 59.9), contains('20 %'));
    expect(RefillLevels.validate(double.nan, 80), isNotNull);
    expect(RefillLevels.validate(20, double.nan), isNotNull);
  });

  group('screen', () {
    late _FakeService svc;
    setUp(() => svc = _FakeService());

    final save = find.byKey(const Key('refill-levels-save'));
    bool canSave(WidgetTester t) =>
        t.widget<ElevatedButton>(save).onPressed != null;

    Future<void> show(WidgetTester tester, Widget home) async {
      tester.view.physicalSize = const Size(360, 640); // a small phone
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.reset);
      await tester.pumpWidget(ChangeNotifierProvider<IrrigationService>.value(
          value: svc, child: MaterialApp(home: home)));
      await tester.pumpAndSettle();
    }

    Future<void> drag(WidgetTester tester, String key, double dx) async {
      await tester.drag(find.byKey(Key(key)), Offset(dx, 0));
      await tester.pump();
    }

    testWidgets('opens from the tank levels and shows the loaded values',
        (tester) async {
      await show(tester, const TankScreen());
      await tester.tap(find.byKey(const Key('open-refill-levels')));
      await tester.pumpAndSettle();
      expect(find.byType(RefillLevelsScreen), findsOneWidget);
      expect(find.text('Water tank refill'), findsOneWidget);
      expect(find.text('Start refill at 20 %'), findsOneWidget);
      expect(find.text('Stop refill at 80 %'), findsOneWidget);
      expect(canSave(tester), isFalse);
    });

    testWidgets('saves both levels as whole percents and starts no refill',
        (tester) async {
      await show(tester, const RefillLevelsScreen());
      await drag(tester, 'refill-start-slider', -400);
      await drag(tester, 'refill-stop-slider', 400);
      expect(find.text('Start refill at 15 %'), findsOneWidget);
      expect(find.text('Stop refill at 95 %'), findsOneWidget);
      await tester.tap(save);
      await tester.pumpAndSettle();
      expect(svc.saved, [(15.0, 95.0)]);
      expect(svc.refills, 0);
      expect(find.byKey(const Key('refill-levels-saved')), findsOneWidget);
      expect(canSave(tester), isFalse);
    });

    testWidgets('every slider step is a whole percent', (tester) async {
      await show(tester, const RefillLevelsScreen());
      for (var dx = -120.0; dx <= 120; dx += 7) {
        await drag(tester, 'refill-stop-slider', dx);
        final v = tester
            .widget<Slider>(find.byKey(const Key('refill-stop-slider')))
            .value;
        expect(v, v.roundToDouble());
      }
    });

    testWidgets('levels too close together show why and block Save',
        (tester) async {
      await show(tester, const RefillLevelsScreen());
      await drag(tester, 'refill-start-slider', 400); // 50
      await drag(tester, 'refill-stop-slider', -400); // 40
      expect(find.byKey(const Key('refill-levels-invalid')), findsOneWidget);
      expect(canSave(tester), isFalse);
    });

    testWidgets('a failed save shows the reason and keeps the choice',
        (tester) async {
      svc.saveResult = const RefillLevelsResult.failed('Cannot reach the server');
      await show(tester, const RefillLevelsScreen());
      await drag(tester, 'refill-stop-slider', 400);
      await tester.tap(save);
      await tester.pumpAndSettle();
      expect(find.text('Cannot reach the server'), findsOneWidget);
      expect(find.byKey(const Key('refill-levels-saved')), findsNothing);
      expect(find.text('Stop refill at 95 %'), findsOneWidget);
      expect(canSave(tester), isTrue);
    });

    testWidgets('a failed load can be tried again', (tester) async {
      svc.loadResult = const RefillLevelsResult.failed('Cannot reach the server');
      await show(tester, const RefillLevelsScreen());
      expect(save, findsNothing);
      svc.loadResult =
          const RefillLevelsResult.ok(RefillLevels(start: 30, stop: 90));
      await tester.tap(find.byKey(const Key('refill-levels-retry')));
      await tester.pumpAndSettle();
      expect(find.text('Start refill at 30 %'), findsOneWidget);
      expect(find.byKey(const Key('refill-levels-error')), findsNothing);
    });
  });

  group('api', () {
    late List<http.Request> requests;
    late http.Response answer;
    late ApiIrrigationService svc;

    http.Response levels(num start, num stop) => http.Response(
        jsonEncode({
          'device_id': 'rayyeport',
          'start_pct': start,
          'stop_pct': stop,
          'updated_at': 1764590000.0,
          'updated_by': 'firebase:x',
        }),
        200);

    setUp(() {
      requests = [];
      answer = levels(20, 80);
      svc = ApiIrrigationService(
        baseUrl: 'http://127.0.0.1:8001',
        tokenProvider: ({bool forceRefresh = false}) async => 'id-token',
        client: MockClient((r) async {
          requests.add(r);
          return answer;
        }),
      );
      addTearDown(svc.dispose);
    });

    test('load reads GET /devices/{id}/refill-levels', () async {
      final r = await svc.loadRefillLevels();
      expect((r.value!.start, r.value!.stop), (20, 80));
      expect(requests.single.method, 'GET');
      expect(requests.single.url.path, '/devices/rayyeport/refill-levels');
      expect(requests.single.headers['Authorization'], 'Bearer id-token');
    });

    test('save sends one PUT with both levels and no command', () async {
      answer = levels(25, 85);
      final r = await svc.saveRefillLevels(25, 85);
      expect((r.value!.start, r.value!.stop), (25, 85));
      expect(requests.single.method, 'PUT');
      expect(requests.single.url.path, '/devices/rayyeport/refill-levels');
      expect(jsonDecode(requests.single.body),
          {'start_pct': 25.0, 'stop_pct': 85.0});
      expect(svc.notifications.first['title'], 'Refill levels saved');
      expect(svc.refillStatus.label, isNull);
    });

    test('bad levels are refused without a request', () async {
      expect((await svc.saveRefillLevels(40, 50)).error, contains('20 %'));
      expect(requests, isEmpty);
    });

    test('an older server, a refusal and an odd reply become messages',
        () async {
      answer = http.Response('{"detail":"Not Found"}', 404);
      expect((await svc.loadRefillLevels()).error,
          'This server does not support refill levels yet');
      answer = http.Response(
          '{"detail":"No registered raspberry-pi with this id"}', 404);
      expect((await svc.saveRefillLevels(25, 85)).error,
          'No registered raspberry-pi with this id');
      answer = http.Response('{"start_pct":20}', 200);
      expect((await svc.loadRefillLevels()).error,
          'Unexpected reply from the server');
      expect(svc.notifications, isEmpty);
    });
  });

  group('simulated mode', () {
    late DateTime now;
    late SimulatedIrrigationService svc;

    SimulatedIrrigationService sim(double water) {
      now = DateTime.utc(2026, 12, 25, 12);
      svc = SimulatedIrrigationService(clock: () => now, waterTankLevel: water);
      addTearDown(svc.dispose);
      return svc;
    }

    void ticks(int n) {
      for (var i = 0; i < n; i++) {
        now = now.add(const Duration(seconds: 4));
        svc.tick();
      }
    }

    double? level() => svc.systemStatus.waterTankLevel;

    test('refills by itself from 20 % to 80 %, not from 21 %', () {
      sim(21);
      ticks(5);
      expect(level(), 21);
      sim(20);
      ticks(1);
      expect(svc.refillStatus.running, isTrue);
      ticks(40);
      expect(level(), 80);
      expect(svc.refillStatus.running, isFalse);
    });

    test('a manual refill stops at 80 % and is refused when full', () async {
      sim(70);
      await svc.refillTank(durationS: 300);
      ticks(10);
      expect(level(), 80);
      await svc.refillTank();
      expect(svc.refillStatus.running, isFalse);
      expect(svc.refillStatus.label, contains('already full'));
      expect(svc.refillStatus.warning, isTrue);
    });

    test('saved levels are used; saving alone starts nothing', () async {
      sim(35);
      expect((await svc.loadRefillLevels()).value!.start, 20);
      expect((await svc.saveRefillLevels(40, 50)).error, isNotNull);
      expect((await svc.saveRefillLevels(40, 60)).error, isNull);
      expect(svc.refillStatus.running, isFalse);
      ticks(20);
      expect(level(), 60);
    });

    test('a lower stop level ends a refill without draining the tank',
        () async {
      sim(70);
      await svc.refillTank(durationS: 300);
      ticks(1);
      await svc.saveRefillLevels(20, 50);
      ticks(1);
      expect(level(), 73);
      expect(svc.refillStatus.running, isFalse);
    });

    test('Stop holds the automatic refill for 15 min; auto mode off too',
        () async {
      sim(10);
      ticks(2);
      expect(svc.refillStatus.running, isTrue);
      await svc.stopAll();
      ticks(5);
      expect(svc.refillStatus.running, isFalse);
      now = now.add(const Duration(minutes: 15));
      svc.setAutoMode(false);
      ticks(1);
      expect(svc.refillStatus.running, isFalse);
      svc.setAutoMode(true);
      ticks(1);
      expect(svc.refillStatus.running, isTrue);
    });
  });
}
