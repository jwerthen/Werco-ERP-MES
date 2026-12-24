"""Current-user auth cache: skip the PK read on a hit, fail closed on stale or tampered blobs."""

import json
import threading
import time
from datetime import datetime, timedelta

import redis
from sqlalchemy import event, text

from app.core import redis_support
from app.core.config import settings
from app.core.floor_pin import AUTH_METHOD_PIN, floor_pin_stamp
from app.core.redis_support import (
    auth_invalidation_incomplete,
    mark_auth_invalidation_failed,
    reset_sync_redis_for_tests,
)
from app.core.security import create_access_token
from app.models.company import Company
from app.models.document import DocumentAccessLevel
from app.models.user import User, UserRole
from app.services import auth_user_cache
from app.services.access_identity import resolve_access_identity
from app.services.auth_user_cache import (
    cache_payload_is_safe,
    company_cache_key,
    company_gen_key,
    company_is_active,
    current_company_generation,
    current_user_generation,
    get_cached_user_snapshot,
    invalidate_user_auth_cache,
    load_user_for_auth,
    sign_cache_payload,
    snapshot_company,
    snapshot_user,
    store_company_snapshot,
    store_user_snapshot,
    user_cache_key,
    user_from_snapshot,
    user_gen_key,
    user_untrusted_key,
)
from app.services.document_access import can_view_document


class FakeRedis:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value):
        self.store[key] = value

    def setex(self, key, _ttl, value):
        self.store[key] = value

    def incr(self, key):
        nxt = int(self.store.get(key) or 0) + 1
        self.store[key] = str(nxt)
        return nxt

    def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)

    def eval(self, _script, _numkeys, gen_key, cache_key, expected_gen, ttl, value):
        current = self.store.get(gen_key)
        if current is None:
            self.store[gen_key] = str(expected_gen)
        elif str(current) != str(expected_gen):
            return 0
        self.setex(cache_key, ttl, value)
        return 1

    def ping(self):
        return True

    def close(self):
        pass


def _use_fake_redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(settings, "REDIS_URL", "redis://fake/0")
    monkeypatch.setattr("app.core.redis_support.get_sync_redis", lambda wait=False: fake)
    return fake


def _count_table_selects(db_session, table_name):
    statements = []

    def _before_cursor_execute(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    event.listen(db_session.bind, "before_cursor_execute", _before_cursor_execute)
    return statements, lambda: event.remove(db_session.bind, "before_cursor_execute", _before_cursor_execute)


def _selects_against(statements, table_name):
    needle = f"FROM {table_name}"
    return [sql for sql in statements if needle in sql.replace('"', "").replace("`", "")]


def test_cache_hit_skips_the_user_query(db_session, test_user):
    first = load_user_for_auth(db_session, test_user.id)
    assert first is not None
    snapshot = get_cached_user_snapshot(test_user.id)
    assert snapshot is not None
    assert snapshot["id"] == test_user.id
    assert snapshot["role"] == test_user.role.value
    assert cache_payload_is_safe(snapshot)

    db_session.expunge_all()
    statements, stop = _count_table_selects(db_session, "users")
    try:
        second = load_user_for_auth(db_session, test_user.id)
        user_selects = _selects_against(statements, "users")
    finally:
        stop()

    assert second.id == test_user.id
    assert second.email == test_user.email
    assert second.role == test_user.role
    assert user_selects == []


def test_cache_hit_skips_the_company_query(db_session, test_user):
    assert company_is_active(db_session, test_user.company_id) is True
    db_session.expunge_all()
    statements, stop = _count_table_selects(db_session, "companies")
    try:
        active = company_is_active(db_session, test_user.company_id)
        company_selects = _selects_against(statements, "companies")
    finally:
        stop()
    assert active is True
    assert company_selects == []


def test_role_change_is_visible_on_the_next_lookup(db_session, test_user):
    load_user_for_auth(db_session, test_user.id)
    test_user.role = UserRole.VIEWER
    db_session.commit()

    reloaded = load_user_for_auth(db_session, test_user.id)
    assert reloaded.role == UserRole.VIEWER


def test_deactivation_invalidates_and_identity_refuses(db_session, test_user):
    token = create_access_token(subject=test_user.id, company_id=test_user.company_id)
    payload = {"user_id": str(test_user.id), "company_id": test_user.company_id}
    resolve_access_identity(db_session, payload)

    test_user.is_active = False
    db_session.commit()

    try:
        resolve_access_identity(db_session, payload)
        raised = False
    except Exception as exc:
        raised = True
        assert getattr(exc, "status_code", None) == 403
    assert raised
    assert token  # token itself is unchanged; the live row decides


def test_snapshot_rebuilds_a_user_without_secrets():
    rebuilt = user_from_snapshot(
        {
            "id": 9,
            "kind": "user",
            "company_id": 1,
            "email": "a@example.com",
            "first_name": "A",
            "last_name": "B",
            "role": "operator",
            "is_active": True,
            "is_superuser": False,
            "export_authorized": False,
            "engineering_authorized": False,
            "has_floor_pin": False,
        }
    )
    assert rebuilt is not None
    assert rebuilt.id == 9
    assert rebuilt.role == UserRole.OPERATOR
    assert rebuilt.hashed_password is None
    assert rebuilt.employee_id is None
    assert user_from_snapshot({"id": "nope"}) is None
    assert user_from_snapshot({"id": 9, "company_id": 1, "role": "admin", "hashed_password": "x"}) is None


def test_cache_never_returns_another_users_row(db_session, test_user, admin_user):
    load_user_for_auth(db_session, test_user.id)
    load_user_for_auth(db_session, admin_user.id)
    assert get_cached_user_snapshot(test_user.id)["id"] == test_user.id
    assert get_cached_user_snapshot(admin_user.id)["id"] == admin_user.id
    assert load_user_for_auth(db_session, test_user.id).email != admin_user.email


def test_tenant_claim_still_checked_after_lookup(db_session, test_user):
    other = Company(name="Other", slug="other-cache", is_active=True)
    db_session.add(other)
    db_session.commit()

    load_user_for_auth(db_session, test_user.id)
    payload = {"user_id": str(test_user.id), "company_id": other.id}
    try:
        resolve_access_identity(db_session, payload)
        raised = False
    except Exception as exc:
        raised = True
        assert getattr(exc, "status_code", None) == 401
    assert raised


def test_password_change_is_visible_on_the_next_lookup(db_session, test_user):
    load_user_for_auth(db_session, test_user.id)
    test_user.hashed_password = "changed-hash"
    test_user.must_change_password = False
    db_session.commit()
    reloaded = load_user_for_auth(db_session, test_user.id)
    assert reloaded.hashed_password == "changed-hash"


def test_authenticated_request_still_works(client, auth_headers, test_user):
    first = client.get("/api/v1/users/me", headers=auth_headers)
    assert first.status_code == 200
    second = client.get("/api/v1/users/me", headers=auth_headers)
    assert second.status_code == 200
    assert second.json()["id"] == test_user.id
    assert second.json()["employee_id"] == test_user.employee_id


def test_redis_snapshot_omits_secrets_and_is_signed(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    test_user.floor_pin_hash = "pin-hash-must-not-leak"
    test_user.hashed_password = "password-hash-must-not-leak"
    db_session.commit()

    load_user_for_auth(db_session, test_user.id)
    raw = fake.store[user_cache_key(test_user.id)]
    envelope = json.loads(raw)
    payload = envelope["p"]
    assert envelope["m"]
    assert payload["id"] == test_user.id
    assert "hashed_password" not in payload
    assert "floor_pin_hash" not in payload
    assert "employee_id" not in payload
    assert "pin-hash-must-not-leak" not in raw
    assert "password-hash-must-not-leak" not in raw
    assert test_user.employee_id not in raw
    assert cache_payload_is_safe(payload)
    assert get_cached_user_snapshot(test_user.id)["role"] == test_user.role.value


def test_healthy_redis_miss_does_not_use_process_memory(db_session, test_user, monkeypatch):
    load_user_for_auth(db_session, test_user.id)
    assert get_cached_user_snapshot(test_user.id) is not None

    fake = _use_fake_redis(monkeypatch)
    assert fake.store.get(user_cache_key(test_user.id)) is None
    assert get_cached_user_snapshot(test_user.id) is None

    live = load_user_for_auth(db_session, test_user.id)
    assert live.role == test_user.role
    cached = get_cached_user_snapshot(test_user.id)
    assert cached["role"] == test_user.role.value


def _simulate_other_worker_user_write(db_session, fake, user_id, sql, params):
    """Commit a write the way another worker would, then drop only the Redis key.

    Process memory on this worker is left holding the pre-write snapshot so a
    healthy Redis miss cannot fall back to it.
    """
    stale = get_cached_user_snapshot(user_id)
    assert stale is not None
    db_session.execute(text(sql), params)
    auth_user_cache._bump_db_generation(db_session, "user", user_id)
    db_session.commit()
    fake.store.pop(user_cache_key(user_id), None)
    db_session.expunge_all()


def test_role_change_on_another_worker_cannot_keep_the_old_role(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    user_id = test_user.id
    load_user_for_auth(db_session, user_id)
    _simulate_other_worker_user_write(
        db_session,
        fake,
        user_id,
        "UPDATE users SET role = :role WHERE id = :id",
        {"role": UserRole.VIEWER.name, "id": user_id},
    )

    reloaded = load_user_for_auth(db_session, user_id)
    assert reloaded.role == UserRole.VIEWER


def test_deactivation_on_another_worker_cannot_keep_the_user_active(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    user_id = test_user.id
    payload = {"user_id": str(user_id), "company_id": test_user.company_id}
    resolve_access_identity(db_session, payload)
    _simulate_other_worker_user_write(
        db_session,
        fake,
        user_id,
        "UPDATE users SET is_active = 0 WHERE id = :id",
        {"id": user_id},
    )

    try:
        resolve_access_identity(db_session, payload)
        raised = False
    except Exception as exc:
        raised = True
        assert getattr(exc, "status_code", None) == 403
    assert raised


def test_password_change_on_another_worker_cannot_keep_the_old_hash(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    user_id = test_user.id
    load_user_for_auth(db_session, user_id)
    _simulate_other_worker_user_write(
        db_session,
        fake,
        user_id,
        "UPDATE users SET hashed_password = :hashed WHERE id = :id",
        {"hashed": "changed-on-other-worker", "id": user_id},
    )

    reloaded = load_user_for_auth(db_session, user_id)
    assert reloaded.hashed_password == "changed-on-other-worker"


def test_pin_change_on_another_worker_ends_the_pin_session(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    user_id = test_user.id
    company_id = test_user.company_id
    original_set_at = datetime.utcnow()
    test_user.floor_pin_hash = "live-pin-hash"
    test_user.floor_pin_set_at = original_set_at
    db_session.commit()

    payload = {
        "user_id": str(user_id),
        "company_id": company_id,
        "auth_methods": ["badge", AUTH_METHOD_PIN],
        "pin_set_stamp": floor_pin_stamp(original_set_at),
    }
    resolve_access_identity(db_session, payload)

    new_set_at = original_set_at + timedelta(minutes=5)
    _simulate_other_worker_user_write(
        db_session,
        fake,
        user_id,
        "UPDATE users SET floor_pin_hash = :hashed, floor_pin_set_at = :set_at WHERE id = :id",
        {"hashed": "rotated-pin-hash", "set_at": new_set_at, "id": user_id},
    )

    try:
        resolve_access_identity(db_session, payload)
        raised = False
    except Exception as exc:
        raised = True
        assert getattr(exc, "status_code", None) == 401
        detail = getattr(exc, "detail", None)
        assert isinstance(detail, dict)
        assert detail.get("code") == "floor_pin_reauth_required"
    assert raised


def test_company_deactivation_on_another_worker_cannot_keep_the_company_active(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    user_id = test_user.id
    company_id = test_user.company_id
    payload = {"user_id": str(user_id), "company_id": company_id}
    resolve_access_identity(db_session, payload)
    db_session.execute(
        text("UPDATE companies SET is_active = 0 WHERE id = :id"),
        {"id": company_id},
    )
    auth_user_cache._bump_db_generation(db_session, "company", company_id)
    db_session.commit()
    fake.store.pop(company_cache_key(company_id), None)
    db_session.expunge_all()

    try:
        resolve_access_identity(db_session, payload)
        raised = False
    except Exception as exc:
        raised = True
        assert getattr(exc, "status_code", None) == 403
    assert raised


def test_tampered_redis_blob_cannot_change_role_active_or_export(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    load_user_for_auth(db_session, test_user.id)

    tampered = {
        "id": test_user.id,
        "company_id": test_user.company_id,
        "email": test_user.email,
        "first_name": test_user.first_name,
        "last_name": test_user.last_name,
        "role": UserRole.ADMIN.value,
        "is_superuser": True,
        "is_active": True,
        "export_authorized": True,
        "engineering_authorized": True,
        "hashed_password": "stolen",
        "floor_pin_hash": "stolen-pin",
        "employee_id": "BADGE-TAMPER",
        "has_floor_pin": False,
    }
    fake.store[user_cache_key(test_user.id)] = json.dumps(tampered)
    fake.store[company_cache_key(test_user.company_id)] = json.dumps({"id": test_user.company_id, "is_active": True})

    live = load_user_for_auth(db_session, test_user.id)
    assert live.role == test_user.role
    assert live.is_superuser is False
    assert live.is_active is True
    assert live.export_authorized is False
    assert live.engineering_authorized is False
    assert live.employee_id == test_user.employee_id
    assert live.hashed_password == test_user.hashed_password

    signed_but_edited = json.loads(sign_cache_payload(snapshot_user(test_user)))
    signed_but_edited["p"]["role"] = UserRole.ADMIN.value
    signed_but_edited["p"]["export_authorized"] = True
    signed_but_edited["p"]["is_superuser"] = True
    fake.store[user_cache_key(test_user.id)] = json.dumps(signed_but_edited)

    edited = load_user_for_auth(db_session, test_user.id)
    assert edited.role == test_user.role
    assert edited.export_authorized is False
    assert edited.is_superuser is False

    test_user.is_active = False
    test_user.role = UserRole.VIEWER
    test_user.export_authorized = False
    db_session.commit()
    fake.store[user_cache_key(test_user.id)] = json.dumps(tampered)

    stale = load_user_for_auth(db_session, test_user.id)
    assert stale.is_active is False
    assert stale.role == UserRole.VIEWER
    assert stale.export_authorized is False

    payload = {"user_id": str(test_user.id), "company_id": test_user.company_id}
    try:
        resolve_access_identity(db_session, payload)
        raised = False
    except Exception as exc:
        raised = True
        assert getattr(exc, "status_code", None) == 403
    assert raised


def test_tampered_company_blob_cannot_keep_a_deactivated_company_active(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    company = db_session.query(Company).filter(Company.id == test_user.company_id).first()
    resolve_access_identity(db_session, {"user_id": str(test_user.id), "company_id": test_user.company_id})

    company.is_active = False
    db_session.commit()
    fake.store[company_cache_key(company.id)] = json.dumps({"id": company.id, "is_active": True})

    try:
        resolve_access_identity(db_session, {"user_id": str(test_user.id), "company_id": company.id})
        raised = False
    except Exception as exc:
        raised = True
        assert getattr(exc, "status_code", None) == 403
    assert raised


def test_export_grant_comes_from_the_verified_snapshot_or_live_row(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    load_user_for_auth(db_session, test_user.id)
    fake.store[user_cache_key(test_user.id)] = json.dumps(
        {"id": test_user.id, "export_authorized": True, "role": "admin"}
    )
    live = load_user_for_auth(db_session, test_user.id)
    assert live.export_authorized is False
    document = type(
        "Doc",
        (),
        {"access_level": DocumentAccessLevel.EXPORT_CONTROLLED.value, "company_id": test_user.company_id},
    )()
    assert can_view_document(live, document) is False


def test_redis_outage_does_not_authorize_leftover_process_memory(db_session, test_user, monkeypatch):
    from app.services import auth_user_cache

    user_id = test_user.id
    original_role = test_user.role
    load_user_for_auth(db_session, user_id)
    stale = snapshot_user(test_user)
    stale["role"] = UserRole.ADMIN.value
    stale["gen"] = 0
    stale["epoch"] = 0
    stale["iat"] = 1
    stale["exp"] = 2**31 - 1
    auth_user_cache._write_memory(auth_user_cache._memory_users, user_id, sign_cache_payload(stale))

    monkeypatch.setattr(settings, "REDIS_URL", "redis://fake/0")
    monkeypatch.setattr("app.core.redis_support.get_sync_redis", lambda wait=False: None)

    db_session.execute(
        text("UPDATE users SET role = :role WHERE id = :id"),
        {"role": UserRole.VIEWER.name, "id": user_id},
    )
    db_session.commit()
    db_session.expunge_all()

    reloaded = load_user_for_auth(db_session, user_id)
    assert reloaded.role == UserRole.VIEWER
    assert reloaded.role != original_role
    assert get_cached_user_snapshot(user_id) is None


def test_replayed_signed_envelope_is_rejected_after_invalidation(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    user_id = test_user.id
    load_user_for_auth(db_session, user_id)
    captured = fake.store[user_cache_key(user_id)]
    captured_gen = fake.store[user_gen_key(user_id)]
    captured_epoch = fake.store.get("auth:epoch")
    assert captured
    assert captured_gen is not None

    test_user.role = UserRole.VIEWER
    db_session.commit()
    fake.store[user_cache_key(user_id)] = captured
    fake.store[user_gen_key(user_id)] = captured_gen
    if captured_epoch is None:
        fake.store.pop("auth:epoch", None)
    else:
        fake.store["auth:epoch"] = captured_epoch
    db_session.expunge_all()

    assert get_cached_user_snapshot(user_id, db_session) is None
    reloaded = load_user_for_auth(db_session, user_id)
    assert reloaded.role == UserRole.VIEWER


def test_fill_redis_blip_does_not_mark_invalidation_failed(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    user_id = test_user.id
    load_user_for_auth(db_session, user_id)
    fake.store.pop(user_cache_key(user_id), None)
    fake.store.pop(user_gen_key(user_id), None)

    real_set = fake.set
    real_setex = fake.setex
    real_eval = fake.eval

    def _fail_write(*_args, **_kwargs):
        raise RuntimeError("redis fill failed")

    fake.set = _fail_write
    fake.setex = _fail_write
    fake.eval = _fail_write
    db_session.expunge_all()
    filled = load_user_for_auth(db_session, user_id)
    assert filled is not None
    assert filled.id == user_id
    assert not auth_invalidation_incomplete()
    assert get_cached_user_snapshot(user_id, db_session) is None

    fake.set = real_set
    fake.setex = real_setex
    fake.eval = real_eval
    db_session.expunge_all()
    load_user_for_auth(db_session, user_id)
    assert get_cached_user_snapshot(user_id, db_session) is not None
    assert not auth_invalidation_incomplete()

    db_session.expunge_all()
    statements, stop = _count_table_selects(db_session, "users")
    try:
        hit = load_user_for_auth(db_session, user_id)
        user_selects = _selects_against(statements, "users")
    finally:
        stop()
    assert hit.id == user_id
    assert user_selects == []


def test_non_integer_generation_is_not_a_valid_first_fill(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    user_id = test_user.id
    load_user_for_auth(db_session, user_id)
    fake.store[user_gen_key(user_id)] = "nope"
    db_session.expunge_all()

    assert get_cached_user_snapshot(user_id, db_session) is None
    reloaded = load_user_for_auth(db_session, user_id)
    assert reloaded.id == user_id
    assert reloaded.role == test_user.role


def test_fill_after_invalidation_does_not_restore_the_old_snapshot(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    user_id = test_user.id
    expected_gen = current_user_generation(user_id, db_session)
    stale_user = db_session.query(User).filter(User.id == user_id).first()
    assert stale_user is not None
    original_role = stale_user.role

    test_user.role = UserRole.VIEWER
    db_session.commit()
    store_user_snapshot(stale_user, expected_gen=expected_gen)

    assert get_cached_user_snapshot(user_id) is None
    assert fake.store.get(user_cache_key(user_id)) is None
    db_session.expunge_all()
    reloaded = load_user_for_auth(db_session, user_id)
    assert reloaded.role == UserRole.VIEWER
    assert reloaded.role != original_role
    cached = get_cached_user_snapshot(user_id)
    assert cached["role"] == UserRole.VIEWER.value
    assert fake.store.get(user_gen_key(user_id)) is not None


def test_invalidation_still_deletes_when_redis_client_is_available(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    user_id = test_user.id
    load_user_for_auth(db_session, user_id)
    assert fake.store.get(user_cache_key(user_id))
    invalidate_user_auth_cache(user_id)
    assert fake.store.get(user_cache_key(user_id)) is None
    assert int(fake.store.get(user_gen_key(user_id)) or 0) >= 1


def test_failed_generation_bump_cannot_restore_the_old_snapshot(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    user_id = test_user.id
    load_user_for_auth(db_session, user_id)
    expected_gen = current_user_generation(user_id, db_session)
    stale_user = db_session.query(User).filter(User.id == user_id).first()
    assert stale_user is not None
    original_role = stale_user.role
    captured = fake.store[user_cache_key(user_id)]

    def _fail_incr(key):
        raise RuntimeError("generation bump failed")

    real_set = fake.set

    def _fail_gen_set(key, value):
        if ":gen:" in str(key):
            raise RuntimeError("generation set failed")
        return real_set(key, value)

    fake.incr = _fail_incr
    fake.set = _fail_gen_set
    test_user.role = UserRole.VIEWER
    db_session.commit()

    # A reader that loaded the pre-change row must not write it back under the
    # unchanged generation, and a replayed envelope must not authorize.
    store_user_snapshot(stale_user, expected_gen=expected_gen)
    fake.store[user_cache_key(user_id)] = captured
    db_session.expunge_all()

    assert fake.store.get(user_untrusted_key(user_id))
    assert get_cached_user_snapshot(user_id) is None
    reloaded = load_user_for_auth(db_session, user_id)
    assert reloaded.role == UserRole.VIEWER
    assert reloaded.role != original_role
    cached = get_cached_user_snapshot(user_id)
    if cached is not None:
        assert cached["role"] == UserRole.VIEWER.value


def test_failed_invalidation_does_not_serve_the_old_snapshot(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    user_id = test_user.id
    load_user_for_auth(db_session, user_id)
    original_role = test_user.role
    captured = fake.store[user_cache_key(user_id)]
    assert captured

    real_incr = fake.incr
    real_delete = fake.delete
    real_set = fake.set
    real_setex = fake.setex

    def _fail_write(*_args, **_kwargs):
        raise RuntimeError("redis write failed")

    fake.incr = _fail_write
    fake.delete = _fail_write
    fake.set = _fail_write
    fake.setex = _fail_write
    test_user.role = UserRole.VIEWER
    db_session.commit()

    # Writes failed, but GET still works and the shared client stays cached.
    # The previous snapshot must not authorize the old role.
    assert fake.store.get(user_cache_key(user_id)) == captured
    db_session.expunge_all()
    assert get_cached_user_snapshot(user_id) is None
    reloaded = load_user_for_auth(db_session, user_id)
    assert reloaded.role == UserRole.VIEWER
    assert reloaded.role != original_role

    fake.incr = real_incr
    fake.delete = real_delete
    fake.set = real_set
    fake.setex = real_setex
    db_session.expunge_all()
    recovered = load_user_for_auth(db_session, user_id)
    assert recovered.role == UserRole.VIEWER

    db_session.expunge_all()
    statements, stop = _count_table_selects(db_session, "users")
    try:
        hit = load_user_for_auth(db_session, user_id)
        user_selects = _selects_against(statements, "users")
    finally:
        stop()
    assert hit.role == UserRole.VIEWER
    assert user_selects == []


def test_pending_invalidation_sets_survive_concurrent_reads(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    user_id = test_user.id
    load_user_for_auth(db_session, user_id)

    def _fail_write(*_args, **_kwargs):
        raise RuntimeError("redis write failed")

    fake.incr = _fail_write
    fake.delete = _fail_write
    fake.set = _fail_write
    fake.setex = _fail_write

    errors = []

    def _writer():
        try:
            for offset in range(200):
                invalidate_user_auth_cache(user_id + (offset % 5))
        except Exception as exc:
            errors.append(exc)

    def _reader():
        try:
            for _ in range(200):
                get_cached_user_snapshot(user_id)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_writer), threading.Thread(target=_reader), threading.Thread(target=_reader)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
        assert not thread.is_alive()
    assert errors == []
    reloaded = load_user_for_auth(db_session, user_id)
    assert reloaded is not None
    assert reloaded.id == user_id


def test_pending_invalidation_read_does_not_wait_for_reconnect(db_session, test_user, monkeypatch):
    reset_sync_redis_for_tests()
    monkeypatch.setattr(settings, "REDIS_URL", "redis://127.0.0.1:1/0")
    started = threading.Event()
    release = threading.Event()

    class SlowClient:
        def ping(self):
            started.set()
            release.wait(timeout=2)
            return True

        def get(self, _key):
            return None

        def close(self):
            pass

    monkeypatch.setattr(redis, "from_url", lambda *_args, **_kwargs: SlowClient())

    worker = threading.Thread(target=redis_support.get_sync_redis)
    worker.start()
    assert started.wait(timeout=1)

    with auth_user_cache._pending_lock:
        auth_user_cache._pending_user_invalidations.add(int(test_user.id))
    mark_auth_invalidation_failed()

    began = time.monotonic()
    snapshot = get_cached_user_snapshot(test_user.id)
    elapsed = time.monotonic() - began
    assert snapshot is None
    assert elapsed < 0.2

    reloaded = load_user_for_auth(db_session, test_user.id)
    assert reloaded is not None
    assert reloaded.id == test_user.id

    release.set()
    worker.join(timeout=2)
    reset_sync_redis_for_tests()
    monkeypatch.setattr(settings, "REDIS_URL", None)


def test_user_envelope_copied_onto_company_key_cannot_reactivate_tenant(db_session, test_user, monkeypatch):
    """A MAC-valid user envelope must not authorize a company lookup with the same id."""
    fake = _use_fake_redis(monkeypatch)
    company_id = int(test_user.company_id)
    load_user_for_auth(db_session, test_user.id)
    assert company_is_active(db_session, company_id) is True

    user_payload = snapshot_user(test_user)
    company = db_session.query(Company).filter(Company.id == company_id).one()
    company.is_active = False
    db_session.commit()
    db_session.expunge_all()

    user_payload["id"] = company_id
    user_payload["is_active"] = True
    company_gen = current_company_generation(company_id, db_session)
    redis_gen = 0
    fake.store[company_gen_key(company_id)] = str(redis_gen)
    epoch = auth_user_cache.current_auth_epoch()
    if epoch is None:
        epoch = 0
        fake.store["auth:epoch"] = "0"
    stamped = auth_user_cache._stamp_freshness(
        user_payload,
        generation=int(company_gen),
        epoch=int(epoch),
        redis_generation=redis_gen,
    )
    fake.store[company_cache_key(company_id)] = sign_cache_payload(stamped)

    assert company_is_active(db_session, company_id) is False
