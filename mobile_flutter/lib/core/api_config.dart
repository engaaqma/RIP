/// Single source of truth for the RIP API base URL in Flutter (ARC-27, FLT-03).
/// THIS IS THE ONLY DART FILE ALLOWED TO DEFINE `BASE_URL`.
class ApiConfig {
  ApiConfig._();

  // Android emulator maps host localhost to 10.0.2.2; override via --dart-define=RIP_API_URL=...
  static const String BASE_URL = String.fromEnvironment(
    'RIP_API_URL',
    defaultValue: 'http://10.0.2.2:8001',
  );

  static String get rootUrl => BASE_URL;

  static const Duration requestTimeout = Duration(seconds: 15);
}
