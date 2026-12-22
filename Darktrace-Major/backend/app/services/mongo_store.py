"""MongoDB store for the DarkTrace dev backend (alerts, threats and crawler records).

This is the backend half of ``database/noSQL/``: the collections,
validators and seed data live there (``init-mongo.js``, ``models.py``,
``seed.py``); this module is the only place ``dev_server.py`` talks to
MongoDB from. It uses the shared client in
``database/noSQL/mongo_client.py`` (Motor, async) so there is exactly
one connection setup in the repo.

Collections used here (all in the ``darktrace`` database):
  alerts  — durable home of the alerts dev_server used to keep in Redis
            (``darktrace:alerts`` list). Redis is no longer used by the
            dev backend at all.
  threats — threat-intelligence documents seeded from
            ``python -m database.noSQL.seed``.
  crawler_records — normalized records delivered by the real M2 crawler.

Cross-store references are plain strings: ``alerts.case_id`` /
``threats.case_id`` point at Postgres ``cases.case_id`` and
``threats.assigned_to`` / ``alerts.created_by`` at ``users.usr_id``.
There is no join — the caller does a second lookup when it needs the
Postgres side.

All datetimes are stored as BSON dates and returned as ISO strings.
``_id`` is the human-readable id (``alert_001``, ``thr-001``), so the
API can return it as ``id`` without exposing ObjectIds.
"""

from __future__ import annotations

import hashlib
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from pymongo.errors import DuplicateKeyError

# database/ lives at the repository root, next to backend/.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from database.noSQL.models import Alert as AlertModel  # noqa: E402
from database.noSQL.models import Threat as ThreatModel  # noqa: E402
from database.noSQL.mongo_client import close_mongo, health_check as mongo_health  # noqa: E402
from database.noSQL.mongo_client import init_mongo, mongo  # noqa: E402

__all__ = [
    "init_mongo_store",
    "close_mongo_store",
    "mongo_health_check",
    "create_alert",
    "list_alerts",
    "update_alert_status",
    "alerts_by_severity",
    "list_threats",
    "get_threat",
    "update_threat",
    "insert_threat",
    "insert_crawler_record",
    "list_crawler_records",
    "review_crawler_record",
    "count_crawler_records",
]

SEVERITIES = ("critical", "high", "medium", "low")
THREAT_STATUSES = ("active", "triaged", "contained", "closed", "false_positive")
ALERT_STATUSES = ("active", "acknowledged", "resolved", "false_positive")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    return value


def _alert_out(doc: dict) -> dict:
    return {
        "id": doc["alert_id"],
        "title": doc["title"],
        "severity": doc["severity"],
        "ioc": doc.get("ioc"),
        "type": doc.get("type"),
        "source": doc.get("source"),
        "description": doc.get("description") or "",
        "status": doc.get("status", "active"),
        "threat_id": doc.get("threat_id"),
        "case_id": doc.get("case_id"),
        "sent_to_siem": doc.get("sent_to_siem", False),
        "created_at": _iso(doc.get("created_at")),
    }


def _threat_out(doc: dict) -> dict:
    out = {k: _iso(v) for k, v in doc.items() if k != "_id"}
    out["id"] = doc.get("threat_id", doc.get("_id"))
    return out


async def init_mongo_store() -> None:
    """Connect and create the indexes this backend relies on.

    Validators are applied by ``database/noSQL/init-mongo.js`` (run by
    docker compose on first start, or manually with mongosh); indexes
    are created here too so a manually-started MongoDB still works.
    """
    db = await init_mongo()
    await db["threats"].create_index([("severity", 1), ("detected_at", -1)])
    await db["threats"].create_index([("category", 1), ("detected_at", -1)])
    await db["threats"].create_index([("source.source_id", 1), ("detected_at", -1)])
    await db["threats"].create_index([("status", 1), ("detected_at", -1)])
    await db["threats"].create_index([("case_id", 1)])
    await db["threats"].create_index([("indicators.value", 1)])
    await db["threats"].create_index([("title", "text"), ("description", "text")])
    await db["alerts"].create_index([("severity", 1), ("created_at", -1)])
    await db["alerts"].create_index([("status", 1), ("created_at", -1)])
    await db["alerts"].create_index([("case_id", 1)])
    await db["indicators"].create_index(
        [("type", 1), ("value", 1)], unique=True, name="uniq_indicator"
    )
    await db["crawler_records"].create_index("record_id", unique=True)
    await db["crawler_records"].create_index([("collected_at", -1)])


async def close_mongo_store() -> None:
    await close_mongo()


async def mongo_health_check() -> dict:
    return await mongo_health()


async def _next_alert_seq() -> int:
    db = mongo()
    doc = await db["counters"].find_one_and_update(
        {"_id": "alert"},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=True,
    )
    return doc["seq"]


# ------------------------------------------------------------------ alerts


async def create_alert(
    *,
    title: str,
    severity: str,
    ioc: Optional[str] = None,
    type: Optional[str] = None,
    source: Optional[str] = None,
    description: Optional[str] = None,
    threat_id: Optional[str] = None,
    case_id: Optional[str] = None,
    created_by: Optional[str] = None,
) -> dict:
    """Insert one alert and return its API shape. Raises ValueError on
    a bad severity (the endpoint turns it into a 422)."""
    if severity not in SEVERITIES:
        raise ValueError(f"Invalid severity {severity!r}")
    now = _now()
    seq = await _next_alert_seq()
    alert_id = f"alert_{seq:03d}"
    doc = AlertModel(
        alert_id=alert_id,
        title=title,
        severity=severity,  # type: ignore[arg-type]
        type=type,
        ioc=ioc,
        source=source,
        description=description or "",
        threat_id=threat_id,
        case_id=case_id,
        created_by=created_by,
        # No dispatcher is wired into this API path; severity is not proof of delivery.
        sent_to_siem=False,
        created_at=now,
        updated_at=now,
    ).model_dump()
    doc["_id"] = alert_id
    await mongo()["alerts"].insert_one(doc)
    return _alert_out(doc)


async def list_alerts(*, severity: Optional[str] = None, case_id: Optional[str] = None,
                      limit: int = 100) -> list[dict]:
    query: dict = {}
    if severity:
        query["severity"] = severity
    if case_id:
        query["case_id"] = case_id
    cursor = mongo()["alerts"].find(query).sort("created_at", -1).limit(limit)
    return [_alert_out(doc) async for doc in cursor]


async def update_alert_status(alert_id: str, status: str) -> Optional[dict]:
    """Update alert lifecycle status and return the API representation."""
    if status not in ALERT_STATUSES:
        raise ValueError(f"Invalid alert status {status!r}")
    current = await mongo()["alerts"].find_one({"alert_id": alert_id})
    if not current:
        return None
    transitions = {
        "active": {"acknowledged", "false_positive"},
        "acknowledged": {"resolved", "false_positive"},
        "resolved": {"active"},
        "false_positive": {"active"},
    }
    if current.get("status", "active") != status and status not in transitions.get(current.get("status", "active"), set()):
        raise ValueError(f"Alert cannot move from {current.get('status', 'active')} to {status}")
    if current.get("status", "active") == status:
        return _alert_out(current)
    doc = await mongo()["alerts"].find_one_and_update(
        {"alert_id": alert_id, "status": current.get("status", "active")},
        {"$set": {"status": status, "updated_at": _now()}},
        return_document=True,
    )
    if not doc:
        raise ValueError("Alert status changed concurrently; refresh and try again")
    return _alert_out(doc) if doc else None


async def count_threats() -> int:
    return await mongo()["threats"].estimated_document_count()


async def alerts_by_severity() -> dict[str, int]:
    counts = {severity: 0 for severity in SEVERITIES}
    async for row in mongo()["alerts"].aggregate(
        [{"$group": {"_id": "$severity", "count": {"$sum": 1}}}]
    ):
        if row["_id"] in counts:
            counts[row["_id"]] = row["count"]
    return counts


# ----------------------------------------------------------------- threats


async def list_threats(
    *,
    severity: Optional[str] = None,
    category: Optional[str] = None,
    status: Optional[str] = None,
    source_id: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict]:
    query: dict = {}
    if severity:
        query["severity"] = severity
    if category:
        query["category"] = category
    if status:
        query["status"] = status
    if source_id:
        query["source.source_id"] = source_id
    if q:
        query["$text"] = {"$search": q}
    cursor = (
        mongo()["threats"]
        .find(query)
        .sort("detected_at", -1)
        .skip(offset)
        .limit(limit)
    )
    return [_threat_out(doc) async for doc in cursor]


async def get_threat(threat_id: str) -> Optional[dict]:
    doc = await mongo()["threats"].find_one({"threat_id": threat_id})
    return _threat_out(doc) if doc else None


async def update_threat(threat_id: str, patch: dict) -> Optional[dict]:
    """Patch status / case_id / assigned_to. Returns the updated threat
    or None if it does not exist. Raises ValueError on a bad status."""
    allowed = {"status", "case_id", "assigned_to"}
    updates = {k: v for k, v in patch.items() if k in allowed}
    if "status" in updates and updates["status"] not in THREAT_STATUSES:
        raise ValueError(f"Invalid threat status {updates['status']!r}")
    if not updates:
        return await get_threat(threat_id)
    updates["updated_at"] = _now()
    doc = await mongo()["threats"].find_one_and_update(
        {"threat_id": threat_id},
        {"$set": updates},
        return_document=True,
    )
    return _threat_out(doc) if doc else None


async def attach_alert_to_case(alert_id: str, case_id: str) -> Optional[dict]:
    """Link a MongoDB alert to a PostgreSQL case by stable case ID."""
    doc = await mongo()["alerts"].find_one_and_update(
        {"alert_id": alert_id}, {"$set": {"case_id": case_id, "updated_at": _now()}},
        return_document=True,
    )
    return _alert_out(doc) if doc else None


async def insert_threat(doc: dict) -> dict:
    """Insert a threat document (used by tests / ingestion). Validates
    it against the shared Pydantic model first."""
    validated = ThreatModel(**{k: v for k, v in doc.items() if k != "_id"}).model_dump()
    validated["_id"] = validated["threat_id"]
    await mongo()["threats"].insert_one(validated)
    return _threat_out(validated)


async def insert_crawler_record(record: dict) -> bool:
    """Persist one normalized crawler record; return False for an idempotent retry."""
    try:
        result = await mongo()["crawler_records"].update_one(
            {"record_id": record["record_id"]},
            {"$setOnInsert": {**record, "_id": record["record_id"]}},
            upsert=True,
        )
    except DuplicateKeyError:
        inserted = False
    else:
        inserted = result.upserted_id is not None
    await ensure_crawler_review_alert(record)
    return inserted


async def ensure_crawler_review_alert(record: dict) -> None:
    """Create one low-confidence dashboard alert per record with review cues."""
    extra = record.get("extra") if isinstance(record.get("extra"), dict) else {}
    signals = extra.get("review_signals") if isinstance(extra.get("review_signals"), list) else []
    if not signals or not record.get("record_id"):
        return
    categories = sorted({str(signal.get("category", "other")) for signal in signals if isinstance(signal, dict)})
    if not categories:
        return
    record_id = str(record["record_id"])
    alert_id = f"crawler_review_{hashlib.sha256(record_id.encode('utf-8')).hexdigest()[:24]}"
    category_label = ", ".join(category.replace("_", " ") for category in categories)
    now = _now()
    doc = AlertModel(
        alert_id=alert_id,
        title=f"Crawler review requested: {category_label}"[:240],
        severity="low",
        type="crawler_review_cue",
        ioc=record.get("url"),
        source=record.get("source"),
        description=(
            "Low-confidence keyword cues require analyst review; this is not a threat verdict. "
            f"Record: {record_id}. Categories: {category_label}."
        ),
        status="active",
        created_at=now,
        updated_at=now,
    ).model_dump()
    doc["_id"] = alert_id
    await mongo()["alerts"].update_one(
        {"_id": alert_id}, {"$setOnInsert": doc}, upsert=True
    )


async def list_crawler_records(*, limit: int = 100, offset: int = 0) -> list[dict]:
    cursor = (
        mongo()["crawler_records"]
        .find({}, {"_id": 0})
        .sort("collected_at", -1)
        .skip(offset)
        .limit(limit)
    )
    records = [doc async for doc in cursor]
    for record in records:
        content = record.get("content", "")
        if len(content) > 4000:
            record["content"] = content[:4000]
            record["content_truncated"] = True
    return records


async def review_crawler_record(
    record_id: str, *, status: str, note: str, reviewed_by: str
) -> Optional[dict]:
    """Store an analyst assessment separately from machine-derived cues."""
    if status not in {"relevant", "not_relevant", "needs_follow_up"}:
        raise ValueError("Invalid analyst review status")
    review = {
        "status": status,
        "note": note.strip(),
        "reviewed_by": reviewed_by,
        "reviewed_at": _now(),
    }
    doc = await mongo()["crawler_records"].find_one_and_update(
        {"record_id": record_id},
        {"$set": {"analyst_review": review}},
        return_document=True,
    )
    if not doc:
        return None
    record = {key: value for key, value in doc.items() if key != "_id"}
    record["analyst_review"]["reviewed_at"] = _iso(record["analyst_review"].get("reviewed_at"))
    content = record.get("content", "")
    if len(content) > 4000:
        record["content"] = content[:4000]
        record["content_truncated"] = True
    return record


async def count_crawler_records() -> int:
    return await mongo()["crawler_records"].count_documents({})
