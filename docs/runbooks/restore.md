# دليل النسخ الاحتياطي والاستعادة (`INF-08`)

## 1. سياسة التدوير المعتمدة
- **نسخ يومية:** 7 نسخ (`daily/YYYY-MM-DD`).
- **نسخ أسبوعية:** 4 نسخ (`weekly/YYYY-Www`).
- **نسخ شهرية:** 6 نسخ (`monthly/YYYY-MM`).
- **النطاق المشمول:**
  1. تصدير مخطط `RIP_OWNER` عبر Oracle Data Pump (`expdp`).
  2. أرشيف ملفات التخزين (`StorageBackend` uploads).

## 2. أوامر النسخ الاحتياطي (Oracle Data Pump + Storage)
```bash
# 1) Oracle Data Pump export
expdp SYSTEM/\"$ORACLE_SYSTEM_PWD\"@FREEPDB1 \
  schemas=RIP_OWNER \
  directory=DATA_PUMP_DIR \
  dumpfile=rip_owner_$(date +%F).dmp \
  logfile=rip_owner_$(date +%F).log

# 2) Storage archive + manifest checksum
python scripts/backup_drill.py --mode backup --storage-dir /var/lib/rip/uploads --backup-dir /var/backups/rip
```

## 3. إجراء الاستعادة الفعلية والتحقق
```bash
# 1) استعادة قاعدة البيانات على مثيل نظيف
impdp SYSTEM/\"$ORACLE_SYSTEM_PWD\"@FREEPDB1 \
  schemas=RIP_OWNER \
  directory=DATA_PUMP_DIR \
  dumpfile=rip_owner_YYYY-MM-DD.dmp \
  table_exists_action=REPLACE

# 2) استعادة ملفات التخزين والتحقق من SHA-256 وعدد الصفوف وزمن الاستعادة
python scripts/backup_drill.py --mode restore --backup-file /var/backups/rip/daily/backup_YYYY-MM-DD.zip --restore-dir /tmp/rip_restore_verify
```

## 4. بوابة قبول الاستعادة
1. تطابق `SHA-256` لجميع الملفات المستعادة مع البيان (`manifest.json`).
2. التحقق من عدد الصفوف في `restaurants`, `sales_unified`, `inventory`, `ai_offers`.
3. تشغيل `ut_tenant_isolation.sql` للتأكد من سلامة العزل والصلاحيات بعد الاستعادة.
4. توثيق **زمن الاستعادة الفعلي** في سجل العمليات.
