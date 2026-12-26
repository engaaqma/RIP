import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:rip_mobile/core/api_client.dart';
import 'package:rip_mobile/core/token_store.dart';

class _InMemoryRefreshStorage implements RefreshTokenStorage {
  String? stored;

  @override
  Future<void> deleteRefreshToken() async => stored = null;

  @override
  Future<String?> readRefreshToken() async => stored;

  @override
  Future<void> writeRefreshToken(String token) async => stored = token;
}

void main() {
  test(
    'TokenStore keeps access token in memory and refresh in secure storage',
    () async {
      final vault = _InMemoryRefreshStorage();
      final store = TokenStore(vault);

      await store.saveSession(
        accessToken: 'acc-1',
        refreshToken: 'ref-1',
        role: 'manager',
      );
      expect(store.accessToken, 'acc-1');
      expect(await store.getRefreshToken(), 'ref-1');
      expect(vault.stored, 'ref-1');

      await store.clear();
      expect(store.accessToken, isNull);
      expect(vault.stored, isNull);
    },
  );

  test(
    'ApiClient injects Bearer token and performs single-retry refresh on 401',
    () async {
      final vault = _InMemoryRefreshStorage();
      final store = TokenStore(vault);
      await store.saveSession(
        accessToken: 'expired-acc',
        refreshToken: 'valid-ref',
        role: 'owner',
      );

      var analyticsCalls = 0;
      var refreshCalls = 0;
      final mockHttp = MockClient((req) async {
        if (req.url.path == '/api/v1/analytics') {
          analyticsCalls++;
          if (analyticsCalls == 1) {
            expect(req.headers['Authorization'], 'Bearer expired-acc');
            return http.Response(jsonEncode({'code': 'UNAUTHORIZED'}), 401);
          }
          expect(req.headers['Authorization'], 'Bearer fresh-acc');
          return http.Response(jsonEncode({'total_orders_count': 5}), 200);
        }
        if (req.url.path == '/api/v1/auth/refresh') {
          refreshCalls++;
          return http.Response(
            jsonEncode({
              'access_token': 'fresh-acc',
              'refresh_token': 'fresh-ref',
              'role': 'owner',
            }),
            200,
          );
        }
        return http.Response('not found', 404);
      });

      final client = ApiClient(
        tokenStore: store,
        httpClient: mockHttp,
        rootUrlOverride: 'http://localhost:8001',
      );
      final res = await client.getJson('/api/v1/analytics');
      expect(res['total_orders_count'], 5);
      expect(analyticsCalls, 2);
      expect(refreshCalls, 1);
      expect(store.accessToken, 'fresh-acc');
      expect(vault.stored, 'fresh-ref');
    },
  );

  test(
    'ApiClient maps network and timeout errors to Arabic messages',
    () async {
      final store = TokenStore(_InMemoryRefreshStorage());
      final offlineHttp = MockClient(
        (_) async => throw const SocketException('offline'),
      );
      final offlineClient = ApiClient(
        tokenStore: store,
        httpClient: offlineHttp,
        rootUrlOverride: 'http://localhost:8001',
      );

      await expectLater(
        offlineClient.getJson('/api/v1/analytics'),
        throwsA(
          isA<ApiException>()
              .having((e) => e.code, 'code', 'NETWORK_ERROR')
              .having((e) => e.messageAr, 'messageAr', contains('الإنترنت')),
        ),
      );

      final slowHttp = MockClient((_) async => throw TimeoutException('slow'));
      final slowClient = ApiClient(
        tokenStore: store,
        httpClient: slowHttp,
        rootUrlOverride: 'http://localhost:8001',
      );
      await expectLater(
        slowClient.getJson('/api/v1/analytics'),
        throwsA(isA<ApiException>().having((e) => e.code, 'code', 'TIMEOUT')),
      );
    },
  );
}
