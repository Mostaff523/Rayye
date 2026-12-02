import 'package:flutter/foundation.dart';
import '../../models/actuator.dart';
import '../../models/plant_zone.dart';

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

  const TankRefillStatus({this.label, this.busy = false, this.warning = false});
  static const idle = TankRefillStatus();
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

  /// Why the data could not be refreshed (offline, signed out, server error),
  /// or `null` when the last refresh worked.
  String? get lastError => null;

  /// Whether automatic watering is enabled.
  bool get autoMode;

  /// Connection, tank and daily usage summary.
  SystemStatus get systemStatus;

  /// Monitored zones (unmodifiable).
  List<PlantZone> get zones;

  /// Newest-first alerts/activity. Keys: `title`, `body` (String),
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
