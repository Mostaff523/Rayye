import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';
import 'package:rayye/models/plant_zone.dart';
import 'package:rayye/screens/dashboard_screen.dart';
import 'package:rayye/screens/tank_screen.dart';
import 'package:rayye/services/irrigation/irrigation_service.dart';
import 'package:rayye/theme/app_theme.dart';
import 'package:rayye/widgets/water_tank.dart';

/// Records refill and stop requests; the statuses are set by the test.
class _FakeService extends IrrigationService {
  final requested = <int>[];
  int stops = 0;
  TankRefillStatus status = TankRefillStatus.idle;
  CommandStatus stop = CommandStatus.idle;
  double? fert;
  Duration? waterAge, fertAge;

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
      waterTankAge: waterAge,
      fertTankAge: fertAge,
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

  final field = find.byKey(const Key('refill-custom-field'));
  final button = find.byKey(const Key('refill-button'));

  // A 360 x 640 phone; an overflow there fails the test.
  void phone(WidgetTester tester) {
    tester.view.physicalSize = const Size(360, 640);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
  }

  Future<void> type(WidgetTester tester, String text) async {
    await tester.scrollUntilVisible(field, 100,
        scrollable: find.byType(Scrollable).first);
    await tester.enterText(field, text);
    await tester.pump();
  }

  Future<void> tapRefill(WidgetTester tester) async {
    await tester.ensureVisible(button);
    await tester.pump();
    await tester.tap(button);
    await tester.pump();
  }

  bool selected(WidgetTester tester, int s) =>
      tester.widget<ChoiceChip>(find.byKey(Key('refill-$s'))).selected;

  testWidgets('a typed time is sent; typing and presets replace each other',
      (tester) async {
    phone(tester);
    await show(tester);
    await type(tester, '90');
    expect(selected(tester, 60), isFalse);
    await tapRefill(tester);
    expect(svc.requested, [90]);
    expect(find.textContaining('for up to 90 s'), findsOneWidget);

    await tester.ensureVisible(find.byKey(const Key('refill-120')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('refill-120')));
    await tester.pump();
    expect(selected(tester, 120), isTrue);
    expect(tester.widget<TextField>(field).controller!.text, isEmpty);
    await tapRefill(tester);
    expect(svc.requested, [90, 120]);
  });

  testWidgets('accepts 1 and 300 s', (tester) async {
    phone(tester);
    await show(tester);
    for (final v in ['1', '300']) {
      await type(tester, v);
      await tapRefill(tester);
    }
    expect(svc.requested, [1, 300]);
  });

  testWidgets('out of range or not a number shows an error and sends nothing',
      (tester) async {
    phone(tester);
    await show(tester);
    const bad = {
      '0': 'Too short: at least 1 s',
      '301': 'Too long: at most 300 s (5 min)',
      '99999999999999999999': 'Too long: at most 300 s (5 min)',
      '-5': 'Whole seconds only, e.g. 90',
      '1.5': 'Whole seconds only, e.g. 90',
      '': 'Enter a time in seconds (1-300)',
    };
    await type(tester, '5'); // so that clearing the field is a change
    for (final e in bad.entries) {
      await type(tester, e.key);
      expect(find.text(e.value), findsOneWidget, reason: '"${e.key}"');
      expect(tester.widget<TextField>(field).controller!.text, e.key);
      await tapRefill(tester);
    }
    expect(svc.requested, isEmpty);
  });

  testWidgets('a Pi rejection stays on screen after a typed refill at 360 px',
      (tester) async {
    const why = 'Rejected: P2 refill is turned off on the Pi '
        '(--no-refill / refill.enabled=false)';
    phone(tester);
    await show(tester);
    await type(tester, '45');
    await tapRefill(tester);
    svc.set(const TankRefillStatus(label: why, warning: true));
    await tester.pumpAndSettle();

    final rect = tester.getRect(find.text(why));
    expect(rect.top, greaterThanOrEqualTo(kToolbarHeight));
    expect(rect.bottom, lessThanOrEqualTo(640));
    expect(find.byIcon(Icons.warning_amber_rounded), findsOneWidget);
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

  testWidgets('a level shows its age; only an old one is marked and greyed',
      (tester) async {
    svc.fert = 62;
    svc.waterAge = const Duration(seconds: 5);
    svc.fertAge = const Duration(minutes: 14);
    await show(tester);

    Color? colorOf(String text) =>
        tester.widget<Text>(find.text(text)).style!.color;
    Finder inTank(String tank, String text) => find.descendant(
        of: find.byKey(Key('tank-$tank')), matching: find.text(text));

    expect(inTank('water', '22%, 5 s ago'), findsOneWidget);
    expect(inTank('water', 'Old reading'), findsNothing);
    expect(inTank('fert', '62%, 14 min ago'), findsOneWidget);
    expect(inTank('fert', 'Old reading'), findsOneWidget);
    expect(colorOf('22%, 5 s ago'), AppTheme.amber);
    expect(colorOf('62%, 14 min ago'), AppTheme.bark);

    // The same value turns old as it ages.
    svc.waterAge = WaterTank.oldAfter + const Duration(seconds: 1);
    svc.set(TankRefillStatus.idle);
    await tester.pump();
    expect(inTank('water', 'Old reading'), findsOneWidget);
    expect(colorOf('22%, 1 min ago'), AppTheme.bark);
    expect(find.text('No reading'), findsNothing);
  });

  testWidgets('dashboard shows old levels with their age',
      (tester) async {
    svc.fert = 100;
    svc.waterAge = const Duration(minutes: 59);
    svc.fertAge = const Duration(days: 400);
    tester.view.physicalSize = const Size(600, 1000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    await tester.pumpWidget(ChangeNotifierProvider<IrrigationService>.value(
      value: svc,
      child: const MaterialApp(home: DashboardScreen()),
    ));
    expect(find.text('22%, 59 min ago'), findsOneWidget);
    expect(find.text('100%, 400 d ago'), findsOneWidget);
    expect(find.text('Old reading'), findsNWidgets(2));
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
