import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';
import 'package:rayye/models/plant_zone.dart';
import 'package:rayye/screens/tank_screen.dart';
import 'package:rayye/services/irrigation/irrigation_service.dart';

/// Records refill requests; the refill status is set by the test.
class _FakeService extends IrrigationService {
  final requested = <int>[];
  TankRefillStatus status = TankRefillStatus.idle;

  void set(TankRefillStatus s) {
    status = s;
    notifyListeners();
  }

  @override
  TankRefillStatus get refillStatus => status;

  @override
  Future<void> refillTank({int durationS = 60}) async =>
      requested.add(durationS);

  @override
  bool get autoMode => false;
  @override
  SystemStatus get systemStatus => const SystemStatus(
      connected: true,
      waterTankLevel: 22,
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

  Future<void> show(WidgetTester tester) => tester.pumpWidget(
        ChangeNotifierProvider<IrrigationService>.value(
          value: svc,
          child: const MaterialApp(home: TankScreen()),
        ),
      );

  setUp(() => svc = _FakeService());

  testWidgets('sends the picked duration (largest choice is 300 s)',
      (tester) async {
    await show(tester);
    expect(find.text('22%'), findsOneWidget);
    expect(IrrigationService.refillChoices.reduce((a, b) => a > b ? a : b),
        IrrigationService.maxRefillSeconds);
    await tester.tap(find.byKey(const Key('refill-300')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('refill-button')));
    await tester.pump();
    expect(svc.requested, [300]);
  });

  testWidgets('"Refilling…" is shown and disables the button',
      (tester) async {
    await show(tester);
    svc.set(const TankRefillStatus(label: 'Refilling…', busy: true));
    await tester.pump();
    expect(find.text('Refilling…'), findsOneWidget);
    await tester.tap(find.byKey(const Key('refill-button')));
    await tester.pump();
    expect(svc.requested, isEmpty);
  });

  testWidgets('a rejected refill shows a warning and allows a retry',
      (tester) async {
    await show(tester);
    svc.set(const TankRefillStatus(
        label: 'Rejected: zone run active', warning: true));
    await tester.pump();
    expect(find.text('Rejected: zone run active'), findsOneWidget);
    expect(find.byIcon(Icons.warning_amber_rounded), findsOneWidget);
    await tester.tap(find.byKey(const Key('refill-button')));
    await tester.pump();
    expect(svc.requested, [60]);
  });
}
