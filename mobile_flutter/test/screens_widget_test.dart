import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:rip_mobile/core/api_client.dart';
import 'package:rip_mobile/core/providers.dart';
import 'package:rip_mobile/core/theme.dart';
import 'package:rip_mobile/core/token_store.dart';
import 'package:rip_mobile/features/auth/auth_screen.dart';
import 'package:rip_mobile/features/dashboard/dashboard_screen.dart';
import 'package:rip_mobile/features/forecasts/forecasts_screen.dart';
import 'package:rip_mobile/features/inventory/inventory_screen.dart';
import 'package:rip_mobile/features/smart_offers/smart_offers_screen.dart';

class _MemStorage implements RefreshTokenStorage {
  @override
  Future<void> deleteRefreshToken() async {}
  @override
  Future<String?> readRefreshToken() async => null;
  @override
  Future<void> writeRefreshToken(String token) async {}
}

http.Response _utf8Json(Map<String, dynamic> data) {
  return http.Response.bytes(
    utf8.encode(jsonEncode(data)),
    200,
    headers: const {'content-type': 'application/json; charset=utf-8'},
  );
}

Widget _wrap375(Widget child, ApiClient client, {bool dark = false}) {
  return ProviderScope(
    overrides: [
      apiClientProvider.overrideWithValue(client),
      tokenStoreProvider.overrideWithValue(TokenStore(_MemStorage())),
    ],
    child: MediaQuery(
      data: const MediaQueryData(size: Size(375, 812)),
      child: MaterialApp(
        theme: buildRipLightTheme(),
        darkTheme: buildRipDarkTheme(),
        themeMode: dark ? ThemeMode.dark : ThemeMode.light,
        locale: const Locale('ar'),
        supportedLocales: const [Locale('ar'), Locale('en')],
        localizationsDelegates: const [
          GlobalMaterialLocalizations.delegate,
          GlobalWidgetsLocalizations.delegate,
          GlobalCupertinoLocalizations.delegate,
        ],
        home: Scaffold(body: child),
      ),
    ),
  );
}

void main() {
  testWidgets('AuthScreen renders RTL Arabic login on 375px width', (
    tester,
  ) async {
    final client = ApiClient(
      tokenStore: TokenStore(_MemStorage()),
      httpClient: MockClient((_) async => _utf8Json({})),
      rootUrlOverride: 'http://localhost:8001',
    );
    await tester.pumpWidget(_wrap375(const AuthScreen(), client));
    await tester.pumpAndSettle();

    expect(find.text('تسجيل دخول المدير'), findsOneWidget);
    expect(find.byKey(const Key('login_email_field')), findsOneWidget);
    expect(find.byKey(const Key('login_password_field')), findsOneWidget);
  });

  testWidgets(
    'Dashboard, Inventory, Forecasts, Offers render cleanly at 375px',
    (tester) async {
      final mockHttp = MockClient((req) async {
        if (req.url.path == '/api/v1/analytics') {
          return _utf8Json({
            'base_currency': 'YER',
            'total_sales': '15000.00',
            'net_profit': '6000.00',
            'total_orders_count': 12,
            'what_happened_today_ar': 'المبيعات مستقرة اليوم.',
            'daily_series': [
              {'business_date': '2026-12-25', 'total_sales': '15000.00'},
            ],
          });
        }
        if (req.url.path == '/api/v1/inventory') {
          return _utf8Json({
            'items': [
              {
                'item_name': 'طماطم',
                'unit': 'kg',
                'current_qty': '3',
                'reorder_threshold': '5',
                'alert_active': true,
              },
            ],
          });
        }
        if (req.url.path == '/api/v1/ml/forecast') {
          return _utf8Json({
            'status': 'ok',
            'base_currency': 'YER',
            'confidence_score': '0.8500',
            'predictions': [
              {
                'forecast_date': '2026-12-27',
                'min_sales': '12000',
                'max_sales': '18000',
                'is_slump_day': false,
              },
            ],
          });
        }
        if (req.url.path == '/api/v1/ml/clusters') {
          return _utf8Json({
            'status': 'ok',
            'items': [
              {'item_name': 'شاورما', 'cluster': 'star'},
            ],
          });
        }
        if (req.url.path == '/api/v1/offers') {
          return _utf8Json({
            'items': [
              {
                'id': '00000000-0000-0000-0000-000000000001',
                'title_ar': 'عرض ساعات الركود',
                'status': 'new',
                'confidence_score': '0.80',
                'rationale': {'summary_ar': 'طلب منخفض الساعة 15:00'},
                'proposed_discount_pct': '10.00',
                'margin_protection_note_ar': 'محمي بهامش 25%',
              },
            ],
          });
        }
        return _utf8Json({});
      });

      final client = ApiClient(
        tokenStore: TokenStore(_MemStorage()),
        httpClient: mockHttp,
        rootUrlOverride: 'http://localhost:8001',
      );

      await tester.pumpWidget(_wrap375(const DashboardScreen(), client));
      await tester.pumpAndSettle();
      expect(find.text('15000 YER'), findsOneWidget);
      expect(find.text('ماذا حدث اليوم؟'), findsOneWidget);

      await tester.pumpWidget(
        _wrap375(const InventoryScreen(), client, dark: true),
      );
      await tester.pumpAndSettle();
      expect(find.text('طماطم'), findsOneWidget);
      expect(find.text('منخفض'), findsOneWidget);

      await tester.pumpWidget(_wrap375(const ForecastsScreen(), client));
      await tester.pumpAndSettle();
      expect(find.text('أصناف تربحك أكثر'), findsOneWidget);
      expect(find.textContaining('K-Means'), findsNothing);

      await tester.pumpWidget(_wrap375(const SmartOffersScreen(), client));
      await tester.pumpAndSettle();
      expect(find.text('عرض ساعات الركود'), findsOneWidget);
    },
  );
}
