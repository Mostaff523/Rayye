import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';
import 'package:rayye/models/plant_zone.dart';
import 'package:rayye/models/zone_thresholds.dart';
import 'package:rayye/screens/thresholds_screen.dart';
import 'package:rayye/services/irrigation/irrigation_service.dart';

class _FakeService extends IrrigationService {
  ThresholdsResult loadResult = const ThresholdsResult.ok(
      ZoneThresholds(zoneId: '1', name: 'Field A', low: 30, high: 55));
  ThresholdsResult? saveResult;
  final saved = <(String, double, double)>[];
  int loads = 0;

  @override
  Future<ThresholdsResult> loadThresholds(String zoneId) async {
    loads++;
    return loadResult;
  }

  @override
  Future<ThresholdsResult> saveThresholds(
      String zoneId, double low, double high) async {
    saved.add((zoneId, low, high));
    return saveResult ??
        ThresholdsResult.ok(
            ZoneThresholds(zoneId: zoneId, name: 'Field A', low: low, high: high));
  }

  @override
  Future<void> refillTank({int durationS = 60}) async {}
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
}

void main() {
  late _FakeService svc;

  Future<void> show(WidgetTester tester) async {
    await tester.pumpWidget(ChangeNotifierProvider<IrrigationService>.value(
      value: svc,
      child: const MaterialApp(home: ThresholdsScreen(zoneId: '1')),
    ));
    await tester.pump(); // post-frame load
    await tester.pump();
  }

  Future<void> drag(WidgetTester tester, String key, double dx) async {
    await tester.drag(find.byKey(Key(key)), Offset(dx, 0));
    await tester.pump();
  }

  setUp(() => svc = _FakeService());

  test('validate: needs a 5 % gap inside 0..100', () {
    expect(ZoneThresholds.validate(30, 55), isNull);
    expect(ZoneThresholds.validate(30, 35), isNull);
    expect(ZoneThresholds.validate(30, 34), isNotNull);
    expect(ZoneThresholds.validate(-1, 50), isNotNull);
    expect(ZoneThresholds.validate(50, 101), isNotNull);
  });

  testWidgets('shows the loaded values; Save is off until something changes',
      (tester) async {
    await show(tester);
    expect(find.text('Water below 30 %'), findsOneWidget);
    expect(find.text('Wet at 55 %'), findsOneWidget);
    expect(tester.widget<ElevatedButton>(find.byKey(const Key('thresholds-save'))).onPressed,
        isNull);
  });

  testWidgets('moving a slider enables Save, which sends both values',
      (tester) async {
    await show(tester);
    // A drag starts at the slider's middle (50 %), so -400 px ends well below 30.
    await drag(tester, 'low-slider', -400);
    final btn = tester.widget<ElevatedButton>(find.byKey(const Key('thresholds-save')));
    expect(btn.onPressed, isNotNull);
    await tester.tap(find.byKey(const Key('thresholds-save')));
    await tester.pump();
    await tester.pump();
    expect(svc.saved, hasLength(1));
    expect(svc.saved.single.$1, '1');
    expect(svc.saved.single.$2, lessThan(30));
    expect(svc.saved.single.$3, 55);
    expect(find.byKey(const Key('thresholds-saved')), findsOneWidget);
    expect(find.byKey(const Key('thresholds-error')), findsNothing);
  });

  testWidgets('a gap under 5 % shows why and blocks Save', (tester) async {
    await show(tester);
    await drag(tester, 'low-slider', 600); // push low past high
    expect(find.byKey(const Key('thresholds-invalid')), findsOneWidget);
    expect(tester.widget<ElevatedButton>(find.byKey(const Key('thresholds-save'))).onPressed,
        isNull);
    expect(svc.saved, isEmpty);
  });

  testWidgets('a refused save shows the server\'s reason as a warning',
      (tester) async {
    svc.saveResult =
        const ThresholdsResult.failed('Zone 1 uses the thresholds of plant 2');
    await show(tester);
    await drag(tester, 'high-slider', 40);
    await tester.tap(find.byKey(const Key('thresholds-save')));
    await tester.pump();
    await tester.pump();
    expect(find.text('Zone 1 uses the thresholds of plant 2'), findsOneWidget);
    expect(find.byIcon(Icons.warning_amber_rounded), findsOneWidget);
    expect(find.byKey(const Key('thresholds-saved')), findsNothing);
  });

  testWidgets('a failed load shows the error and Try again reloads',
      (tester) async {
    svc.loadResult = const ThresholdsResult.failed('Not Found');
    await show(tester);
    expect(find.text('Not Found'), findsOneWidget);
    expect(find.byKey(const Key('low-slider')), findsNothing);

    svc.loadResult = const ThresholdsResult.ok(
        ZoneThresholds(zoneId: '1', name: 'Field A', low: 20, high: 70));
    await tester.tap(find.byKey(const Key('thresholds-retry')));
    await tester.pump();
    await tester.pump();
    expect(svc.loads, 2);
    expect(find.text('Water below 20 %'), findsOneWidget);
    expect(find.byKey(const Key('thresholds-error')), findsNothing);
  });
}
