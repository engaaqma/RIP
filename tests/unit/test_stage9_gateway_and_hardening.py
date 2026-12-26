"""Stage 9 tests: API-03 contract parity (:8000 vs :8001), API-10 removal, UX-10 & INF-08."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess  # noqa: S404
import time
from pathlib import Path

import httpx

from scripts.backup_drill import create_backup_archive, restore_and_verify
from scripts.generate_demo_dataset import generate_demo_csv

ROOT = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_ready(url: str, timeout: float = 8.0) -> None:
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        try:
            r = httpx.get(url, timeout=1.0)
            if r.status_code == 200:
                return
        except Exception:  # noqa: S110
            pass
        time.sleep(0.15)
    raise AssertionError(f"Service did not become ready at {url}")


def test_laravel_gateway_stateless_and_contract_parity_api_03() -> None:
    """Verify API-03 & API-09: identical HTTP status & JSON structure on FastAPI vs Laravel."""
    laravel_dir = ROOT / "backend_laravel"
    assert (laravel_dir / "routes" / "api.php").exists()
    assert (laravel_dir / "app" / "Services" / "FastApiBridgeService.php").exists()

    # Zero DB migrations or auth models in backend_laravel (AUT-01, API-09)
    for php_file in laravel_dir.rglob("*.php"):
        txt = php_file.read_text(encoding="utf-8")
        assert "CREATE TABLE" not in txt.upper()
        assert "PDO" not in txt

    api_port = _free_port()
    gw_port = _free_port()

    env_api = os.environ.copy()
    env_api["PYTHONPATH"] = str(ROOT)
    api_proc = subprocess.Popen(  # noqa: S603
        [
            "/home/antigravity/RIP/.venv/bin/python",
            "-m",
            "uvicorn",
            "ai_service_fastapi.app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(api_port),
        ],
        cwd=str(ROOT),
        env=env_api,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    env_gw = os.environ.copy()
    env_gw["FASTAPI_UPSTREAM_URL"] = f"http://127.0.0.1:{api_port}"
    php_bin = shutil.which("php") or "/usr/bin/php"
    gw_proc = subprocess.Popen(  # noqa: S603
        [php_bin, "-S", f"127.0.0.1:{gw_port}", "backend_laravel/public/index.php"],
        cwd=str(ROOT),
        env=env_gw,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    try:
        _wait_ready(f"http://127.0.0.1:{api_port}/healthz")
        _wait_ready(f"http://127.0.0.1:{gw_port}/healthz")

        for method, path, payload in [
            ("GET", "/healthz", None),
            ("GET", "/api/v1/analytics", None),  # 401 unauthorized envelope
            ("POST", "/api/v1/auth/login", {"email": "bad"}),  # 422 validation envelope
        ]:
            if method == "GET":
                r_api = httpx.get(f"http://127.0.0.1:{api_port}{path}", timeout=5.0)
                r_gw = httpx.get(f"http://127.0.0.1:{gw_port}{path}", timeout=5.0)
            else:
                r_api = httpx.post(f"http://127.0.0.1:{api_port}{path}", json=payload, timeout=5.0)
                r_gw = httpx.post(f"http://127.0.0.1:{gw_port}{path}", json=payload, timeout=5.0)

            assert r_api.status_code == r_gw.status_code
            assert set(r_api.json().keys()) == set(r_gw.json().keys())
            if "code" in r_api.json():
                assert r_api.json()["code"] == r_gw.json()["code"]
            assert "X-Request-ID" in r_gw.headers

        # /api/v1/integrations/* bypasses Laravel (404 on gateway)
        r_int_gw = httpx.get(f"http://127.0.0.1:{gw_port}/api/v1/integrations/auth-verify")
        assert r_int_gw.status_code == 404
        assert r_int_gw.json()["code"] == "DIRECT_FASTAPI_ONLY"
    finally:
        gw_proc.terminate()
        api_proc.terminate()
        gw_proc.wait(timeout=5)
        api_proc.wait(timeout=5)


def test_automated_laravel_removal_api_10(tmp_path: Path) -> None:
    """Verify API-10: deleting backend_laravel/ in temp copy leaves system 100% functional."""
    temp_repo = tmp_path / "rip_without_laravel"
    shutil.copytree(
        ROOT,
        temp_repo,
        ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", ".pytest_cache", "build"),
    )
    shutil.rmtree(temp_repo / "backend_laravel")
    assert not (temp_repo / "backend_laravel").exists()

    # Verify the 2 BASE_URL config files point directly to FastAPI (not :8000)
    apex_cfg = (temp_repo / "oracle_db" / "apex" / "api_endpoint_config.sql").read_text(
        encoding="utf-8"
    )
    flutter_cfg = (temp_repo / "mobile_flutter" / "lib" / "core" / "api_config.dart").read_text(
        encoding="utf-8"
    )
    assert ":8001" in apex_cfg and ":8000" not in apex_cfg
    assert ":8001" in flutter_cfg and ":8000" not in flutter_cfg

    res = subprocess.run(  # noqa: S603
        ["/home/antigravity/RIP/.venv/bin/python", "scripts/ci_checks.py"],
        cwd=str(temp_repo),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr


def test_demo_dataset_and_backup_restore_drill(tmp_path: Path) -> None:
    """Verify UX-10 demo dataset & INF-08 backup/restore SHA-256 parity and timing."""
    demo_csv = generate_demo_csv(tmp_path / "demo.csv")
    lines = demo_csv.read_text(encoding="utf-8-sig").strip().splitlines()
    assert len(lines) > 200

    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir()
    (uploads_dir / "demo.csv").write_bytes(demo_csv.read_bytes())

    backup_zip = create_backup_archive(uploads_dir, tmp_path / "backups", tier="daily")
    assert backup_zip.exists()

    restore_dir = tmp_path / "restored"
    drill = restore_and_verify(backup_zip, restore_dir)
    assert drill.verified is True
    assert drill.files_count == 1
    assert drill.duration_ms >= 0.0
    assert (restore_dir / "demo.csv").read_bytes() == demo_csv.read_bytes()

    for doc in [
        ROOT / "docs" / "demo_script.md",
        ROOT / "docs" / "security_review.md",
        ROOT / "docs" / "runbooks" / "restore.md",
        ROOT / "docs" / "runbooks" / "laravel_removal.md",
        ROOT / "docs" / "user_guide_ar.md",
        ROOT / "docs" / "security_exceptions.md",
    ]:
        assert doc.exists(), f"Missing Stage 9 doc: {doc}"
