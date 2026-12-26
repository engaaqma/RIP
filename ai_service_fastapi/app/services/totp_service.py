"""Mandatory Platform Admin TOTP service using pyotp & hashed recovery codes (COM-23)."""

from __future__ import annotations

import secrets

import pyotp

from ai_service_fastapi.app.core.security import hash_sha256
from ai_service_fastapi.app.services.commercial_service import make_qr_png_base64


def generate_totp_enrollment(
    email: str, *, issuer: str = "RIP Platform Admin"
) -> tuple[str, str, str, list[str], list[str]]:
    """Generate TOTP secret, otpauth URI, QR PNG base64, and 10 recovery codes + hashes."""
    secret = pyotp.random_base32()
    totp = pyotp.TOTP(secret)
    uri = totp.provisioning_uri(name=email, issuer_name=issuer)
    qr_b64 = make_qr_png_base64(uri)

    raw_codes: list[str] = []
    hashed_codes: list[str] = []
    for _ in range(10):
        part1 = secrets.token_hex(2).upper()
        part2 = secrets.token_hex(2).upper()
        code = f"{part1}-{part2}"
        raw_codes.append(code)
        hashed_codes.append(hash_sha256(code))

    return secret, uri, qr_b64, raw_codes, hashed_codes


def verify_totp_code(secret: str, code: str) -> bool:
    totp = pyotp.TOTP(secret)
    return bool(totp.verify(code.strip(), valid_window=1))
