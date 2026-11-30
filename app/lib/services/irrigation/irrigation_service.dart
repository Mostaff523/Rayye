import 'package:flutter/foundation.dart';
import '../../models/plant_zone.dart';

/// What the screens need from the irrigation system.
///
/// Screens depend only on this interface (via
/// `context.watch<IrrigationService>()`), so the data source can be swapped
/// in `main.dart` without touching any screen:
/// - [SimulatedIrrigationService] – in-memory simulation (current default).
/// - an API implementation – talks to the Rayye backend with the user's
///   Firebase ID token (to be added).
///
/// Implementations call [notifyListeners] whenever any getter's value changes.
abstract class IrrigationService extends ChangeNotifier {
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
