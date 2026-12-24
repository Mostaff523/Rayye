import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:rayye/services/irrigation/api_irrigation_service.dart';
import 'package:rayye/services/irrigation/irrigation_backend.dart';
import 'package:rayye/services/irrigation/irrigation_service.dart';
import 'package:rayye/services/irrigation/simulated_irrigation_service.dart';

/// Fake alpha server: answers the routes ApiIrrigationService uses.
class _FakeApi {
  DateTime now = DateTime.utc(2026, 12, 1, 12);
  final requests = <http.Request>[];

  // Mutable server state.
  String sv3State = 'off';
  double? sv3At;
  bool sv3Enabled = true;
  int? fertLevel = 9;
  int fertAgeS = 10; // age of the fertigation row
  int readUpTo = 0; // alerts with id <= this are read on the server
  int readAllStatus = 200;
  List<Map<String, dynamic>> extraNotifications = [];
  int thresholdsStatus = 200;
  String thresholdsDetail = '';
  double low = 30;
  double high = 55;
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
          if (fertLevel != null)
            {
              'device_id': 'rayyeport',
              'sensor_id': 'tank-fert',
              'level_pct': fertLevel,
              'received_at': nowEpoch - fertAgeS
            },
          {
            'device_id': 'rayyeport',
            'sensor_id': 'tank-water',
            'level_pct': 63,
            'received_at': nowEpoch - 10
          },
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
          'enabled': sv3Enabled,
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
          'id': 7,
          'event_type': 'low_water_level',
          'severity': 'warning',
          'message': 'Water level 12%',
          'created_at': nowEpoch - 60,
          'read_at': readUpTo >= 7 ? nowEpoch : null,
        },
        ...extraNotifications,
      ]);
    }
    if (r.method == 'POST' && path == '/notifications/read-all') {
      if (readAllStatus != 200) {
        return http.Response('{"detail":"Not Found"}', readAllStatus);
      }
      readUpTo = (jsonDecode(r.body) as Map)['up_to_id'] as int;
      return ok({'read': 1, 'up_to_id': readUpTo});
    }
    if (path == '/zones/1/thresholds') {
      if (thresholdsStatus != 200) {
        return http.Response(
            jsonEncode({'detail': thresholdsDetail}), thresholdsStatus);
      }
      if (r.method == 'PUT') {
        final b = jsonDecode(r.body) as Map;
        low = (b['low'] as num).toDouble();
        high = (b['high'] as num).toDouble();
      }
      return ok({
        'zone_id': 1,
        'name': 'Field A',
        'low': low,
        'high': high,
        'effective': {'low': low, 'high': high},
        'source': 'zone',
        'updated_at': nowEpoch,
      });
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
    expect(svc.systemStatus.fertTankLevel, 9); // its own value
    expect(svc.systemStatus.totalIrrigationsToday, 3); // slow cycle on #0
    expect(svc.systemStatus.waterUsedTodayLiters, 12.5);
    expect(svc.zones[0].moistureHistory, [38.0, 40.0]); // oldest first
    expect(svc.actuators.map((a) => a.id), ['SV3', 'P1', 'P2']);
    expect(svc.actuators[0].isOn, isFalse);
    expect(svc.actuators[1].isOn, isNull); // never reported
    expect(svc.notifications.single['title'], 'Low water level');
    expect(svc.notifications.single['isWarning'], isTrue);
  });

  test('no tank-fert row = no reading (null), not 0', () async {
    api.fertLevel = null;
    await svc.refresh();
    expect(svc.systemStatus.waterTankLevel, 63);
    expect(svc.systemStatus.fertTankLevel, isNull);
    expect(svc.systemStatus.fertTankAge, isNull);
  });

  test('an old tank row keeps its level and reports its age', () async {
    api.fertAgeS = 14 * 60;
    await svc.refresh();
    expect(svc.systemStatus.fertTankLevel, 9);
    expect(svc.systemStatus.fertTankAge, const Duration(minutes: 14));
    expect(svc.systemStatus.waterTankLevel, 63);
    expect(svc.systemStatus.waterTankAge, const Duration(seconds: 10));
  });

  test('tank ages grow while the cloud is unreachable', () async {
    await svc.refresh();
    api.fail401Times = 100;
    api.now = api.now.add(const Duration(days: 2));
    await svc.refresh();
    expect(svc.lastError, isNotNull);
    expect(svc.systemStatus.waterTankLevel, 63);
    expect(svc.systemStatus.fertTankLevel, 9);
    expect(svc.systemStatus.waterTankAge,
        const Duration(days: 2, seconds: 10));
  });

  test('a later reply without a tank keeps its last known level', () async {
    await svc.refresh();
    api.fertLevel = null;
    api.now = api.now.add(const Duration(minutes: 3));
    await svc.refresh();
    expect(svc.systemStatus.fertTankLevel, 9);
    expect(svc.systemStatus.fertTankAge,
        const Duration(minutes: 3, seconds: 10));
  });

  test('a tank stamp ahead of the phone clock is 0 s old', () async {
    api.fertAgeS = -30;
    await svc.refresh();
    expect(svc.systemStatus.fertTankAge, Duration.zero);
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

  group('alerts', () {
    test('rows carry their id; cleared (read) rows are not listed', () async {
      api.extraNotifications = [
        {
          'id': 9,
          'event_type': 'actuator_failure',
          'severity': 'critical',
          'message': 'lockout: no flow',
          'created_at': api.nowEpoch - 30,
          'read_at': null,
        },
        {
          'id': 8,
          'event_type': 'device_timeout',
          'severity': 'high',
          'message': 'old',
          'created_at': api.nowEpoch - 90,
          'read_at': api.nowEpoch - 10,
        },
      ];
      await svc.refresh();
      expect(svc.notifications.map((n) => n['id']), [7, 9].reversed.toList());
      expect(svc.notifications.first['title'], 'Actuator failure');
      expect(svc.notifications.first['isWarning'], isTrue);
    });

    test('Clear hides at once and marks the shown alerts read (up_to_id)',
        () async {
      api.extraNotifications = [
        {
          'id': 9,
          'event_type': 'actuator_failure',
          'severity': 'critical',
          'message': 'lockout: no flow',
          'created_at': api.nowEpoch - 30,
          'read_at': null,
        },
      ];
      await svc.refresh();
      expect(svc.notifications, hasLength(2));
      api.now = api.now.add(const Duration(seconds: 1));
      svc.clearNotifications();
      expect(svc.notifications, isEmpty);
      await Future<void>.delayed(const Duration(milliseconds: 20));
      final post = api.posts().singleWhere(
          (r) => r.url.path == '/notifications/read-all');
      expect(jsonDecode(post.body), {'up_to_id': 9});
    });

    test('a failed server clear leaves a warning', () async {
      api.readAllStatus = 404;
      await svc.refresh();
      svc.clearNotifications();
      await Future<void>.delayed(const Duration(milliseconds: 20));
      final n = svc.notifications.single;
      expect(n['title'], 'Alerts not cleared on the server');
      expect(n['isWarning'], isTrue);
    });

    test('Clear with only local entries sends nothing', () async {
      svc.clearNotifications();
      await Future<void>.delayed(const Duration(milliseconds: 20));
      expect(api.posts(), isEmpty);
    });
  });

  group('thresholds', () {
    test('load reads GET /zones/{id}/thresholds', () async {
      final r = await svc.loadThresholds('1');
      expect(r.error, isNull);
      expect(r.value!.low, 30);
      expect(r.value!.high, 55);
      expect(r.value!.name, 'Field A');
      expect(api.requests.last.url.path, '/zones/1/thresholds');
    });

    test('save sends PUT {low, high} and updates the zone threshold',
        () async {
      await svc.refresh();
      final r = await svc.saveThresholds('1', 25, 60);
      expect(r.error, isNull);
      final put = api.requests.lastWhere((r) => r.method == 'PUT');
      expect(put.url.path, '/zones/1/thresholds');
      expect(jsonDecode(put.body), {'low': 25.0, 'high': 60.0});
      expect(put.headers['Authorization'], 'Bearer id-token-1');
      expect(r.value!.high, 60);
      expect(svc.zones[0].threshold, 25);
      expect(svc.notifications.first['title'], 'Thresholds saved');
    });

    test('a gap below 5 % is refused without a request', () async {
      final r = await svc.saveThresholds('1', 40, 43);
      expect(r.error, contains('5 %'));
      expect(api.requests.where((r) => r.method == 'PUT'), isEmpty);
      expect((await svc.saveThresholds('1', -1, 50)).error, isNotNull);
      expect((await svc.saveThresholds('1', 50, 101)).error, isNotNull);
    });

    test('server refusals come back as the error text, nothing throws',
        () async {
      api.thresholdsStatus = 409;
      api.thresholdsDetail = 'Zone 1 uses the thresholds of plant 2';
      final r = await svc.saveThresholds('1', 25, 60);
      expect(r.value, isNull);
      expect(r.error, 'Zone 1 uses the thresholds of plant 2');
      expect((await svc.loadThresholds('1')).error, isNotNull);
    });

    test('an older server without the route reports an error', () async {
      api.thresholdsStatus = 404;
      api.thresholdsDetail = 'Not Found';
      expect((await svc.loadThresholds('1')).error, 'Not Found');
    });
  });

  group('stop_all', () {
    Map<String, dynamic> lastBody() =>
        jsonDecode(api.posts().last.body) as Map<String, dynamic>;

    test('done: stopStatus is a success, body is stop_all', () async {
      await svc.refresh();
      api.commandStatuses = ['done'];
      expect(svc.stopStatus.label, isNull);
      final labels = <String?>[];
      svc.addListener(() => labels.add(svc.stopStatus.label));

      await svc.stopAll();

      expect(lastBody()['type'], 'stop_all');
      expect(labels.first, 'Stopping…');
      expect(svc.stopStatus.label, startsWith('Stopped'));
      expect(svc.stopStatus.warning, isFalse);
      expect(svc.stopStatus.busy, isFalse);
    });

    test('rejected / failed show the Pi\'s reason as a warning', () async {
      await svc.refresh();
      api.commandStatuses = ['rejected'];
      api.ackDetail = 'busy';
      await svc.stopAll();
      expect(svc.stopStatus.label, 'Stop rejected: busy');
      expect(svc.stopStatus.warning, isTrue);

      api.commandStatuses = ['failed'];
      api.ackDetail = 'control loop busy';
      await svc.stopAll();
      expect(svc.stopStatus.label, 'Stop failed: control loop busy');
      expect(svc.stopStatus.warning, isTrue);
    });

    test('expired and cloud errors are warnings', () async {
      await svc.refresh();
      api.commandStatuses = ['queued', 'expired'];
      await svc.stopAll();
      expect(svc.stopStatus.label, startsWith('Stop expired'));
      expect(svc.stopStatus.warning, isTrue);

      api.postStatus = 409;
      await svc.stopAll();
      expect(svc.stopStatus.label, startsWith('Stop failed'));
      expect(svc.stopStatus.warning, isTrue);
    });

    test('the result is shown for 20 s only', () async {
      await svc.refresh();
      api.commandStatuses = ['done'];
      await svc.stopAll();
      expect(svc.stopStatus.label, isNotNull);
      api.now = api.now.add(const Duration(seconds: 21));
      expect(svc.stopStatus.label, isNull);
    });

    test('stop_all ends "Refilling…" and a stale P2 "on" does not bring it back',
        () async {
      api.p2State = 'on';
      api.p2At = api.nowEpoch - 10;
      await svc.refresh();
      expect(svc.refillStatus.running, isTrue);
      expect(svc.refillStatus.label, 'Refilling…');

      api.commandStatuses = ['done'];
      await svc.stopAll();
      // The registry still has the old "on" (reported before the stop).
      await svc.refresh();
      expect(svc.refillStatus.label, isNull);
      expect(svc.refillStatus.running, isFalse);

      // The Pi reports P2 off; later a newer "on" (a new refill) counts.
      api.now = api.now.add(const Duration(seconds: 10));
      api.p2State = 'on';
      api.p2At = api.nowEpoch;
      await svc.refresh();
      expect(svc.refillStatus.label, 'Refilling…');
    });

    test('rejected stop leaves the refill running', () async {
      api.p2State = 'on';
      api.p2At = api.nowEpoch - 10;
      await svc.refresh();
      api.commandStatuses = ['rejected'];
      await svc.stopAll();
      expect(svc.refillStatus.label, 'Refilling…');
    });
  });

  group('Watering… label and its stop path', () {
    test('label is "Watering…" only after ACK done or a valve reported on',
        () async {
      await svc.refresh();
      expect(svc.zoneStatusLabel('1'), isNull);
      await svc.waterZone('1');
      expect(svc.zoneStatusLabel('1'), 'Watering…');
      expect(svc.zoneStatusLabel('2'), isNull);
    });

    test('tapping the pump of a watering zone sends stop_all', () async {
      await svc.refresh();
      await svc.waterZone('1');
      expect(svc.zones[0].pumpActive, isTrue);
      api.commandStatuses = ['done'];
      svc.togglePump('1');
      await Future<void>.delayed(const Duration(milliseconds: 50));
      expect((jsonDecode(api.posts().last.body) as Map)['type'], 'stop_all');
      expect(svc.zoneStatusLabel('1'), isNull);
    });

    test('every zone shows "Stopping…" while stop_all is in flight', () async {
      await svc.refresh();
      await svc.waterZone('1');
      final labels = <String?>[];
      svc.addListener(() => labels.add(svc.zoneStatusLabel('1')));
      api.commandStatuses = ['queued', 'done'];
      await svc.stopAll();
      expect(labels.first, 'Stopping…');
      expect(labels.last, isNull);
    });

    test('a stale valve "on" report does not revive "Watering…" after a stop',
        () async {
      await svc.refresh();
      await svc.waterZone('1');
      api.sv3State = 'on';
      api.sv3At = api.nowEpoch - 3; // reported before the stop
      api.commandStatuses = ['done'];
      await svc.stopAll();
      await svc.refresh();
      expect(svc.zones[0].pumpActive, isFalse);
      expect(svc.zoneStatusLabel('1'), isNull);

      // A newer "on" (someone started another run) counts again.
      api.now = api.now.add(const Duration(seconds: 10));
      api.sv3At = api.nowEpoch;
      await svc.refresh();
      expect(svc.zoneStatusLabel('1'), 'Watering…');
    });

    test('a stop the Pi rejects leaves "Watering…" on', () async {
      await svc.refresh();
      await svc.waterZone('1');
      api.commandStatuses = ['rejected'];
      await svc.stopAll();
      expect(svc.zoneStatusLabel('1'), 'Watering…');
      expect(svc.stopStatus.warning, isTrue);
    });

    test('a failed start never shows "Watering…" (failed ACK)', () async {
      api.commandStatuses = ['failed'];
      api.ackDetail = 'control loop busy';
      await svc.refresh();
      await svc.waterZone('1');
      expect(svc.zoneStatusLabel('1'), 'Failed: control loop busy');
      expect(svc.zones[0].pumpActive, isFalse);
    });
  });

  group('set_actuator', () {
    Map<String, dynamic> lastBody() =>
        jsonDecode(api.posts().last.body) as Map<String, dynamic>;

    test('body is right; ACK done shows "Running…"', () async {
      await svc.refresh();
      final labels = <String?>[];
      svc.addListener(() => labels.add(svc.actuatorStatus('SV3').label));
      expect(svc.actuatorStatus('SV3').label, isNull);

      await svc.setActuator('SV3', durationS: 30);

      expect(lastBody(), {
        'device_id': 'rayyeport',
        'type': 'set_actuator',
        'args': {'actuator': 'SV3', 'on': true, 'duration_s': 30},
        'ttl_s': 120,
      });
      expect(labels, containsAllInOrder(['Sending…', 'Queued…']));
      expect(svc.actuatorStatus('SV3').label, 'Running…');
      expect(svc.actuatorStatus('SV3').busy, isTrue);
      expect(svc.actuatorStatus('SV3').warning, isFalse);
      expect(svc.actuatorStatus('SV1').label, isNull); // others unaffected
    });

    test('only SV1-SV4 and P2 are ever sent (P1, unknown are not)',
        () async {
      expect(IrrigationService.manualActuators, ['SV1', 'SV2', 'SV3', 'SV4', 'P2']);
      await svc.refresh();
      for (final id in ['P1', 'XX']) {
        await svc.setActuator(id);
      }
      expect(api.posts(), isEmpty);
      for (final id in IrrigationService.manualActuators) {
        await svc.setActuator(id, durationS: 15);
        api.now = api.now.add(const Duration(seconds: 20));
        await svc.refresh();
      }
      final sent = [
        for (final r in api.posts())
          ((jsonDecode(r.body) as Map)['args'] as Map)['actuator']
      ];
      expect(sent, IrrigationService.manualActuators);
    });

    test('duration is clamped to 1..600 s', () async {
      await svc.refresh();
      await svc.setActuator('SV3', durationS: 9999);
      expect((lastBody()['args'] as Map)['duration_s'], 600);
      api.commandStatuses = ['done'];
      await svc.setActuator('SV4', durationS: 0);
      expect((lastBody()['args'] as Map)['duration_s'], 1);
    });

    test('ends when the Pi reports it off after the ACK, not before',
        () async {
      await svc.refresh();
      await svc.setActuator('SV3', durationS: 300);
      api.sv3State = 'off';
      api.sv3At = api.nowEpoch - 5; // stale
      await svc.refresh();
      expect(svc.actuatorStatus('SV3').label, 'Running…');

      api.now = api.now.add(const Duration(seconds: 20));
      api.sv3At = api.nowEpoch;
      await svc.refresh();
      expect(svc.actuatorStatus('SV3').label, isNull);
      expect(svc.actuatorStatus('SV3').busy, isFalse);
    });

    test('optimistic state times out after duration_s', () async {
      await svc.refresh();
      await svc.setActuator('SV3', durationS: 15);
      api.now = api.now.add(const Duration(seconds: 16));
      await svc.refresh();
      expect(svc.actuatorStatus('SV3').busy, isFalse);
    });

    test('rejected / failed / expired are warnings, never "Running…"',
        () async {
      await svc.refresh();
      api.commandStatuses = ['rejected'];
      api.ackDetail = 'SV1 and SV2 never together';
      await svc.setActuator('SV3');
      var s = svc.actuatorStatus('SV3');
      expect(s.label, 'Rejected: SV1 and SV2 never together');
      expect(s.warning, isTrue);
      expect(s.busy, isFalse);
      expect(svc.notifications.first['isWarning'], isTrue);

      api.commandStatuses = ['failed'];
      api.ackDetail = 'edge error';
      await svc.setActuator('SV3');
      s = svc.actuatorStatus('SV3');
      expect(s.label, 'Failed: edge error');
      expect(s.warning, isTrue);

      api.commandStatuses = ['queued', 'expired'];
      await svc.setActuator('SV3');
      s = svc.actuatorStatus('SV3');
      expect(s.label, 'Pi did not pick it up');
      expect(s.warning, isTrue);
    });

    test('cloud error on POST is a warning', () async {
      api.postStatus = 409;
      await svc.refresh();
      await svc.setActuator('SV3');
      expect(svc.actuatorStatus('SV3').warning, isTrue);
      expect(svc.actuatorStatus('SV3').label, isNotNull);
    });

    test('a disabled actuator sends nothing', () async {
      api.sv3Enabled = false;
      await svc.refresh();
      await svc.setActuator('SV3');
      expect(api.posts(), isEmpty);
      expect(svc.actuatorStatus('SV3').label, 'Disabled in the system');
      expect(svc.actuatorStatus('SV3').warning, isTrue);
    });

    test('two quick taps queue only one command', () async {
      await svc.refresh();
      await Future.wait([svc.setActuator('SV3'), svc.setActuator('SV3')]);
      expect(api.posts(), hasLength(1));
    });

    test('reported on counts as running; stop_all done clears it', () async {
      api.sv3State = 'on';
      api.sv3At = api.nowEpoch - 5;
      await svc.refresh();
      expect(svc.actuatorStatus('SV3').label, 'Running…');
      api.commandStatuses = ['done'];
      await svc.stopAll();
      await svc.refresh(); // stale "on" is ignored after the stop
      expect(svc.actuatorStatus('SV3').label, isNull);
    });
  });

  group('manual Stop', () {
    Map<String, dynamic> lastBody() =>
        jsonDecode(api.posts().last.body) as Map<String, dynamic>;

    test('own run: shows the time left; Stop sends one set_actuator off',
        () async {
      await svc.refresh();
      await svc.setActuator('SV3', durationS: 60);
      var run = svc.actuatorRun('SV3');
      expect(run.running, isTrue);
      expect(run.stopsOnlyThis, isTrue);
      expect(run.remaining, const Duration(seconds: 60));
      api.now = api.now.add(const Duration(seconds: 20));
      expect(svc.actuatorRun('SV3').remaining, const Duration(seconds: 40));

      final before = api.posts().length;
      await svc.stopActuator('SV3');
      expect(api.posts().length, before + 1);
      expect(lastBody()['type'], 'set_actuator');
      expect(lastBody()['args'], {'actuator': 'SV3', 'on': false});
      expect(svc.actuatorRun('SV3').running, isFalse);
      expect(svc.actuatorStatus('SV3').label, isNull);
    });

    test('a stale "on" report in the 60 s after a stop is not "Running"',
        () async {
      await svc.refresh();
      await svc.setActuator('SV3', durationS: 60);
      api.now = api.now.add(const Duration(seconds: 5));
      api.sv3State = 'on';
      api.sv3At = api.nowEpoch - 1; // reported before the stop
      await svc.stopActuator('SV3');
      api.now = api.now.add(const Duration(seconds: 10));
      await svc.refresh();
      expect(svc.actuatorRun('SV3').running, isFalse);
      expect(svc.actuatorStatus('SV3').label, isNull);

      // A report NEWER than the stop ACK is real: the output is on again.
      api.now = api.now.add(const Duration(seconds: 5));
      api.sv3At = api.nowEpoch;
      await svc.refresh();
      expect(svc.actuatorRun('SV3').running, isTrue);
    });

    test('after the 60 s window a real "on" report shows again', () async {
      await svc.refresh();
      await svc.setActuator('SV3', durationS: 60);
      await svc.stopActuator('SV3');
      api.now = api.now.add(const Duration(seconds: 61));
      api.sv3State = 'on';
      api.sv3At = api.nowEpoch - 100; // old, but the window is over
      await svc.refresh();
      expect(svc.actuatorRun('SV3').running, isTrue);
    });

    test('started elsewhere (Pi reports on): time unknown, Stop = stop_all',
        () async {
      api.sv3State = 'on';
      api.sv3At = api.nowEpoch - 5;
      await svc.refresh();
      final run = svc.actuatorRun('SV3');
      expect(run.running, isTrue);
      expect(run.remaining, isNull);
      expect(run.stopsOnlyThis, isFalse);

      api.commandStatuses = ['done'];
      await svc.stopActuator('SV3');
      expect(api.posts(), hasLength(1));
      expect(lastBody()['type'], 'stop_all');
      await svc.refresh(); // the stale "on" is ignored
      expect(svc.actuatorRun('SV3').running, isFalse);
    });

    test('idle: Stop sends nothing', () async {
      await svc.refresh();
      await svc.stopActuator('SV3');
      await svc.stopActuator('P1');
      expect(api.posts(), isEmpty);
    });

    test('two quick taps send one command', () async {
      await svc.refresh();
      await svc.setActuator('SV3', durationS: 60);
      final before = api.posts().length;
      await Future.wait([svc.stopActuator('SV3'), svc.stopActuator('SV3')]);
      expect(api.posts().length, before + 1);
    });

    test('rejected: still running, reason shown as a warning', () async {
      await svc.refresh();
      await svc.setActuator('SV3', durationS: 60);
      api.commandStatuses = ['rejected'];
      api.ackDetail = 'SV3 belongs to the active run; use stop_all';
      await svc.stopActuator('SV3');
      expect(svc.actuatorRun('SV3').running, isTrue);
      final s = svc.actuatorStatus('SV3');
      expect(s.warning, isTrue);
      expect(s.label, 'Stop rejected: SV3 belongs to the active run; use stop_all');
    });

    test('Stop on an unknown or P1 id never sends', () async {
      await svc.refresh();
      for (final id in ['P1', 'XX']) {
        expect(svc.actuatorRun(id).running, isFalse);
        await svc.stopActuator(id);
      }
      expect(api.posts(), isEmpty);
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
