import 'package:flutter_secure_storage/flutter_secure_storage.dart';

/// Secure Keystore/Keychain abstraction for Refresh Token only (AUT-11, FLT-04).
abstract class RefreshTokenStorage {
  Future<String?> readRefreshToken();
  Future<void> writeRefreshToken(String token);
  Future<void> deleteRefreshToken();
}

class SecureRefreshTokenStorage implements RefreshTokenStorage {
  static const _key = 'rip_refresh_token';
  final FlutterSecureStorage _storage;

  SecureRefreshTokenStorage([FlutterSecureStorage? storage])
    : _storage =
          storage ??
          const FlutterSecureStorage(
            aOptions: AndroidOptions(encryptedSharedPreferences: true),
          );

  @override
  Future<String?> readRefreshToken() => _storage.read(key: _key);

  @override
  Future<void> writeRefreshToken(String token) =>
      _storage.write(key: _key, value: token);

  @override
  Future<void> deleteRefreshToken() => _storage.delete(key: _key);
}

/// Holds Access Token in RAM ONLY and delegates Refresh Token to Keychain/Keystore (AUT-11).
class TokenStore {
  final RefreshTokenStorage _secureStorage;

  String? _accessTokenInMemory;
  String? _roleInMemory;

  TokenStore(this._secureStorage);

  String? get accessToken => _accessTokenInMemory;
  String? get role => _roleInMemory;

  Future<void> saveSession({
    required String accessToken,
    required String refreshToken,
    required String role,
  }) async {
    _accessTokenInMemory = accessToken;
    _roleInMemory = role;
    await _secureStorage.writeRefreshToken(refreshToken);
  }

  void updateAccessTokenOnly(String accessToken) {
    _accessTokenInMemory = accessToken;
  }

  Future<String?> getRefreshToken() => _secureStorage.readRefreshToken();

  Future<void> clear() async {
    _accessTokenInMemory = null;
    _roleInMemory = null;
    await _secureStorage.deleteRefreshToken();
  }
}
