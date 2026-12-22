"""Settings validation and database engine construction."""
from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import text

from src.registry.db import Base, SessionLocal, build_engine, get_db
from src.shared.config import DEFAULT_API_KEY, Settings, settings

PROD_OK = dict(
    app_env="production",
    backend_api_key="s3cret-key",
    backend_evidence_capture_url="http://backend:8000/api/v1/evidence/capture",
    require_evidence_capture=True,
    database_url="postgresql+psycopg2://u:p@db:5432/x",
    dedup_backend="redis",
)


class TestSettings:
    def test_defaults_are_safe_for_development(self):
        s = Settings(_env_file=None)
        assert s.app_env == "development" and s.max_retries == 3 and s.max_redirects == 5
        assert s.tor_socks_proxy == "" and s.dedup_backend == "memory"

    def test_valid_production_config(self):
        assert Settings(_env_file=None, **PROD_OK).app_env == "production"

    @pytest.mark.parametrize(
        "override, message",
        [
            ({"backend_api_key": DEFAULT_API_KEY}, "BACKEND_API_KEY"),
            ({"database_url": "sqlite:///x.db"}, "SQLite"),
            ({"dedup_backend": "memory"}, "DEDUP_BACKEND"),
        ],
    )
    def test_production_rejects_unsafe_values(self, override, message):
        with pytest.raises(ValidationError, match=message):
            Settings(_env_file=None, **{**PROD_OK, **override})

    @pytest.mark.parametrize("field", ["max_retries", "crawl_rate_limit", "crawl_concurrency",
                                       "request_timeout", "scheduler_interval_s"])
    def test_numeric_bounds(self, field):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **{field: 0})

    def test_invalid_enum_rejected(self):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, dedup_backend="mongo")

    def test_env_vars_are_read(self, monkeypatch):
        monkeypatch.setenv("MAX_RETRIES", "7")
        assert Settings(_env_file=None).max_retries == 7


class TestEngineBuilder:
    def test_sqlite_memory_works(self):
        eng = build_engine("sqlite:///:memory:")
        with eng.connect() as conn:
            assert conn.execute(text("select 1")).scalar() == 1

    def test_sqlite_file_works(self, tmp_path):
        eng = build_engine(f"sqlite:///{(tmp_path / 'x.db').as_posix()}")
        with eng.connect() as conn:
            assert conn.execute(text("select 1")).scalar() == 1
        eng.dispose()

    def test_server_database_gets_pool_settings(self):
        eng = build_engine("postgresql+psycopg2://u:p@localhost:5432/x")  # lazy: no connection
        assert eng.pool.size() == settings.db_pool_size
        eng.dispose()

    def test_get_db_yields_and_closes_session(self):
        gen = get_db()
        session = next(gen)
        assert session is not None
        with pytest.raises(StopIteration):
            next(gen)

    def test_metadata_has_registry_tables(self):
        from src.registry import models  # noqa: F401

        assert {"sources", "crawl_jobs"} <= set(Base.metadata.tables)
        assert SessionLocal is not None
