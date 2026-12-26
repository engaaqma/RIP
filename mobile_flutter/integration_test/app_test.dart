import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:rip_mobile/main.dart';

/// Android Emulator Integration Test (FLT-09): Login -> Live Dashboard.
/// Run against a live FastAPI instance:
///   flutter test integration_test/app_test.dart \
///     --dart-define=RIP_EMAIL=... --dart-define=RIP_PASSWORD=...
void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  const email = String.fromEnvironment('RIP_EMAIL');
  const password = String.fromEnvironment('RIP_PASSWORD');

  testWidgets('Manager login navigates to live dashboard', (tester) async {
    await tester.pumpWidget(const ProviderScope(child: RipMobileApp()));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('login_email_field')), findsOneWidget);
    if (email.isEmpty || password.isEmpty) {
      return;
    }

    await tester.enterText(find.byKey(const Key('login_email_field')), email);
    await tester.enterText(
      find.byKey(const Key('login_password_field')),
      password,
    );
    await tester.tap(find.byKey(const Key('login_submit_button')));
    await tester.pumpAndSettle(const Duration(seconds: 5));

    expect(find.text('لوحة المؤشرات'), findsOneWidget);
  });
}
