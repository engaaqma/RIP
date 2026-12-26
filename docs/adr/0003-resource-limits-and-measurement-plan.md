# ADR-0003: Container Resource Limits (`mem_limit`) and Measurement Plan

- **Status:** Proposed (Pending Live Docker Measurement)
- **Date:** 2026-12-25
- **Rules Referenced:** `INF-05`, `OPEN-02`, `ARC-01`

## Context
Rule `INF-05` requires setting container `mem_limit` values based on **actual measured idle and load consumption** rather than guessing, while leaving **>= 20% of host RAM free**.
In addition, `OPEN-02` requires deciding production server sizing once Stage 1 local measurements are complete.

## Current Host Baseline (Observed 2026-12-25)
- **OS:** Windows (WSL2 / Docker Desktop not yet installed)
- **Total Physical RAM:** ~31.82 GiB (`33,367,696 KB`)
- **Available RAM (idle):** ~19.33 GiB (`20,266,252 KB`)
- **Free Disk:** `C:` = `25.96 GB`, `D:` = `645.09 GB` (Docker/WSL virtual disk should be placed on `D:` because `C:` headroom is tight for Oracle + ORDS/APEX images).

## Initial Baseline Limits in `infra/docker-compose.yml` (To Be Calibrated)
| Service | Initial `mem_limit` | Rationale |
|---|---|---|
| `oracle` (`database/free`) | `4g` | Oracle Free caps SGA+PGA at 2 GB (`ARC-01`), plus OS/listener/APEX PL/SQL overhead |
| `ords` (ORDS + APEX) | `1536m` | JVM + ORDS connection pool + APEX static serving |
| `redis` | `256m` | Rate-limit counters and Arq queue metadata (`maxmemory 192mb`) |
| `api` (FastAPI) | `512m` | Auth + REST API + `oracledb` pool (expands to `1g` in Stage 5/6 for Pandas/ML) |

## Verification Procedure (To Run Once Docker Is Installed)
1. Start the full stack: `docker compose -f infra/docker-compose.yml up -d`.
2. Measure idle usage: `docker stats --no-stream` after all services report healthy.
3. Measure under simulated load (50 concurrent requests via `locust` or `httpx`).
4. Update `infra/docker-compose.yml` `mem_limit` values and record actual observed figures in `docs/resource_measurement_report.md`, resolving `OPEN-02`.
