"""Short-TTL cache for auth-path user and company lookups.

The access JWT is still verified on every request. A verified cache hit
rebuilds the user (or the company's active flag) and skips the ``users`` /
``companies`` primary-key read. Password hashes, PIN hashes, and badge
``employee_id`` are never written to Redis or process memory.

Authorization fields (role, active state, tenant, export / engineering
grants, PIN-set stamp) live in an HMAC-SHA256 envelope keyed by
``SECRET_KEY``. The MAC also covers ``iat``, ``exp``, and the per-row
generation, and the subject kind (`user` vs `company`), so a captured
envelope cannot be written back after the key is deleted or copied onto
the other subject's key. Unsigned JSON, a bad MAC, an expired payload, a
stale generation, a payload that names another row, or a payload whose
kind does not match the lookup is a miss and loads the live database row. The generation a hit must match lives in
``auth_cache_generations``, not in Redis: rewriting ``auth:user:gen:{id}``
or ``auth:epoch`` cannot roll that counter back, so a captured envelope
cannot authorize a pre-invalidation identity. A missing or non-integer
Redis generation is a miss, never generation 0. Any ORM write to a user
or company bumps the database generation in the same transaction and
deletes the Redis key after commit (and on rollback of a flushed write)
so every worker misses before the next request can use the old value. If
the Redis generation bump cannot complete, the row is marked untrusted
and later fills cannot restore the old snapshot. If invalidation cannot
finish at all, cache reads refuse Redis snapshots until recovery bumps
``auth:epoch``.

When ``REDIS_URL`` is set, process memory is never used for authorization:
a Redis outage, cooldown, or in-flight reconnect loads the live database
row. Memory is the cache only when Redis is not configured. Each snapshot
carries a generation and epoch so a fill that raced a write cannot restore
the previous role, active state, or grants.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import time
from datetime import datetime
from typing import Any, Dict, Optional, Set

from sqlalchemy import event, text
from sqlalchemy.orm import Session, make_transient_to_detached, object_session

from app.core.config import settings
from app.core.redis_support import (
    auth_invalidation_incomplete,
    mark_auth_invalidation_failed,
    redis_configured,
    redis_delete,
    redis_incr,
    redis_read,
    redis_set,
    redis_setex,
    redis_setex_if_gen,
    retry_failed_auth_invalidation,
)
from app.models.auth_cache_generation import AuthCacheGeneration
from app.models.company import Company
from app.models.user import User, UserRole

logger = logging.getLogger(__name__)

_USER_PREFIX = "auth:user:"
_COMPANY_PREFIX = "auth:company:"
_USER_GEN_PREFIX = "auth:user:gen:"
_COMPANY_GEN_PREFIX = "auth:company:gen:"
_USER_UNTRUSTED_PREFIX = "auth:user:untrusted:"
_COMPANY_UNTRUSTED_PREFIX = "auth:company:untrusted:"
_EPOCH_KEY = "auth:epoch"
_SESSION_USERS = "werco_auth_cache_user_ids"
_SESSION_COMPANIES = "werco_auth_cache_company_ids"
_SESSION_BUMPED_USERS = "werco_auth_cache_bumped_user_ids"
_SESSION_BUMPED_COMPANIES = "werco_auth_cache_bumped_company_ids"
_ENVELOPE_VERSION = 1
_SUBJECT_USER = "user"
_SUBJECT_COMPANY = "company"
_BUMP_GENERATION_SQL = text("""
    INSERT INTO auth_cache_generations (subject_kind, subject_id, generation)
    VALUES (:kind, :subject_id, 1)
    ON CONFLICT (subject_kind, subject_id)
    DO UPDATE SET generation = auth_cache_generations.generation + 1
    """)

# Never persisted. Reloaded from the live row when a handler reads them.
_UNCACHED_USER_ATTRS = ("employee_id", "hashed_password", "floor_pin_hash")

_FORBIDDEN_CACHE_FIELDS = frozenset(
    {
        "hashed_password",
        "floor_pin_hash",
        "employee_id",
    }
)

_USER_SNAPSHOT_FIELDS = (
    "id",
    "company_id",
    "email",
    "first_name",
    "last_name",
    "role",
    "department",
    "phone",
    "is_active",
    "is_superuser",
    "password_changed_at",
    "failed_login_attempts",
    "locked_until",
    "floor_pin_set_at",
    "floor_pin_failed_attempts",
    "floor_pin_locked_until",
    "floor_pin_reset_required",
    "has_floor_pin",
    "export_authorized",
    "export_authorized_at",
    "export_authorized_by",
    "engineering_authorized",
    "engineering_authorized_at",
    "engineering_authorized_by",
    "created_at",
    "updated_at",
    "created_by",
    "must_change_password",
)

_DATETIME_FIELDS = frozenset(
    {
        "password_changed_at",
        "locked_until",
        "floor_pin_set_at",
        "floor_pin_locked_until",
        "export_authorized_at",
        "engineering_authorized_at",
        "created_at",
        "updated_at",
    }
)

_memory_users: Dict[int, tuple[float, str]] = {}
_memory_companies: Dict[int, tuple[float, str]] = {}
_memory_user_gens: Dict[int, int] = {}
_memory_company_gens: Dict[int, int] = {}
_memory_lock = threading.Lock()
_pending_lock = threading.Lock()
_listeners_registered = False
_pending_user_invalidations: Set[int] = set()
_pending_company_invalidations: Set[int] = set()


def _ttl() -> int:
    return int(getattr(settings, "AUTH_USER_CACHE_TTL_SECONDS", 15) or 15)


def user_cache_key(user_id: int) -> str:
    return f"{_USER_PREFIX}{int(user_id)}"


def company_cache_key(company_id: int) -> str:
    return f"{_COMPANY_PREFIX}{int(company_id)}"


def user_gen_key(user_id: int) -> str:
    return f"{_USER_GEN_PREFIX}{int(user_id)}"


def company_gen_key(company_id: int) -> str:
    return f"{_COMPANY_GEN_PREFIX}{int(company_id)}"


def user_untrusted_key(user_id: int) -> str:
    return f"{_USER_UNTRUSTED_PREFIX}{int(user_id)}"


def company_untrusted_key(company_id: int) -> str:
    return f"{_COMPANY_UNTRUSTED_PREFIX}{int(company_id)}"


def _parse_counter(raw: Optional[str]) -> Optional[int]:
    """Parse a Redis generation or epoch. Missing or non-integer is not 0."""
    if raw is None or raw == "":
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    if str(value) != str(raw).strip():
        return None
    return value


def _memory_gen(store: Dict[int, int], key: int) -> int:
    with _memory_lock:
        return int(store.get(key, 0))


def _bump_memory_gen(store: Dict[int, int], key: int) -> None:
    with _memory_lock:
        store[key] = int(store.get(key, 0)) + 1


def current_auth_epoch() -> Optional[int]:
    if not redis_configured():
        return 0
    healthy, raw = redis_read(_EPOCH_KEY)
    if not healthy:
        return None
    if raw is None or raw == "":
        return 0
    return _parse_counter(raw)


def _db_generation(db: Session, kind: str, subject_id: int) -> int:
    row = (
        db.query(AuthCacheGeneration.generation)
        .filter(
            AuthCacheGeneration.subject_kind == kind,
            AuthCacheGeneration.subject_id == int(subject_id),
        )
        .first()
    )
    if row is None:
        return 0
    return int(row[0])


def _bump_db_generation(session: Session, kind: str, subject_id: int) -> None:
    session.execute(_BUMP_GENERATION_SQL, {"kind": kind, "subject_id": int(subject_id)})


def current_user_generation(user_id: int, db: Optional[Session] = None) -> Optional[int]:
    if db is not None:
        return _db_generation(db, _SUBJECT_USER, int(user_id))
    if not redis_configured():
        return _memory_gen(_memory_user_gens, int(user_id))
    healthy, raw = redis_read(user_gen_key(user_id))
    if not healthy:
        return None
    if raw is None or raw == "":
        return 0
    return _parse_counter(raw)


def current_company_generation(company_id: int, db: Optional[Session] = None) -> Optional[int]:
    if db is not None:
        return _db_generation(db, _SUBJECT_COMPANY, int(company_id))
    if not redis_configured():
        return _memory_gen(_memory_company_gens, int(company_id))
    healthy, raw = redis_read(company_gen_key(company_id))
    if not healthy:
        return None
    if raw is None or raw == "":
        return 0
    return _parse_counter(raw)


def _generation_is_untrusted(untrusted_key: str) -> bool:
    healthy, raw = redis_read(untrusted_key)
    if not healthy:
        return True
    return raw is not None


def _pending_invalidations_open() -> bool:
    with _pending_lock:
        return bool(_pending_user_invalidations) or bool(_pending_company_invalidations)


def _advance_generation(gen_key: str, *, wait: bool = True) -> bool:
    """Advance ``gen_key`` so in-flight fills and old snapshots cannot match.

    INCR is the normal path. If it fails, SET a unique generation. If that
    also fails, the caller marks the row untrusted.
    """
    if redis_incr(gen_key, wait=wait) is not None:
        return True
    return redis_set(gen_key, str(time.time_ns()), wait=wait)


def _mark_untrusted(untrusted_key: str, *, wait: bool = True) -> bool:
    if redis_setex(untrusted_key, _ttl() + 5, "1", wait=wait):
        return True
    return redis_set(untrusted_key, "1", wait=wait)


def _invalidate_redis_snapshot(*, gen_key: str, cache_key: str, untrusted_key: str, wait: bool = True) -> bool:
    advanced = _advance_generation(gen_key, wait=wait)
    deleted = redis_delete(cache_key, wait=wait)
    if advanced and deleted:
        redis_delete(untrusted_key, wait=wait)
        return True
    # Generation did not move, or the snapshot is still in Redis. Refuse hits
    # and fills until a later invalidation completes, and bump the epoch so
    # other workers also miss old snapshots.
    marked = _mark_untrusted(untrusted_key, wait=wait)
    if not advanced:
        redis_delete(gen_key, wait=wait)
    epoch_bumped = redis_incr(_EPOCH_KEY, wait=wait) is not None
    if not epoch_bumped or not marked:
        mark_auth_invalidation_failed()
        return False
    return marked and (advanced or deleted or epoch_bumped)


def _auth_cache_reads_blocked() -> bool:
    """Refuse Redis snapshots while a prior invalidation is still incomplete."""
    if not auth_invalidation_incomplete() and not _pending_invalidations_open():
        return False
    _retry_pending_auth_invalidations(wait=False)
    return auth_invalidation_incomplete() or _pending_invalidations_open()


def _retry_pending_auth_invalidations(*, wait: bool = False) -> None:
    with _pending_lock:
        pending_users = list(_pending_user_invalidations)
        pending_companies = list(_pending_company_invalidations)
    for user_id in pending_users:
        if _invalidate_redis_snapshot(
            gen_key=user_gen_key(user_id),
            cache_key=user_cache_key(user_id),
            untrusted_key=user_untrusted_key(user_id),
            wait=wait,
        ):
            with _pending_lock:
                _pending_user_invalidations.discard(user_id)
    for company_id in pending_companies:
        if _invalidate_redis_snapshot(
            gen_key=company_gen_key(company_id),
            cache_key=company_cache_key(company_id),
            untrusted_key=company_untrusted_key(company_id),
            wait=wait,
        ):
            with _pending_lock:
                _pending_company_invalidations.discard(company_id)
    if not _pending_invalidations_open():
        retry_failed_auth_invalidation(wait=wait)


def invalidate_user_auth_cache(user_id: int) -> None:
    if redis_configured():
        if _invalidate_redis_snapshot(
            gen_key=user_gen_key(user_id),
            cache_key=user_cache_key(user_id),
            untrusted_key=user_untrusted_key(user_id),
        ):
            with _pending_lock:
                _pending_user_invalidations.discard(int(user_id))
        else:
            with _pending_lock:
                _pending_user_invalidations.add(int(user_id))
            mark_auth_invalidation_failed()
    with _memory_lock:
        _memory_users.pop(int(user_id), None)
    _bump_memory_gen(_memory_user_gens, int(user_id))


def invalidate_company_auth_cache(company_id: int) -> None:
    if redis_configured():
        if _invalidate_redis_snapshot(
            gen_key=company_gen_key(company_id),
            cache_key=company_cache_key(company_id),
            untrusted_key=company_untrusted_key(company_id),
        ):
            with _pending_lock:
                _pending_company_invalidations.discard(int(company_id))
        else:
            with _pending_lock:
                _pending_company_invalidations.add(int(company_id))
            mark_auth_invalidation_failed()
    with _memory_lock:
        _memory_companies.pop(int(company_id), None)
    _bump_memory_gen(_memory_company_gens, int(company_id))


def clear_auth_user_cache_for_tests() -> None:
    with _memory_lock:
        user_ids = list(set(_memory_users) | set(_memory_user_gens))
        company_ids = list(set(_memory_companies) | set(_memory_company_gens))
        _memory_users.clear()
        _memory_companies.clear()
        _memory_user_gens.clear()
        _memory_company_gens.clear()
    keys = [_EPOCH_KEY]
    keys.extend(user_cache_key(user_id) for user_id in user_ids)
    keys.extend(user_gen_key(user_id) for user_id in user_ids)
    keys.extend(company_cache_key(company_id) for company_id in company_ids)
    keys.extend(company_gen_key(company_id) for company_id in company_ids)
    keys.extend(user_untrusted_key(user_id) for user_id in user_ids)
    keys.extend(company_untrusted_key(company_id) for company_id in company_ids)
    with _pending_lock:
        _pending_user_invalidations.clear()
        _pending_company_invalidations.clear()
    redis_delete(*keys)


def cache_payload_is_safe(payload: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(payload, dict):
        return False
    inner = payload.get("p") if "p" in payload and "m" in payload else payload
    if not isinstance(inner, dict):
        return False
    return not (_FORBIDDEN_CACHE_FIELDS & set(inner))


def _canonical_payload(payload: Dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _mac_for(payload: Dict[str, Any]) -> str:
    secret = (settings.SECRET_KEY or "").encode("utf-8")
    return hmac.new(secret, _canonical_payload(payload).encode("utf-8"), hashlib.sha256).hexdigest()


def sign_cache_payload(payload: Dict[str, Any]) -> str:
    """HMAC envelope. Unsigned JSON is never written."""
    envelope = {"v": _ENVELOPE_VERSION, "p": payload, "m": _mac_for(payload)}
    return json.dumps(envelope, separators=(",", ":"), default=str)


def verify_cache_envelope(raw: Optional[str], expected_id: int, expected_kind: str) -> Optional[Dict[str, Any]]:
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
    if payload.get("id") != expected_id:
        return None
    if payload.get("kind") != expected_kind:
        return None
    if not cache_payload_is_safe(payload):
        return None
    try:
        expires_at = int(payload["exp"])
    except (KeyError, TypeError, ValueError):
        return None
    if expires_at <= int(time.time()):
        return None
    return payload


def _serialize_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, UserRole):
        return value.value
    return value


def _parse_datetime(value: Any) -> Optional[datetime]:
    if value is None or isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value:
        return None
    text = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        return parsed.replace(tzinfo=None)
    return parsed


def snapshot_user(user: User) -> Dict[str, Any]:
    """Non-secret auth snapshot. Never includes hashes or badge employee_id."""
    payload: Dict[str, Any] = {}
    for field in _USER_SNAPSHOT_FIELDS:
        if field == "has_floor_pin":
            payload[field] = bool(getattr(user, "floor_pin_hash", None))
            continue
        payload[field] = _serialize_value(getattr(user, field, None))
    payload["kind"] = _SUBJECT_USER
    return payload


def snapshot_company(company: Company) -> Dict[str, Any]:
    return {"id": int(company.id), "is_active": bool(company.is_active), "kind": _SUBJECT_COMPANY}


def _stamp_freshness(
    payload: Dict[str, Any], *, generation: int, epoch: int, redis_generation: Optional[int] = None
) -> Dict[str, Any]:
    stamped = dict(payload)
    now = int(time.time())
    stamped["gen"] = int(generation)
    stamped["epoch"] = int(epoch)
    if redis_generation is not None:
        stamped["rgen"] = int(redis_generation)
    stamped["iat"] = now
    stamped["exp"] = now + _ttl()
    return stamped


def _read_memory(store: Dict[int, tuple[float, str]], key: int, expected_kind: str) -> Optional[Dict[str, Any]]:
    now = time.monotonic()
    with _memory_lock:
        entry = store.get(key)
        raw = entry[1] if entry and entry[0] > now else None
        if entry and entry[0] <= now:
            store.pop(key, None)
    if raw is None:
        return None
    return verify_cache_envelope(raw, key, expected_kind)


def _write_memory(store: Dict[int, tuple[float, str]], key: int, envelope: str) -> None:
    with _memory_lock:
        store[key] = (time.monotonic() + _ttl(), envelope)


def _snapshot_matches_counters(payload: Dict[str, Any], *, generation: int, epoch: int) -> bool:
    try:
        return int(payload.get("gen", -1)) == int(generation) and int(payload.get("epoch", -1)) == int(epoch)
    except (TypeError, ValueError):
        return False


def _snapshot_matches_db_generation(payload: Dict[str, Any], db: Optional[Session], kind: str, subject_id: int) -> bool:
    if db is None:
        return True
    try:
        return int(payload.get("gen", -1)) == _db_generation(db, kind, int(subject_id))
    except (TypeError, ValueError):
        return False


def _live_redis_generation(gen_key: str) -> Optional[int]:
    healthy, raw = redis_read(gen_key)
    if not healthy or raw is None:
        return None
    return _parse_counter(raw)


def _fill_redis_generation(gen_key: str) -> Optional[int]:
    """Generation to stamp on a fill. Missing is 0; unhealthy or non-integer skips the fill.

    A fill must not call ``redis_set``: that helper records a failed invalidation
    when Redis is unavailable, and a first fill is not an invalidation.
    ``redis_setex_if_gen`` initializes a missing key without that flag.
    """
    healthy, raw = redis_read(gen_key)
    if not healthy:
        return None
    if raw is None or raw == "":
        return 0
    return _parse_counter(raw)


def get_cached_user_snapshot(user_id: int, db: Optional[Session] = None) -> Optional[Dict[str, Any]]:
    if redis_configured():
        if _auth_cache_reads_blocked():
            return None
        if _generation_is_untrusted(user_untrusted_key(user_id)):
            return None
        healthy, raw = redis_read(user_cache_key(user_id))
        if not healthy:
            return None
        payload = verify_cache_envelope(raw, user_id, _SUBJECT_USER)
        if payload is None:
            return None
        generation = _live_redis_generation(user_gen_key(user_id))
        epoch = current_auth_epoch()
        if generation is None or epoch is None:
            return None
        if not _snapshot_matches_db_generation(payload, db, _SUBJECT_USER, user_id):
            return None
        try:
            if int(payload.get("epoch", -1)) != int(epoch):
                return None
            if int(payload.get("rgen", -1)) != int(generation):
                return None
        except (TypeError, ValueError):
            return None
        return payload
    payload = _read_memory(_memory_users, user_id, _SUBJECT_USER)
    if payload is None:
        return None
    memory_gen = _memory_gen(_memory_user_gens, int(user_id))
    if db is not None:
        memory_gen = _db_generation(db, _SUBJECT_USER, int(user_id))
    if not _snapshot_matches_counters(payload, generation=memory_gen, epoch=0):
        return None
    return payload


def get_cached_company_snapshot(company_id: int, db: Optional[Session] = None) -> Optional[Dict[str, Any]]:
    if redis_configured():
        if _auth_cache_reads_blocked():
            return None
        if _generation_is_untrusted(company_untrusted_key(company_id)):
            return None
        healthy, raw = redis_read(company_cache_key(company_id))
        if not healthy:
            return None
        payload = verify_cache_envelope(raw, company_id, _SUBJECT_COMPANY)
        if payload is None:
            return None
        generation = _live_redis_generation(company_gen_key(company_id))
        epoch = current_auth_epoch()
        if generation is None or epoch is None:
            return None
        if not _snapshot_matches_db_generation(payload, db, _SUBJECT_COMPANY, company_id):
            return None
        try:
            if int(payload.get("epoch", -1)) != int(epoch):
                return None
            if int(payload.get("rgen", -1)) != int(generation):
                return None
        except (TypeError, ValueError):
            return None
        return payload
    payload = _read_memory(_memory_companies, company_id, _SUBJECT_COMPANY)
    if payload is None:
        return None
    memory_gen = _memory_gen(_memory_company_gens, int(company_id))
    if db is not None:
        memory_gen = _db_generation(db, _SUBJECT_COMPANY, int(company_id))
    if not _snapshot_matches_counters(payload, generation=memory_gen, epoch=0):
        return None
    return payload


def store_user_snapshot(user: User, expected_gen: Optional[int] = None) -> None:
    if user is None or user.id is None:
        return
    payload = snapshot_user(user)
    if not cache_payload_is_safe(payload):
        return
    session = object_session(user)
    if redis_configured():
        if _auth_cache_reads_blocked():
            return
        if _generation_is_untrusted(user_untrusted_key(user.id)):
            return
        generation = current_user_generation(user.id, db=session)
        redis_generation = _fill_redis_generation(user_gen_key(user.id))
        epoch = current_auth_epoch()
        if generation is None or redis_generation is None or epoch is None:
            return
        if expected_gen is not None and generation != expected_gen:
            return
        payload = _stamp_freshness(
            payload, generation=int(generation), epoch=int(epoch), redis_generation=int(redis_generation)
        )
        redis_setex_if_gen(
            user_gen_key(user.id),
            user_cache_key(user.id),
            int(redis_generation),
            _ttl(),
            sign_cache_payload(payload),
        )
        return
    generation = (
        _db_generation(session, _SUBJECT_USER, int(user.id))
        if session is not None
        else _memory_gen(_memory_user_gens, int(user.id))
    )
    if expected_gen is not None and generation != expected_gen:
        return
    payload = _stamp_freshness(payload, generation=int(generation), epoch=0)
    _write_memory(_memory_users, int(user.id), sign_cache_payload(payload))


def store_company_snapshot(company: Company, expected_gen: Optional[int] = None) -> None:
    if company is None or company.id is None:
        return
    payload = snapshot_company(company)
    session = object_session(company)
    if redis_configured():
        if _auth_cache_reads_blocked():
            return
        if _generation_is_untrusted(company_untrusted_key(company.id)):
            return
        generation = current_company_generation(company.id, db=session)
        redis_generation = _fill_redis_generation(company_gen_key(company.id))
        epoch = current_auth_epoch()
        if generation is None or redis_generation is None or epoch is None:
            return
        if expected_gen is not None and generation != expected_gen:
            return
        payload = _stamp_freshness(
            payload, generation=int(generation), epoch=int(epoch), redis_generation=int(redis_generation)
        )
        redis_setex_if_gen(
            company_gen_key(company.id),
            company_cache_key(company.id),
            int(redis_generation),
            _ttl(),
            sign_cache_payload(payload),
        )
        return
    generation = (
        _db_generation(session, _SUBJECT_COMPANY, int(company.id))
        if session is not None
        else _memory_gen(_memory_company_gens, int(company.id))
    )
    if expected_gen is not None and generation != expected_gen:
        return
    payload = _stamp_freshness(payload, generation=int(generation), epoch=0)
    _write_memory(_memory_companies, int(company.id), sign_cache_payload(payload))


def user_from_snapshot(snapshot: Dict[str, Any]) -> Optional[User]:
    """Rebuild a detached User from a verified snapshot. Secrets stay unloaded."""
    if not isinstance(snapshot, dict) or snapshot.get("id") is None:
        return None
    if snapshot.get("kind") != _SUBJECT_USER:
        return None
    if not cache_payload_is_safe(snapshot):
        return None
    try:
        user_id = int(snapshot["id"])
        company_id = int(snapshot["company_id"])
        role = UserRole(snapshot["role"])
    except (KeyError, TypeError, ValueError):
        return None
    user = User(
        id=user_id,
        company_id=company_id,
        email=snapshot.get("email") or "",
        first_name=snapshot.get("first_name") or "",
        last_name=snapshot.get("last_name") or "",
        role=role,
        department=snapshot.get("department"),
        phone=snapshot.get("phone"),
        is_active=bool(snapshot.get("is_active")),
        is_superuser=bool(snapshot.get("is_superuser")),
        password_changed_at=_parse_datetime(snapshot.get("password_changed_at")),
        failed_login_attempts=snapshot.get("failed_login_attempts") or 0,
        locked_until=_parse_datetime(snapshot.get("locked_until")),
        floor_pin_set_at=_parse_datetime(snapshot.get("floor_pin_set_at")),
        floor_pin_failed_attempts=snapshot.get("floor_pin_failed_attempts") or 0,
        floor_pin_locked_until=_parse_datetime(snapshot.get("floor_pin_locked_until")),
        floor_pin_reset_required=bool(snapshot.get("floor_pin_reset_required")),
        export_authorized=bool(snapshot.get("export_authorized")),
        export_authorized_at=_parse_datetime(snapshot.get("export_authorized_at")),
        export_authorized_by=snapshot.get("export_authorized_by"),
        engineering_authorized=bool(snapshot.get("engineering_authorized")),
        engineering_authorized_at=_parse_datetime(snapshot.get("engineering_authorized_at")),
        engineering_authorized_by=snapshot.get("engineering_authorized_by"),
        created_at=_parse_datetime(snapshot.get("created_at")),
        updated_at=_parse_datetime(snapshot.get("updated_at")),
        created_by=snapshot.get("created_by"),
        must_change_password=bool(snapshot.get("must_change_password")),
    )
    # Truthy sentinel so pin_session_still_valid can run without the real hash.
    # The live hash is expired on the session-attached instance before any flush.
    if snapshot.get("has_floor_pin"):
        user.floor_pin_hash = "cached-pin-present"
    else:
        user.floor_pin_hash = None
    return user


def _attach_cached_user(db: Session, snapshot: Dict[str, Any]) -> Optional[User]:
    rebuilt = user_from_snapshot(snapshot)
    if rebuilt is None:
        return None
    # merge(load=False) requires a detached instance with a primary-key identity.
    # Missing secret columns stay expired so the first read reloads them and a
    # later flush cannot write NULL or the PIN sentinel over the live row.
    make_transient_to_detached(rebuilt)
    user = db.merge(rebuilt, load=False)
    db.expire(user, list(_UNCACHED_USER_ATTRS))
    return user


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
    """Return the user for ``user_id``, from a verified cache hit or the live row."""
    snapshot = get_cached_user_snapshot(user_id, db)
    if snapshot is not None:
        cached = _attach_cached_user(db, snapshot)
        if cached is not None:
            return cached
    expected_gen = current_user_generation(user_id, db=db)
    user = db.query(User).filter(User.id == user_id).first()
    if user is not None:
        store_user_snapshot(user, expected_gen=expected_gen)
    return user


def company_is_active(db: Session, company_id: int) -> Optional[bool]:
    """``True`` / ``False`` when the company exists, ``None`` when it does not."""
    snapshot = get_cached_company_snapshot(company_id, db)
    if snapshot is not None and snapshot.get("kind") == _SUBJECT_COMPANY and "is_active" in snapshot:
        return bool(snapshot["is_active"])
    expected_gen = current_company_generation(company_id, db=db)
    company = db.query(Company).filter(Company.id == company_id).first()
    if company is None:
        return None
    store_company_snapshot(company, expected_gen=expected_gen)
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
        bumped_users: Set[int] = session.info.setdefault(_SESSION_BUMPED_USERS, set())
        bumped_companies: Set[int] = session.info.setdefault(_SESSION_BUMPED_COMPANIES, set())
        for obj in list(session.new) + list(session.dirty) + list(session.deleted):
            if isinstance(obj, User) and obj.id is not None:
                _track(session, _SESSION_USERS, obj.id)
                if int(obj.id) not in bumped_users:
                    _bump_db_generation(session, _SUBJECT_USER, int(obj.id))
                    bumped_users.add(int(obj.id))
            elif isinstance(obj, Company) and obj.id is not None:
                _track(session, _SESSION_COMPANIES, obj.id)
                if int(obj.id) not in bumped_companies:
                    _bump_db_generation(session, _SUBJECT_COMPANY, int(obj.id))
                    bumped_companies.add(int(obj.id))

    @event.listens_for(Session, "after_commit")
    def _invalidate_auth_cache_after_commit(session: Session) -> None:
        session.info.pop(_SESSION_BUMPED_USERS, None)
        session.info.pop(_SESSION_BUMPED_COMPANIES, None)
        for user_id in session.info.pop(_SESSION_USERS, set()):
            invalidate_user_auth_cache(user_id)
        for company_id in session.info.pop(_SESSION_COMPANIES, set()):
            invalidate_company_auth_cache(company_id)

    @event.listens_for(Session, "after_rollback")
    def _drop_auth_cache_tracking(session: Session) -> None:
        session.info.pop(_SESSION_BUMPED_USERS, None)
        session.info.pop(_SESSION_BUMPED_COMPANIES, None)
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
