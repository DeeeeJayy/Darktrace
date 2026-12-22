"""Central configuration loaded from environment / .env file."""
from __future__ import annotations

from typing import Literal

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_API_KEY = "mock-api-key"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Deployment environment. "production" enables stricter validation below.
    app_env: Literal["development", "test", "production"] = "development"

    # Database
    database_url: str = Field(
        default="postgresql+psycopg2://cyart:cyart@localhost:5432/darkweb",
        validation_alias=AliasChoices("CRAWLER_DATABASE_URL", "DATABASE_URL"),
    )
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)

    # Redis / Celery
    redis_url: str = "redis://localhost:6379/0"

    # Backend ingestion
    backend_ingest_url: str = "http://localhost:8001/api/v1/ingest"
    backend_api_key: str = DEFAULT_API_KEY
    backend_evidence_capture_url: str = ""
    require_evidence_capture: bool = False
    crawler_build: str = "CyArt-M2-Crawler/1.0.0"
    ingest_timeout_s: int = Field(default=30, ge=1)

    # SOCKS5 hostname resolution must happen through Tor for .onion names.
    tor_socks_proxy: str = Field(default="", validation_alias=AliasChoices("CRAWLER_TOR_SOCKS_PROXY", "TOR_SOCKS_PROXY"))

    # Logging
    log_level: str = "INFO"

    # Crawl behaviour
    crawl_concurrency: int = Field(default=4, ge=1)       # Celery worker processes
    crawl_rate_limit: int = Field(default=30, ge=1)       # global pages/minute ceiling
    max_retries: int = Field(default=3, ge=1)             # HTTP + Celery retry limit
    retry_backoff_base: float = Field(default=2.0, ge=1.0)  # exponential base (seconds)
    request_timeout: int = Field(default=45, ge=1)        # default per-request timeout (s)
    max_redirects: int = Field(default=5, ge=0)
    max_response_bytes: int = Field(default=10 * 1024 * 1024, ge=1024)
    user_agent: str = "CyArt-M2-Crawler/1.0 (authorized research)"
    robots_cache_ttl_s: int = Field(default=3600, ge=1)

    # Health
    health_check_interval: int = Field(default=300, ge=1)   # seconds between probe sweeps
    health_slow_response_ms: int = 2000        # a single slow success degrades
    health_stale_success_age_s: int = 86400    # last success older than this -> stale
    health_low_success_ratio: float = 0.5      # success ratio below this degrades

    # Scheduler: how often the scheduler scans for due sources
    scheduler_interval_s: int = Field(default=60, ge=1)
    # A queued/running job older than this is considered abandoned
    job_stale_after_s: int = Field(default=3600, ge=1)

    # Dedup store: "memory" (per-process) or "redis" (shared across workers)
    dedup_backend: Literal["memory", "redis"] = "memory"
    dedup_max_entries: int = Field(default=100_000, ge=1)   # exact-hash LRU size (memory backend)
    dedup_near_window: int = Field(default=10_000, ge=1)    # most recent SimHashes compared

    # Config-driven source registration
    sources_config_path: str = "config/sources.json"

    # Crash/resume checkpoint store (file-based SQLite, separate from registry)
    crawl_checkpoint_db: str = "data/crawl_checkpoints.db"

    @model_validator(mode="after")
    def _production_guards(self) -> Settings:
        if self.app_env == "production":
            if self.backend_api_key == DEFAULT_API_KEY:
                raise ValueError("BACKEND_API_KEY must be changed from the default in production")
            if not self.require_evidence_capture or not self.backend_evidence_capture_url:
                raise ValueError("Evidence capture URL and REQUIRE_EVIDENCE_CAPTURE=true are required in production")
            if self.database_url.startswith("sqlite"):
                raise ValueError("DATABASE_URL must not be SQLite in production")
            if self.dedup_backend != "redis":
                raise ValueError("DEDUP_BACKEND must be 'redis' in production (shared across workers)")
        return self


settings = Settings()
