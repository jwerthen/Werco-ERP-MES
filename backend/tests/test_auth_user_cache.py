"""Current-user cache: hit, invalidation, fail-closed validation, tenant isolation."""

from app.core.security import create_access_token
from app.models.company import Company
from app.models.user import User, UserRole
from app.services.access_identity import resolve_access_identity
from app.services.auth_user_cache import (
    get_cached_user_snapshot,
    load_user_for_auth,
    user_from_snapshot,
)


def test_second_lookup_uses_the_cached_snapshot(db_session, test_user):
    first = load_user_for_auth(db_session, test_user.id)
    assert first is not None
    snapshot = get_cached_user_snapshot(test_user.id)
    assert snapshot is not None
    assert snapshot["id"] == test_user.id
    assert snapshot["company_id"] == test_user.company_id

    second = load_user_for_auth(db_session, test_user.id)
    assert second.id == test_user.id
    assert second.email == test_user.email


def test_role_change_invalidates_the_cache(db_session, test_user):
    load_user_for_auth(db_session, test_user.id)
    assert get_cached_user_snapshot(test_user.id) is not None

    test_user.role = UserRole.VIEWER
    db_session.commit()

    assert get_cached_user_snapshot(test_user.id) is None
    reloaded = load_user_for_auth(db_session, test_user.id)
    assert reloaded.role == UserRole.VIEWER


def test_deactivation_invalidates_and_identity_refuses(db_session, test_user):
    token = create_access_token(subject=test_user.id, company_id=test_user.company_id)
    payload = {"user_id": str(test_user.id), "company_id": test_user.company_id}
    resolve_access_identity(db_session, payload)

    test_user.is_active = False
    db_session.commit()

    assert get_cached_user_snapshot(test_user.id) is None
    try:
        resolve_access_identity(db_session, payload)
        raised = False
    except Exception as exc:
        raised = True
        assert getattr(exc, "status_code", None) == 403
    assert raised
    assert token  # token itself is unchanged; the live row decides


def test_mismatched_snapshot_is_rejected():
    assert user_from_snapshot({"id": 0}) is None
    assert user_from_snapshot({"id": "nope"}) is None
    rebuilt = user_from_snapshot({"id": 9, "company_id": 1})
    assert rebuilt is None  # missing required columns fail closed


def test_cache_never_returns_another_users_row(db_session, test_user, admin_user):
    load_user_for_auth(db_session, test_user.id)
    load_user_for_auth(db_session, admin_user.id)
    assert get_cached_user_snapshot(test_user.id)["id"] == test_user.id
    assert get_cached_user_snapshot(admin_user.id)["id"] == admin_user.id
    assert get_cached_user_snapshot(test_user.id)["email"] != admin_user.email


def test_tenant_claim_still_checked_after_cache_hit(db_session, test_user):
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


def test_password_change_invalidates_cached_hash(db_session, test_user):
    load_user_for_auth(db_session, test_user.id)
    test_user.hashed_password = "changed-hash"
    test_user.must_change_password = False
    db_session.commit()
    assert get_cached_user_snapshot(test_user.id) is None
    reloaded = load_user_for_auth(db_session, test_user.id)
    assert reloaded.hashed_password == "changed-hash"


def test_authenticated_request_still_works_with_cache(client, auth_headers, test_user):
    first = client.get("/api/v1/users/me", headers=auth_headers)
    assert first.status_code == 200
    second = client.get("/api/v1/users/me", headers=auth_headers)
    assert second.status_code == 200
    assert second.json()["id"] == test_user.id
