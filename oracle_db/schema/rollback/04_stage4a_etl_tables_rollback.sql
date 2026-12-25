-- Rollback script for 04_stage4a_etl_tables.sql (COD-09)
WHENEVER SQLERROR CONTINUE
DROP VIEW RIP_OWNER.v_data_quality_issues;
DROP VIEW RIP_OWNER.v_ingestion_jobs;
DROP VIEW RIP_OWNER.v_uploaded_files;
DROP TABLE RIP_OWNER.data_quality_issues CASCADE CONSTRAINTS;
DROP TABLE RIP_OWNER.ingestion_jobs CASCADE CONSTRAINTS;
DROP TABLE RIP_OWNER.uploaded_files CASCADE CONSTRAINTS;
