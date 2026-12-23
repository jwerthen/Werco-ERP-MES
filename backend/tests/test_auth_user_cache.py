"""Current-user auth lookups: live row, Redis lookup key, tamper resistance."""

import json

from app.core.security import create_access_token
from app.models.company import Company
from app.models.document import DocumentAccessLevel
from app.models.user import UserRole
from app.services.access_identity import resolve_access_identity
from app.services.auth_user_cache import (
    cache_payload_is_safe,
    company_cache_key,
    get_cached_user_snapshot,
    load_user_for_auth,
    user_cache_key,
    user_from_snapshot,
)
from app.services.document_access import can_view_document


class FakeRedis:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def setex(self, key, _ttl, value):
        self.store[key] = value

    def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)

    def ping(self):
        return True

    def close(self):
        pass


def _use_fake_redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr("app.core.redis_support.get_sync_redis", lambda: fake)
    return fake


def test_second_lookup_uses_the_live_row(db_session, test_user):
    first = load_user_for_auth(db_session, test_user.id)
    assert first is not None
    snapshot = get_cached_user_snapshot(test_user.id)
    assert snapshot == {"id": test_user.id}
    assert cache_payload_is_safe(snapshot)

    second = load_user_for_auth(db_session, test_user.id)
    assert second.id == test_user.id
    assert second.email == test_user.email
    assert second.role == test_user.role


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


def test_snapshot_is_never_rebuilt_into_a_user():
    assert user_from_snapshot({"id": 0}) is None
    assert user_from_snapshot({"id": "nope"}) is None
    assert user_from_snapshot({"id": 9, "company_id": 1, "role": "admin"}) is None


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


def test_redis_lookup_key_omits_secrets_and_auth_fields(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    test_user.floor_pin_hash = "pin-hash-must-not-leak"
    test_user.hashed_password = "password-hash-must-not-leak"
    db_session.commit()

    load_user_for_auth(db_session, test_user.id)
    raw = fake.store[user_cache_key(test_user.id)]
    payload = json.loads(raw)
    assert payload == {"id": test_user.id}
    assert "hashed_password" not in payload
    assert "floor_pin_hash" not in payload
    assert "employee_id" not in payload
    assert "role" not in payload
    assert cache_payload_is_safe(payload)


def test_healthy_redis_miss_does_not_use_process_memory(db_session, test_user, monkeypatch):
    load_user_for_auth(db_session, test_user.id)
    assert get_cached_user_snapshot(test_user.id) is not None

    fake = _use_fake_redis(monkeypatch)
    assert fake.store.get(user_cache_key(test_user.id)) is None
    assert get_cached_user_snapshot(test_user.id) is None

    live = load_user_for_auth(db_session, test_user.id)
    assert live.role == test_user.role
    assert json.loads(fake.store[user_cache_key(test_user.id)]) == {"id": test_user.id}


def test_tampered_redis_blob_cannot_change_role_active_or_export(db_session, test_user, monkeypatch):
    fake = _use_fake_redis(monkeypatch)
    load_user_for_auth(db_session, test_user.id)

    tampered = {
        "id": test_user.id,
        "role": UserRole.ADMIN.value,
        "is_superuser": True,
        "is_active": True,
        "company_id": test_user.company_id,
        "export_authorized": True,
        "engineering_authorized": True,
        "hashed_password": "stolen",
        "floor_pin_hash": "stolen-pin",
        "employee_id": "BADGE-TAMPER",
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


def test_export_grant_comes_from_the_live_row(db_session, test_user, monkeypatch):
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
