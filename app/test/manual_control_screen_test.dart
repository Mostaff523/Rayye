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
  final stoppedOne = <String>[];
  final Map<String, ActuatorRun> runs = {};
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
  ActuatorRun actuatorRun(String id) => runs[id] ?? ActuatorRun.idle;
  @override
  Future<void> stopActuator(String id) async => stoppedOne.add(id);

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

  testWidgets('presets are 5 s, 10 s, 30 s, 1 min, 5 min', (tester) async {
    expect(IrrigationService.manualChoices, [5, 10, 30, 60, 300]);
    expect(IrrigationService.maxManualSeconds, 600); // cloud + Pi limit
    await show(tester);
    for (final label in ['5 s', '10 s', '30 s', '1 min', '5 min']) {
      expect(find.widgetWithText(ChoiceChip, label), findsOneWidget,
          reason: label);
    }
    expect(find.widgetWithText(ChoiceChip, '2 min'), findsNothing);
    await tester.tap(find.byKey(const Key('manual-5')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('manual-run-SV1')));
    await tester.pump();
    expect(svc.sent, [('SV1', 5)]);
  });

  group('custom time', () {
    Future<void> type(WidgetTester tester, String text) async {
      await tester.enterText(find.byKey(const Key('manual-custom-field')), text);
      await tester.pump();
    }

    Future<void> start(WidgetTester tester) async {
      await tester.tap(find.byKey(const Key('manual-run-SV3')));
      await tester.pump();
    }

    testWidgets('a valid value is sent instead of the preset', (tester) async {
      await show(tester);
      await type(tester, '90');
      await start(tester);
      expect(svc.sent, [('SV3', 90)]);
      await type(tester, '1');
      await start(tester);
      await type(tester, '600');
      await start(tester);
      expect(svc.sent, [('SV3', 90), ('SV3', 1), ('SV3', 600)]);
      expect(find.textContaining('Too'), findsNothing);
    });

    testWidgets('empty: message, nothing is sent', (tester) async {
      await show(tester);
      await type(tester, '45');
      await type(tester, '');
      expect(find.text('Enter a time in seconds (1-600)'), findsOneWidget);
      await start(tester);
      expect(svc.sent, isEmpty);
    });

    testWidgets('too small (0): message, nothing is sent', (tester) async {
      await show(tester);
      await type(tester, '0');
      expect(find.text('Too short: at least 1 s'), findsOneWidget);
      await start(tester);
      expect(svc.sent, isEmpty);
    });

    testWidgets('too large (601): message, nothing is sent', (tester) async {
      await show(tester);
      await type(tester, '601');
      expect(find.text('Too long: at most 600 s (10 min)'), findsOneWidget);
      await start(tester);
      expect(svc.sent, isEmpty);
    });

    testWidgets('not a whole number: message, nothing is sent', (tester) async {
      await show(tester);
      await type(tester, '1.5');
      expect(find.text('Whole seconds only, e.g. 90'), findsOneWidget);
      await start(tester);
      expect(svc.sent, isEmpty);
    });

    testWidgets('only one is active: a preset clears the field and back',
        (tester) async {
      await show(tester);
      await type(tester, '90');
      expect(tester.widget<ChoiceChip>(find.byKey(const Key('manual-30'))).selected,
          isFalse);
      await tester.tap(find.byKey(const Key('manual-60')));
      await tester.pump();
      expect(tester.widget<TextField>(find.byKey(const Key('manual-custom-field')))
          .controller!.text, isEmpty);
      await start(tester);
      expect(svc.sent, [('SV3', 60)]);
      await type(tester, '12');
      await start(tester);
      expect(svc.sent.last, ('SV3', 12));
    });

    test('ManualDuration.parse', () {
      expect(ManualDuration.parse(' 15 ').seconds, 15);
      expect(ManualDuration.parse('99999999999999999999').error,
          startsWith('Too long'));
      expect(ManualDuration.parse('-5').error, startsWith('Whole seconds'));
    });
  });

  group('Stop', () {
    testWidgets('shown only while running; idle tiles have no Stop',
        (tester) async {
      await show(tester);
      for (final id in IrrigationService.manualActuators) {
        expect(find.byKey(Key('manual-stop-$id')), findsNothing, reason: id);
      }
      svc.change(() => svc.runs['SV3'] = const ActuatorRun(
          running: true, remaining: Duration(seconds: 25)));
      await tester.pump();
      expect(find.byKey(const Key('manual-stop-SV3')), findsOneWidget);
      expect(find.byKey(const Key('manual-stop-SV4')), findsNothing);
      expect(find.byKey(const Key('manual-run-SV3')), findsNothing);
      expect(find.text('Running · 0:25 left'), findsOneWidget);
      expect(find.text('Stop'), findsOneWidget);
      // The run ends (Pi reports off): Stop is gone, Switch on is back.
      svc.change(() => svc.runs.clear());
      await tester.pump();
      expect(find.byKey(const Key('manual-stop-SV3')), findsNothing);
      expect(find.byKey(const Key('manual-run-SV3')), findsOneWidget);
    });

    testWidgets('tapping Stop sends exactly one command, none when idle',
        (tester) async {
      await show(tester);
      svc.change(() => svc.runs['P2'] = const ActuatorRun(
          running: true, remaining: Duration(seconds: 70)));
      await tester.pump();
      expect(find.text('Running · 1:10 left'), findsOneWidget);
      await tester.tap(find.byKey(const Key('manual-stop-P2')));
      await tester.pump();
      expect(svc.stoppedOne, ['P2']);
      expect(svc.stops, 0);
      expect(svc.sent, isEmpty);
    });

    testWidgets('a run started elsewhere: time unknown, label says Stop all',
        (tester) async {
      await show(tester);
      svc.change(() => svc.runs['SV4'] =
          const ActuatorRun(running: true, stopsOnlyThis: false));
      await tester.pump();
      expect(find.text('Running (time left unknown)'), findsOneWidget);
      expect(find.text('Stop all'), findsNWidgets(2)); // top button + tile
      expect(find.textContaining('ends every output'), findsOneWidget);
      await tester.tap(find.byKey(const Key('manual-stop-SV4')));
      await tester.pump();
      expect(svc.stoppedOne, ['SV4']);
    });

    testWidgets('disabled while its stop is in flight', (tester) async {
      await show(tester);
      svc.change(() => svc.runs['SV3'] =
          const ActuatorRun(running: true, stopping: true));
      await tester.pump();
      await tester.tap(find.byKey(const Key('manual-stop-SV3')));
      await tester.pump();
      expect(svc.stoppedOne, isEmpty);
    });

    testWidgets('P1 and MV1 have no tile, no Start and no Stop', (tester) async {
      await show(tester);
      for (final id in ['P1', 'MV1']) {
        expect(find.byKey(Key('manual-run-$id')), findsNothing);
        expect(find.byKey(Key('manual-stop-$id')), findsNothing);
        expect(find.byKey(Key('state-$id')), findsNothing);
      }
      expect(IrrigationService.manualActuators, ['SV1', 'SV2', 'SV3', 'SV4', 'P2']);
    });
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
