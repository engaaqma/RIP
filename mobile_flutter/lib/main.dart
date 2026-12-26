import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'core/providers.dart';
import 'core/theme.dart';
import 'features/auth/auth_screen.dart';
import 'features/dashboard/dashboard_screen.dart';
import 'features/forecasts/forecasts_screen.dart';
import 'features/inventory/inventory_screen.dart';
import 'features/smart_offers/smart_offers_screen.dart';

void main() {
  runApp(const ProviderScope(child: RipMobileApp()));
}

class RipMobileApp extends ConsumerWidget {
  const RipMobileApp({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final themeMode = ref.watch(themeModeProvider);
    final locale = ref.watch(localeProvider);
    final auth = ref.watch(authControllerProvider);

    return MaterialApp(
      title: 'RIP Manager',
      debugShowCheckedModeBanner: false,
      theme: buildRipLightTheme(),
      darkTheme: buildRipDarkTheme(),
      themeMode: themeMode,
      locale: locale,
      supportedLocales: const [Locale('ar'), Locale('en')],
      localizationsDelegates: const [
        GlobalMaterialLocalizations.delegate,
        GlobalWidgetsLocalizations.delegate,
        GlobalCupertinoLocalizations.delegate,
      ],
      home: auth.isAuthenticated
          ? const ManagerHomeShell()
          : const AuthScreen(),
    );
  }
}

class ManagerHomeShell extends ConsumerStatefulWidget {
  const ManagerHomeShell({super.key});

  @override
  ConsumerState<ManagerHomeShell> createState() => _ManagerHomeShellState();
}

class _ManagerHomeShellState extends ConsumerState<ManagerHomeShell> {
  int _index = 0;

  static const _screens = [
    DashboardScreen(),
    InventoryScreen(),
    ForecastsScreen(),
    SmartOffersScreen(),
  ];

  @override
  Widget build(BuildContext context) {
    final isAr = ref.watch(localeProvider).languageCode == 'ar';
    final titles = isAr
        ? ['لوحة المؤشرات', 'المخزون', 'التوقعات', 'العروض الذكية']
        : ['Dashboard', 'Inventory', 'Forecasts', 'Smart Offers'];

    return Scaffold(
      appBar: AppBar(
        title: Text(titles[_index]),
        actions: [
          IconButton(
            tooltip: isAr ? 'الوضع الليلي' : 'Theme',
            icon: const Icon(Icons.brightness_6_outlined),
            onPressed: () {
              final cur = ref.read(themeModeProvider);
              ref.read(themeModeProvider.notifier).state = cur == ThemeMode.dark
                  ? ThemeMode.light
                  : ThemeMode.dark;
            },
          ),
          IconButton(
            tooltip: isAr ? 'تسجيل الخروج' : 'Sign Out',
            icon: const Icon(Icons.logout),
            onPressed: () => ref.read(authControllerProvider.notifier).logout(),
          ),
        ],
      ),
      body: _screens[_index],
      bottomNavigationBar: NavigationBar(
        selectedIndex: _index,
        onDestinationSelected: (i) => setState(() => _index = i),
        destinations: [
          NavigationDestination(
            icon: const Icon(Icons.dashboard_outlined),
            label: isAr ? 'المؤشرات' : 'Dashboard',
          ),
          NavigationDestination(
            icon: const Icon(Icons.inventory_2_outlined),
            label: isAr ? 'المخزون' : 'Inventory',
          ),
          NavigationDestination(
            icon: const Icon(Icons.auto_graph_outlined),
            label: isAr ? 'التوقعات' : 'Forecasts',
          ),
          NavigationDestination(
            icon: const Icon(Icons.local_offer_outlined),
            label: isAr ? 'العروض' : 'Offers',
          ),
        ],
      ),
    );
  }
}
