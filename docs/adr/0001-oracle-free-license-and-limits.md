# ADR-0001: Oracle Database Free License and Technical Limits

- **Status:** Accepted
- **Date:** 2026-12-25
- **Rules Referenced:** `ARC-01`, `ARC-06`, `D-01`, `OPEN-02`

## Context
The platform requires a 100% free relational database supporting SQL, PL/SQL, Application Contexts (`SYS_CONTEXT`), and Oracle APEX (`FREEPDB1` + ORDS). Paid editions (SE2/EE) violate `ARC-01`.

## Decision
Use **Oracle Database 23ai Free** (`container-registry.oracle.com/database/free` / `gvenzl/oracle-free`) with pluggable database `FREEPDB1`, distributed under the **Oracle Free Use Terms and Conditions (FUTC)**.

## Verified License & Technical Limits
1. **Commercial Use:** Permitted under Oracle Free Use Terms and Conditions (FUTC) without license fees; however, Oracle provides **no official support, patches, or security updates** for the Free tier.
2. **CPU Limit:** Maximum **2 CPU threads/cores** for foreground processes.
3. **RAM Limit:** Maximum **2 GB RAM** combined (`SGA + PGA`).
4. **User Data Storage Limit:** Maximum **12 GB** of user data (`ORA-12954` is raised if exceeded).
5. **Instance Limit:** Maximum **1 instance per logical environment** (`ORA-00442` if multiple instances are started in the same logical host/container).
6. **VPD:** Not required (`D-01`/`D-02`); tenant isolation uses `Application Context + Secured Views (WITH CHECK OPTION) + PL/SQL Packages + Restricted Privileges`.

## Consequences & Mitigations (`ARC-06`)
- Because the **12 GB user data ceiling** is shared across all tenant restaurants:
  - No Bronze/raw uncleaned row tables in Oracle (`DB-14`).
  - Original uploaded files live in `StorageBackend` and are purged 30 days after successful processing (`DB-14`).
  - Suspended tenant data is purged/anonymized after 90 days (`COM-20`).
  - Capacity monitoring alerts trigger at **70% (warning = 8.4 GB)** and **85% (critical = 10.2 GB)** (`ARC-06`, `DEF-20`).
  - Server sizing (`OPEN-02`) must account for container overhead + ORDS/APEX + Redis + FastAPI + Worker + Scheduler while preserving >= 20% free host RAM (`INF-05`).
