"""
Mock backend ingestion sink (development / demo only - never deploy this).

Accepts POST /api/v1/ingest, stores records in memory, returns 201.
Returns 409 if the same X-Idempotency-Key is seen again, 401 without an API
key, 400 for a missing idempotency key or a body that is not a JSON object.

Run:
    uvicorn --app-dir scripts mock_backend:app --port 8001
or:
    python scripts/mock_backend.py
"""
from __future__ import annotations

import json
import threading
from typing import Any

import structlog
from fastapi import FastAPI, Header, HTTPException, Request, Response

app = FastAPI(title="CyArt Mock Backend Sink", version="1.0")
structlog.configure(processors=[structlog.dev.ConsoleRenderer()])
log = structlog.get_logger()

MAX_STORED = 10_000

_lock = threading.Lock()
_seen_ids: set[str] = set()
_records: list[dict[str, Any]] = []


def reset() -> None:
    """Clear stored state (used by tests)."""
    with _lock:
        _seen_ids.clear()
        _records.clear()


@app.post("/api/v1/ingest", status_code=201)
async def ingest(
    request: Request,
    x_idempotency_key: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
):
    if not x_api_key:
        raise HTTPException(status_code=401, detail="Missing X-API-Key")
    if not x_idempotency_key:
        raise HTTPException(status_code=400, detail="Missing X-Idempotency-Key")

    try:
        body = json.loads(await request.body())
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="Body must be valid JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object")

    with _lock:
        if x_idempotency_key in _seen_ids:
            log.info("mock_ingest_duplicate", record_id=x_idempotency_key)
            return Response(status_code=409, content="already ingested")
        _seen_ids.add(x_idempotency_key)
        _records.append(body)
        if len(_records) > MAX_STORED:
            del _records[: len(_records) - MAX_STORED]

    log.info("mock_ingest_ok", record_id=x_idempotency_key, url=body.get("url", ""))
    return {"record_id": x_idempotency_key, "status": "accepted"}


@app.get("/api/v1/records")
async def list_records() -> dict[str, Any]:
    with _lock:
        return {"count": len(_records), "records": _records[-20:]}


@app.get("/health")
async def health() -> dict[str, Any]:
    with _lock:
        return {"status": "ok", "ingested_count": len(_records)}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8001)
