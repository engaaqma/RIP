# ADR-0004: Login Identifier and APEX Authentication (`OPEN-01`)

- **Status:** Accepted (Owner Decision `D-08`)
- **Date:** 2026-12-25
- **Rules Referenced:** `AUT-01`, `AUT-03`, `AUT-12`, `AUT-13`, `OPEN-01`

## Context
Section 20.3 (`OPEN-01`) required an owner decision before Stage 3 on:
1. What login identifier users enter (email, phone, or username; sequential numeric IDs are prohibited).
2. Confirming that password verification happens exclusively through FastAPI (`AUT-01`, `AUT-12`) rather than directly inside Oracle PL/SQL.

## Decision
- **Login Identifier:** **Email address (`email`)**, normalized (trimmed and lowercased) and unique across active/non-deleted users.
- **Authentication Authority:** **FastAPI (`POST /api/v1/auth/login`)** is the sole authentication engine using `argon2id` (`AUT-03`). Oracle APEX uses a Custom Authentication Scheme that calls FastAPI **server-side only** via `pkg_api_bridge` (`AUT-12`, `AUT-13`) and stores `rip_session_id` and tokens in restricted server-side session items.

## Consequences
- `users.email` is `NOT NULL` with a case-insensitive unique index (`LOWER(email)`) on non-deleted rows.
- `OPEN-01` is marked **RESOLVED** in `docs/PROJECT_RULES.md` and `docs/PROGRESS.md`.
