import 'api_irrigation_service.dart';
import 'irrigation_service.dart';
import 'simulated_irrigation_service.dart';

/// Which [IrrigationService] the app runs on, chosen at build/run time with
/// `--dart-define` (nothing is hard-coded, no secrets involved):
///
/// | define                | default                                        |
/// |-----------------------|------------------------------------------------|
/// | `RAYYE_BACKEND`       | `sim` (`sim` = simulated, `api` = cloud API)   |
/// | `RAYYE_API_BASE_URL`  | `https://rayye-api.italynorth.cloudapp.azure.com` |
/// | `RAYYE_DEVICE_ID`     | `rayyeport`                                    |
///
/// Alpha through the SSH tunnel to the VM's 127.0.0.1:8001:
/// ```
/// flutter run --dart-define=RAYYE_BACKEND=api \
///             --dart-define=RAYYE_API_BASE_URL=http://127.0.0.1:8001
/// ```
/// On a phone run `adb reverse tcp:8001 tcp:8001` first so 127.0.0.1 reaches
/// the laptop; on the Android emulator use `http://10.0.2.2:8001` instead.
/// Plain `http://` only works in debug builds (cleartext is allowed in the
/// debug manifest only).
class IrrigationBackend {
  IrrigationBackend._();

  static const String backend =
      String.fromEnvironment('RAYYE_BACKEND', defaultValue: 'sim');
  static const String apiBaseUrl = String.fromEnvironment(
    'RAYYE_API_BASE_URL',
    defaultValue: 'https://rayye-api.italynorth.cloudapp.azure.com',
  );
  static const String deviceId =
      String.fromEnvironment('RAYYE_DEVICE_ID', defaultValue: 'rayyeport');

  static bool get useApi => backend.toLowerCase() == 'api';

  /// Builds the selected service; the API one is already polling.
  static IrrigationService create({
    String? backendName,
    String? baseUrl,
    String? device,
  }) {
    final api = (backendName ?? backend).toLowerCase() == 'api';
    if (!api) return SimulatedIrrigationService();
    return ApiIrrigationService(
      baseUrl: baseUrl ?? apiBaseUrl,
      deviceId: device ?? deviceId,
    )..start();
  }
}
