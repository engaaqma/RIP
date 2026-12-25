# ADR-0003: Container Resource Limits (`mem_limit`) and Measurement Plan

- **Status:** Accepted (Calibrated with Live Docker Measurements on 2026-12-25)
- **Date:** 2026-12-25
- **Rules Referenced:** `INF-05`, `OPEN-02`, `ARC-01`

## Context
Rule `INF-05` requires setting container `mem_limit` values based on **actual measured idle and load consumption** rather than guessing, while leaving **>= 20% of host RAM free**.
In addition, `OPEN-02` requires deciding production server sizing once Stage 1 local measurements are complete.

## Host Environment (Measured 2026-12-25)
- **OS:** Windows with Docker Desktop / WSL2
- **Total Physical RAM (Observed):** `15.79 GiB` (`16,555,320 KB`) — *(earlier pre-Docker baseline note recorded ~31.82 GiB; calibrated conservatively against current `15.79 GiB` host)*
- **Free Disk:** `C:` = `12.43 GB`, `D:` = `34.74 GB`
- **Container Images (Cached Locally, `ARC-05`):**
  - `container-registry.oracle.com/database/free:latest` (Oracle Free `23.26.4.0.0`)
  - `container-registry.oracle.com/database/ords:latest`
  - `redis:7-alpine` *(kept intentionally to avoid unnecessary re-download)*
  - `infra-api` (FastAPI non-root multi-stage image, `INF-04`)

## Live Measured Usage vs. `mem_limit` (`docker stats --no-stream`)
| Service | `mem_limit` | Idle RAM (`Mem %`) | Idle CPU | Under Light Load RAM (`Mem %`) | Load CPU | PIDs |
|---|---|---|---|---|---|---|
| `rip-oracle` (`FREEPDB1`) | `4g` (`4096 MiB`) | `2.032 GiB` (`50.80%`) | `4.05%` | `2.101 GiB` (`52.52%`) | `3.58%` | `96–98` |
| `rip-ords-apex` (ORDS :8181→8080) | `1536m` | `867.2 MiB` (`56.46%`) | `0.16%` | `879.7 MiB` (`57.27%`) | `0.39%` | `52` |
| `rip-fastapi` (:8001) | `512m` | `58.21 MiB` (`11.37%`) | `0.25%` | `56.38 MiB` (`11.01%`) | `0.24%` | `2–4` |
| `rip-redis` (`127.0.0.1:6379`) | `256m` | `4.535 MiB` (`1.77%`) | `3.92%` | `5.242 MiB` (`2.05%`) | `0.72%` | `6–7` |
| **Total** | **`6.25 GiB`** | **`~2.94 GiB`** | — | **`~3.02 GiB`** | — | — |

## Headroom Evaluation (`INF-05`)
- Sum of configured `mem_limit`: `6.25 GiB` = **`39.6%`** of `15.79 GiB` host RAM, preserving **`60.4%` (`9.54 GiB`)** headroom (comfortably exceeds the `>= 20%` requirement).
- Measured peak under light load (Stages 1–3 test suite + live Oracle/Redis requests): **`~3.02 GiB`** (`19.1%` of host RAM).
- `mem_limit` values in `infra/docker-compose.yml` are kept as-is (`4g`, `1536m`, `256m`, `512m`) for Stages 1–3; `api` and `worker` will be re-measured in Stages 4–6 once Pandas/NumPy/Scikit-learn are added.

## Local Compose Fixes Preserved (Documented in `README.md`)
1. `oracle` healthcheck: `["CMD", "/opt/oracle/checkDBStatus.sh"]`.
2. `ords` `CONN_STRING`: `"oracle:1521/FREEPDB1"`.
3. `ords` `ORACLE_USER_PWD: ${ORACLE_SYS_PASSWORD}` alongside `ORACLE_PWD`.
4. `ords` port mapping: `"${ORDS_PORT:-8181}:8080"` with `ORDS_PORT=8181` in `.env` (port `8080` reserved on Windows).

## Status of `OPEN-02`
- **Stage 1 Measurement:** **Complete.** Minimum recommended production host (for Stage 10 / P13 planning): **4 vCPU, 12–16 GB RAM, ≥ 60 GB SSD** (leaving room for Oracle Free 2 GB SGA+PGA cap + ORDS/APEX JVM + FastAPI/Worker/Scheduler + Redis + Caddy + OS + Data Pump backups).
- Final provider/hosting selection remains **OPEN** for owner sign-off prior to Stage 10 production deployment.
