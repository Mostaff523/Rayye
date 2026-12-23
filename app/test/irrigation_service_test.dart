import 'package:flutter_test/flutter_test.dart';
import 'package:rayye/models/plant_zone.dart';
import 'package:rayye/services/irrigation/irrigation_service.dart';
import 'package:rayye/services/irrigation/simulated_irrigation_service.dart';

PlantZone _zone(String id) => PlantZone(
      id: id,
      name: 'Zone $id',
      plantType: 'Tomato',
      soilType: 'Loam',
      sensorType: 'Capacitive',
      icon: '🌱',
      moisture: 50,
      threshold: 30,
    );

void main() {
  // Used only through the interface, as the screens do.
  late IrrigationService svc;
  late int notified;

  setUp(() {
    svc = SimulatedIrrigationService();
    notified = 0;
    svc.addListener(() => notified++);
  });

  tearDown(() => svc.dispose());

  test('starts empty, auto mode on', () {
    expect(svc.zones, isEmpty);
    expect(svc.autoMode, isTrue);
    expect(svc.systemStatus.connected, isFalse);
    expect(svc.systemStatus.fertTankLevel, 80);
  });

  test('add, update and remove a zone notifies listeners', () {
    svc.addZone(_zone('a'));
    expect(svc.zones.map((z) => z.id), ['a']);

    svc.setThreshold('a', 42);
    expect(svc.zones.single.threshold, 42);

    svc.togglePump('a');
    expect(svc.zones.single.pumpActive, isTrue);

    svc.removeZone('a');
    expect(svc.zones, isEmpty);
    expect(notified, 4);
  });

  test('auto mode and notifications', () {
    svc.setAutoMode(false);
    expect(svc.autoMode, isFalse);
    expect(svc.notifications.first['title'], 'Auto Mode OFF');

    svc.clearNotifications();
    expect(svc.notifications, isEmpty);
  });

  test('setZones replaces all zones', () {
    svc.addZone(_zone('a'));
    svc.setZones([_zone('b'), _zone('c')]);
    expect(svc.zones.map((z) => z.id), ['b', 'c']);
  });

  test('simulated refill shows "Refilling…" and ignores a second tap',
      () async {
    expect(svc.refillStatus.label, isNull);
    await svc.refillTank(durationS: 999);
    expect(svc.refillStatus.label, 'Refilling…');
    expect(svc.refillStatus.busy, isTrue);
    expect(svc.notifications.first['title'], 'Refilling tank');
    expect(svc.notifications.first['body'], contains('300 s')); // capped
    final n = svc.notifications.length;
    await svc.refillTank();
    expect(svc.notifications.length, n);
  });
}
