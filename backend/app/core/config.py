"""Centralized environment-based configuration for DataVision AI."""

from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "DataVision AI"
    app_env: Literal["development", "staging", "production", "test"] = "development"
    debug: bool = False
    log_level: str = "INFO"
    api_v1_prefix: str = "/api/v1"

    backend_host: str = "0.0.0.0"
    backend_port: int = 8000
    cors_origins: str = "http://localhost:5173,http://localhost:3000,http://localhost:8080"
    frontend_url: str = "http://localhost:5173"
    trusted_hosts: str = "localhost,127.0.0.1,testserver"
    trusted_proxy_cidrs: str = ""

    # Database (conservative pool sizes to stay safely below PG max_connections=100)
    database_url: str = "postgresql+psycopg://datavision_app:datavision_app_dev_pw@127.0.0.1:5432/datavision"
    database_migration_url: str = "postgresql+psycopg://datavision_owner:datavision_owner_dev_pw@127.0.0.1:5432/datavision"
    db_pool_size: int = 5
    db_max_overflow: int = 5

    # Security & JWT
    jwt_secret_key: str = Field(default_factory=lambda: secrets.token_urlsafe(48))
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 14
    encryption_key: str = ""
    cookie_secure: bool = False
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"

    # Rate Limiting (distributed Redis for prod; memory fallback for local dev)
    rate_limit_enabled: bool = True
    rate_limit_backend: Literal["auto", "redis", "memory"] = "auto"
    redis_url: str = ""
    rate_limit_fail_closed: bool = True
    rate_limit_default_per_minute: int = 180
    rate_limit_auth_per_minute: int = 20
    rate_limit_login_account_per_5min: int = 10
    rate_limit_upload_per_minute: int = 20
    rate_limit_share_per_minute: int = 60

    # Storage & Resource Limits
    storage_backend: Literal["local", "s3"] = "local"
    storage_dir: Path = Path("./storage")
    temp_dir: Path = Path("./tmp")
    s3_endpoint_url: str = ""
    s3_bucket: str = ""
    s3_region: str = "auto"
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_prefix: str = "datavision"

    max_upload_mb: int = 100
    max_rows: int = 1_000_000
    max_columns: int = 200
    max_zip_expansion_ratio: int = 20
    max_concurrent_jobs_per_org: int = 3
    query_timeout_seconds: int = 15
    analysis_timeout_seconds: int = 120
    duckdb_memory_limit: str = "512MB"
    duckdb_threads: int = 2
    worker_poll_interval_seconds: float = 1.0
    worker_stale_job_seconds: int = 180
    worker_heartbeat_max_age_seconds: int = 35
    worker_retry_base_seconds: int = 5
    worker_id: str = "worker-1"

    # AI Provider
    ai_provider: Literal["groq", "deterministic"] = "groq"
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_timeout_seconds: int = 30
    groq_max_retries: int = 2

    # Email
    email_backend: Literal["console", "smtp"] = "console"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from_email: str = "noreply@datavision.local"
    smtp_use_tls: bool = True

    # Connectors
    allow_private_connector_hosts: bool = False
    connector_max_rows: int = 100_000
    connector_timeout_seconds: int = 20

    # Observability
    sentry_dsn: str = ""

    @field_validator("storage_dir", "temp_dir", mode="before")
    @classmethod
    def _coerce_path(cls, value: str | Path) -> Path:
        return Path(value)

    @field_validator("database_url", "database_migration_url", mode="before")
    @classmethod
    def _normalize_postgres_scheme(cls, value: str) -> str:
        if isinstance(value, str):
            if value.startswith("postgres://"):
                return "postgresql+psycopg://" + value[len("postgres://"):]
            if value.startswith("postgresql://"):
                return "postgresql+psycopg://" + value[len("postgresql://"):]
        return value

    @model_validator(mode="after")
    def _validate_production(self) -> "Settings":
        if self.app_env == "production":
            if len(self.jwt_secret_key) < 32 or "change_me" in self.jwt_secret_key.lower():
                raise ValueError("JWT_SECRET_KEY must be a strong >=32 char secret in production")
            if not self.encryption_key or "change_me" in self.encryption_key.lower():
                raise ValueError("ENCRYPTION_KEY must be configured in production")
            if "dev_pw" in self.database_url.lower() or "change_me" in self.database_url.lower():
                raise ValueError("DATABASE_URL must not use default dev/placeholder credentials in production")
            if self.debug:
                raise ValueError("DEBUG must be false in production")
            if self.storage_backend == "s3" and (not self.s3_bucket or not self.s3_access_key_id or not self.s3_secret_access_key):
                raise ValueError("S3_BUCKET, S3_ACCESS_KEY_ID, and S3_SECRET_ACCESS_KEY are required when STORAGE_BACKEND=s3")
            if self.rate_limit_backend == "redis" and not self.redis_url:
                raise ValueError("REDIS_URL is required when RATE_LIMIT_BACKEND=redis")
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def trusted_host_list(self) -> list[str]:
        return [h.strip() for h in self.trusted_hosts.split(",") if h.strip()]

    @property
    def trusted_proxy_cidr_list(self) -> list[str]:
        return [c.strip() for c in self.trusted_proxy_cidrs.split(",") if c.strip()]

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
