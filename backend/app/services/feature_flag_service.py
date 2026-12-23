"""Per-company feature flags with a short Redis / in-process cache.

Resolution: a ``company_feature_flags`` row wins; otherwise the matching
install-wide setting. Missing company_id falls back to the setting so callers
that have not yet threaded a tenant keep the old global behavior.

Cache misses that cannot be read from the database fall back to the setting
(the safe default: both labor-cost flags stay OFF unless explicitly enabled).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Dict, Optional

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.redis_support import redis_delete, redis_get, redis_setex
from app.models.company_feature_flag import CompanyFeatureFlag

logger = logging.getLogger(__name__)

FLAG_LABOR_COST_ROLLUP = "labor_cost_rollup_enabled"
FLAG_REQUIRE_APPROVED_LABOR = "require_approved_labor_for_cost"

KNOWN_FLAGS = (FLAG_LABOR_COST_ROLLUP, FLAG_REQUIRE_APPROVED_LABOR)

_CACHE_PREFIX = "feature_flags:"
_memory: Dict[int, tuple[float, Dict[str, bool]]] = {}
_memory_lock = threading.Lock()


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


def invalidate_company_feature_flags(company_id: int) -> None:
    redis_delete(cache_key(company_id))
    with _memory_lock:
        _memory.pop(int(company_id), None)


def clear_feature_flag_cache_for_tests() -> None:
    with _memory_lock:
        _memory.clear()


def _read_cache(company_id: int) -> Optional[Dict[str, bool]]:
    raw = redis_get(cache_key(company_id))
    if raw:
        try:
            payload = json.loads(raw)
            if isinstance(payload, dict) and payload.get("company_id") == company_id:
                flags = payload.get("flags")
                if isinstance(flags, dict):
                    return {str(k): bool(v) for k, v in flags.items()}
        except (TypeError, ValueError):
            return None
    now = time.monotonic()
    with _memory_lock:
        entry = _memory.get(company_id)
        if entry and entry[0] > now:
            return dict(entry[1])
        if entry:
            _memory.pop(company_id, None)
    return None


def _write_cache(company_id: int, flags: Dict[str, bool]) -> None:
    payload = json.dumps({"company_id": company_id, "flags": flags})
    redis_setex(cache_key(company_id), _ttl(), payload)
    with _memory_lock:
        _memory[company_id] = (time.monotonic() + _ttl(), dict(flags))


def resolved_flags(company_id: int, db: Optional[Session] = None) -> Dict[str, bool]:
    cached = _read_cache(company_id)
    if cached is not None:
        return {key: bool(cached.get(key, default_for(key))) for key in KNOWN_FLAGS}

    close = False
    session = db
    if session is None:
        from app.db.database import SessionLocal

        session = SessionLocal()
        close = True
    try:
        rows = session.query(CompanyFeatureFlag).filter(CompanyFeatureFlag.company_id == company_id).all()
        overrides = {row.flag_key: bool(row.enabled) for row in rows if row.flag_key in KNOWN_FLAGS}
        flags = {key: overrides.get(key, default_for(key)) for key in KNOWN_FLAGS}
        _write_cache(company_id, flags)
        return flags
    except Exception as exc:
        logger.warning("Feature-flag read failed for company %s (%s); using install defaults", company_id, exc)
        return {key: default_for(key) for key in KNOWN_FLAGS}
    finally:
        if close:
            session.close()


def is_enabled(company_id: Optional[int], flag_key: str, db: Optional[Session] = None) -> bool:
    if flag_key not in KNOWN_FLAGS:
        raise KeyError(flag_key)
    if company_id is None:
        return default_for(flag_key)
    return bool(resolved_flags(int(company_id), db=db)[flag_key])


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
    invalidate_company_feature_flags(company_id)
    return row
