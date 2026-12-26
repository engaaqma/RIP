import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'api_client.dart';
import 'token_store.dart';

final refreshStorageProvider = Provider<RefreshTokenStorage>(
  (ref) => SecureRefreshTokenStorage(),
);

final tokenStoreProvider = Provider<TokenStore>(
  (ref) => TokenStore(ref.watch(refreshStorageProvider)),
);

final apiClientProvider = Provider<ApiClient>(
  (ref) => ApiClient(tokenStore: ref.watch(tokenStoreProvider)),
);

class AuthState {
  final bool isAuthenticated;
  final bool isLoading;
  final String? role;
  final String? errorMessage;

  const AuthState({
    this.isAuthenticated = false,
    this.isLoading = false,
    this.role,
    this.errorMessage,
  });

  AuthState copyWith({
    bool? isAuthenticated,
    bool? isLoading,
    String? role,
    String? errorMessage,
  }) {
    return AuthState(
      isAuthenticated: isAuthenticated ?? this.isAuthenticated,
      isLoading: isLoading ?? this.isLoading,
      role: role ?? this.role,
      errorMessage: errorMessage,
    );
  }
}

class AuthController extends StateNotifier<AuthState> {
  final ApiClient _client;
  final TokenStore _tokenStore;

  AuthController(this._client, this._tokenStore) : super(const AuthState());

  Future<bool> login(String email, String password) async {
    state = state.copyWith(isLoading: true, errorMessage: null);
    try {
      final res = await _client.postJson('/api/v1/auth/login', {
        'email': email.trim().toLowerCase(),
        'password': password,
      }, withAuth: false);
      final access = res['access_token'] as String? ?? '';
      final refresh = res['refresh_token'] as String? ?? '';
      final role = res['role'] as String? ?? 'viewer';
      if (access.isEmpty || refresh.isEmpty) {
        state = state.copyWith(
          isLoading: false,
          errorMessage: 'استجابة الدخول غير مكتملة. حاول مجدداً.',
        );
        return false;
      }
      await _tokenStore.saveSession(
        accessToken: access,
        refreshToken: refresh,
        role: role,
      );
      state = AuthState(isAuthenticated: true, isLoading: false, role: role);
      return true;
    } on ApiException catch (e) {
      state = state.copyWith(isLoading: false, errorMessage: e.messageAr);
      return false;
    } catch (_) {
      state = state.copyWith(
        isLoading: false,
        errorMessage: 'حدث خطأ غير متوقع أثناء تسجيل الدخول.',
      );
      return false;
    }
  }

  Future<void> logout() async {
    final refresh = await _tokenStore.getRefreshToken();
    if (refresh != null && refresh.isNotEmpty) {
      try {
        await _client.postJson('/api/v1/auth/logout', {
          'refresh_token': refresh,
        });
      } catch (_) {
        // Clear local session regardless of network state
      }
    }
    await _tokenStore.clear();
    state = const AuthState(isAuthenticated: false);
  }
}

final authControllerProvider = StateNotifierProvider<AuthController, AuthState>(
  (ref) => AuthController(
    ref.watch(apiClientProvider),
    ref.watch(tokenStoreProvider),
  ),
);
