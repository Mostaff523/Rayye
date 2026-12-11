import 'package:flutter/foundation.dart';
import '../../models/actuator.dart';
import '../../models/plant_zone.dart';
import '../../models/zone_advice.dart';
import '../../models/zone_thresholds.dart';

/// What the tank screen shows about a manual refill (`refill_tank`, P2).
class TankRefillStatus {
  /// e.g. `Sending…`, `Queued…`, `Refilling…`, `Rejected: zone run active`;
  /// `null` when there is nothing to show.
  final String? label;

  /// A refill command is in flight or P2 is (believed to be) running: the
  /// Refill button is disabled.
  final bool busy;

  /// [label] is a problem (rejected / failed / expired / cloud error).
  final bool warning;

  /// The Pi ACKed the refill and P2 is (believed to be) running, i.e. the
  /// label is "Refilling…": the Stop refill button is shown. `false` while
  /// the command is still `Sending…` / `Queued…`.
  final bool running;

  const TankRefillStatus(
      {this.label,
      this.busy = false,
      this.warning = false,
      this.running = false});
  static const idle = TankRefillStatus();
}

/// Progress / result of one command the user sent (stop_all, set_actuator).
class CommandStatus {
  /// e.g. `Sending…`, `Queued…`, `Stopping…`, `Running…`,
  /// `Rejected: P1 only runs inside a zone run`; `null` = nothing to show.
  final String? label;

  /// The command is in flight or its effect is (believed to be) still on:
  /// the button that sends it is disabled.
  final bool busy;

  /// [label] is a problem (rejected / failed / expired / cloud error).
  final bool warning;

  const CommandStatus({this.label, this.busy = false, this.warning = false});
  static const idle = CommandStatus();
}

/// What the screens need from the irrigation system.
///
/// Screens depend only on this interface (via
/// `context.watch<IrrigationService>()`), so the data source can be swapped
/// in `main.dart` without touching any screen:
/// - [SimulatedIrrigationService] – in-memory simulation (current default).
/// - [ApiIrrigationService] – talks to the Rayye backend (API v0.4) with the
///   user's Firebase ID token. Chosen in `main.dart` (see `app_config.dart`).
///
/// Implementations call [notifyListeners] whenever any getter's value changes.
abstract class IrrigationService extends ChangeNotifier {
  /// Actuator registry as last reported by the Pi (SV1-SV4, P1, P2, MV1).
  /// Empty for implementations that have no actuators.
  List<ActuatorState> get actuators => const [];

  /// Short transient status for a zone's last manual action, e.g.
  /// `Sending…`, `Queued…`, `Watering…`, `Rejected: tank empty`; `null` when
  /// there is nothing to show.
  String? zoneStatusLabel(String zoneId) => null;

  /// Longest manual refill the cloud accepts (`refill_tank` duration_s 1-300,
  /// = the Pi's P2 refill hard cap).
  static const int maxRefillSeconds = 300;

  /// Refill choices offered on the tank screen (seconds).
  static const List<int> refillChoices = [30, 60, 120, 180, 300];

  /// State of the last manual refill.
  TankRefillStatus get refillStatus => TankRefillStatus.idle;

  /// Ask for a manual water-tank refill (P2, the well pump) for up to
  /// [durationS] seconds (clamped to 1..[maxRefillSeconds]). The Pi decides:
  /// it may refuse (e.g. during a zone run) or stop early (tank full).
  /// Completes when the request has been answered; never throws.
  Future<void> refillTank({int durationS = 60});

  /// Actuators the Pi accepts for a manual, timed `set_actuator`: the four
  /// solenoid valves and the well pump. P1 (main pump) and MV1 (main valve)
  /// are refused by the Pi - they only run inside a zone run - so the app
  /// does not offer them.
  static const List<String> manualActuators = [
    'SV1',
    'SV2',
    'SV3',
    'SV4',
    'P2'
  ];

  /// Manual run lengths offered (seconds); the cloud accepts 1-600.
  static const List<int> manualChoices = [15, 30, 60, 120, 300];
  static const int maxManualSeconds = 600;

  /// Progress / result of the last `stop_all` (the Pi has no per-zone or
  /// per-actuator stop; this stops everything, in the safe order).
  CommandStatus get stopStatus => CommandStatus.idle;

  /// Send `stop_all`. Completes when the Pi has answered; never throws.
  Future<void> stopAll() async {}

  /// Progress / result of the last manual `set_actuator` for [actuatorId].
  CommandStatus actuatorStatus(String actuatorId) => CommandStatus.idle;

  /// Switch [actuatorId] (one of [manualActuators]) on for [durationS]
  /// seconds (clamped to 1..[maxManualSeconds]). The Pi decides and may
  /// refuse (interlocks, lockout, tank level...). Never throws.
  Future<void> setActuator(String actuatorId, {int durationS = 30}) async {}

  /// Read the watering thresholds (low / high moisture %) of a zone.
  /// Never throws: failures come back as [ThresholdsResult.error].
  Future<ThresholdsResult> loadThresholds(String zoneId) async =>
      const ThresholdsResult.failed('Not available');

  /// Save new thresholds for a zone. Changing them switches nothing: the Pi
  /// reads them and decides. Never throws; see [loadThresholds].
  Future<ThresholdsResult> saveThresholds(
          String zoneId, double low, double high) async =>
      const ThresholdsResult.failed('Not available');

  /// Read-only advice for a zone (`GET /zones/{id}/recommendation`).
  /// Sends nothing but that GET. Never throws: a missing endpoint (older
  /// backend), network error or timeout all come back as
  /// [AdviceResult.unavailable].
  Future<AdviceResult> loadAdvice(String zoneId) async =>
      const AdviceResult.unavailable();

  /// Why the data could not be refreshed (offline, signed out, server error),
  /// or `null` when the last refresh worked.
  String? get lastError => null;

  /// Whether automatic watering is enabled.
  bool get autoMode;

  /// Connection, tank and daily usage summary.
  SystemStatus get systemStatus;

  /// Monitored zones (unmodifiable).
  List<PlantZone> get zones;

  /// Newest-first alerts/activity. Keys: `id` (int, only for alerts that
  /// come from the cloud), `title`, `body` (String),
  /// `time` (DateTime), `isWarning`, `isInfo` (bool).
  List<Map<String, dynamic>> get notifications;

  /// Manually start or stop watering for a zone.
  void togglePump(String zoneId);

  /// Set the moisture threshold (%) below which a zone needs water.
  void setThreshold(String zoneId, double value);

  void setAutoMode(bool value);

  void addZone(PlantZone zone);

  void removeZone(String zoneId);

  /// Replace all zones (used by the device-connection flow).
  void setZones(List<PlantZone> zones);

  void clearNotifications();
}
