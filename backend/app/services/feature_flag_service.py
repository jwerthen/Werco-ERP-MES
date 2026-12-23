"""Per-company feature flags with a short Redis / in-process cache.

Resolution: a ``company_feature_flags`` row wins; otherwise the matching
install-wide setting. Missing company_id falls back to the setting so callers
that have not yet threaded a tenant keep the old global behavior.

When Redis is healthy it is the only cache: a missing key is a miss, even if
this process still holds a local map. Process memory is used only when Redis
is unavailable. Redis values are HMAC-SHA256 envelopes keyed by
``SECRET_KEY``; unsigned JSON or a bad MAC is a miss. A cache miss reads
through the caller's session; it does not open a second ``SessionLocal``,
and a database error is not swallowed into the install default.

Invalidation runs after commit so a concurrent reader cannot refill Redis
with the still-uncommitted (old) map.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import time
from typing import Any, Dict, Optional, Set

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.redis_support import redis_delete, redis_is_healthy, redis_read, redis_setex
from app.models.company_feature_flag import CompanyFeatureFlag

logger = logging.getLogger(__name__)

FLAG_LABOR_COST_ROLLUP = "labor_cost_rollup_enabled"
FLAG_REQUIRE_APPROVED_LABOR = "require_approved_labor_for_cost"

KNOWN_FLAGS = (FLAG_LABOR_COST_ROLLUP, FLAG_REQUIRE_APPROVED_LABOR)

_CACHE_PREFIX = "feature_flags:"
_SESSION_COMPANIES = "werco_feature_flag_company_ids"
_ENVELOPE_VERSION = 1
_memory: Dict[int, tuple[float, Dict[str, bool]]] = {}
_memory_lock = threading.Lock()
_listeners_registered = False


def _ttl() -> int:
    return int(getattr(settings, "FEATURE_FLAG_CACHE_TTL_SECONDS", 30) or 30)


def default_for(flag_key: str) -> bool:
    if flag_key == FLAG_LABOR_COST_ROLLUP:
        return bool(settings.LABOR_COST_ROLLUP_ENABLED)
    if flag_key == FLAG_REQUIRE_APPROVED_LABOR:
        return bool(settings.REQUIRE_APPROVED_LABOR_FOR_COST)
    raise KeyError(flag_key)


def cache_key(company_id: int) -> str:
    return f"{_CACHE_PREFIX}{int(company_id)}"


def _canonical_payload(payload: Dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _mac_for(payload: Dict[str, Any]) -> str:
    secret = (settings.SECRET_KEY or "").encode("utf-8")
    return hmac.new(secret, _canonical_payload(payload).encode("utf-8"), hashlib.sha256).hexdigest()


def sign_flag_payload(payload: Dict[str, Any]) -> str:
    envelope = {"v": _ENVELOPE_VERSION, "p": payload, "m": _mac_for(payload)}
    return json.dumps(envelope, separators=(",", ":"), default=str)


def verify_flag_envelope(raw: Optional[str], company_id: int) -> Optional[Dict[str, bool]]:
    if not raw:
        return None
    try:
        envelope = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(envelope, dict):
        return None
    payload = envelope.get("p")
    mac = envelope.get("m")
    if envelope.get("v") != _ENVELOPE_VERSION or not isinstance(payload, dict) or not isinstance(mac, str):
        return None
    if not hmac.compare_digest(mac, _mac_for(payload)):
        return None
    if payload.get("company_id") != company_id:
        return None
    try:
        expires_at = int(payload["exp"])
    except (KeyError, TypeError, ValueError):
        return None
    if expires_at <= int(time.time()):
        return None
    flags = payload.get("flags")
    if not isinstance(flags, dict):
        return None
    return {str(k): bool(v) for k, v in flags.items()}


def invalidate_company_feature_flags(company_id: int) -> None:
    redis_delete(cache_key(company_id))
    with _memory_lock:
        _memory.pop(int(company_id), None)


def clear_feature_flag_cache_for_tests() -> None:
    with _memory_lock:
        company_ids = list(_memory)
        _memory.clear()
    if company_ids:
        redis_delete(*[cache_key(company_id) for company_id in company_ids])


def _read_cache(company_id: int) -> Optional[Dict[str, bool]]:
    healthy, raw = redis_read(cache_key(company_id))
    if healthy:
        return verify_flag_envelope(raw, company_id)
    now = time.monotonic()
    with _memory_lock:
        entry = _memory.get(company_id)
        if entry and entry[0] > now:
            return dict(entry[1])
        if entry:
            _memory.pop(company_id, None)
    return None


def _write_cache(company_id: int, flags: Dict[str, bool]) -> None:
    now = int(time.time())
    payload = {
        "company_id": int(company_id),
        "flags": dict(flags),
        "iat": now,
        "exp": now + _ttl(),
    }
    if redis_is_healthy():
        redis_setex(cache_key(company_id), _ttl(), sign_flag_payload(payload))
        return
    with _memory_lock:
        _memory[company_id] = (time.monotonic() + _ttl(), dict(flags))


def resolved_flags(company_id: int, db: Optional[Session] = None) -> Dict[str, bool]:
    cached = _read_cache(company_id)
    if cached is not None:
        return {key: bool(cached.get(key, default_for(key))) for key in KNOWN_FLAGS}

    if db is None:
        raise RuntimeError("Feature-flag cache miss requires the request session")
    rows = db.query(CompanyFeatureFlag).filter(CompanyFeatureFlag.company_id == company_id).all()
    overrides = {row.flag_key: bool(row.enabled) for row in rows if row.flag_key in KNOWN_FLAGS}
    flags = {key: overrides.get(key, default_for(key)) for key in KNOWN_FLAGS}
    _write_cache(company_id, flags)
    return flags


def is_enabled(company_id: Optional[int], flag_key: str, db: Optional[Session] = None) -> bool:
    if flag_key not in KNOWN_FLAGS:
        raise KeyError(flag_key)
    if company_id is None:
        return default_for(flag_key)
    return bool(resolved_flags(int(company_id), db=db)[flag_key])


def _track_company(session: Session, company_id: Optional[int]) -> None:
    if company_id is None:
        return
    tracked: Set[int] = session.info.setdefault(_SESSION_COMPANIES, set())
    tracked.add(int(company_id))


def set_flag(
    db: Session,
    *,
    company_id: int,
    flag_key: str,
    enabled: bool,
    updated_by: Optional[int],
) -> CompanyFeatureFlag:
    if flag_key not in KNOWN_FLAGS:
        raise KeyError(flag_key)
    row = (
        db.query(CompanyFeatureFlag)
        .filter(CompanyFeatureFlag.company_id == company_id, CompanyFeatureFlag.flag_key == flag_key)
        .first()
    )
    if row is None:
        row = CompanyFeatureFlag(company_id=company_id, flag_key=flag_key, enabled=bool(enabled), updated_by=updated_by)
        db.add(row)
    else:
        row.enabled = bool(enabled)
        row.updated_by = updated_by
    db.flush()
    _track_company(db, company_id)
    return row


def _register_listeners() -> None:
    global _listeners_registered
    if _listeners_registered:
        return
    _listeners_registered = True

    @event.listens_for(Session, "after_flush")
    def _track_feature_flag_writes(session: Session, _flush_context) -> None:
        for obj in list(session.new) + list(session.dirty) + list(session.deleted):
            if isinstance(obj, CompanyFeatureFlag):
                _track_company(session, obj.company_id)

    @event.listens_for(Session, "after_commit")
    def _invalidate_feature_flags_after_commit(session: Session) -> None:
        for company_id in session.info.pop(_SESSION_COMPANIES, set()):
            invalidate_company_feature_flags(company_id)

    @event.listens_for(Session, "after_rollback")
    def _drop_feature_flag_tracking(session: Session) -> None:
        for company_id in session.info.pop(_SESSION_COMPANIES, set()):
            invalidate_company_feature_flags(company_id)


_register_listeners()
