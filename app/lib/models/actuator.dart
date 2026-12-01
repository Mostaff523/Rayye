/// One entry of the backend's actuator registry (`GET /actuators`).
///
/// [isOn] is what the Pi last reported - never what someone asked for.
/// `null` means the Pi has not reported this actuator yet.
class ActuatorState {
  final String id; // SV1..SV4, P1, P2, MV1
  final String kind; // solenoid | pump | motorised-valve
  final String role;
  final int? zoneId;
  final bool enabled;
  final bool? isOn;
  final DateTime? reportedAt;

  const ActuatorState({
    required this.id,
    required this.kind,
    required this.role,
    this.zoneId,
    this.enabled = true,
    this.isOn,
    this.reportedAt,
  });

  factory ActuatorState.fromJson(Map<String, dynamic> j) {
    final state = j['state'];
    final at = j['state_at'];
    return ActuatorState(
      id: j['id'] as String,
      kind: (j['kind'] as String?) ?? '',
      role: (j['role'] as String?) ?? '',
      zoneId: (j['zone_id'] as num?)?.toInt(),
      enabled: (j['enabled'] as bool?) ?? true,
      isOn: state == 'on'
          ? true
          : state == 'off'
              ? false
              : null,
      reportedAt: at is num
          ? DateTime.fromMillisecondsSinceEpoch((at * 1000).round())
          : null,
    );
  }
}
