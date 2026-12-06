import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';
import 'package:rayye/models/actuator.dart';
import 'package:rayye/models/plant_zone.dart';
import 'package:rayye/screens/manual_control_screen.dart';
import 'package:rayye/services/irrigation/irrigation_service.dart';

/// Records manual requests; the statuses are set by the test.
class _FakeService extends IrrigationService {
  final sent = <(String, int)>[];
  int stops = 0;
  CommandStatus stop = CommandStatus.idle;
  final Map<String, CommandStatus> manual = {};
  List<ActuatorState> registry = const [];

  void change(void Function() f) {
    f();
    notifyListeners();
  }

  @override
  List<ActuatorState> get actuators => registry;
  @override
  CommandStatus get stopStatus => stop;
  @override
  Future<void> stopAll() async => stops++;
  @override
  CommandStatus actuatorStatus(String id) => manual[id] ?? CommandStatus.idle;
  @override
  Future<void> setActuator(String id, {int durationS = 30}) async =>
      sent.add((id, durationS));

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
    tester.view.physicalSize = const Size(800, 2400);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(
      ChangeNotifierProvider<IrrigationService>.value(
        value: svc,
        child: const MaterialApp(home: ManualControlScreen()),
      ),
    );
  }

  setUp(() => svc = _FakeService());

  testWidgets('offers SV1-SV4 and P2 only - never P1 or MV1', (tester) async {
    await show(tester);
    for (final id in ['SV1', 'SV2', 'SV3', 'SV4', 'P2']) {
      expect(find.byKey(Key('manual-run-$id')), findsOneWidget, reason: id);
    }
    expect(find.byKey(const Key('manual-run-P1')), findsNothing);
    expect(find.byKey(const Key('manual-run-MV1')), findsNothing);
    expect(find.byKey(const Key('stop-all-button')), findsOneWidget);
  });

  testWidgets('"Switch on" sends the picked duration (default 30 s)',
      (tester) async {
    await show(tester);
    await tester.tap(find.byKey(const Key('manual-run-SV3')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('manual-300')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('manual-run-P2')));
    await tester.pump();
    expect(svc.sent, [('SV3', 30), ('P2', 300)]);
    expect(IrrigationService.manualChoices.every(
        (s) => s >= 1 && s <= IrrigationService.maxManualSeconds), isTrue);
  });

  testWidgets('shows the registry state per actuator', (tester) async {
    svc.registry = const [
      ActuatorState(id: 'SV3', kind: 'solenoid', role: '', isOn: true),
      ActuatorState(id: 'SV4', kind: 'solenoid', role: '', isOn: false),
    ];
    await show(tester);
    expect(tester.widget<Text>(find.byKey(const Key('state-SV3'))).data, 'ON');
    expect(tester.widget<Text>(find.byKey(const Key('state-SV4'))).data, 'OFF');
    expect(tester.widget<Text>(find.byKey(const Key('state-SV1'))).data,
        'No report');
  });

  testWidgets('Running… disables that row only', (tester) async {
    await show(tester);
    svc.change(() => svc.manual['SV3'] =
        const CommandStatus(label: 'Running…', busy: true));
    await tester.pump();
    expect(find.text('Running…'), findsOneWidget);
    await tester.tap(find.byKey(const Key('manual-run-SV3')));
    await tester.pump();
    expect(svc.sent, isEmpty);
    await tester.tap(find.byKey(const Key('manual-run-SV4')));
    await tester.pump();
    expect(svc.sent, [('SV4', 30)]);
  });

  testWidgets('a rejected request shows the reason as a warning and can retry',
      (tester) async {
    await show(tester);
    svc.change(() => svc.manual['SV1'] = const CommandStatus(
        label: 'Rejected: SV1 and SV2 never together', warning: true));
    await tester.pump();
    expect(find.text('Rejected: SV1 and SV2 never together'), findsOneWidget);
    expect(find.byIcon(Icons.warning_amber_rounded), findsOneWidget);
    await tester.tap(find.byKey(const Key('manual-run-SV1')));
    await tester.pump();
    expect(svc.sent, [('SV1', 30)]);
  });

  testWidgets('a disabled actuator cannot be switched on', (tester) async {
    svc.registry = const [
      ActuatorState(id: 'SV2', kind: 'solenoid', role: '', enabled: false),
    ];
    await show(tester);
    expect(find.text('Disabled in the system'), findsOneWidget);
    await tester.tap(find.byKey(const Key('manual-run-SV2')));
    await tester.pump();
    expect(svc.sent, isEmpty);
  });

  testWidgets('Stop all sends stop_all; success and failure are shown',
      (tester) async {
    await show(tester);
    await tester.tap(find.byKey(const Key('stop-all-button')));
    await tester.pump();
    expect(svc.stops, 1);

    svc.change(() => svc.stop = const CommandStatus(
        label: 'Stopped: the Pi switched everything off.'));
    await tester.pump();
    expect(find.text('Stopped: the Pi switched everything off.'),
        findsOneWidget);
    expect(find.byIcon(Icons.warning_amber_rounded), findsNothing);

    svc.change(() => svc.stop =
        const CommandStatus(label: 'Stop failed: edge error', warning: true));
    await tester.pump();
    expect(find.text('Stop failed: edge error'), findsOneWidget);
    expect(find.byIcon(Icons.warning_amber_rounded), findsOneWidget);
  });

  testWidgets('while stopping, Stop all and every Switch on are disabled',
      (tester) async {
    await show(tester);
    svc.change(
        () => svc.stop = const CommandStatus(label: 'Stopping…', busy: true));
    await tester.pump();
    expect(find.text('Stopping…'), findsOneWidget);
    await tester.tap(find.byKey(const Key('stop-all-button')));
    await tester.tap(find.byKey(const Key('manual-run-SV3')));
    await tester.pump();
    expect(svc.stops, 0);
    expect(svc.sent, isEmpty);
  });
}
