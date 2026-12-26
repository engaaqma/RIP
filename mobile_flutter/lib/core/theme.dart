import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

/// Sage & Saffron Palette (FLT-06) with WCAG AA contrast.
class RipPalette {
  RipPalette._();

  // Light
  static const Color lightPrimary = Color(0xFF1F4E3D);
  static const Color lightSecondary = Color(0xFFD4A24C);
  static const Color lightBackground = Color(0xFFFAF7F2);
  static const Color lightSurface = Color(0xFFFFFFFF);
  static const Color lightText = Color(0xFF18231E);

  // Dark
  static const Color darkBackground = Color(0xFF0F1512);
  static const Color darkSurface = Color(0xFF17201B);
  static const Color darkPrimary = Color(0xFF4FA383);
  static const Color darkSecondary = Color(0xFFE0B563);
  static const Color darkText = Color(0xFFEEF3F0);
}

ThemeData buildRipLightTheme() {
  const scheme = ColorScheme.light(
    primary: RipPalette.lightPrimary,
    onPrimary: Colors.white,
    secondary: RipPalette.lightSecondary,
    onSecondary: Color(0xFF141A17),
    surface: RipPalette.lightSurface,
    onSurface: RipPalette.lightText,
  );
  return ThemeData(
    useMaterial3: true,
    fontFamily: 'RIPArabic',
    colorScheme: scheme,
    scaffoldBackgroundColor: RipPalette.lightBackground,
    cardTheme: const CardThemeData(
      color: RipPalette.lightSurface,
      elevation: 0,
      margin: EdgeInsets.symmetric(vertical: 6),
    ),
  );
}

ThemeData buildRipDarkTheme() {
  const scheme = ColorScheme.dark(
    primary: RipPalette.darkPrimary,
    onPrimary: Color(0xFF0F1512),
    secondary: RipPalette.darkSecondary,
    onSecondary: Color(0xFF0F1512),
    surface: RipPalette.darkSurface,
    onSurface: RipPalette.darkText,
  );
  return ThemeData(
    useMaterial3: true,
    fontFamily: 'RIPArabic',
    colorScheme: scheme,
    scaffoldBackgroundColor: RipPalette.darkBackground,
    cardTheme: const CardThemeData(
      color: RipPalette.darkSurface,
      elevation: 0,
      margin: EdgeInsets.symmetric(vertical: 6),
    ),
  );
}

final themeModeProvider = StateProvider<ThemeMode>((ref) => ThemeMode.system);
final localeProvider = StateProvider<Locale>((ref) => const Locale('ar'));
