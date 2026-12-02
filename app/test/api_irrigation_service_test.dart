import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:rayye/services/irrigation/api_irrigation_service.dart';
import 'package:rayye/services/irrigation/irrigation_backend.dart';
import 'package:rayye/services/irrigation/simulated_irrigation_service.dart';

/// Fake alpha server: answers the routes ApiIrrigationService uses.
class _FakeApi {
  DateTime now = DateTime.utc(2026, 12, 1, 12);
  final requests = <http.Request>[];

  // Mutable server state.
  String sv3State = 'off';
  double? sv3At;
  String? p2State;
  double? p2At;
  List<String> commandStatuses = ['queued', 'delivered', 'done']; // per GET
  String ackDetail = 'run started';
  int postStatus = 201;
  int? fail401Times;
  double get nowEpoch => now.millisecondsSinceEpoch / 1000;
  int _polls = 0;
  String lastType = '';

  Map<String, dynamic> command(String status) => {
        'id': 17,
        'device_id': 'rayyeport',
        'type': lastType,
        'status': status,
        'expires_at': nowEpoch + 120,
        'acked_at': status == 'queued' || status == 'delivered'
            ? null
            : nowEpoch,
        'result_detail': ackDetail,
      };

  Future<http.Response> handle(http.Request r) async {
    requests.add(r);
    if (fail401Times != null && fail401Times! > 0) {
      fail401Times = fail401Times! - 1;
      return http.Response('{"detail":"bad token"}', 401);
    }
    final path = r.url.path;
    http.Response ok(Object body, [int code = 200]) =>
        http.Response(jsonEncode(body), code,
            headers: {'content-type': 'application/json'});

    if (r.method == 'GET' && path == '/dashboard') {
      return ok({
        'zones': [
          {
            'id': 1,
            'name': 'Field A',
            'mode': 'manual',
            'low': 30,
            'high': 55,
            'moisture': 41.5,
            'effective_thresholds': [28, 60],
          },
          {'id': 2, 'name': 'Field B', 'moisture': null, 'low': 30},
        ],
        'water_levels': [
          {'device_id': 'rayyeport', 'sensor_id': 'tank-fert', 'level_pct': 9},
          {'device_id': 'rayyeport', 'sensor_id': 'tank-water', 'level_pct': 63},
        ],
      });
    }
    if (r.method == 'GET' && path == '/actuators') {
      return ok([
        {
          'id': 'SV3',
          'kind': 'solenoid',
          'role': 'Zone 1 valve',
          'zone_id': 1,
          'enabled': true,
          'state': sv3State,
          'state_at': sv3At,
        },
        {
          'id': 'P1',
          'kind': 'pump',
          'role': 'main pump',
          'zone_id': null,
          'enabled': true,
          'state': null,
          'state_at': null,
        },
        {
          'id': 'P2',
          'kind': 'pump',
          'role': 'well pump',
          'zone_id': null,
          'enabled': true,
          'state': p2State,
          'state_at': p2At,
        },
      ]);
    }
    if (r.method == 'GET' && path == '/devices') {
      return ok([
        {'id': 'rayyeport', 'kind': 'raspberry-pi', 'last_seen': nowEpoch - 10},
      ]);
    }
    if (r.method == 'GET' && path == '/notifications') {
      return ok([
        {
          'event_type': 'low_water_level',
          'severity': 'warning',
          'message': 'Water level 12%',
          'created_at': nowEpoch - 60,
        }
      ]);
    }
    if (r.method == 'GET' && path == '/reports/summary') {
      return ok({'watering_sessions': 3, 'estimated_liters': 12.5});
    }
    if (r.method == 'GET' && path.startsWith('/zones/')) {
      return ok([
        {'moisture': 40.0},
        {'moisture': 38.0},
      ]);
    }
    if (r.method == 'POST' && path == '/commands') {
      lastType = (jsonDecode(r.body) as Map)['type'] as String;
      _polls = 0;
      return postStatus == 201
          ? ok(command('queued'), 201)
          : http.Response('{"detail":"Unknown zone 9"}', postStatus);
    }
    if (r.method == 'GET' && path == '/commands/17') {
      final s = commandStatuses[
          _polls < commandStatuses.length ? _polls : commandStatuses.length - 1];
      _polls++;
      return ok(command(s));
    }
    return http.Response('not found', 404);
  }

  List<http.Request> posts() =>
      requests.where((r) => r.method == 'POST').toList();
}

void main() {
  late _FakeApi api;
  late ApiIrrigationService svc;
  late List<bool> forceFlags;
  String? token;

  setUp(() {
    api = _FakeApi();
    token = 'id-token-1';
    forceFlags = [];
    svc = ApiIrrigationService(
      baseUrl: 'http://127.0.0.1:8001/',
      tokenProvider: ({bool forceRefresh = false}) async {
        forceFlags.add(forceRefresh);
        return forceRefresh && token != null ? 'id-token-2' : token;
      },
      client: MockClient(api.handle),
      commandPollInterval: Duration.zero,
      clock: () => api.now,
    );
  });

  tearDown(() => svc.dispose());

  test('every request carries the Firebase ID token; base URL slash trimmed',
      () async {
    await svc.refresh();
    expect(api.requests, isNotEmpty);
    for (final r in api.requests) {
      expect(r.headers['Authorization'], 'Bearer id-token-1');
      expect(r.url.toString(), startsWith('http://127.0.0.1:8001/'));
      expect(r.url.toString(), isNot(contains('8001//')));
    }
  });

  test('reads zones, tank, actuators, notifications and Pi status', () async {
    await svc.refresh();
    expect(svc.lastError, isNull);
    expect(svc.zones.map((z) => z.id), ['1', '2']);
    expect(svc.zones[0].name, 'Field A');
    expect(svc.zones[0].moisture, 41.5);
    expect(svc.zones[0].threshold, 28); // effective low
    expect(svc.zones[1].moisture, 0); // no reading yet, nothing to keep
    expect(svc.systemStatus.connected, isTrue);
    expect(svc.systemStatus.waterTankLevel, 63);
    expect(svc.systemStatus.totalIrrigationsToday, 3); // slow cycle on #0
    expect(svc.systemStatus.waterUsedTodayLiters, 12.5);
    expect(svc.zones[0].moistureHistory, [38.0, 40.0]); // oldest first
    expect(svc.actuators.map((a) => a.id), ['SV3', 'P1', 'P2']);
    expect(svc.actuators[0].isOn, isFalse);
    expect(svc.actuators[1].isOn, isNull); // never reported
    expect(svc.notifications.single['title'], 'Low water level');
    expect(svc.notifications.single['isWarning'], isTrue);
  });

  test('Pi counts as offline when its heartbeat is old', () async {
    api.now = api.now.add(const Duration(minutes: 5));
    // last_seen = nowEpoch - 10 is regenerated; shift the app clock instead.
    final late = ApiIrrigationService(
      baseUrl: 'http://x',
      tokenProvider: ({bool forceRefresh = false}) async => 't',
      client: MockClient(api.handle),
      clock: () => api.now.add(const Duration(minutes: 5)),
    );
    await late.refresh();
    expect(late.systemStatus.connected, isFalse);
    late.dispose();
  });

  test('signed out: no request is sent and the error says so', () async {
    token = null;
    await svc.refresh();
    expect(api.requests, isEmpty);
    expect(svc.lastError, 'Not signed in');
    expect(svc.systemStatus.connected, isFalse);
  });

  test('401 -> one retry with a force-refreshed token', () async {
    api.fail401Times = 1;
    await svc.refresh();
    expect(forceFlags, contains(true));
    expect(api.requests.any((r) => r.headers['Authorization'] == 'Bearer id-token-2'),
        isTrue);
  });

  test('403 is shown as a not-allowed message', () async {
    final denied = ApiIrrigationService(
      baseUrl: 'http://x',
      tokenProvider: ({bool forceRefresh = false}) async => 't',
      client: MockClient((_) async => http.Response('{"detail":"no"}', 403)),
    );
    await denied.refresh();
    expect(denied.lastError, contains('not allowed'));
    denied.dispose();
  });

  test('water_zone: body is right; ACK done shows "Watering…"', () async {
    await svc.refresh();
    final labels = <String?>[];
    svc.addListener(() => labels.add(svc.zoneStatusLabel('1')));

    await svc.waterZone('1');

    final post = api.posts().firstWhere((r) => r.url.path == '/commands');
    expect(jsonDecode(post.body), {
      'device_id': 'rayyeport',
      'type': 'water_zone',
      'args': {'zone_id': 1, 'duration_s': 60, 'source': 'water'},
      'ttl_s': 120,
    });
    expect(post.headers['Authorization'], 'Bearer id-token-1');
    expect(labels, containsAllInOrder(['Sending…', 'Queued…']));
    expect(svc.zoneStatusLabel('1'), 'Watering…');
    expect(svc.zones[0].pumpActive, isTrue);
    expect(svc.zones[1].pumpActive, isFalse);
    expect(svc.zones[0].lastIrrigated, isNotNull);
  });

  test('watering ends when the Pi reports the valve off after the ACK',
      () async {
    await svc.refresh();
    await svc.waterZone('1');
    expect(svc.zones[0].pumpActive, isTrue);

    // Stale "off" from before the ACK must not cancel the run...
    api.sv3State = 'off';
    api.sv3At = api.nowEpoch - 5;
    await svc.refresh();
    expect(svc.zones[0].pumpActive, isTrue);

    // ...a newer "off" (tank empty, rain, ...) does.
    api.now = api.now.add(const Duration(seconds: 20));
    api.sv3At = api.nowEpoch;
    await svc.refresh();
    expect(svc.zones[0].pumpActive, isFalse);
    expect(svc.zoneStatusLabel('1'), isNull);
  });

  test('a valve reported on counts as watering even without our command',
      () async {
    api.sv3State = 'on';
    api.sv3At = api.nowEpoch;
    await svc.refresh();
    expect(svc.zones[0].pumpActive, isTrue);
    expect(svc.zoneStatusLabel('1'), 'Watering…');
  });

  test('the optimistic run state times out after duration_s', () async {
    await svc.refresh();
    await svc.waterZone('1', durationS: 30);
    api.now = api.now.add(const Duration(seconds: 31));
    await svc.refresh();
    expect(svc.zones[0].pumpActive, isFalse);
  });

  test('rejected ACK is a warning, never "watering"', () async {
    api.commandStatuses = ['delivered', 'rejected'];
    api.ackDetail = 'tank empty';
    await svc.refresh();
    await svc.waterZone('1');
    expect(svc.zones[0].pumpActive, isFalse);
    expect(svc.zoneStatusLabel('1'), 'Rejected: tank empty');
    final n = svc.notifications.first;
    expect(n['isWarning'], isTrue);
    expect(n['body'], contains('tank empty'));
  });

  test('command that expires is reported, not watering', () async {
    api.commandStatuses = ['queued', 'expired'];
    await svc.refresh();
    await svc.waterZone('1');
    expect(svc.zones[0].pumpActive, isFalse);
    expect(svc.zoneStatusLabel('1'), 'Pi did not pick it up');
  });

  test('cloud error on POST (422 unknown zone) surfaces its detail', () async {
    api.postStatus = 422;
    await svc.refresh();
    await svc.waterZone('1');
    expect(svc.zoneStatusLabel('1'), 'Unknown zone 9');
    expect(svc.zones[0].pumpActive, isFalse);
  });

  test('togglePump twice quickly queues only one command', () async {
    await svc.refresh();
    svc.togglePump('1');
    svc.togglePump('1');
    await Future<void>.delayed(const Duration(milliseconds: 50));
    expect(api.posts().where((r) => r.url.path == '/commands'), hasLength(1));
  });

  test('togglePump on a watering zone queues stop_all and clears watering',
      () async {
    await svc.refresh();
    await svc.waterZone('1');
    expect(svc.zones[0].pumpActive, isTrue);

    api.commandStatuses = ['done'];
    await svc.stopAll();

    final stop = api.posts().last;
    expect(jsonDecode(stop.body), {
      'device_id': 'rayyeport',
      'type': 'stop_all',
      'args': <String, dynamic>{},
      'ttl_s': 120,
    });
    expect(svc.zones[0].pumpActive, isFalse);
    expect(svc.zoneStatusLabel('1'), isNull);
  });

  test('zone/threshold/auto-mode edits send nothing', () async {
    await svc.refresh();
    final before = api.requests.length;
    svc.setAutoMode(true);
    svc.setThreshold('1', 50);
    svc.removeZone('1');
    expect(api.requests.length, before);
    expect(svc.notifications.first['title'], 'Not available yet');
  });

  test('clearNotifications hides server notifications it already got',
      () async {
    await svc.refresh();
    expect(svc.notifications, isNotEmpty);
    api.now = api.now.add(const Duration(seconds: 1));
    svc.clearNotifications();
    await svc.refresh();
    expect(svc.notifications, isEmpty);
  });

  group('refill_tank', () {
    test('body is right; ACK done shows "Refilling…" (P2 started)', () async {
      await svc.refresh();
      final labels = <String?>[];
      svc.addListener(() => labels.add(svc.refillStatus.label));
      expect(svc.refillStatus.label, isNull);

      await svc.refillTank(durationS: 120);

      final post = api.posts().single;
      expect(jsonDecode(post.body), {
        'device_id': 'rayyeport',
        'type': 'refill_tank',
        'args': {'duration_s': 120},
        'ttl_s': 120,
      });
      expect(labels, containsAllInOrder(['Sending…', 'Queued…']));
      expect(svc.refillStatus.label, 'Refilling…');
      expect(svc.refillStatus.busy, isTrue);
      expect(svc.refillStatus.warning, isFalse);
      expect(svc.notifications.first['title'], 'Refilling tank');
      expect(svc.notifications.first['isInfo'], isTrue);
      // Refilling is not watering.
      expect(svc.zones.every((z) => !z.pumpActive), isTrue);
    });

    test('duration is capped at 300 s', () async {
      await svc.refresh();
      await svc.refillTank(durationS: 900);
      expect((jsonDecode(api.posts().single.body) as Map)['args'],
          {'duration_s': 300});
    });

    test('ends when the Pi reports P2 off after the ACK, not before',
        () async {
      await svc.refresh();
      await svc.refillTank(durationS: 300);
      api.p2State = 'off';
      api.p2At = api.nowEpoch - 5; // stale report from before the ACK
      await svc.refresh();
      expect(svc.refillStatus.label, 'Refilling…');

      api.now = api.now.add(const Duration(seconds: 30));
      api.p2At = api.nowEpoch; // tank full / stopped
      await svc.refresh();
      expect(svc.refillStatus.label, isNull);
      expect(svc.refillStatus.busy, isFalse);
    });

    test('optimistic state times out after duration_s', () async {
      await svc.refresh();
      await svc.refillTank(durationS: 30);
      api.now = api.now.add(const Duration(seconds: 31));
      await svc.refresh();
      expect(svc.refillStatus.busy, isFalse);
    });

    test('P2 reported on counts as refilling', () async {
      api.p2State = 'on';
      api.p2At = api.nowEpoch;
      await svc.refresh();
      expect(svc.refillStatus.label, 'Refilling…');
    });

    test('rejected ACK is a warning, never "Refilling…"', () async {
      api.commandStatuses = ['delivered', 'rejected'];
      api.ackDetail = 'zone run active';
      await svc.refresh();
      await svc.refillTank();
      expect(svc.refillStatus.label, 'Rejected: zone run active');
      expect(svc.refillStatus.warning, isTrue);
      expect(svc.refillStatus.busy, isFalse);
      expect(svc.notifications.first['isWarning'], isTrue);
      expect(svc.notifications.first['body'], contains('zone run active'));
    });

    test('expired command is a warning', () async {
      api.commandStatuses = ['queued', 'expired'];
      await svc.refresh();
      await svc.refillTank();
      expect(svc.refillStatus.label, 'Pi did not pick it up');
      expect(svc.refillStatus.warning, isTrue);
    });

    test('cloud error on POST is a warning', () async {
      api.postStatus = 409;
      await svc.refresh();
      await svc.refillTank();
      expect(svc.refillStatus.warning, isTrue);
      expect(svc.refillStatus.label, isNotNull);
    });

    test('two quick taps queue only one command', () async {
      await svc.refresh();
      await Future.wait([svc.refillTank(), svc.refillTank()]);
      expect(api.posts(), hasLength(1));
    });

    test('stop_all done clears the optimistic refill', () async {
      await svc.refresh();
      await svc.refillTank(durationS: 300);
      api.commandStatuses = ['done'];
      await svc.stopAll();
      expect(svc.refillStatus.busy, isFalse);
    });
  });

  group('backend selection', () {
    test('default is the simulation', () {
      final s = IrrigationBackend.create();
      expect(s, isA<SimulatedIrrigationService>());
      s.dispose();
    });

    test('api selects ApiIrrigationService with the given base URL', () {
      final s = IrrigationBackend.create(
          backendName: 'api', baseUrl: 'http://127.0.0.1:8001');
      expect(s, isA<ApiIrrigationService>());
      s.dispose();
    });
  });
}
