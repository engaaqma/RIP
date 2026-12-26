"""Stage 7 Playwright E2E Manager Journey for Oracle APEX (APX-09, APX-12, UX-01..10).

Run once ORDS/APEX and FastAPI containers are running:
    RIP_APEX_E2E_URL=http://localhost:8080/ords/r/rip_apex/rip_restaurant \\
    RIP_E2E_EMAIL=manager@example.com \\
    RIP_E2E_PASSWORD=... \\
    python scripts/e2e_apex_playwright.py
"""

from __future__ import annotations

import os
import sys
from typing import Any


def run_e2e_journey() -> int:
    base_url = os.environ.get("RIP_APEX_E2E_URL", "").strip()
    email = os.environ.get("RIP_E2E_EMAIL", "").strip()
    password = os.environ.get("RIP_E2E_PASSWORD", "").strip()
    if not base_url or not email or not password:
        print(
            "Set RIP_APEX_E2E_URL, RIP_E2E_EMAIL, and RIP_E2E_PASSWORD to run APEX E2E.",
            file=sys.stderr,
        )
        return 2

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(locale="ar-YE")
        page: Any = context.new_page()

        # 1. Login page & RTL check
        page.goto(base_url, wait_until="networkidle")
        assert page.locator("html").get_attribute("dir") == "rtl"

        page.fill('input[name="P9999_USERNAME"]', email)
        page.fill('input[name="P9999_PASSWORD"]', password)
        page.click('button[type="submit"]')
        page.wait_for_load_state("networkidle")

        # 2. Verify restricted session item tampering fails (APX-05)
        tamper_url = f"{base_url}?P_RIP_SESSION_ID=00000000000000000000000000000000"
        resp = page.goto(tamper_url, wait_until="networkidle")
        assert resp is not None and resp.status >= 400

        # 3. Verify Dark Mode toggle & human-language UI (APX-09, UX-01)
        page.goto(base_url, wait_until="networkidle")
        page.evaluate("window.RIPApexUI && window.RIPApexUI.toggleTheme()")
        assert page.locator("html").get_attribute("data-theme") == "dark"

        body_text = page.inner_text("body")
        assert "K-Means" not in body_text
        assert "Linear Regression" not in body_text

        browser.close()
    print("APEX Playwright E2E manager journey passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_e2e_journey())
