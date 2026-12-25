import 'dart:async';
import 'dart:convert';

import 'package:firebase_auth/firebase_auth.dart';
import 'package:http/http.dart' as http;

import '../../models/actuator.dart';
import '../../models/plant_zone.dart';
import '../../models/sensor_reading.dart';
import '../../models/weather_forecast.dart';
import '../../models/zone_advice.dart';
import '../../models/refill_levels.dart';
import '../../models/zone_thresholds.dart';
import 'irrigation_service.dart';

/// Returns the user's Firebase ID token, or `null` when nobody is signed in.
/// [forceRefresh] is set on the one retry after a 401.
typedef IdTokenProvider = Future<String?> Function({bool forceRefresh});

/// Default [IdTokenProvider]: the signed-in Firebase user's ID token.
/// The SDK caches it and renews it shortly before it expires (~1 h).
Future<String?> firebaseIdToken({bool forceRefresh = false}) async {
  try {
    return await FirebaseAuth.instance.currentUser
        ?.getIdToken(forceRefresh);
  } catch (_) {
    return null; // Firebase not initialised yet, or the user just signed out.
  }
}

/// A non-2xx answer, a missing token or an unreachable server.
class ApiException implements Exception {
  final int? statusCode;
  final String message;
  const ApiException(this.message, {this.statusCode});

  @override
  String toString() => 'ApiException($statusCode): $message';
}

/// [IrrigationService] backed by the Rayye cloud API v0.4
/// (`docs/ARCHITECTURE.md`, "Cloud API v0.4").
///
/// * Every request carries `Authorization: Bearer <Firebase ID token>`.
/// * Reads: `/dashboard` (zones, moisture, tank), `/actuators`, `/devices`,
///   `/notifications`, plus `/zones/{id}/telemetry` and `/reports/summary`
///   on a slower cycle.
/// * Writes: only `POST /commands` with `water_zone`, `stop_all`,
///   `refill_tank` or `set_actuator` (timed "on", SV1-SV4 / P2 only). The cloud never switches anything; the Pi decides and
///   says so in its ACK.
/// * ACK meaning: `done` for `water_zone` = the run **started** (not
///   finished) - the zone shows "Watering…" until the Pi reports the zone
///   valve off, the run time is up, or a `stop_all` is ACKed. `rejected` /
///   `failed` / `expired` are shown as a warning, never as watering.
/// * `refill_tank` (P2, 1-300 s) works the same way: ACK `done` = P2
///   **started** ("Refilling…" until P2 is reported off after the ACK, the
///   time is up, or a `stop_all` is ACKed).
///
/// Also: `GET/PUT /zones/{id}/thresholds` (alpha.6; they switch nothing, the
/// Pi reads them) and `POST /notifications/read-all` ("clear" = mark read).
///
/// Not supported from the app yet (shown as an info notification, nothing is
/// sent): add/remove zone, auto mode - the Pi owns those rules.
class ApiIrrigationService extends IrrigationService {
  ApiIrrigationService({
    required String baseUrl,
    String deviceId = 'rayyeport',
    IdTokenProvider tokenProvider = firebaseIdToken,
    http.Client? client,
    this.manualRunSeconds = 60,
    this.pollInterval = const Duration(seconds: 5),
    this.commandPollInterval = const Duration(seconds: 2),
    this.requestTimeout = const Duration(seconds: 10),
    DateTime Function()? clock,
  })  : _base = baseUrl.replaceFirst(RegExp(r'/+$'), ''),
        _deviceId = deviceId,
        _tokenProvider = tokenProvider,
        _client = client ?? http.Client(),
        _ownsClient = client == null,
        _clock = clock ?? DateTime.now;

  /// Length of a manual `water_zone` run (cloud accepts 1-600 s).
  final int manualRunSeconds;
  @override
  int get zoneRunSeconds => manualRunSeconds;
  final Duration pollInterval;
  final Duration commandPollInterval;
  final Duration requestTimeout;

  /// The Pi counts as connected if its last heartbeat is this recent.
  static const Duration piOnlineWithin = Duration(seconds: 90);

  /// How often (in refresh cycles) the slower data is fetched.
  static const int _slowEvery = 6;

  final String _base;
  final String _deviceId;
  final IdTokenProvider _tokenProvider;
  final http.Client _client;
  final bool _ownsClient;
  final DateTime Function() _clock;

  Timer? _timer;
  bool _disposed = false;
  bool _refreshing = false;
  int _cycle = 0;

  // ── Data shown by the screens ────────────────────────────────────────────
  SystemStatus _status = const SystemStatus(
    connected: false,
    waterTankLevel: null,
    totalIrrigationsToday: 0,
    waterUsedTodayLiters: 0,
  );
  List<PlantZone> _zones = [];
  List<ActuatorState> _actuators = [];
  List<Map<String, dynamic>> _serverNotifications = [];
  final List<Map<String, dynamic>> _localNotifications = [];
  bool _autoMode = false;
  String? _error;
  final Map<String, List<double>> _history = {};
  final Map<String, DateTime> _lastIrrigated = {};

  // ── Command bookkeeping ──────────────────────────────────────────────────
  /// zoneId -> label while its water_zone command is in flight.
  final Map<String, String> _inFlight = {};

  /// Zones whose last run started by this app draws from the fert tank.
  final Set<String> _fertRuns = {};
  bool _stopping = false;

  /// zoneId -> when the commanded run ends (set on a `done` ACK) and when the
  /// ACK came in (to tell a stale "off" report from the run ending).
  final Map<String, DateTime> _runUntil = {};
  final Map<String, DateTime> _ackedAt = {};

  /// zoneId -> (message, shown until) after a rejected/failed command.
  final Map<String, ({String text, DateTime until})> _problems = {};

  /// Manual refill (`refill_tank`): label while in flight, when the refill
  /// ends (set on a `done` ACK) / when it was ACKed, and the last problem.
  String? _refillSending;
  DateTime? _refillUntil;
  DateTime? _refillAckedAt;
  ({String text, DateTime until})? _refillProblem;

  /// When the last `stop_all` was ACKed `done`. For [_staleAfterStop] after
  /// that, an "on" report older than the ACK is stale (the Pi has not yet
  /// uploaded the "off" that followed) and is ignored.
  DateTime? _stopAckedAt;
  static const Duration _staleAfterStop = Duration(seconds: 60);

  /// Last `stop_all` outcome (shown 20 s) - see [stopStatus].
  ({String text, bool warning, DateTime until})? _stopResult;

  /// Manual `set_actuator` bookkeeping, per actuator id.
  final Map<String, String> _manualSending = {};
  final Map<String, DateTime> _manualUntil = {};
  final Map<String, DateTime> _manualAckedAt = {};
  final Map<String, ({String text, DateTime until})> _manualProblems = {};

  /// Per-output Stop (`set_actuator` off): ids with a stop in flight, when
  /// each was last ACKed `done` (an "on" report not newer than that is stale
  /// for [_staleAfterStop]), and the last failed stop.
  final Set<String> _stoppingOne = {};
  final Map<String, DateTime> _offAckedAt = {};
  final Map<String, ({String text, DateTime until})> _stopProblems = {};

  @override
  bool get autoMode => _autoMode;
  @override
  SystemStatus get systemStatus => SystemStatus(
        connected: _status.connected,
        // Aged on every read, so the age also grows while the cloud is
        // unreachable.
        waterTankLevel: _water?.pct,
        fertTankLevel: _fert?.pct,
        waterTankAge: _ageOf(_water),
        fertTankAge: _ageOf(_fert),
        totalIrrigationsToday: _status.totalIrrigationsToday,
        waterUsedTodayLiters: _status.waterUsedTodayLiters,
      );

  /// Last known tank rows from `/dashboard`: level and `received_at`. For a Pi
  /// upload that is the Pi's clock when it queued the value, not when the
  /// sensor measured it (up to about a minute earlier).
  ({double pct, DateTime at})? _water;
  ({double pct, DateTime at})? _fert;

  /// Never negative (the phone and Pi clocks differ a little).
  Duration? _ageOf(({double pct, DateTime at})? r) {
    if (r == null) return null;
    final d = _clock().difference(r.at);
    return d.isNegative ? Duration.zero : d;
  }
  @override
  List<PlantZone> get zones => List.unmodifiable(_zones);
  @override
  List<ActuatorState> get actuators => List.unmodifiable(_actuators);
  @override
  String? get lastError => _error;

  @override
  List<Map<String, dynamic>> get notifications {
    final all = [..._localNotifications, ..._serverNotifications]
      ..sort((a, b) => (b['time'] as DateTime).compareTo(a['time'] as DateTime));
    return List.unmodifiable(all.take(50));
  }

  // ── Lifecycle ────────────────────────────────────────────────────────────

  /// Starts polling (first refresh immediately). Safe to call once.
  void start() {
    if (_timer != null || _disposed) return;
    unawaited(refresh());
    _timer = Timer.periodic(pollInterval, (_) => unawaited(refresh()));
  }

  @override
  void dispose() {
    _disposed = true;
    _timer?.cancel();
    if (_ownsClient) _client.close();
    super.dispose();
  }

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  // ── HTTP ─────────────────────────────────────────────────────────────────

  Future<dynamic> _request(String method, String path,
      {Map<String, dynamic>? body}) async {
    var forceRefresh = false;
    for (var attempt = 0; attempt < 2; attempt++) {
      final token = await _tokenProvider(forceRefresh: forceRefresh);
      if (token == null || token.isEmpty) {
        throw const ApiException('Not signed in', statusCode: 401);
      }
      final req = http.Request(method, Uri.parse('$_base$path'))
        ..headers['Authorization'] = 'Bearer $token'
        ..headers['Accept'] = 'application/json';
      if (body != null) {
        req.headers['Content-Type'] = 'application/json';
        req.body = jsonEncode(body);
      }
      final http.Response res;
      try {
        res = await http.Response.fromStream(
            await _client.send(req).timeout(requestTimeout));
      } on TimeoutException {
        throw const ApiException('Server did not answer in time');
      } catch (_) {
        throw const ApiException('Cannot reach the server');
      }
      // An expired/rejected ID token: ask Firebase for a fresh one, once.
      if (res.statusCode == 401 && attempt == 0) {
        forceRefresh = true;
        continue;
      }
      if (res.statusCode < 200 || res.statusCode >= 300) {
        throw ApiException(_errorText(res), statusCode: res.statusCode);
      }
      return res.body.isEmpty ? null : jsonDecode(res.body);
    }
    throw const ApiException('Sign-in expired', statusCode: 401);
  }

  String _errorText(http.Response res) {
    if (res.statusCode == 401) return 'Sign-in expired - sign in again';
    if (res.statusCode == 403) {
      return 'This account is not allowed to use the system';
    }
    try {
      final detail = (jsonDecode(res.body) as Map)['detail'];
      if (detail is String) return detail;
      if (detail != null) return detail.toString();
    } catch (_) {}
    return 'Server error ${res.statusCode}';
  }

  Future<dynamic> _get(String path) => _request('GET', path);

  // ── Reading ──────────────────────────────────────────────────────────────

  /// One poll cycle. Public so tests (and pull-to-refresh) can call it.
  Future<void> refresh() async {
    if (_refreshing || _disposed) return;
    _refreshing = true;
    try {
      final results = await Future.wait([
        _get('/dashboard'),
        _get('/actuators'),
        _get('/devices'),
        _get('/notifications'),
      ]);
      final dashboard = results[0] as Map<String, dynamic>;
      _actuators = (results[1] as List)
          .map((a) => ActuatorState.fromJson(a as Map<String, dynamic>))
          .toList();
      _applyRunEnded();
      _applyRefillEnded();
      _applyManualEnded();
      _applyDevices(results[2] as List);
      _serverNotifications = _parseNotifications(results[3] as List);
      _applyDashboard(dashboard);
      _error = null;
      if (_cycle % _slowEvery == 0) await _refreshSlow();
      _cycle++;
    } on ApiException catch (e) {
      _error = e.message;
      _status = _withConnected(false);
    } catch (e) {
      _error = 'Unexpected reply from the server';
      _status = _withConnected(false);
    } finally {
      _refreshing = false;
    }
    _notify();
  }

  /// Slower data; failures here never flag the connection as broken.
  Future<void> _refreshSlow() async {
    try {
      final summary = await _get('/reports/summary?period=day')
          as Map<String, dynamic>;
      _status = SystemStatus(
        connected: _status.connected,
        waterTankLevel: null, // see systemStatus
        totalIrrigationsToday: (summary['watering_sessions'] as num).toInt(),
        waterUsedTodayLiters: (summary['estimated_liters'] as num).toDouble(),
      );
    } catch (_) {}
    for (final z in _zones) {
      try {
        final rows = await _get('/zones/${z.id}/telemetry?limit=20') as List;
        final values = [
          for (final r in rows.reversed)
            if ((r as Map)['moisture'] is num)
              (r['moisture'] as num).toDouble()
        ];
        if (values.isNotEmpty) _history[z.id] = values;
      } catch (_) {}
    }
    _zones = [for (final z in _zones) _decorate(z)];
  }

  void _applyDevices(List devices) {
    final pi = devices.cast<Map>().firstWhere((d) => d['id'] == _deviceId,
        orElse: () => const {});
    final seen = pi['last_seen'];
    final online = seen is num &&
        _clock().difference(
                DateTime.fromMillisecondsSinceEpoch((seen * 1000).round())) <=
            piOnlineWithin;
    _status = _withConnected(online);
  }

  SystemStatus _withConnected(bool connected) => SystemStatus(
        connected: connected,
        waterTankLevel: null, // see systemStatus
        totalIrrigationsToday: _status.totalIrrigationsToday,
        waterUsedTodayLiters: _status.waterUsedTodayLiters,
      );

  void _applyDashboard(Map<String, dynamic> d) {
    ({double pct, DateTime at})? water;
    ({double pct, DateTime at})? fert;
    for (final l in (d['water_levels'] as List? ?? const [])) {
      if (l is! Map || l['level_pct'] is! num) continue;
      final at = _fromEpoch(l['received_at']);
      if (at == null) continue; // unknown age
      final row = (pct: (l['level_pct'] as num).toDouble(), at: at);
      // The server sends one row per device and sensor: keep the newest.
      if (l['sensor_id'] == 'tank-water' &&
          (water == null || at.isAfter(water.at))) {
        water = row;
      }
      if (l['sensor_id'] == 'tank-fert' &&
          (fert == null || at.isAfter(fert.at))) {
        fert = row;
      }
    }
    // A reply without a tank does not erase its last known level.
    _water = water ?? _water;
    _fert = fert ?? _fert;

    final rows = (d['zones'] as List? ?? const []).cast<Map>();
    _autoMode = rows.any((z) => z['mode'] == 'auto');
    _zones = [
      for (final z in rows)
        _decorate(PlantZone(
          id: '${z['id']}',
          name: (z['name'] as String?) ?? 'Zone ${z['id']}',
          plantType: '—',
          soilType: '—',
          sensorType: 'Soil sensor',
          icon: '🌱',
          // null = no fresh reading: say so, never show an old value.
          moisture: (z['moisture'] as num?)?.toDouble() ?? 0,
          hasReading: z['moisture'] is num,
          threshold: _lowThreshold(z),
        )),
    ];
  }

  double _lowThreshold(Map z) {
    final eff = z['effective_thresholds'];
    if (eff is List && eff.isNotEmpty && eff[0] is num) {
      return (eff[0] as num).toDouble();
    }
    return (z['low'] as num?)?.toDouble() ?? 30;
  }

  /// Adds the live bits (watering state, history, last run) to a zone.
  PlantZone _decorate(PlantZone z) => z.copyWith(
        pumpActive: _isWatering(z.id),
        moistureHistory: _history[z.id] ?? z.moistureHistory,
        lastIrrigated: _lastIrrigated[z.id],
      );

  /// "Clear all" hides what the server already sent (it has no delete).
  DateTime? _clearedAt;

  /// Only alerts nobody has cleared (`read_at == null`; "clear" = mark read).
  List<Map<String, dynamic>> _parseNotifications(List rows) => [
        for (final r in rows.cast<Map>())
          if (r['read_at'] == null &&
              (_clearedAt == null ||
                  (((r['created_at'] as num?) ?? 0) * 1000).round() >
                      _clearedAt!.millisecondsSinceEpoch))
          {
            'id': r['id'],
            'title': _humanise(r['event_type'] as String? ?? 'notice'),
            'body': (r['message'] as String?) ?? '',
            'time': DateTime.fromMillisecondsSinceEpoch(
                (((r['created_at'] as num?) ?? 0) * 1000).round()),
            'isWarning': r['severity'] != 'info',
            'isInfo': r['severity'] == 'info',
          }
      ];

  String _humanise(String s) {
    final t = s.replaceAll('_', ' ');
    return t.isEmpty ? t : t[0].toUpperCase() + t.substring(1);
  }

  // ── Watering state ───────────────────────────────────────────────────────

  /// The Pi reports [a] on - unless that report is older than a `stop_all`
  /// ACKed `done` a moment ago (then it is stale, the stop switched it off).
  bool _reportedOn(ActuatorState? a) {
    if (a?.isOn != true) return false;
    final at = a!.reportedAt;
    if (at == null) return true;
    // Same rule for a `stop_all` and for this output's own `set_actuator` off.
    for (final cut in [_stopAckedAt, _offAckedAt[a.id]]) {
      if (cut == null) continue;
      final recent = _clock().difference(cut) <= _staleAfterStop;
      if (recent && !at.isAfter(cut)) return false;
    }
    return true;
  }

  ActuatorState? _valveFor(String zoneId) {
    final id = int.tryParse(zoneId);
    for (final a in _actuators) {
      if (a.kind == 'solenoid' && a.zoneId == id) return a;
    }
    return null;
  }

  /// Watering = the Pi reports the zone valve on, OR the Pi ACKed a
  /// `water_zone` as `done` (run started) and the run has not ended yet.
  bool _isWatering(String zoneId) {
    if (_reportedOn(_valveFor(zoneId))) return true;
    final until = _runUntil[zoneId];
    return until != null && _clock().isBefore(until);
  }

  /// The open source valve the Pi reports decides (SV1 water, SV2 fert), so a
  /// run started elsewhere is named correctly; before those reports arrive,
  /// what this app asked for.
  @override
  bool zoneFertigating(String zoneId) {
    if (!_isWatering(zoneId)) return false;
    if (_reportedOn(_actuator('SV1'))) return false;
    if (_reportedOn(_actuator('SV2'))) return true;
    final until = _runUntil[zoneId];
    return until != null &&
        _clock().isBefore(until) &&
        _fertRuns.contains(zoneId);
  }

  @override
  bool zoneCommandPending(String zoneId) => _inFlight.containsKey(zoneId);

  /// A fresh "valve off" report (newer than the ACK) means the run ended
  /// early (tank empty, rain, lockout, stop...) - drop the optimistic state.
  void _applyRunEnded() {
    for (final zoneId in _runUntil.keys.toList()) {
      final valve = _valveFor(zoneId);
      final acked = _ackedAt[zoneId];
      final at = valve?.reportedAt;
      if (valve?.isOn == false &&
          at != null &&
          acked != null &&
          at.isAfter(acked)) {
        _runUntil.remove(zoneId);
        _ackedAt.remove(zoneId);
      }
    }
  }

  @override
  String? zoneStatusLabel(String zoneId) {
    if (_stopping) return 'Stopping…';
    final sending = _inFlight[zoneId];
    if (sending != null) return sending;
    if (_isWatering(zoneId)) {
      return zoneFertigating(zoneId) ? 'Fertigating…' : 'Watering…';
    }
    final p = _problems[zoneId];
    if (p != null && _clock().isBefore(p.until)) return p.text;
    return null;
  }

  // ── Refill (P2) ──────────────────────────────────────────────────────────

  ActuatorState? get _p2 {
    for (final a in _actuators) {
      if (a.id == 'P2') return a;
    }
    return null;
  }

  /// Refilling = the Pi reports P2 on, OR it ACKed a `refill_tank` as `done`
  /// (P2 started) and the refill time is not up yet.
  bool get _isRefilling {
    if (_reportedOn(_p2)) return true;
    final until = _refillUntil;
    return until != null && _clock().isBefore(until);
  }

  /// A "P2 off" report newer than the ACK = the refill ended (tank full,
  /// level lost, stop...).
  void _applyRefillEnded() {
    final acked = _refillAckedAt;
    final at = _p2?.reportedAt;
    if (acked != null &&
        _p2?.isOn == false &&
        at != null &&
        at.isAfter(acked)) {
      _refillUntil = null;
      _refillAckedAt = null;
    }
  }

  @override
  TankRefillStatus get refillStatus {
    if (_refillSending != null) {
      return TankRefillStatus(label: _refillSending, busy: true);
    }
    if (_isRefilling) {
      return const TankRefillStatus(
          label: 'Refilling…', busy: true, running: true);
    }
    final p = _refillProblem;
    if (p != null && _clock().isBefore(p.until)) {
      return TankRefillStatus(label: p.text, warning: true);
    }
    return TankRefillStatus.idle;
  }

  /// Queue `refill_tank` and follow it until the Pi ACKs. Never throws.
  @override
  Future<void> refillTank({int durationS = 60}) async {
    if (_refillSending != null || _isRefilling || _stopping) return;
    final run = durationS.clamp(1, IrrigationService.maxRefillSeconds);
    _refillProblem = null;
    _refillSending = 'Sending…';
    _notify();
    try {
      final cmd = await _postCommand('refill_tank', {'duration_s': run});
      _refillSending = 'Queued…';
      _notify();
      final done = await _follow(cmd);
      switch (done?['status']) {
        case 'done':
          // ACK done = P2 STARTED, not finished.
          final acked = _fromEpoch(done!['acked_at']) ?? _clock();
          _refillAckedAt = acked;
          _refillUntil = acked.add(Duration(seconds: run));
          _addLocal('Refilling tank', 'The Pi started P2 for up to $run s.',
              isInfo: true);
          break;
        case null:
          _refillWarning('No answer from the Pi', 'Lost track of the command.');
          break;
        case 'expired':
          _refillWarning('Pi did not pick it up',
              'The command expired before the Pi took it.');
          break;
        default:
          final why = (done!['result_detail'] as String?) ?? '';
          _refillWarning(
              '${_cap(done['status'])}${why.isEmpty ? '' : ': $why'}',
              'The Pi ${done['status']} the refill${why.isEmpty ? '' : ' ($why)'}.');
      }
    } on ApiException catch (e) {
      _refillWarning(e.message, e.message);
    } finally {
      _refillSending = null;
      _notify();
    }
  }

  void _refillWarning(String label, String body) {
    _refillProblem = (
      text: label,
      until: _clock().add(const Duration(seconds: 20)),
    );
    _addLocal('Refill did not start', body, isWarning: true);
  }

  // ── Commands ─────────────────────────────────────────────────────────────

  /// Tap on a zone's pump button: watering -> `stop_all`, otherwise
  /// `water_zone`. (The Pi has no per-zone stop; `stop_all` stops every run.)
  @override
  void togglePump(String zoneId) {
    if (_isWatering(zoneId)) {
      unawaited(stopAll());
    } else {
      unawaited(waterZone(zoneId));
    }
  }

  /// Queue `water_zone` and follow it until the Pi ACKs. Completes when the
  /// command is finished (or abandoned); never throws.
  Future<void> waterZone(String zoneId, {int? durationS}) =>
      _runZone(zoneId, 'water', durationS);

  /// Like [waterZone], from the fertigation tank.
  @override
  Future<void> fertigateZone(String zoneId) async {
    if (_isWatering(zoneId)) return; // stop it first; send nothing
    await _runZone(zoneId, 'fert', null);
  }

  Future<void> _runZone(String zoneId, String source, int? durationS) async {
    final fert = source == 'fert';
    final kind = fert ? 'Fertigation' : 'Watering';
    void problem(String label, String body) =>
        _problem(zoneId, label, body, title: '$kind did not start');
    final id = int.tryParse(zoneId);
    if (id == null || _inFlight.containsKey(zoneId) || _stopping) return;
    final run = (durationS ?? manualRunSeconds).clamp(1, 600);
    _problems.remove(zoneId);
    _inFlight[zoneId] = 'Sending…';
    _notify();
    try {
      final cmd = await _postCommand('water_zone',
          {'zone_id': id, 'duration_s': run, 'source': source});
      _inFlight[zoneId] = 'Queued…';
      _notify();
      final done = await _follow(cmd);
      final name = _zoneName(zoneId);
      if (done == null) {
        problem('No answer from the Pi', '$name: lost track of the command.');
      } else {
        switch (done['status']) {
          case 'done':
            // ACK done = the run STARTED, not finished.
            final acked = _fromEpoch(done['acked_at']) ?? _clock();
            _ackedAt[zoneId] = acked;
            _runUntil[zoneId] = acked.add(Duration(seconds: run));
            if (fert) {
              _fertRuns.add(zoneId);
            } else {
              _fertRuns.remove(zoneId);
              _lastIrrigated[zoneId] = acked; // "Last watered": water only
            }
            _addLocal(
                fert ? 'Fertigating $name' : 'Watering $name',
                fert
                    ? 'The Pi started a $run s run from the fertigation tank.'
                    : 'The Pi started a $run s run.',
                isInfo: true);
            break;
          case 'rejected':
          case 'failed':
            final why = (done['result_detail'] as String?) ?? '';
            problem('${_cap(done['status'])}: $why',
                '$name: the Pi ${done['status']} the run${why.isEmpty ? '' : ' ($why)'}.');
            break;
          case 'expired':
            problem('Pi did not pick it up',
                '$name: the command expired before the Pi took it.');
            break;
          default:
            problem('Command ${done['status']}',
                '$name: command ${done['status']}.');
        }
      }
    } on ApiException catch (e) {
      problem(e.message, '${_zoneName(zoneId)}: ${e.message}');
    } finally {
      _inFlight.remove(zoneId);
      _zones = [for (final z in _zones) _decorate(z)];
      _notify();
    }
  }

  @override
  CommandStatus get stopStatus {
    if (_stopping) return const CommandStatus(label: 'Stopping…', busy: true);
    final r = _stopResult;
    if (r != null && _clock().isBefore(r.until)) {
      return CommandStatus(label: r.text, warning: r.warning);
    }
    return CommandStatus.idle;
  }

  void _setStopResult(String text, {required bool warning}) {
    _stopResult = (
      text: text,
      warning: warning,
      until: _clock().add(const Duration(seconds: 20)),
    );
  }

  /// Queue `stop_all` and follow it until the Pi ACKs. Never throws.
  ///
  /// There is no per-zone or per-actuator stop command in the API
  /// (ARCHITECTURE.md, "Command queue"): this stops every run, manual output
  /// and refill, in the Pi's safe order.
  @override
  Future<void> stopAll() async {
    if (_stopping) return;
    _stopping = true;
    _stopResult = null;
    _notify();
    try {
      final cmd = await _postCommand('stop_all', const {});
      final done = await _follow(cmd);
      switch (done?['status']) {
        case 'done':
          _runUntil.clear();
          _ackedAt.clear();
          _refillUntil = null;
          _refillAckedAt = null;
          _manualUntil.clear();
          _manualAckedAt.clear();
          _stopAckedAt = _fromEpoch(done!['acked_at']) ?? _clock();
          _setStopResult('Stopped: the Pi switched everything off.',
              warning: false);
          _addLocal('Stopped', 'The Pi stopped all watering.', isInfo: true);
          break;
        case null:
          _setStopResult('Stop not confirmed: no answer from the Pi. '
              'Check the system.', warning: true);
          _addLocal('Stop not confirmed',
              'No answer from the Pi - check the system.',
              isWarning: true);
          break;
        case 'expired':
          _setStopResult('Stop expired: the Pi did not pick it up. '
              'Check the system.', warning: true);
          _addLocal('Stop expired',
              'The Pi did not pick up the stop - check the system.',
              isWarning: true);
          break;
        default:
          final why = (done!['result_detail'] as String?) ?? '';
          _setStopResult(
              'Stop ${done['status']}${why.isEmpty ? '' : ': $why'}',
              warning: true);
          _addLocal('Stop ${done['status']}',
              'The Pi ${done['status']} the stop${why.isEmpty ? '' : ' ($why)'}.',
              isWarning: true);
      }
    } on ApiException catch (e) {
      _setStopResult('Stop failed: ${e.message}', warning: true);
      _addLocal('Stop failed', e.message, isWarning: true);
    } finally {
      _stopping = false;
      _zones = [for (final z in _zones) _decorate(z)];
      _notify();
    }
  }

  // ── Manual actuators (set_actuator) ──────────────────────────────────────

  ActuatorState? _actuator(String id) {
    for (final a in _actuators) {
      if (a.id == id) return a;
    }
    return null;
  }

  /// On = the Pi reports it on, OR it ACKed our `set_actuator` as `done`
  /// (started) and the time is not up yet.
  bool _isManualOn(String id) {
    if (_reportedOn(_actuator(id))) return true;
    final until = _manualUntil[id];
    return until != null && _clock().isBefore(until);
  }

  /// A fresh "off" report (newer than the ACK) ends the optimistic state.
  void _applyManualEnded() {
    for (final id in _manualUntil.keys.toList()) {
      final a = _actuator(id);
      final acked = _manualAckedAt[id];
      final at = a?.reportedAt;
      if (a?.isOn == false && at != null && acked != null && at.isAfter(acked)) {
        _manualUntil.remove(id);
        _manualAckedAt.remove(id);
      }
    }
  }

  @override
  CommandStatus actuatorStatus(String actuatorId) {
    if (_stopping) return const CommandStatus(label: 'Stopping…', busy: true);
    if (_stoppingOne.contains(actuatorId)) {
      return const CommandStatus(label: 'Stopping…', busy: true);
    }
    final sending = _manualSending[actuatorId];
    if (sending != null) return CommandStatus(label: sending, busy: true);
    final sp = _stopProblems[actuatorId];
    if (sp != null && _clock().isBefore(sp.until)) {
      return CommandStatus(
          label: sp.text, warning: true, busy: _isManualOn(actuatorId));
    }
    if (_isManualOn(actuatorId)) {
      return const CommandStatus(label: 'Running…', busy: true);
    }
    final p = _manualProblems[actuatorId];
    if (p != null && _clock().isBefore(p.until)) {
      return CommandStatus(label: p.text, warning: true);
    }
    return CommandStatus.idle;
  }

  /// Queue a timed `set_actuator` (on) and follow it until the Pi ACKs.
  /// ACK `done` = the output was switched on (the Pi switches it off again
  /// after [durationS]). Never throws.
  @override
  Future<void> setActuator(String actuatorId, {int durationS = 30}) async {
    if (!IrrigationService.manualActuators.contains(actuatorId)) return;
    if (_manualSending.containsKey(actuatorId) ||
        _stoppingOne.contains(actuatorId) ||
        _stopping ||
        _isManualOn(actuatorId)) {
      return;
    }
    _manualProblems.remove(actuatorId);
    if (_actuator(actuatorId)?.enabled == false) {
      _manualProblem(actuatorId, 'Disabled in the system');
      _notify();
      return;
    }
    final run = durationS.clamp(1, IrrigationService.maxManualSeconds);
    _manualSending[actuatorId] = 'Sending…';
    _notify();
    try {
      final cmd = await _postCommand('set_actuator',
          {'actuator': actuatorId, 'on': true, 'duration_s': run});
      _manualSending[actuatorId] = 'Queued…';
      _notify();
      final done = await _follow(cmd);
      switch (done?['status']) {
        case 'done':
          final acked = _fromEpoch(done!['acked_at']) ?? _clock();
          _manualAckedAt[actuatorId] = acked;
          _manualUntil[actuatorId] = acked.add(Duration(seconds: run));
          _addLocal('$actuatorId on',
              'The Pi switched $actuatorId on for up to $run s.',
              isInfo: true);
          break;
        case null:
          _manualProblem(actuatorId, 'No answer from the Pi',
              body: '$actuatorId: lost track of the command.');
          break;
        case 'expired':
          _manualProblem(actuatorId, 'Pi did not pick it up',
              body: '$actuatorId: the command expired before the Pi took it.');
          break;
        default:
          final why = (done!['result_detail'] as String?) ?? '';
          _manualProblem(
              actuatorId, '${_cap(done['status'])}${why.isEmpty ? '' : ': $why'}',
              body:
                  '$actuatorId: the Pi ${done['status']} it${why.isEmpty ? '' : ' ($why)'}.');
      }
    } on ApiException catch (e) {
      _manualProblem(actuatorId, e.message, body: '$actuatorId: ${e.message}');
    } finally {
      _manualSending.remove(actuatorId);
      _notify();
    }
  }

  void _manualProblem(String id, String label, {String? body}) {
    _manualProblems[id] = (
      text: label,
      until: _clock().add(const Duration(seconds: 20)),
    );
    if (body != null) _addLocal('$id did not start', body, isWarning: true);
  }

  @override
  ActuatorRun actuatorRun(String actuatorId) {
    if (!IrrigationService.manualActuators.contains(actuatorId)) {
      return ActuatorRun.idle;
    }
    final until = _manualUntil[actuatorId];
    Duration? left;
    if (until != null) {
      left = until.difference(_clock());
      if (left.isNegative) left = Duration.zero;
    }
    return ActuatorRun(
      running: _isManualOn(actuatorId),
      remaining: left,
      stopsOnlyThis: until != null,
      stopping: _stopping || _stoppingOne.contains(actuatorId),
    );
  }

  /// Stop one manual output. The Pi reports no "started by" and its
  /// `set_actuator` off only really ends outputs it started as manual ones
  /// (a refill's P2 or a zone run's valve is not ended by it; the Pi may even
  /// ACK `done`). So `set_actuator` off is used only for a run THIS app
  /// started (known from its own ACK); for anything else, `stop_all`.
  @override
  Future<void> stopActuator(String actuatorId) async {
    if (!IrrigationService.manualActuators.contains(actuatorId)) return;
    if (_stopping || _stoppingOne.contains(actuatorId)) return;
    if (!_isManualOn(actuatorId)) return; // idle: nothing to stop, send nothing
    if (!_manualUntil.containsKey(actuatorId)) {
      await stopAll();
      return;
    }
    _stopProblems.remove(actuatorId);
    _stoppingOne.add(actuatorId);
    _notify();
    try {
      final cmd = await _postCommand(
          'set_actuator', {'actuator': actuatorId, 'on': false});
      final done = await _follow(cmd);
      switch (done?['status']) {
        case 'done':
          _manualUntil.remove(actuatorId);
          _manualAckedAt.remove(actuatorId);
          _offAckedAt[actuatorId] = _fromEpoch(done!['acked_at']) ?? _clock();
          _addLocal('$actuatorId off', 'The Pi switched $actuatorId off.',
              isInfo: true);
          break;
        case null:
          _stopProblem(actuatorId, 'Stop not confirmed: no answer from the Pi');
          break;
        case 'expired':
          _stopProblem(actuatorId, 'Stop expired: the Pi did not pick it up');
          break;
        default:
          final why = (done!['result_detail'] as String?) ?? '';
          _stopProblem(actuatorId,
              'Stop ${done['status']}${why.isEmpty ? '' : ': $why'}');
      }
    } on ApiException catch (e) {
      _stopProblem(actuatorId, 'Stop failed: ${e.message}');
    } finally {
      _stoppingOne.remove(actuatorId);
      _notify();
    }
  }

  void _stopProblem(String id, String label) {
    _stopProblems[id] = (
      text: label,
      until: _clock().add(const Duration(seconds: 20)),
    );
    _addLocal('$id did not stop', label, isWarning: true);
  }

  Future<Map<String, dynamic>> _postCommand(
      String type, Map<String, dynamic> args) async {
    final res = await _request('POST', '/commands', body: {
      'device_id': _deviceId,
      'type': type,
      'args': args,
      'ttl_s': 120,
    });
    return res as Map<String, dynamic>;
  }

  /// Polls `GET /commands/{id}` until it leaves queued/delivered. Returns the
  /// final command, or `null` if the answers stopped coming.
  Future<Map<String, dynamic>?> _follow(Map<String, dynamic> cmd) async {
    final id = cmd['id'];
    var current = cmd;
    final expires = _fromEpoch(cmd['expires_at']) ??
        _clock().add(const Duration(seconds: 120));
    final giveUp = expires.add(const Duration(seconds: 15));
    var failures = 0;
    while (!_disposed) {
      final status = current['status'];
      if (status != 'queued' && status != 'delivered') return current;
      if (!_clock().isBefore(giveUp)) return null;
      await Future<void>.delayed(commandPollInterval);
      try {
        current = (await _get('/commands/$id')) as Map<String, dynamic>;
        failures = 0;
      } on ApiException {
        if (++failures >= 5) return null;
      }
    }
    return null;
  }

  DateTime? _fromEpoch(dynamic t) => t is num
      ? DateTime.fromMillisecondsSinceEpoch((t * 1000).round())
      : null;

  String _zoneName(String zoneId) {
    for (final z in _zones) {
      if (z.id == zoneId) return z.name;
    }
    return 'Zone $zoneId';
  }

  String _cap(Object? s) {
    final t = '$s';
    return t.isEmpty ? t : t[0].toUpperCase() + t.substring(1);
  }

  void _problem(String zoneId, String label, String body,
      {required String title}) {
    _problems[zoneId] = (
      text: label,
      until: _clock().add(const Duration(seconds: 20)),
    );
    _addLocal(title, body, isWarning: true);
  }

  void _addLocal(String title, String body,
      {bool isWarning = false, bool isInfo = false}) {
    _localNotifications.insert(0, {
      'title': title,
      'body': body,
      'time': _clock(),
      'isWarning': isWarning,
      'isInfo': isInfo,
    });
    if (_localNotifications.length > 30) _localNotifications.removeLast();
  }

  // ── Not supported from the app (yet) ─────────────────────────────────────

  void _notSupported(String what) {
    _addLocal('Not available yet',
        '$what cannot be changed from the app yet - the Pi owns it.',
        isInfo: true);
    _notify();
  }

  /// The old single-value slider: use the thresholds screen instead
  /// ([saveThresholds]); nothing is sent from here.
  @override
  void setThreshold(String zoneId, double value) =>
      _notSupported('Thresholds from the slider');

  @override
  void setAutoMode(bool value) => _notSupported('Automatic mode');

  @override
  void addZone(PlantZone zone) => _notSupported('Zones');

  @override
  void removeZone(String zoneId) => _notSupported('Zones');

  @override
  void setZones(List<PlantZone> zones) => _notSupported('Zones');

  /// Hides everything at once, then marks the alerts the screen showed as
  /// read on the server (`POST /notifications/read-all` with `up_to_id`, so an
  /// alert that arrived meanwhile stays unread). If that fails the alerts
  /// stay hidden for now but come back after a restart: a warning says so.
  @override
  void clearNotifications() {
    int? newest;
    for (final n in _serverNotifications) {
      final id = n['id'];
      if (id is int && (newest == null || id > newest)) newest = id;
    }
    _localNotifications.clear();
    _clearedAt = _clock();
    _serverNotifications = _serverNotifications
        .where((n) => (n['time'] as DateTime).isAfter(_clearedAt!))
        .toList();
    _notify();
    if (newest != null) unawaited(_markRead(newest));
  }

  Future<void> _markRead(int upToId) async {
    try {
      await _request('POST', '/notifications/read-all',
          body: {'up_to_id': upToId});
    } on ApiException catch (e) {
      _addLocal('Alerts not cleared on the server',
          '${e.message}. They may reappear after a restart.',
          isWarning: true);
      _notify();
    }
  }

  // ── Thresholds ───────────────────────────────────────────────────────────

  @override
  Future<ThresholdsResult> loadThresholds(String zoneId) async {
    try {
      final j = await _get('/zones/$zoneId/thresholds');
      return ThresholdsResult.ok(
          ZoneThresholds.fromJson(j as Map<String, dynamic>));
    } on ApiException catch (e) {
      return ThresholdsResult.failed(e.message);
    } catch (_) {
      return const ThresholdsResult.failed('Unexpected reply from the server');
    }
  }

  @override
  Future<ThresholdsResult> saveThresholds(
      String zoneId, double low, double high) async {
    final bad = ZoneThresholds.validate(low, high);
    if (bad != null) return ThresholdsResult.failed(bad);
    try {
      final j = await _request('PUT', '/zones/$zoneId/thresholds',
          body: {'low': low, 'high': high});
      final saved = ZoneThresholds.fromJson(j as Map<String, dynamic>);
      _zones = [
        for (final z in _zones)
          z.id == zoneId ? z.copyWith(threshold: saved.effectiveLow ?? saved.low) : z
      ];
      _addLocal('Thresholds saved',
          '${_zoneName(zoneId)}: water below ${saved.low.toStringAsFixed(0)} %, '
          'wet at ${saved.high.toStringAsFixed(0)} %.',
          isInfo: true);
      _notify();
      return ThresholdsResult.ok(saved);
    } on ApiException catch (e) {
      return ThresholdsResult.failed(e.message);
    } catch (_) {
      return const ThresholdsResult.failed('Unexpected reply from the server');
    }
  }

  // ── Water tank refill levels ─────────────────────────────────────────────

  String get _refillLevelsPath => '/devices/$_deviceId/refill-levels';

  @override
  Future<RefillLevelsResult> loadRefillLevels() =>
      _refillLevels(() => _get(_refillLevelsPath));

  @override
  Future<RefillLevelsResult> saveRefillLevels(double start, double stop) async {
    final bad = RefillLevels.validate(start, stop);
    if (bad != null) return RefillLevelsResult.failed(bad);
    final r = await _refillLevels(() => _request('PUT', _refillLevelsPath,
        body: {'start_pct': start, 'stop_pct': stop}));
    final saved = r.value;
    if (saved != null) {
      _addLocal('Refill levels saved',
          'Water tank: refill starts at ${saved.start.toStringAsFixed(0)} %, '
          'stops at ${saved.stop.toStringAsFixed(0)} %.',
          isInfo: true);
      _notify();
    }
    return r;
  }

  Future<RefillLevelsResult> _refillLevels(
      Future<dynamic> Function() call) async {
    try {
      final j = await call();
      return RefillLevelsResult.ok(
          RefillLevels.fromJson(j as Map<String, dynamic>));
    } on ApiException catch (e) {
      // A backend without this route answers the plain "Not Found".
      return RefillLevelsResult.failed(
          e.statusCode == 404 && e.message == 'Not Found'
              ? 'This server does not support refill levels yet'
              : e.message);
    } catch (_) {
      return const RefillLevelsResult.failed('Unexpected reply from the server');
    }
  }

  // ── Soil sensors (read-only) ─────────────────────────────────────────────

  @override
  Future<SensorReadingsResult> loadSensorReadings(String zoneId,
      {bool full = false}) async {
    try {
      // 1000 is the backend's maximum; rows come newest first.
      final rows = await _get(
          '/zones/$zoneId/telemetry?limit=${full ? 1000 : 100}') as List;
      return SensorReadingsResult.ok(SensorReading.newestPerSensor(rows,
          expected: SensorReading.expectedFor(zoneId)));
    } on ApiException catch (e) {
      return SensorReadingsResult.failed(e.message);
    } catch (_) {
      return const SensorReadingsResult.failed(
          'Unexpected reply from the server');
    }
  }

  // ── Advice (read-only) ───────────────────────────────────────────────────

  @override
  Future<AdviceResult> loadAdvice(String zoneId) async {
    try {
      final j = await _get('/zones/$zoneId/recommendation');
      return AdviceResult.ok(ZoneAdvice.fromJson(j as Map<String, dynamic>));
    } catch (_) {
      // 404 (older backend), offline, timeout, odd reply: the card shows a
      // quiet "Advice unavailable".
      return const AdviceResult.unavailable();
    }
  }

  // ── Weather (read-only) ──────────────────────────────────────────────────

  @override
  Future<WeatherResult> loadWeather() async {
    try {
      final j = await _get('/weather');
      final f = WeatherForecast.fromJson(j as Map<String, dynamic>);
      if (f.days.isEmpty) {
        return const WeatherResult.failed('The server sent no forecast');
      }
      return WeatherResult.ok(f);
    } on ApiException catch (e) {
      return WeatherResult.failed(switch (e.statusCode) {
        503 => 'The server has no forecast right now',
        404 => 'This server does not provide weather yet',
        _ => e.message,
      });
    } catch (_) {
      return const WeatherResult.failed('Unexpected reply from the server');
    }
  }
}
