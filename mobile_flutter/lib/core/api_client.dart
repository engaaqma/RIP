import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:http/http.dart' as http;

import 'api_config.dart';
import 'token_store.dart';

class ApiException implements Exception {
  final int statusCode;
  final String code;
  final String messageAr;

  const ApiException({
    required this.statusCode,
    required this.code,
    required this.messageAr,
  });

  @override
  String toString() => messageAr;
}

/// Central HTTP client injecting Bearer token, single-retry refresh on 401,
/// and Arabic error mapping (FLT-03, UX-02, UX-09).
class ApiClient {
  final http.Client _http;
  final TokenStore _tokenStore;
  final String _rootUrl;

  ApiClient({
    required TokenStore tokenStore,
    http.Client? httpClient,
    String? rootUrlOverride,
  }) : _tokenStore = tokenStore,
       _http = httpClient ?? http.Client(),
       _rootUrl = rootUrlOverride ?? ApiConfig.rootUrl;

  Uri _uri(String path, [Map<String, String>? query]) {
    final cleanRoot = _rootUrl.endsWith('/')
        ? _rootUrl.substring(0, _rootUrl.length - 1)
        : _rootUrl;
    final cleanPath = path.startsWith('/') ? path : '/$path';
    return Uri.parse('$cleanRoot$cleanPath').replace(queryParameters: query);
  }

  Map<String, String> _headers({bool withAuth = true}) {
    final map = <String, String>{
      'Content-Type': 'application/json',
      'Accept': 'application/json',
    };
    final token = _tokenStore.accessToken;
    if (withAuth && token != null && token.isNotEmpty) {
      map['Authorization'] = 'Bearer $token';
    }
    return map;
  }

  Future<Map<String, dynamic>> getJson(
    String path, {
    Map<String, String>? query,
  }) async {
    return _executeWithSingleRefresh(
      () => _http
          .get(_uri(path, query), headers: _headers())
          .timeout(ApiConfig.requestTimeout),
    );
  }

  Future<Map<String, dynamic>> postJson(
    String path,
    Map<String, dynamic> body, {
    bool withAuth = true,
  }) async {
    final encoded = jsonEncode(body);
    return _executeWithSingleRefresh(
      () => _http
          .post(
            _uri(path),
            headers: _headers(withAuth: withAuth),
            body: encoded,
          )
          .timeout(ApiConfig.requestTimeout),
      allowRefresh: withAuth,
    );
  }

  Future<Map<String, dynamic>> _executeWithSingleRefresh(
    Future<http.Response> Function() send, {
    bool allowRefresh = true,
  }) async {
    http.Response response;
    try {
      response = await send();
    } on TimeoutException {
      throw const ApiException(
        statusCode: 408,
        code: 'TIMEOUT',
        messageAr: 'انتهت مهلة الاتصال بالخادم. تحقق من الشبكة وحاول مجدداً.',
      );
    } on SocketException {
      throw const ApiException(
        statusCode: 0,
        code: 'NETWORK_ERROR',
        messageAr:
            'تعذر الاتصال بالخادم. تأكد من اتصالك بالإنترنت وحاول مجدداً.',
      );
    } on http.ClientException {
      throw const ApiException(
        statusCode: 0,
        code: 'NETWORK_ERROR',
        messageAr: 'حدث انقطاع في الشبكة أثناء الطلب. حاول مجدداً.',
      );
    }

    if (response.statusCode == 401 && allowRefresh) {
      final refreshed = await _tryRefreshOnce();
      if (refreshed) {
        try {
          response = await send();
        } on TimeoutException {
          throw const ApiException(
            statusCode: 408,
            code: 'TIMEOUT',
            messageAr: 'انتهت مهلة الاتصال بالخادم بعد تجديد الجلسة.',
          );
        } on SocketException {
          throw const ApiException(
            statusCode: 0,
            code: 'NETWORK_ERROR',
            messageAr: 'تعذر الاتصال بالخادم. تأكد من الشبكة وحاول مجدداً.',
          );
        }
      }
    }

    return _decodeOrThrow(response);
  }

  Future<bool> _tryRefreshOnce() async {
    final refreshToken = await _tokenStore.getRefreshToken();
    if (refreshToken == null || refreshToken.isEmpty) {
      return false;
    }
    try {
      final resp = await _http
          .post(
            _uri('/api/v1/auth/refresh'),
            headers: _headers(withAuth: false),
            body: jsonEncode({'refresh_token': refreshToken}),
          )
          .timeout(ApiConfig.requestTimeout);
      if (resp.statusCode == 200) {
        final data = jsonDecode(resp.body) as Map<String, dynamic>;
        final newAccess = data['access_token'] as String?;
        final newRefresh = data['refresh_token'] as String?;
        final role =
            (data['role'] as String?) ?? (_tokenStore.role ?? 'viewer');
        if (newAccess != null && newRefresh != null) {
          await _tokenStore.saveSession(
            accessToken: newAccess,
            refreshToken: newRefresh,
            role: role,
          );
          return true;
        }
      }
      await _tokenStore.clear();
      return false;
    } catch (_) {
      return false;
    }
  }

  Map<String, dynamic> _decodeOrThrow(http.Response response) {
    Map<String, dynamic> decoded = {};
    if (response.body.isNotEmpty) {
      try {
        final raw = jsonDecode(response.body);
        if (raw is Map<String, dynamic>) {
          decoded = raw;
        }
      } catch (_) {
        // Non-JSON error body handled below
      }
    }
    if (response.statusCode >= 200 && response.statusCode < 300) {
      return decoded;
    }

    final serverMsg = decoded['message'] as String?;
    final code = (decoded['code'] as String?) ?? 'HTTP_${response.statusCode}';
    final fallbackAr = switch (response.statusCode) {
      401 => 'انتهت جلستك أو بيانات الدخول غير صحيحة. سجل الدخول مجدداً.',
      403 => 'ليس لديك صلاحية لتنفيذ هذا الإجراء.',
      404 => 'المورد المطلوب غير موجود.',
      429 => 'تم إرسال طلبات كثيرة. انتظر قليلاً وحاول مجدداً.',
      >= 500 => 'حدث خلل مؤقت في الخادم. حاول مجدداً بعد قليل.',
      _ => 'تعذر إتمام الطلب. تحقق من البيانات وحاول مجدداً.',
    };
    throw ApiException(
      statusCode: response.statusCode,
      code: code,
      messageAr: (serverMsg != null && serverMsg.trim().isNotEmpty)
          ? serverMsg
          : fallbackAr,
    );
  }
}
