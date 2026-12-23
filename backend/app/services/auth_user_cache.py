"""Short-TTL cache of the current-user row used by ``resolve_access_identity``.

The access JWT is still verified on every request. This cache only skips the
``users`` / ``companies`` primary-key lookups. A cache hit is accepted only when
the snapshot's ``id`` matches the token's user id; anything else is discarded
and the database is read (fail closed to the live row, never to a guessed
identity). Tenant checks in ``resolve_access_identity`` still run against the
reconstructed user.

Invalidation is strict and happens after commit of any User or Company write,
so a role change, deactivation, password / PIN change, or company switch of
``is_active`` cannot keep serving the previous snapshot. The TTL is a backstop
if a write bypasses the ORM.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime
from typing import Any, Dict, Optional, Set

from sqlalchemy import event
from sqlalchemy.orm import Session, object_session

from app.core.config import settings
from app.core.redis_support import redis_delete, redis_get, redis_setex
from app.models.company import Company
from app.models.user import User, UserRole

logger = logging.getLogger(__name__)

_USER_PREFIX = "auth:user:"
_COMPANY_PREFIX = "auth:company:"
_SESSION_USERS = "werco_auth_cache_user_ids"
_SESSION_COMPANIES = "werco_auth_cache_company_ids"

_memory_users: Dict[int, tuple[float, Dict[str, Any]]] = {}
_memory_companies: Dict[int, tuple[float, Dict[str, Any]]] = {}
_memory_lock = threading.Lock()
_listeners_registered = False

# Columns required to rebuild a detached User for request auth and the handlers
# that read ``current_user`` without issuing a fresh query. ``hashed_password``
# is included because ``POST /users/change-password`` verifies it on the
# request-scoped instance.
_USER_COLUMNS = tuple(column.key for column in User.__table__.columns)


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


def _serialize_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, UserRole):
        return value.value
    return value


def _parse_datetime(value: Any) -> Optional[datetime]:
    if value is None or isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def snapshot_user(user: User) -> Dict[str, Any]:
    payload = {key: _serialize_value(getattr(user, key)) for key in _USER_COLUMNS}
    payload["id"] = int(user.id)
    return payload


def snapshot_company(company: Company) -> Dict[str, Any]:
    return {"id": int(company.id), "is_active": bool(company.is_active)}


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
    payload = _read_json(redis_get(user_cache_key(user_id)), user_id)
    if payload is not None:
        return payload
    return _read_memory(_memory_users, user_id)


def get_cached_company_snapshot(company_id: int) -> Optional[Dict[str, Any]]:
    payload = _read_json(redis_get(company_cache_key(company_id)), company_id)
    if payload is not None:
        return payload
    return _read_memory(_memory_companies, company_id)


def store_user_snapshot(user: User) -> None:
    if user is None or user.id is None:
        return
    payload = snapshot_user(user)
    redis_setex(user_cache_key(user.id), _ttl(), json.dumps(payload, default=str))
    _write_memory(_memory_users, int(user.id), payload)


def store_company_snapshot(company: Company) -> None:
    if company is None or company.id is None:
        return
    payload = snapshot_company(company)
    redis_setex(company_cache_key(company.id), _ttl(), json.dumps(payload))
    _write_memory(_memory_companies, int(company.id), payload)


def user_from_snapshot(snapshot: Dict[str, Any]) -> Optional[User]:
    """Rebuild a detached User. Returns None when the snapshot cannot be validated."""
    try:
        user_id = int(snapshot["id"])
    except (KeyError, TypeError, ValueError):
        return None
    if user_id <= 0:
        return None
    user = User()
    for key in _USER_COLUMNS:
        if key not in snapshot:
            return None
        value = snapshot[key]
        column = User.__table__.columns[key]
        try:
            is_datetime = column.type.python_type is datetime
        except (NotImplementedError, AttributeError):
            is_datetime = False
        if is_datetime:
            value = _parse_datetime(value)
            if snapshot[key] is not None and value is None:
                return None
        if key == "role" and value is not None:
            try:
                value = UserRole(value)
            except ValueError:
                return None
        setattr(user, key, value)
    if int(user.id) != user_id:
        return None
    return user


def load_user_for_auth(db: Session, user_id: int) -> Optional[User]:
    """Return the live user for ``user_id``, preferring a validated cache hit.

    Fail closed: an unreadable or mismatched snapshot is ignored and the
    database is queried. A missing database row stays missing.
    """
    snapshot = get_cached_user_snapshot(user_id)
    if snapshot is not None:
        rebuilt = user_from_snapshot(snapshot)
        if rebuilt is not None and int(rebuilt.id) == int(user_id):
            try:
                return db.merge(rebuilt, load=False)
            except Exception as exc:
                logger.warning("Auth user cache merge failed for user %s (%s); reading the database", user_id, exc)
        else:
            logger.warning("Auth user cache snapshot for user %s could not be validated; reading the database", user_id)
    user = db.query(User).filter(User.id == user_id).first()
    if user is not None:
        store_user_snapshot(user)
    return user


def company_is_active(db: Session, company_id: int) -> Optional[bool]:
    """``True`` / ``False`` when the company exists, ``None`` when it does not."""
    snapshot = get_cached_company_snapshot(company_id)
    if snapshot is not None and snapshot.get("id") == company_id and "is_active" in snapshot:
        return bool(snapshot["is_active"])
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
        # A same-session re-read after flush can have refilled the cache with
        # uncommitted state. Drop those keys so a rollback cannot leave them.
        for user_id in session.info.pop(_SESSION_USERS, set()):
            invalidate_user_auth_cache(user_id)
        for company_id in session.info.pop(_SESSION_COMPANIES, set()):
            invalidate_company_auth_cache(company_id)

    @event.listens_for(User, "after_update")
    def _invalidate_user_on_update(_mapper, _connection, target: User) -> None:
        # Flush-time invalidation closes the window between flush and commit
        # for other workers that would otherwise refill from a still-uncommitted
        # read... they cannot see the uncommitted row, so they would re-cache
        # the OLD committed state. That is correct until commit; after_commit
        # then drops it. Flush-time invalidation still helps the SAME process
        # if a later statement in this request re-reads the user.
        if target.id is not None:
            invalidate_user_auth_cache(target.id)
            session = object_session(target)
            if session is not None:
                _track(session, _SESSION_USERS, target.id)


_register_listeners()
