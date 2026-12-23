import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';
import 'package:rayye/models/plant_zone.dart';
import 'package:rayye/screens/dashboard_screen.dart';
import 'package:rayye/screens/tank_screen.dart';
import 'package:rayye/services/irrigation/irrigation_service.dart';

/// Records refill and stop requests; the statuses are set by the test.
class _FakeService extends IrrigationService {
  final requested = <int>[];
  int stops = 0;
  TankRefillStatus status = TankRefillStatus.idle;
  CommandStatus stop = CommandStatus.idle;
  double? fert;

  void set(TankRefillStatus s) {
    status = s;
    notifyListeners();
  }

  void setStop(CommandStatus s) {
    stop = s;
    notifyListeners();
  }

  @override
  TankRefillStatus get refillStatus => status;

  @override
  CommandStatus get stopStatus => stop;

  @override
  Future<void> stopAll() async => stops++;

  @override
  Future<void> refillTank({int durationS = 60}) async =>
      requested.add(durationS);

  @override
  bool get autoMode => false;
  @override
  SystemStatus get systemStatus => SystemStatus(
      connected: true,
      waterTankLevel: 22,
      fertTankLevel: fert,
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

  testWidgets('shows both tanks; no fertigation reading is not 0 %',
      (tester) async {
    await show(tester);
    expect(find.text('Water'), findsOneWidget);
    expect(find.text('Fertigation'), findsOneWidget);
    expect(find.text('22%'), findsOneWidget);
    expect(find.text('No reading'), findsOneWidget);
    expect(find.text('0%'), findsNothing);
    expect(find.byKey(const Key('refill-button')), findsOneWidget);

    svc.fert = 55;
    svc.set(TankRefillStatus.idle);
    await tester.pump();
    expect(find.text('55%'), findsOneWidget);
    expect(find.text('No reading'), findsNothing);
  });

  testWidgets('dashboard shows both tanks and opens the tank screen',
      (tester) async {
    tester.view.physicalSize = const Size(600, 1000); // the header needs room with the test font
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    await tester.pumpWidget(ChangeNotifierProvider<IrrigationService>.value(
      value: svc,
      child: const MaterialApp(home: DashboardScreen()),
    ));
    expect(find.text('Water'), findsOneWidget);
    expect(find.text('Fertigation'), findsOneWidget);
    expect(find.text('No reading'), findsOneWidget);
    await tester.tap(find.byKey(const Key('open-tank')));
    await tester.pumpAndSettle();
    expect(find.byType(TankScreen), findsOneWidget);
  });

  const refilling =
      TankRefillStatus(label: 'Refilling…', busy: true, running: true);

  testWidgets('Stop refill is hidden unless the tank shows "Refilling…"',
      (tester) async {
    await show(tester);
    expect(find.byKey(const Key('stop-refill-button')), findsNothing);
    svc.set(const TankRefillStatus(label: 'Queued…', busy: true));
    await tester.pump();
    expect(find.byKey(const Key('stop-refill-button')), findsNothing);
    svc.set(refilling);
    await tester.pump();
    expect(find.byKey(const Key('stop-refill-button')), findsOneWidget);
    expect(find.text('Stop refill'), findsOneWidget);
  });

  testWidgets('Stop refill sends stop_all once and is disabled meanwhile',
      (tester) async {
    await show(tester);
    svc.set(refilling);
    await tester.pump();
    await tester.tap(find.byKey(const Key('stop-refill-button')));
    await tester.pump();
    expect(svc.stops, 1);

    svc.setStop(const CommandStatus(label: 'Stopping…', busy: true));
    await tester.pump();
    expect(find.text('Stopping…'), findsOneWidget);
    await tester.tap(find.byKey(const Key('stop-refill-button')));
    await tester.pump();
    expect(svc.stops, 1); // button disabled while the stop is in flight
  });

  testWidgets('a successful stop shows a success banner, button gone',
      (tester) async {
    await show(tester);
    svc.set(refilling);
    await tester.pump();
    svc.set(TankRefillStatus.idle);
    svc.setStop(const CommandStatus(label: 'Stopped: the Pi switched everything off.'));
    await tester.pump();
    expect(find.byKey(const Key('stop-refill-button')), findsNothing);
    expect(find.text('Stopped: the Pi switched everything off.'),
        findsOneWidget);
    expect(find.byIcon(Icons.warning_amber_rounded), findsNothing);
  });

  testWidgets('a failed stop shows a warning and Refilling… keeps its button',
      (tester) async {
    await show(tester);
    svc.set(refilling);
    svc.setStop(const CommandStatus(
        label: 'Stop rejected: busy', warning: true));
    await tester.pump();
    expect(find.text('Stop rejected: busy'), findsOneWidget);
    expect(find.byIcon(Icons.warning_amber_rounded), findsOneWidget);
    expect(find.byKey(const Key('stop-refill-button')), findsOneWidget);
    await tester.tap(find.byKey(const Key('stop-refill-button')));
    await tester.pump();
    expect(svc.stops, 1); // can try again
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
