"""MinIO/S3-compatible evidence storage with per-object COMPLIANCE retention.

Object Lock must be enabled on the bucket. An upload that the server cannot
place under retention fails closed; this module never falls back to mutable disk.
"""
from __future__ import annotations

import io
import os
from datetime import datetime
from typing import Any

from minio import Minio
from minio.retention import COMPLIANCE, Retention


def _client() -> tuple[Minio, str]:
    endpoint = os.getenv("EVIDENCE_ENDPOINT", "").strip()
    access = os.getenv("EVIDENCE_ACCESS_KEY", "").strip()
    secret = os.getenv("EVIDENCE_SECRET_KEY", "").strip()
    bucket = os.getenv("EVIDENCE_BUCKET", "evidence").strip()
    if not endpoint or not access or not secret or not bucket:
        raise RuntimeError("Evidence object-store settings are incomplete")
    client = Minio(endpoint, access_key=access, secret_key=secret,
                   secure=os.getenv("EVIDENCE_SECURE", "false").lower() == "true")
    return client, bucket


def put_raw_evidence(object_key: str, body: bytes, mime_type: str,
                     retain_until: datetime, sha256: str) -> str:
    client, bucket = _client()
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket, object_lock=True)
    client.put_object(
        bucket, object_key, io.BytesIO(body), len(body), content_type=mime_type,
        metadata={"sha256": sha256},
        retention=Retention(COMPLIANCE, retain_until),
    )
    return f"s3://{bucket}/{object_key}"


def read_raw_evidence(storage_uri: str) -> bytes:
    client, configured_bucket = _client()
    if not storage_uri.startswith("s3://"):
        raise ValueError("Evidence URI is invalid")
    bucket, _, key = storage_uri[5:].partition("/")
    if bucket != configured_bucket or not key:
        raise ValueError("Evidence URI is outside the configured bucket")
    response = client.get_object(bucket, key)
    try:
        return response.read()
    finally:
        response.close()
        response.release_conn()


def get_raw_object_metadata(storage_uri: str) -> dict[str, Any]:
    client, configured_bucket = _client()
    if not storage_uri.startswith("s3://"):
        raise ValueError("Evidence URI is invalid")
    bucket, _, key = storage_uri[5:].partition("/")
    if bucket != configured_bucket or not key:
        raise ValueError("Evidence URI is outside the configured bucket")
    stat = client.stat_object(bucket, key)
    return {"size": stat.size, "etag": stat.etag, "metadata": stat.metadata or {}}
