"""Auth-path user and company lookups.

The access JWT is still verified on every request. ``load_user_for_auth`` and
``company_is_active`` always read the live Postgres (or test SQLite) row.
Redis, when healthy, may hold only a non-secret lookup key
``{"id": <pk>}`` under ``auth:user:{id}`` / ``auth:company:{id}``. That key is
never used to rebuild identity, role, active state, tenant, or export /
engineering grants.

Password hashes, PIN hashes, and badge ``employee_id`` are never written to
Redis. A tampered or stale blob cannot change authorization because the live
row is the only source of those fields.

When Redis is healthy a missing key is a miss; process memory is used only
when Redis is unavailable, and even then it stores the same lookup key, not a
user snapshot. Invalidation still runs after commit of any User or Company
write so leftover keys from an earlier snapshot format cannot linger.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Dict, Optional, Set

from sqlalchemy import event
from sqlalchemy.orm import Session, object_session

from app.core.config import settings
from app.core.redis_support import redis_delete, redis_is_healthy, redis_read, redis_setex
from app.models.company import Company
from app.models.user import User

logger = logging.getLogger(__name__)

_USER_PREFIX = "auth:user:"
_COMPANY_PREFIX = "auth:company:"
_SESSION_USERS = "werco_auth_cache_user_ids"
_SESSION_COMPANIES = "werco_auth_cache_company_ids"

_FORBIDDEN_CACHE_FIELDS = frozenset(
    {
        "hashed_password",
        "floor_pin_hash",
        "employee_id",
        "role",
        "is_superuser",
        "is_active",
        "company_id",
        "export_authorized",
        "engineering_authorized",
    }
)

_memory_users: Dict[int, tuple[float, Dict[str, Any]]] = {}
_memory_companies: Dict[int, tuple[float, Dict[str, Any]]] = {}
_memory_lock = threading.Lock()
_listeners_registered = False


def _ttl() -> int:
    return int(getattr(settings, "AUTH_USER_CACHE_TTL_SECONDS", 15) or 15)


def user_cache_key(user_id: int) -> str:
    return f"{_USER_PREFIX}{int(user_id)}"


def company_cache_key(company_id: int) -> str:
    return f"{_COMPANY_PREFIX}{int(company_id)}"


def invalidate_user_auth_cache(user_id: int) -> None:
    redis_delete(user_cache_key(user_id))
    with _memory_lock:
        _memory_users.pop(int(user_id), None)


def invalidate_company_auth_cache(company_id: int) -> None:
    redis_delete(company_cache_key(company_id))
    with _memory_lock:
        _memory_companies.pop(int(company_id), None)


def clear_auth_user_cache_for_tests() -> None:
    with _memory_lock:
        user_ids = list(_memory_users)
        company_ids = list(_memory_companies)
        _memory_users.clear()
        _memory_companies.clear()
    if user_ids:
        redis_delete(*[user_cache_key(user_id) for user_id in user_ids])
    if company_ids:
        redis_delete(*[company_cache_key(company_id) for company_id in company_ids])


def lookup_key_payload(row_id: int) -> Dict[str, int]:
    return {"id": int(row_id)}


def snapshot_user(user: User) -> Dict[str, int]:
    """Non-secret lookup key only. Never includes hashes, badge id, or grants."""
    return lookup_key_payload(user.id)


def snapshot_company(company: Company) -> Dict[str, int]:
    return lookup_key_payload(company.id)


def cache_payload_is_safe(payload: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(payload, dict):
        return False
    return not (_FORBIDDEN_CACHE_FIELDS & set(payload))


def _read_memory(store: Dict[int, tuple[float, Dict[str, Any]]], key: int) -> Optional[Dict[str, Any]]:
    now = time.monotonic()
    with _memory_lock:
        entry = store.get(key)
        if entry and entry[0] > now:
            return dict(entry[1])
        if entry:
            store.pop(key, None)
    return None


def _write_memory(store: Dict[int, tuple[float, Dict[str, Any]]], key: int, payload: Dict[str, Any]) -> None:
    with _memory_lock:
        store[key] = (time.monotonic() + _ttl(), dict(payload))


def _read_json(raw: Optional[str], expected_id: int) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("id") != expected_id:
        return None
    return payload


def get_cached_user_snapshot(user_id: int) -> Optional[Dict[str, Any]]:
    healthy, raw = redis_read(user_cache_key(user_id))
    if healthy:
        return _read_json(raw, user_id)
    return _read_memory(_memory_users, user_id)


def get_cached_company_snapshot(company_id: int) -> Optional[Dict[str, Any]]:
    healthy, raw = redis_read(company_cache_key(company_id))
    if healthy:
        return _read_json(raw, company_id)
    return _read_memory(_memory_companies, company_id)


def store_user_snapshot(user: User) -> None:
    if user is None or user.id is None:
        return
    payload = snapshot_user(user)
    if redis_is_healthy():
        redis_setex(user_cache_key(user.id), _ttl(), json.dumps(payload))
        return
    _write_memory(_memory_users, int(user.id), payload)


def store_company_snapshot(company: Company) -> None:
    if company is None or company.id is None:
        return
    payload = snapshot_company(company)
    if redis_is_healthy():
        redis_setex(company_cache_key(company.id), _ttl(), json.dumps(payload))
        return
    _write_memory(_memory_companies, int(company.id), payload)


def user_from_snapshot(snapshot: Dict[str, Any]) -> Optional[User]:
    """Identity is never rebuilt from a cache blob. Kept for fail-closed tests."""
    return None


def load_password_hash_for_verification(db: Session, user: User) -> Optional[str]:
    """Return the live password hash from the request-scoped user or the database."""
    hashed = getattr(user, "hashed_password", None)
    if hashed:
        return hashed
    if user is None or user.id is None:
        return None
    row = db.query(User.hashed_password).filter(User.id == user.id).first()
    if row is None:
        return None
    hashed = row[0]
    user.hashed_password = hashed
    return hashed


def load_user_for_auth(db: Session, user_id: int) -> Optional[User]:
    """Return the live user for ``user_id``.

    The cache is a non-secret lookup key only. Authorization fields always
    come from the database row. A missing row stays missing.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if user is not None:
        store_user_snapshot(user)
    return user


def company_is_active(db: Session, company_id: int) -> Optional[bool]:
    """``True`` / ``False`` when the company exists, ``None`` when it does not.

    Always reads the live company row so a stale or tampered cache key cannot
    keep a deactivated company available.
    """
    company = db.query(Company).filter(Company.id == company_id).first()
    if company is None:
        return None
    store_company_snapshot(company)
    return bool(company.is_active)


def _track(session: Session, bucket: str, value: Optional[int]) -> None:
    if value is None:
        return
    tracked: Set[int] = session.info.setdefault(bucket, set())
    tracked.add(int(value))


def _register_listeners() -> None:
    global _listeners_registered
    if _listeners_registered:
        return
    _listeners_registered = True

    @event.listens_for(Session, "after_flush")
    def _track_auth_cache_writes(session: Session, _flush_context) -> None:
        for obj in list(session.new) + list(session.dirty) + list(session.deleted):
            if isinstance(obj, User) and obj.id is not None:
                _track(session, _SESSION_USERS, obj.id)
            elif isinstance(obj, Company) and obj.id is not None:
                _track(session, _SESSION_COMPANIES, obj.id)

    @event.listens_for(Session, "after_commit")
    def _invalidate_auth_cache_after_commit(session: Session) -> None:
        for user_id in session.info.pop(_SESSION_USERS, set()):
            invalidate_user_auth_cache(user_id)
        for company_id in session.info.pop(_SESSION_COMPANIES, set()):
            invalidate_company_auth_cache(company_id)

    @event.listens_for(Session, "after_rollback")
    def _drop_auth_cache_tracking(session: Session) -> None:
        for user_id in session.info.pop(_SESSION_USERS, set()):
            invalidate_user_auth_cache(user_id)
        for company_id in session.info.pop(_SESSION_COMPANIES, set()):
            invalidate_company_auth_cache(company_id)

    @event.listens_for(User, "after_update")
    def _invalidate_user_on_update(_mapper, _connection, target: User) -> None:
        if target.id is not None:
            invalidate_user_auth_cache(target.id)
            session = object_session(target)
            if session is not None:
                _track(session, _SESSION_USERS, target.id)


_register_listeners()
