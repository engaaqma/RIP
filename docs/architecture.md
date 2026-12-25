# معمارية منصة RIP (Architecture Overview)

## 1. تدفق الطلبات والمكوّنات

```mermaid
flowchart LR
    WebUser["مدير / مالك المطعم (متصفح)"] -->|HTTPS / APEX Session| APEX["Oracle APEX + ORDS (RIP_APEX)"]
    MobileUser["مدير المطعم (Android)"] -->|REST + JWT| GW["بوابة Laravel المؤقتة :8000 (المرحلة 9 فقط)"]
    MobileUser -->|REST + JWT (بعد إزالة Laravel)| API
    POS["أنظمة خارجية / POS"] -->|X-API-Key + Idempotency-Key| API["FastAPI Engine :8001"]
    APEX -->|Server-side pkg_api_bridge (AUT-13)| API
    APEX -->|قراءة قوائم محمية فقط| DB[("Oracle Database Free\nFREEPDB1")]
    API -->|RIP_APP + pkg_ctx.set_tenant| DB
    API -->|Rate Limit + Queue| Redis[("Redis")]
    Worker["Arq Worker / Scheduler (RIP_JOBS)"] -->|pkg_ctx.set_job_tenant| DB
    Worker -->|Jobs| Redis
```

## 2. نموذج العزل في Oracle (`Section 4`)

```mermaid
sequenceDiagram
    participant Client as Client (APEX / Flutter / API)
    participant FastAPI as FastAPI (RIP_APP)
    participant Oracle as Oracle FREEPDB1 (pkg_ctx + Views)

    Client->>FastAPI: Request + Bearer JWT (contains sid)
    FastAPI->>FastAPI: Verify JWT signature & kid (AUT-02/04)
    FastAPI->>Oracle: Acquire pooled connection
    FastAPI->>Oracle: CALL pkg_ctx.set_tenant(p_session_id)
    Oracle->>Oracle: Validate session, user, membership, restaurant
    Oracle->>Oracle: Set SYS_CONTEXT('RIP_CTX', 'RESTAURANT_ID' / 'USER_ID' / 'ROLE')
    FastAPI->>Oracle: Query/DML on Secured Views (WITH CHECK OPTION)
    Oracle-->>FastAPI: Tenant-isolated rows only
    FastAPI->>Oracle: FINALLY: CALL pkg_ctx.clear_tenant()
    FastAPI->>Oracle: Release connection back to pool
```

## 3. فصل الحسابات في Oracle (`Section 3.1`)
- `RIP_OWNER`: مالك الكائنات والهجرة فقط (لا يُستخدم وقت التشغيل).
- `RIP_APP`: اتصال FastAPI لطلبات المستخدمين (Views مؤمَّنة + Packages فقط).
- `RIP_APEX`: اتصال تطبيق المطعم في APEX (نفس قيود `RIP_APP`).
- `RIP_ADMIN`: اتصال إدارة المنصة في المراحل الإدارية (بلا أي وصول للمبيعات أو المخزون أو المصروفات).
- `RIP_JOBS`: اتصال العمال والمُجدول (`set_job_tenant`, `DBMS_SCHEDULER`).
