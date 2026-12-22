import hashlib
from datetime import datetime, timezone

import pytest

import db_utils as db


class FakeConnection:
    def __init__(self):
        self.calls = []

    async def execute(self, query, *args):
        self.calls.append((query, args))
        return "INSERT 0 1"

    async def fetchrow(self, query, *args):
        self.calls.append((query, args))
        return {"case_id": "case_001", "owner_id": "usr_001"}


@pytest.mark.asyncio
async def test_token_revocation_uses_hashed_markers_in_existing_schema():
    conn = FakeConnection()
    jti = "opaque-jti"
    expires_at = datetime(2030, 1, 1, tzinfo=timezone.utc)

    inserted = await db.revoke_token(
        jti, "usr_001", "refresh", expires_at, conn=conn
    )

    query, args = conn.calls[0]
    assert inserted is True
    assert "INSERT INTO refresh_tokens" in query
    assert args == (
        "usr_001",
        hashlib.sha256(b"refresh:opaque-jti").hexdigest(),
        expires_at,
    )


@pytest.mark.asyncio
async def test_case_insert_uses_canonical_schema_owner_column():
    conn = FakeConnection()

    result = await db.create_case("Incident", "", "usr_001", conn=conn)

    query, args = conn.calls[0]
    assert "INSERT INTO cases (title, description, owner_id, priority)" in query
    assert "created_by" not in query
    assert args == ("Incident", "", "usr_001", "medium")
    assert result["owner_id"] == "usr_001"
