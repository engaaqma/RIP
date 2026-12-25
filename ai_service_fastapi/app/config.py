"""Application configuration loaded strictly from environment variables (INF-03, SEC-01)."""

from __future__ import annotations

import json
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    app_name: str = "Restaurant Intelligence Platform"
    log_level: str = "INFO"

    api_host: str = "127.0.0.1"
    api_port: int = 8001
    cors_allowed_origins: str = "http://localhost:8000"
    trusted_proxy_ips: str = "127.0.0.1,172.16.0.0/12"
    client_ip_header: str = "X-Forwarded-For"

    # Oracle runtime configuration (NEVER SYS or RIP_OWNER at runtime)
    oracle_dsn: str = "localhost:1521/FREEPDB1"
    oracle_app_user: str = "RIP_APP"
    oracle_app_password: str = ""
    oracle_jobs_user: str = "RIP_JOBS"
    oracle_jobs_password: str = ""
    oracle_pool_min: int = 2
    oracle_pool_max: int = 10
    oracle_pool_increment: int = 1

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # JWT (AUT-04: >= 32 bytes secret, kid rotation)
    jwt_current_kid: str = "v1"
    jwt_secret_v1: str = ""
    jwt_previous_keys_json: str = "{}"
    jwt_algorithm: str = "HS256"
    jwt_access_expire_minutes: int = 15
    jwt_refresh_expire_days: int = 14

    # Argon2id (AUT-03)
    argon2_time_cost: int = 3
    argon2_memory_cost: int = 65536
    argon2_parallelism: int = 2

    # Rate limit & lockout (AUT-07, AUT-08)
    rate_limit_login_max: int = 10
    rate_limit_login_window_seconds: int = 300
    rate_limit_refresh_max: int = 30
    rate_limit_refresh_window_seconds: int = 300
    lockout_threshold: int = 5
    lockout_base_seconds: int = 60
    lockout_max_seconds: int = 3600

    # Stage 4A Upload & Sales ETL Limits (ETL-02, ETL-14, DB-09, DB-14)
    upload_storage_dir: str = "storage/uploads"
    upload_max_bytes: int = 20 * 1024 * 1024
    upload_max_rows: int = 100_000
    upload_max_xlsx_uncompressed_bytes: int = 100 * 1024 * 1024
    upload_max_xlsx_compression_ratio: int = 100
    upload_max_xlsx_entries: int = 2000
    upload_retention_days: int = 30
    etl_mapping_confidence_threshold: float = 0.6
    etl_extra_data_max_bytes: int = 8192
    default_timezone: str = "Asia/Aden"
    default_currency: str = "YER"
    default_cutoff_hour: int = 4

    @field_validator("jwt_secret_v1")
    @classmethod
    def validate_jwt_secret_length(cls, v: str) -> str:
        if v and len(v.encode("utf-8")) < 32:
            raise ValueError("JWT secret must be at least 32 bytes (AUT-04)")
        return v

    def jwt_keyring(self) -> dict[str, str]:
        keys: dict[str, str] = {}
        if self.jwt_secret_v1:
            if len(self.jwt_secret_v1.encode("utf-8")) < 32:
                raise ValueError("JWT secret must be at least 32 bytes (AUT-04)")
            keys[self.jwt_current_kid] = self.jwt_secret_v1
        raw_prev = self.jwt_previous_keys_json.strip()
        if raw_prev:
            parsed = json.loads(raw_prev)
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    if isinstance(k, str) and isinstance(v, str) and len(v.encode("utf-8")) >= 32:
                        keys[k] = v
        return keys

    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_allowed_origins.split(",") if o.strip()]

    def trusted_proxy_networks(self) -> list[str]:
        return [p.strip() for p in self.trusted_proxy_ips.split(",") if p.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
