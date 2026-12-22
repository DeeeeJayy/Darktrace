"""Bridge DarkTrace source/job records to the real M2 crawler pipeline."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

CRAWLLER_ROOT = Path(__file__).resolve().parents[3] / "crawller"


def _configure_crawler_environment() -> None:
    data_dir = CRAWLLER_ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault(
        "CRAWLER_DATABASE_URL",
        f"sqlite:///{(data_dir / 'backend_registry.db').as_posix()}",
    )
    os.environ.setdefault(
        "BACKEND_INGEST_URL",
        os.getenv("CRAWLER_INGEST_URL", "http://127.0.0.1:8000/api/v1/ingest"),
    )
    os.environ.setdefault(
        "BACKEND_EVIDENCE_CAPTURE_URL",
        os.getenv("CRAWLER_EVIDENCE_CAPTURE_URL", "http://127.0.0.1:8000/api/v1/evidence/capture"),
    )
    os.environ.setdefault("REQUIRE_EVIDENCE_CAPTURE", "true")
    os.environ.setdefault(
        "TOR_SOCKS_PROXY",
        os.getenv("CRAWLER_TOR_SOCKS_PROXY", ""),
    )
    os.environ.setdefault(
        "BACKEND_API_KEY",
        os.getenv("CRAWLER_INGEST_API_KEY", os.getenv("BACKEND_API_KEY", "mock-api-key")),
    )
    if str(CRAWLLER_ROOT) not in sys.path:
        sys.path.insert(0, str(CRAWLLER_ROOT))


def _crawler_source_type(source_type: str) -> str:
    if source_type in {"forum", "marketplace", "paste", "blog"}:
        return source_type
    return "other"


def run_source_pipeline(source: dict[str, Any], run_id: str) -> dict[str, Any]:
    """Mirror an authorized backend source into the crawler registry and execute it."""
    _configure_crawler_environment()

    from src.pipeline.runner import run_pipeline_for_source
    from src.registry.db import Base, SessionLocal, engine
    from src.registry.models import Source
    from src.registry.service import validate_source_url

    Base.metadata.create_all(bind=engine)
    source_id = source["source_id"]
    url = validate_source_url(source.get("onion_addr") or "")
    auth_ref = source.get("auth_ref")
    if not auth_ref or not auth_ref.strip() or source.get("status") != "active":
        raise ValueError(f"Source {source_id} is not authorized and active")

    with SessionLocal() as session:
        crawler_source = session.get(Source, source_id)
        if crawler_source is None:
            crawler_source = Source(
                id=source_id,
                name=source["name"],
                url=url,
                source_type=_crawler_source_type(source["source_type"]),
                auth_ref=auth_ref,
                auth_note=f"DarkTrace authorization record {auth_ref}",
                is_authorized=True,
                crawl_policy=source.get("crawl_policy") or {},
                is_active=True,
            )
            session.add(crawler_source)
        else:
            crawler_source.name = source["name"]
            crawler_source.url = url
            crawler_source.source_type = _crawler_source_type(source["source_type"])
            crawler_source.auth_ref = auth_ref
            crawler_source.auth_note = f"DarkTrace authorization record {auth_ref}"
            crawler_source.is_authorized = True
            crawler_source.crawl_policy = source.get("crawl_policy") or {}
            crawler_source.is_active = True
        session.commit()

    return run_pipeline_for_source(source_id=source_id, run_id=run_id)
