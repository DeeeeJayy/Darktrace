"""
Pipeline runner: coordinates the full Source -> Backend flow for one source.

Flow:
  Source Registry (auth gate)
  -> Crawl Engine (fetch; enforces the source's crawl policy)
  -> Extraction (parse)
  -> Normalization (normalize)
  -> Quality (validate + dedup, shared across runs)
  -> Backend Ingestion (ingest valid, non-duplicate records)
  -> Metrics update

Incremental state (ETag / Last-Modified / content hash) is only advanced once a
record has been delivered (or deliberately dropped as invalid/duplicate). If
ingestion fails the state is left untouched so the next crawl re-fetches the
content instead of skipping it as "unchanged".
"""
from __future__ import annotations

import re
import threading
import time
import uuid
from collections import deque
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx

from src.crawler.checkpoint import CrawlCheckpointStore
from src.crawler.engine import CrawlEngine, CrawlResult
from src.extraction.parsers import ExtractionResult, get_parser_for
from src.ingestion.client import BackendIngestionClient
from src.monitoring.metrics import PipelineMetrics
from src.normalization.normalizer import normalize
from src.quality.validator import QualityChecker, build_dedup_store
from src.registry.db import SessionLocal
from src.registry.service import AuthorizationError, RegistryService
from src.shared.config import settings
from src.shared.logging import configure_logging, get_logger

log = get_logger(__name__)

# Module-level shared instances (reused across tasks in the same worker process)
_crawl_engine = CrawlEngine()
_ingest_client = BackendIngestionClient()

# Lazy module-level checkpoint store (file-based SQLite) for crash/resume.
# Built on first use from settings.crawl_checkpoint_db; tests pass their own.
_checkpoint_store: CrawlCheckpointStore | None = None

# Shared quality checker: dedup state must outlive a single pipeline run,
# otherwise duplicates across sources/runs can never be detected.
_quality_checker: QualityChecker | None = None
_init_lock = threading.Lock()

_MAX_PAGES_PER_RUN = 500
_MAX_DEPTH_PER_RUN = 5


def _crawl_bounds(policy: dict[str, Any] | None) -> tuple[int, int]:
    """Return bounded page/depth limits; the seed is always depth zero."""
    policy = policy or {}
    try:
        max_pages = int(policy.get("max_pages", 100))
    except (TypeError, ValueError):
        max_pages = 1
    try:
        max_depth = int(policy.get("depth", 1))
    except (TypeError, ValueError):
        max_depth = 0
    return max(1, min(max_pages, _MAX_PAGES_PER_RUN)), max(0, min(max_depth, _MAX_DEPTH_PER_RUN))


def _same_origin_url(seed_url: str, candidate: str) -> str | None:
    """Resolve a link and keep only HTTP(S) URLs on the exact seed origin."""
    try:
        resolved = urldefrag(urljoin(seed_url, candidate.strip()))[0]
        seed, target = urlsplit(seed_url), urlsplit(resolved)
        seed_port = seed.port or (443 if seed.scheme == "https" else 80)
        target_port = target.port or (443 if target.scheme == "https" else 80)
        if (target.scheme not in {"http", "https"} or target.username or target.password
                or target.hostname != seed.hostname or target_port != seed_port
                or target.scheme != seed.scheme):
            return None
        return resolved
    except (ValueError, AttributeError):
        return None


def _review_signals(title: str | None, content: str) -> list[dict[str, Any]]:
    """Low-confidence keyword cues for analyst review, never an automated verdict."""
    text = f"{title or ''}\n{content}".casefold()
    cues = {
        "credential_exposure": ("password dump", "credential dump", "stealer log", "combo list"),
        "ransomware_activity": ("ransomware", "decryptor", "ransom note", "victim data"),
        "access_broker_activity": ("initial access", "access for sale", "rdp access", "vpn access"),
        "malware_trade": ("botnet for sale", "malware for sale", "exploit for sale", "c2 panel"),
        "drug_trade": (
            "controlled substance", "controlled substances", "drug for sale", "drugs for sale",
            "drug vendor", "drug marketplace", "drug listing", "narcotics for sale", "narcotic vendor",
            "opioids for sale", "opioid sales", "fentanyl for sale", "heroin for sale", "cocaine for sale",
            "methamphetamine for sale", "meth for sale", "mdma for sale", "ecstasy for sale",
            "cannabis for sale", "synthetic cannabinoids", "prescription drugs for sale", "pills for sale",
            "stimulants for sale", "powder for sale", "bulk narcotics", "illicit pharmacy",
            "unlicensed pharmacy", "fake prescription", "counterfeit medicine", "illegal drugs",
            "banned substances", "drug shipment", "drug trafficking", "wholesale pills", "pill delivery",
            "drug market", "narcotics market", "restricted medication", "unregulated medicine",
            "pharmaceutical diversion", "controlled medication", "drug sales", "substance sales",
        ),
        "weapons_trade": (
            "firearms for sale", "firearm for sale", "gun for sale", "guns for sale", "buy a gun",
            "rifle for sale", "handgun for sale", "pistol for sale", "ammunition for sale", "ammo for sale",
            "ammunition vendor", "weapons for sale", "weapon listing", "firearm vendor", "unregistered firearm",
            "ghost gun", "converted firearm", "gun marketplace", "arms dealer", "small arms",
            "explosives for sale", "detonators for sale", "restricted weapons", "military weapons",
            "firearm shipment", "weapon trafficking", "weapons market", "illegal firearm",
            "stolen firearms", "assault rifle for sale", "gun parts for sale", "ammo listing",
            "weapon vendor", "firearms marketplace", "unlicensed gun seller", "illegal arms trade",
            "firearm sales", "weapon sales", "explosive materials for sale", "prohibited weapon",
            "unregistered guns", "firearm listing", "weapons dealer", "arms trafficking",
        ),
        "human_trafficking": (
            "human trafficking", "trafficking victims", "people for sale", "person for sale",
            "forced labor", "forced labour", "sex trafficking", "child trafficking", "people smuggling",
            "migrant smuggling", "trafficked persons", "trafficked victims", "human sale", "labor trafficking",
            "labour trafficking", "forced prostitution", "commercial sexual exploitation", "exploitation of minors",
            "trafficking network", "trafficking operation", "trafficking service", "victim transport",
            "coerced labor", "coerced labour", "debt bondage", "involuntary servitude", "domestic servitude",
            "forced marriage", "child exploitation", "sexual exploitation", "recruitment trafficking",
            "trafficking route", "trafficking victims for sale", "exploited workers", "forced work",
            "unlawful recruitment", "labor exploitation", "labour exploitation", "trafficking ring",
            "human exploitation", "child sale", "sale of persons", "victim recruitment",
        ),
        "stolen_data_trade": (
            "stolen database", "database for sale", "customer records for sale", "personal data for sale",
            "identity records for sale", "payment card dump", "payment cards for sale", "bank logins for sale",
            "account credentials for sale", "data breach records", "leaked credentials", "stolen credentials",
            "compromised accounts", "identity documents for sale", "private records for sale",
            "exposed customer data", "confidential files for sale", "employee records for sale",
            "medical records for sale", "government data leak", "financial data leak", "credit card dump",
        ),
        "counterfeit_trade": (
            "counterfeit documents", "fake identity documents", "forged passport", "fake passport for sale",
            "counterfeit currency", "fake banknotes", "forged certificate", "counterfeit goods for sale",
            "fake license for sale", "forged identity", "counterfeit identification", "fake identity card",
            "forged documents for sale", "counterfeit product listing", "fake credentials for sale",
            "fraudulent documents", "counterfeit medicine sales", "fake travel documents",
        ),
    }
    signals = []
    for category, terms in cues.items():
        matched = [term for term in terms if re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text)]
        if matched:
            signals.append({
                "category": category,
                "matched_terms": matched,
                "source": "keyword_heuristic",
                "confidence": "low",
                "requires_analyst_review": True,
            })
    return signals


def _get_default_checkpoint_store() -> CrawlCheckpointStore:
    global _checkpoint_store
    with _init_lock:
        if _checkpoint_store is None:
            _checkpoint_store = CrawlCheckpointStore(settings.crawl_checkpoint_db)
        return _checkpoint_store


def get_quality_checker() -> QualityChecker:
    """Return the process-wide QualityChecker (store chosen by DEDUP_BACKEND)."""
    global _quality_checker
    with _init_lock:
        if _quality_checker is None:
            _quality_checker = QualityChecker(build_dedup_store())
        return _quality_checker


def run_pipeline_for_source(
    source_id: str,
    run_id: str | None = None,
    checkpoint_store: CrawlCheckpointStore | None = None,
    quality: QualityChecker | None = None,
) -> dict[str, Any]:
    """
    Run the complete pipeline for one source.
    Returns a metrics dict.
    Raises AuthorizationError if the source has no valid auth record.
    """
    run_id = run_id or str(uuid.uuid4())[:8]
    configure_logging(run_id=run_id)

    metrics = PipelineMetrics(run_id=run_id)
    db = SessionLocal()
    registry = RegistryService(db)
    checker = quality if quality is not None else get_quality_checker()
    store = checkpoint_store if checkpoint_store is not None else _get_default_checkpoint_store()
    job_id: str | None = None

    def _finish(state: str, error: str | None = None) -> None:
        if job_id:
            registry.update_job(job_id, state=state, stats=metrics.to_dict(), error=error,
                                finished_at=datetime.now(UTC))

    try:
        # 1. Authorization gate
        source = registry.get_source(source_id)
        if not source:
            raise ValueError(f"Source {source_id} not found")
        if not source.is_queueable():
            raise AuthorizationError(f"Source {source_id} is not authorized for crawling")

        log.info("pipeline_start", source_id=source_id, url=source.url, run_id=run_id)

        job = registry.create_job(source_id=source_id, run_id=run_id)
        job_id = job.id
        registry.update_job(job_id, state="running", started_at=datetime.now(UTC))

        # Record an in-flight checkpoint so an interrupted run can resume.
        store.save_checkpoint(source_id, run_id, source.url, "running")

        # 2. Bounded breadth-first discovery. Only pages on the exact authorized
        # origin are considered; every page shares the source authorization,
        # rate limit, robots policy, response cap, and evidence capture path.
        max_pages, max_depth = _crawl_bounds(source.crawl_policy)
        pending = deque([(source.url, 0)])
        visited = {source.url}
        failures: list[str] = []
        attempted = 0
        root_result: CrawlResult | None = None
        while pending and attempted < max_pages:
            page_url, depth = pending.popleft()
            attempted += 1
            page_run_id = f"{run_id}-{attempted:04d}"
            crawl_result: CrawlResult = _crawl_engine.fetch(
                source_id=source_id,
                url=page_url,
                crawl_run_id=page_run_id,
                policy=source.crawl_policy,
            )
            if page_url == source.url:
                root_result = crawl_result
                registry.update_health(
                    source_id=source_id,
                    success=crawl_result.success or crawl_result.skipped,
                    response_ms=crawl_result.response_ms,
                )
            metrics.record_fetch(success=crawl_result.success, skipped=crawl_result.skipped,
                                 response_ms=crawl_result.response_ms)
            if crawl_result.skipped:
                continue
            if not crawl_result.success:
                failures.append(f"{page_url}: {crawl_result.error or 'fetch failed'}")
                log.warning("pipeline_fetch_failed", source_id=source_id, url=page_url,
                            error=crawl_result.error)
                continue

            # Preserve exact bytes before parsing or normalization. A distinct
            # page_run_id prevents evidence for sibling pages from colliding.
            if settings.require_evidence_capture:
                capture = _ingest_client.capture_evidence(
                    source_id=source_id, auth_ref=source.auth_ref or "",
                    crawl_run_id=page_run_id, source_url=source.url,
                    fetched_url=crawl_result.final_url or crawl_result.url,
                    raw_bytes=crawl_result.raw_bytes, crawler_build=settings.crawler_build,
                )
                if not capture.success:
                    metrics.record_evidence_capture(success=False)
                    failures.append(f"{page_url}: evidence capture failed ({capture.error or capture.status_code})")
                    continue
                metrics.record_evidence_capture(success=True)

            parser = get_parser_for(
                source.source_type,
                content_type=crawl_result.headers.get("content-type"),
                url=crawl_result.url,
                raw_bytes=crawl_result.raw_bytes,
            )
            extraction: ExtractionResult = parser(
                crawl_result.raw_bytes, crawl_result.final_url or crawl_result.url, source.source_type
            )
            metrics.record_extraction(success=extraction.success)
            if not extraction.success:
                log.warning("pipeline_extraction_failed", source_id=source_id,
                            url=page_url, error=extraction.error)

            record = normalize(crawl_result, extraction, source_type=source.source_type)
            record.provenance.source_url = source.url
            record.provenance.fetched_url = crawl_result.final_url or crawl_result.url
            record.extra["crawl_depth"] = depth
            signals = _review_signals(record.title, record.content)
            if signals:
                record.extra["review_signals"] = signals
            metrics.record_normalization(success=record.is_valid)

            qr = checker.check(record)
            metrics.record_quality(valid=qr.is_valid, duplicate=qr.is_duplicate,
                                   dup_type=qr.duplicate_type)
            page_ingest_failed = False
            if qr.is_valid and not qr.is_duplicate:
                ingest_result = _ingest_client.ingest(record)
                metrics.record_ingestion(success=ingest_result.success, skipped=ingest_result.skipped)
                if not ingest_result.success:
                    checker.release(record)
                    page_ingest_failed = True
                    failures.append(f"{page_url}: ingest_failed: {ingest_result.error or ingest_result.status_code}")
            else:
                reason = "invalid" if not qr.is_valid else "duplicate"
                log.info("pipeline_record_skipped", source_id=source_id, url=page_url,
                         reason=reason, errors=qr.validation_errors)

            if page_url == source.url and not page_ingest_failed:
                registry.update_cursor(source_id, {
                    "last_content_hash": crawl_result.content_hash_sha256,
                    "last_run_id": run_id,
                })
                new_etag = crawl_result.headers.get("etag")
                new_lm = crawl_result.headers.get("last-modified")
                if new_etag or new_lm:
                    registry.update_etag(source_id, new_etag, new_lm)

            if depth < max_depth:
                base_url = crawl_result.final_url or crawl_result.url
                for link in extraction.links:
                    next_url = _same_origin_url(source.url, urljoin(base_url, link))
                    if next_url and next_url not in visited:
                        visited.add(next_url)
                        pending.append((next_url, depth + 1))

        if root_result is None:
            failures.insert(0, "authorized seed page was not attempted")
        elif not root_result.success and len(failures) == 1:
            failures[0] = root_result.error or "authorized seed page could not be fetched"
        if failures:
            error = "; ".join(failures[:5])
            if len(failures) > 5:
                error += f"; and {len(failures) - 5} more failure(s)"
            _finish("failed", error)
            store.save_checkpoint(source_id, run_id, source.url, "failed")
            log.error("pipeline_failed", source_id=source_id, pages_attempted=attempted,
                      pages_discovered=len(visited), error=error, **metrics.to_dict())
        else:
            _finish("done")
            store.mark_complete(source_id, run_id)
            log.info("pipeline_done", source_id=source_id, pages_attempted=attempted,
                     pages_discovered=len(visited), max_pages=max_pages, max_depth=max_depth,
                     **metrics.to_dict())
        return metrics.to_dict()

    except AuthorizationError:
        # Gate blocked the run before any checkpoint was written; nothing to resume.
        raise
    except Exception as exc:
        # A crash leaves the 'running' checkpoint in place so resume can pick it up.
        log.error("pipeline_error", source_id=source_id, error=str(exc))
        try:
            _finish("failed", f"{type(exc).__name__}: {exc}")
        except Exception:  # pragma: no cover - never mask the original error
            db.rollback()
        raise
    finally:
        db.close()


def resume_interrupted_crawls(
    checkpoint_store: CrawlCheckpointStore | None = None,
) -> dict[str, Any]:
    """Re-run crawls that were interrupted (left in 'running'/'checkpointed').

    Lists interrupted checkpoints and re-executes each via ``run_pipeline_for_source``
    in-process, reusing the original run_id so the checkpoint row transitions to
    'done' on success. Does not touch the authorization gate or flow shape.

    Only call this when no worker is mid-crawl (e.g. at start-up): a crawl that is
    still running elsewhere would otherwise be executed twice.
    """
    store = checkpoint_store if checkpoint_store is not None else _get_default_checkpoint_store()
    interrupted = store.list_interrupted()
    results: dict[str, Any] = {"interrupted": len(interrupted), "rerun": [], "errors": []}
    log.info("resume_interrupted_start", interrupted=len(interrupted))

    for cp in interrupted:
        source_id = cp["source_id"]
        run_id = cp["run_id"]
        try:
            metrics = run_pipeline_for_source(
                source_id=source_id, run_id=run_id, checkpoint_store=store
            )
            results["rerun"].append({"source_id": source_id, "run_id": run_id, "metrics": metrics})
        except Exception as exc:
            log.error("resume_interrupted_error", source_id=source_id, run_id=run_id,
                      error=str(exc))
            results["errors"].append({"source_id": source_id, "run_id": run_id, "error": str(exc)})

    log.info("resume_interrupted_done", rerun=len(results["rerun"]), errors=len(results["errors"]))
    return results


def probe_source_health(source_id: str) -> dict[str, Any]:
    """Light probe (HEAD, falling back to a streamed GET) that updates health state.

    Only authorized, queueable sources are probed, through the same proxy
    configuration as the crawler. Never follows redirects.
    """
    db = SessionLocal()
    registry = RegistryService(db)
    try:
        source = registry.get_source(source_id)
        if not source:
            return {"error": "not_found"}
        if not source.is_queueable():
            return {"error": "not_authorized", "source_id": source_id}

        t0 = time.monotonic()
        success = False
        try:
            with _crawl_engine._build_client(timeout=10) as client:
                resp = client.head(source.url)
                if resp.status_code in (405, 501):
                    with client.stream("GET", source.url) as get_resp:
                        status = get_resp.status_code
                else:
                    status = resp.status_code
            success = status < 400
        except httpx.HTTPError as exc:
            log.warning("probe_failed", source_id=source_id, error=str(exc))
        response_ms = (time.monotonic() - t0) * 1000

        updated = registry.update_health(
            source_id, success=success, response_ms=response_ms, touch_crawl=False
        )
        return {"source_id": source_id, "health": updated.health_status if updated else "unknown"}
    finally:
        db.close()


def mark_source_dead(source_id: str, error: str) -> None:
    """Deactivate a source after max retries were exceeded (dead-letter)."""
    from src.registry.models import CrawlJob

    db = SessionLocal()
    registry = RegistryService(db)
    try:
        source = registry.get_source(source_id)
        if source:
            source.is_active = False
            source.health_status = "unavailable"
            job = (
                db.query(CrawlJob)
                .filter(CrawlJob.source_id == source_id)
                .order_by(CrawlJob.created_at.desc())
                .first()
            )
            if job:
                job.state = "dead"
                job.error = error[:1000]
            db.commit()
            log.error("source_marked_dead", source_id=source_id, error=error)
    finally:
        db.close()


def schedule_due_sources() -> dict[str, Any]:
    """Enqueue crawl tasks for sources whose crawl frequency has elapsed.

    Skips sources that are currently unavailable (they are handled by
    ``schedule_health_probes``) and sources that already have a live job.
    """
    from src.crawler.queue import crawl_source

    db = SessionLocal()
    registry = RegistryService(db)
    run_id = str(uuid.uuid4())[:8]
    try:
        enqueued = skipped_unavailable = skipped_busy = 0
        for source in registry.list_due_sources():
            if source.health_status == "unavailable":
                skipped_unavailable += 1
                continue
            if registry.has_active_job(source.id):
                skipped_busy += 1
                continue
            crawl_source.apply_async(
                kwargs={"source_id": source.id, "run_id": run_id}, queue="crawl"
            )
            enqueued += 1

        log.info("scheduler_done", enqueued=enqueued, skipped_unavailable=skipped_unavailable,
                 skipped_busy=skipped_busy)
        return {"run_id": run_id, "enqueued": enqueued,
                "skipped_unavailable": skipped_unavailable, "skipped_busy": skipped_busy}
    finally:
        db.close()


def schedule_health_probes() -> dict[str, Any]:
    """Enqueue a health probe for every queueable source currently unavailable,
    so a recovered source returns to the crawl rotation."""
    from src.crawler.queue import health_check_source

    db = SessionLocal()
    registry = RegistryService(db)
    try:
        probes = 0
        for source in registry.list_queueable_sources():
            if source.health_status == "unavailable":
                health_check_source.apply_async(args=[source.id], queue="health")
                probes += 1
        log.info("health_sweep_done", probes=probes)
        return {"probes": probes}
    finally:
        db.close()
