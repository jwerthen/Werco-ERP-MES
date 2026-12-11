"""Idempotent retries of ``POST /documents/upload`` (bulk "Attach files to BOM", PR 3d).

A client that retries an upload it never saw answered (a dropped connection, a 503 from a
proxy, a tab that reloaded mid-batch) must not publish the same file twice. The uploader may
not even be able to SEE the first copy -- the server only ever raises a document's access
level, e.g. to ``export_controlled`` for an export-controlled component customer -- so a
refetch-to-dedupe is blind. So the client sends an ``idempotency_key`` (a UUID it generates
once per file) and the server answers a retry with the original response.

WHERE THE KEY LIVES. No new table and no migration: the key is recorded in the ``extra_data``
of the upload's REQUIRED ``CREATE`` audit row (``idempotency_key`` plus
``idempotency_fingerprint``, beside the ``content_sha256`` that row has always carried). That
row is written in the same transaction as the document, so "the key exists" and "the document
was published" commit or roll back together -- a failed attempt leaves no key behind and its
retry publishes normally. The receiving precedent (``POST /receiving/deliveries``) keeps its
keys on its own ``receiving_delivery_batches`` header, which a document upload has no use for.
Volume is small (one row per manual upload), so the lookup needs no index.

THE BINDING. A key is bound to ``(company_id, user_id, key)``: the active company (so a
platform admin's key in one tenant never replays in another) and the acting user (an API
token's writes are the bound user's). Another user's or another company's key is simply never
found, so it publishes fresh. The same key with a different file (``content_sha256``) or any
different form field (``idempotency_fingerprint``) is 409, never a replay of the wrong upload.

CONCURRENCY. Two requests carrying the same key are serialized on a transaction-scoped advisory
lock named for that ``(company, user, key)``, taken BEFORE the lookup and held to commit, so the
second one blocks until the first commits and then finds its audit row. The lock is taken before
every other lock the upload takes (the revision chain's row locks, the global document-number
lock, the audit chain lock) and nothing else takes it, so it adds no lock-order cycle. A no-op on
SQLite (``acquire_generator_lock``), like every generator lock.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from typing import Any, List, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Query, Session

from app.db.locks import acquire_generator_lock
from app.models.audit_log import AuditLog

IDEMPOTENCY_KEY_FIELD = "idempotency_key"
IDEMPOTENCY_FINGERPRINT_FIELD = "idempotency_fingerprint"
UPLOAD_BATCH_ID_FIELD = "upload_batch_id"

IDEMPOTENCY_KEY_REUSED_DETAIL = (
    "This idempotency_key was already used for a different upload (another file or other fields). "
    "Use a new key for a new upload."
)
IDEMPOTENCY_KEY_DOCUMENT_GONE_DETAIL = (
    "This idempotency_key was already used for an upload whose document has since been deleted. "
    "Use a new key to upload it again."
)


def parse_upload_uuid(value: Optional[str], field_name: str) -> Optional[str]:
    """``value`` as a canonical lower-case UUID string; None when absent or blank; 422 otherwise."""
    if value is None or not value.strip():
        return None
    try:
        return str(uuid.UUID(value.strip()))
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(status_code=422, detail=f"{field_name} must be a UUID") from None


def upload_request_fingerprint(**fields: Any) -> str:
    """SHA-256 over the upload's form fields (not the file bytes, which ``content_sha256`` covers)."""
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def lock_idempotency_key(db: Session, company_id: int, user_id: int, key: str) -> None:
    """Serialize every request carrying ``(company_id, user_id, key)`` until the holder's transaction ends."""
    acquire_generator_lock(db, f"document_upload_idempotency:{user_id}:{key}", company_id)


def prior_upload_query(db: Session, company_id: int, user_id: int, key: str) -> Query:
    """The ``CREATE`` audit rows an earlier upload with this key wrote: bound to company, user and key."""
    return db.query(AuditLog).filter(
        AuditLog.company_id == company_id,
        AuditLog.user_id == user_id,
        AuditLog.resource_type == "document",
        AuditLog.action == "CREATE",
        AuditLog.extra_data[IDEMPOTENCY_KEY_FIELD].as_string() == key,
    )


def find_prior_upload(db: Session, company_id: int, user_id: int, key: str) -> Optional[AuditLog]:
    """The ``CREATE`` audit row an earlier upload with this key wrote, if one committed."""
    return prior_upload_query(db, company_id, user_id, key).order_by(AuditLog.id).first()


@dataclass
class UploadReplay:
    """What the original upload answered, beyond the document row itself."""

    document_id: int
    access_level_requested: str
    # The level the original upload stored (its audit row's ``new_values``), not today's.
    access_level_stored: str
    access_level_raised_because: List[str] = field(default_factory=list)
    access_level_lifted_document_ids: List[int] = field(default_factory=list)

    @property
    def access_level_raised(self) -> bool:
        return self.access_level_stored != self.access_level_requested


def replay_or_409(prior: AuditLog, *, fingerprint: str, content_sha256: str) -> UploadReplay:
    """The replay of ``prior``, or 409 when this request is not the same upload."""
    extra = prior.extra_data or {}
    if extra.get(IDEMPOTENCY_FINGERPRINT_FIELD) != fingerprint or extra.get("content_sha256") != content_sha256:
        raise HTTPException(status_code=409, detail=IDEMPOTENCY_KEY_REUSED_DETAIL)
    if prior.resource_id is None:
        raise HTTPException(status_code=409, detail=IDEMPOTENCY_KEY_DOCUMENT_GONE_DETAIL)
    new_values = prior.new_values or {}
    raised_because = [str(reason) for reason in extra.get("access_level_raised_because") or []]
    # ``access_level_requested`` is recorded only when the level was raised; otherwise what was
    # asked for is what was stored.
    stored = str(new_values.get("access_level") or "standard")
    requested = str(extra.get("access_level_requested") or stored)
    return UploadReplay(
        document_id=int(prior.resource_id),
        access_level_requested=requested,
        access_level_stored=stored,
        access_level_raised_because=raised_because,
        access_level_lifted_document_ids=[int(i) for i in extra.get("access_level_lifted_document_ids") or []],
    )


def replay_original_values(prior: AuditLog, response_model: Any) -> dict:
    """The fields the original upload answered with, from its ``CREATE`` row's ``new_values``.

    Limited to the response model's own fields, so a replay echoes exactly what the uploader
    was shown when the upload committed, never anything recorded beside it.
    """
    fields = set(getattr(response_model, "model_fields", {}))
    return {k: v for k, v in (prior.new_values or {}).items() if k in fields}
