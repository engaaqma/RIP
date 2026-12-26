"""Stage 8 static & security checks for Flutter mobile app (ARC-27, AUT-11, FLT-01..08)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FLUTTER_DIR = ROOT / "mobile_flutter"


def test_flutter_required_structure_and_5_features() -> None:
    expected = [
        FLUTTER_DIR / "pubspec.yaml",
        FLUTTER_DIR / "lib" / "main.dart",
        FLUTTER_DIR / "lib" / "core" / "api_config.dart",
        FLUTTER_DIR / "lib" / "core" / "api_client.dart",
        FLUTTER_DIR / "lib" / "core" / "token_store.dart",
        FLUTTER_DIR / "lib" / "core" / "theme.dart",
        FLUTTER_DIR / "lib" / "core" / "state_views.dart",
        FLUTTER_DIR / "lib" / "features" / "auth" / "auth_screen.dart",
        FLUTTER_DIR / "lib" / "features" / "dashboard" / "dashboard_screen.dart",
        FLUTTER_DIR / "lib" / "features" / "inventory" / "inventory_screen.dart",
        FLUTTER_DIR / "lib" / "features" / "forecasts" / "forecasts_screen.dart",
        FLUTTER_DIR / "lib" / "features" / "smart_offers" / "smart_offers_screen.dart",
        FLUTTER_DIR / "integration_test" / "app_test.dart",
    ]
    for path in expected:
        assert path.exists(), f"Missing Stage 8 Flutter artifact: {path}"


def test_flutter_base_url_single_source_and_no_shared_preferences() -> None:
    """Enforce ARC-27, FLT-03, FLT-04, AUT-11."""
    for dart_file in (FLUTTER_DIR / "lib").rglob("*.dart"):
        text = dart_file.read_text(encoding="utf-8")
        assert not re.search(r"\bSharedPreferences\b", text), (
            f"SharedPreferences forbidden in {dart_file}"
        )
        assert "shared_preferences" not in text
        if dart_file.name != "api_config.dart":
            assert not re.search(r"\bBASE_URL\b", text), (
                f"BASE_URL forbidden in {dart_file.name} (ARC-27)"
            )

    pubspec = (FLUTTER_DIR / "pubspec.yaml").read_text(encoding="utf-8")
    assert "flutter_riverpod" in pubspec
    assert "flutter_secure_storage" in pubspec
    assert "fl_chart" in pubspec
    assert "RIPArabic" in pubspec

    gradle = (FLUTTER_DIR / "android" / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    assert "minSdk = 26" in gradle
