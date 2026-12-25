import 'dart:async';
import 'dart:math';
import 'package:flutter/foundation.dart';
import '../../models/plant_zone.dart';
import '../../models/sensor_reading.dart';
import '../../models/refill_levels.dart';
import '../../models/zone_thresholds.dart';
import 'irrigation_service.dart';

/// Offline stand-in for the real backend: random moisture drift on a 4 s
/// timer, all state in memory. Used until the API implementation exists.
class SimulatedIrrigationService extends IrrigationService {
  final Random _rng = Random();
  Timer? _ticker;

  bool _autoMode = true;
  @override
  bool get autoMode => _autoMode;

  late SystemStatus _systemStatus;
  @override
  SystemStatus get systemStatus => _systemStatus;

  late List<PlantZone> _zones;
  @override
  List<PlantZone> get zones => List.unmodifiable(_zones);

  final List<Map<String, dynamic>> _notifications = [];
  @override
  List<Map<String, dynamic>> get notifications =>
      List.unmodifiable(_notifications);

  final DateTime Function() _clock;
  final double _fertLevel;
  final double _waterStart;

  /// [clock], [fertTankLevel] and [waterTankLevel] are for tests.
  SimulatedIrrigationService(
      {DateTime Function()? clock,
      double fertTankLevel = 80,
      double waterTankLevel = 0})
      : _clock = clock ?? DateTime.now,
        _fertLevel = fertTankLevel,
        _waterStart = waterTankLevel {
    _init();
  }

  /// Zones fertigating -> when the run ends.
  final Map<String, DateTime> _fertUntil = {};
  final Map<String, ({String text, DateTime until})> _fertProblems = {};

  @override
  bool zoneFertigating(String zoneId) => _fertUntil.containsKey(zoneId);

  @override
  String? zoneStatusLabel(String zoneId) {
    if (zoneFertigating(zoneId)) return 'Fertigating…';
    final p = _fertProblems[zoneId];
    return p != null && _clock().isBefore(p.until) ? p.text : null;
  }

  /// Like the Pi: refused with a reason, else the full [zoneRunSeconds]
  /// whatever the soil moisture.
  @override
  Future<void> fertigateZone(String zoneId) async {
    final idx = _zones.indexWhere((z) => z.id == zoneId);
    if (idx == -1 || _zones[idx].pumpActive) return;
    final level = _systemStatus.fertTankLevel;
    final String? why = level == null
        ? 'fert tank level missing'
        : level < 15
            ? 'fert tank empty (${level.toStringAsFixed(0)}% < 15%)'
            : _zones.any((z) => z.pumpActive)
                ? 'a run is already in progress'
                : null;
    if (why != null) {
      _fertProblems[zoneId] = (
        text: 'Rejected: $why',
        until: _clock().add(const Duration(seconds: 20)),
      );
      _addNotification('Fertigation did not start',
          '${_zones[idx].name}: $why.', isWarning: true);
    } else {
      _fertProblems.remove(zoneId);
      _fertUntil[zoneId] = _clock().add(Duration(seconds: zoneRunSeconds));
      _zones[idx] = _zones[idx].copyWith(pumpActive: true);
      _stopped = false;
      _addNotification('Fertigating ${_zones[idx].name}',
          'Simulated: $zoneRunSeconds s from the fertigation tank.',
          isInfo: true);
    }
    notifyListeners();
  }

  void _init() {
    _systemStatus = SystemStatus(
      connected: false,
      waterTankLevel: _waterStart,
      fertTankLevel: _fertLevel, // fixed: the fertigation tank has no refill
      totalIrrigationsToday: 0,
      waterUsedTodayLiters: 0,
    );
    _zones = [];
    _ticker = Timer.periodic(const Duration(seconds: 4), (_) => tick());
  }

  /// When the simulated refill (P2) stops; `null` = not refilling.
  DateTime? _refillUntil;
  ({String text, DateTime until})? _refillProblem;

  /// Like the Pi: no automatic refill for 15 min after Stop.
  DateTime? _refillHeldUntil;

  RefillLevels _refillLevels = RefillLevels.defaults;

  @override
  Future<RefillLevelsResult> loadRefillLevels() async =>
      RefillLevelsResult.ok(_refillLevels);

  @override
  Future<RefillLevelsResult> saveRefillLevels(double start, double stop) async {
    final bad = RefillLevels.validate(start, stop);
    if (bad != null) return RefillLevelsResult.failed(bad);
    _refillLevels = RefillLevels(start: start, stop: stop, updatedAt: _clock());
    return RefillLevelsResult.ok(_refillLevels);
  }

  @override
  TankRefillStatus get refillStatus {
    if (_refillUntil != null) {
      return const TankRefillStatus(
          label: 'Refilling…', busy: true, running: true);
    }
    final p = _refillProblem;
    return p != null && _clock().isBefore(p.until)
        ? TankRefillStatus(label: p.text, warning: true)
        : TankRefillStatus.idle;
  }

  /// Simulated manual outputs: actuator id -> when they switch off again.
  final Map<String, DateTime> _manualUntil = {};
  bool _stopped = false;

  @override
  CommandStatus get stopStatus => _stopped
      ? const CommandStatus(label: 'Stopped: everything switched off.')
      : CommandStatus.idle;

  /// Stops every simulated run, manual output and refill.
  @override
  Future<void> stopAll() async {
    _refillUntil = null;
    _refillHeldUntil = _clock().add(const Duration(minutes: 15));
    _manualUntil.clear();
    _fertUntil.clear();
    _zones = [for (final z in _zones) z.copyWith(pumpActive: false)];
    _stopped = true;
    _addNotification('Stopped', 'All watering stopped.', isInfo: true);
    notifyListeners();
  }

  @override
  CommandStatus actuatorStatus(String actuatorId) {
    final until = _manualUntil[actuatorId];
    return until != null && DateTime.now().isBefore(until)
        ? const CommandStatus(label: 'Running…', busy: true)
        : CommandStatus.idle;
  }

  @override
  ActuatorRun actuatorRun(String actuatorId) {
    final until = _manualUntil[actuatorId];
    if (until == null || !DateTime.now().isBefore(until)) {
      return ActuatorRun.idle;
    }
    return ActuatorRun(running: true, remaining: until.difference(DateTime.now()));
  }

  @override
  Future<void> stopActuator(String actuatorId) async {
    if (_manualUntil.remove(actuatorId) == null) return;
    _addNotification('$actuatorId off', 'Simulated: switched off.',
        isInfo: true);
    notifyListeners();
  }

  @override
  Future<void> setActuator(String actuatorId, {int durationS = 30}) async {
    if (!IrrigationService.manualActuators.contains(actuatorId)) return;
    final run = durationS.clamp(1, IrrigationService.maxManualSeconds);
    _manualUntil[actuatorId] = DateTime.now().add(Duration(seconds: run));
    _stopped = false;
    _addNotification('$actuatorId on', 'Simulated: on for up to $run s.',
        isInfo: true);
    notifyListeners();
  }

  /// Simulated refill: the tank rises each tick until it reaches the stop
  /// level (80 % unless changed) or the time is up. Refused when already there.
  @override
  Future<void> refillTank({int durationS = 60}) async {
    if (_refillUntil != null) return;
    final level = _systemStatus.waterTankLevel ?? 0;
    if (level >= _refillLevels.stop) {
      final why = 'water tank already full (${level.toStringAsFixed(0)}% >= '
          '${_refillLevels.stop.toStringAsFixed(0)}%)';
      _refillProblem = (
        text: 'Rejected: $why',
        until: _clock().add(const Duration(seconds: 20)),
      );
      _addNotification('Refill did not start', '$why.', isWarning: true);
      notifyListeners();
      return;
    }
    _refillProblem = null;
    final run = durationS.clamp(1, IrrigationService.maxRefillSeconds);
    _refillUntil = _clock().add(Duration(seconds: run));
    _stopped = false;
    _addNotification('Refilling tank', 'P2 started for up to $run s.',
        isInfo: true);
    notifyListeners();
  }

  /// Like the Pi's automatic refill: starts at or below the start level, not
  /// during a run and not while held after Stop.
  bool _autoRefillDue(double level) {
    final held = _refillHeldUntil;
    return _autoMode &&
        level <= _refillLevels.start &&
        (held == null || !_clock().isBefore(held)) &&
        !_zones.any((z) => z.pumpActive);
  }

  /// One refill step; returns whether anything changed.
  bool _tickRefill() {
    final s = _systemStatus;
    final before = s.waterTankLevel ?? 0;
    final until = _refillUntil;
    if (until == null) {
      if (!_autoRefillDue(before)) return false;
      _refillProblem = null;
      _refillUntil = _clock()
          .add(const Duration(seconds: IrrigationService.maxRefillSeconds));
      _addNotification('Refilling tank',
          'Water tank at ${before.toStringAsFixed(0)}%: P2 started.',
          isInfo: true);
      return true;
    }
    final stop = _refillLevels.stop;
    // A stop level lowered below the current level must not drain the tank.
    final level = before >= stop ? before : min(before + 3, stop);
    _systemStatus = SystemStatus(
      connected: s.connected,
      waterTankLevel: level,
      fertTankLevel: s.fertTankLevel,
      totalIrrigationsToday: s.totalIrrigationsToday,
      waterUsedTodayLiters: s.waterUsedTodayLiters,
    );
    if (level >= stop || !_clock().isBefore(until)) {
      _refillUntil = null;
      _addNotification('Refill finished',
          'Tank at ${level.toStringAsFixed(0)}%.', isInfo: true);
    }
    return true;
  }

  @visibleForTesting
  void tick() {
    bool changed = _tickRefill();
    final now = DateTime.now();
    final before = _manualUntil.length;
    _manualUntil.removeWhere((_, until) => !now.isBefore(until));
    if (_manualUntil.length != before) changed = true;
    for (int i = 0; i < _zones.length; i++) {
      final z = _zones[i];
      double newMoisture = z.moisture;

      final fertEnd = _fertUntil[z.id];
      if (fertEnd != null) {
        final done = !_clock().isBefore(fertEnd);
        if (done) {
          _fertUntil.remove(z.id);
          _addNotification('${z.name} fertigated', 'Fertigation run finished.',
              isInfo: true);
        } else {
          newMoisture =
              (newMoisture + _rng.nextDouble() * 2.5 + 0.5).clamp(0, 100);
        }
        _zones[i] = z.copyWith(
          moisture: newMoisture,
          pumpActive: !done,
          moistureHistory: [...z.moistureHistory.skip(1), newMoisture],
        );
        changed = true;
        continue;
      }

      if (z.pumpActive) {
        newMoisture += _rng.nextDouble() * 2.5 + 0.5;
        if (newMoisture >= z.threshold + 20) {
          _zones[i] = z.copyWith(
            moisture: newMoisture.clamp(0, 100),
            pumpActive: false,
            lastIrrigated: DateTime.now(),
            moistureHistory: [
              ...z.moistureHistory.skip(1),
              newMoisture.clamp(0, 100)
            ],
          );
          _addNotification('${z.name} watered',
              'Pump stopped. Moisture at ${newMoisture.clamp(0, 100).toStringAsFixed(0)}%.',
              isInfo: true);
          changed = true;
          continue;
        }
      } else {
        newMoisture -= _rng.nextDouble() * 0.8 + 0.1;
      }
      newMoisture = newMoisture.clamp(0, 100);

      bool newPump = z.pumpActive;
      if (_autoMode && !z.pumpActive && newMoisture < z.threshold) {
        newPump = true;
        _addNotification('Auto-watering started',
            '${z.name} moisture dropped below ${z.threshold.toInt()}%.',
            isWarning: true);
      }
      if (!z.pumpActive && newMoisture < 20 && z.moisture >= 20) {
        _addNotification('⚠️ Low moisture', '${z.name} is critically dry!',
            isWarning: true);
      }
      _zones[i] = z.copyWith(
        moisture: newMoisture,
        pumpActive: newPump,
        moistureHistory: [...z.moistureHistory.skip(1), newMoisture],
        lastIrrigated:
            (newPump && !z.pumpActive) ? DateTime.now() : z.lastIrrigated,
      );
      changed = true;
    }
    if (changed) notifyListeners();
  }

  @override
  void togglePump(String zoneId) {
    final idx = _zones.indexWhere((z) => z.id == zoneId);
    if (idx == -1) return;
    final z = _zones[idx];
    final active = !z.pumpActive;
    _fertUntil.remove(zoneId);
    _fertProblems.remove(zoneId);
    _zones[idx] = z.copyWith(
      pumpActive: active,
      lastIrrigated: active ? DateTime.now() : z.lastIrrigated,
    );
    _addNotification(active ? 'Pump ON' : 'Pump OFF',
        '${z.name} pump manually ${active ? "activated" : "stopped"}.',
        isInfo: true);
    notifyListeners();
  }

  @override
  void setThreshold(String zoneId, double value) {
    final idx = _zones.indexWhere((z) => z.id == zoneId);
    if (idx == -1) return;
    _zones[idx] = _zones[idx].copyWith(threshold: value);
    notifyListeners();
  }

  /// Simulated "high" per zone (the simulation itself stops at low + 20).
  final Map<String, double> _highs = {};

  @override
  Future<ThresholdsResult> loadThresholds(String zoneId) async {
    final idx = _zones.indexWhere((z) => z.id == zoneId);
    if (idx == -1) return const ThresholdsResult.failed('Unknown zone');
    final z = _zones[idx];
    return ThresholdsResult.ok(ZoneThresholds(
        zoneId: z.id,
        name: z.name,
        low: z.threshold,
        high: _highs[z.id] ?? (z.threshold + 20).clamp(0, 100).toDouble()));
  }

  @override
  Future<ThresholdsResult> saveThresholds(
      String zoneId, double low, double high) async {
    final bad = ZoneThresholds.validate(low, high);
    if (bad != null) return ThresholdsResult.failed(bad);
    if (!_zones.any((z) => z.id == zoneId)) {
      return const ThresholdsResult.failed('Unknown zone');
    }
    _highs[zoneId] = high;
    setThreshold(zoneId, low);
    return loadThresholds(zoneId);
  }

  /// Two sample sensors per zone, around the zone's simulated moisture.
  @override
  Future<SensorReadingsResult> loadSensorReadings(String zoneId,
      {bool full = false}) async {
    final idx = _zones.indexWhere((z) => z.id == zoneId);
    if (idx == -1) return const SensorReadingsResult.failed('Unknown zone');
    final m = _zones[idx].moisture;
    final at = DateTime.now().subtract(const Duration(seconds: 2));
    return SensorReadingsResult.ok([
      SensorReading('SM${idx + 1}A',
          moisture: (m + 1.5).clamp(0, 100).toDouble(), at: at),
      SensorReading('SM${idx + 1}B',
          moisture: (m - 1.5).clamp(0, 100).toDouble(), at: at),
    ]);
  }

  @override
  void setAutoMode(bool value) {
    _autoMode = value;
    _addNotification(value ? 'Auto Mode ON' : 'Auto Mode OFF',
        value ? 'System will water automatically.' : 'Manual control only.',
        isInfo: true);
    notifyListeners();
  }

  @override
  void addZone(PlantZone zone) {
    _zones = [..._zones, zone];
    _addNotification('Zone added', '${zone.name} is now being monitored.',
        isInfo: true);
    notifyListeners();
  }

  @override
  void removeZone(String zoneId) {
    _zones = _zones.where((z) => z.id != zoneId).toList();
    _fertUntil.remove(zoneId);
    notifyListeners();
  }

  @override
  void clearNotifications() {
    _notifications.clear();
    notifyListeners();
  }

  void _addNotification(String title, String body,
      {bool isWarning = false, bool isInfo = false}) {
    _notifications.insert(0, {
      'title': title,
      'body': body,
      'time': DateTime.now(),
      'isWarning': isWarning,
      'isInfo': isInfo,
    });
    if (_notifications.length > 30) _notifications.removeLast();
  }

  @override
  void dispose() {
    _ticker?.cancel();
    super.dispose();
  }

  @override
  void setZones(List<PlantZone> zones) {
    _zones = zones;
    _fertUntil.clear();
    notifyListeners();
  }
}
