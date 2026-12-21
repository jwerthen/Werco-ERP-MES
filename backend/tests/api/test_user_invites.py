"""Hire invites and forced password change (W2.2)."""

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.user import User
from app.models.user_invite import UserInvite

STRONG = "HarborDock-2026"


def _create(client: TestClient, headers: dict, **overrides):
    payload = {
        "employee_id": "INV-1",
        "first_name": "Invited",
        "last_name": "Hire",
        "email": "invited.hire@werco.com",
        "role": "quality",
        "invite": True,
    }
    payload.update(overrides)
    return client.post("/api/v1/users/", headers=headers, json=payload)


@pytest.mark.api
def test_invite_create_returns_link_and_hides_password(client: TestClient, admin_headers, db_session: Session):
    response = _create(client, admin_headers)
    assert response.status_code == status.HTTP_200_OK, response.text
    data = response.json()
    assert data["must_change_password"] is True
    assert data["invite_url"]
    assert "password" not in data
    token = data["invite_url"].rstrip("/").split("/")[-1]
    db_session.rollback()
    row = db_session.query(User).filter(User.id == data["id"]).one()
    assert row.must_change_password is True
    invite = db_session.query(UserInvite).filter(UserInvite.user_id == row.id).one()
    assert invite.accepted_at is None
    assert invite.token_hash != token


@pytest.mark.api
def test_invite_requires_real_email(client: TestClient, admin_headers):
    response = _create(client, admin_headers, email=None, employee_id="INV-2")
    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.api
def test_invite_refuses_a_password_in_the_same_request(client: TestClient, admin_headers):
    response = _create(client, admin_headers, employee_id="INV-3", password=STRONG)
    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.api
def test_hire_accepts_invite_and_signs_in(client: TestClient, admin_headers):
    created = _create(client, admin_headers, employee_id="INV-4", email="accept.hire@werco.com")
    token = created.json()["invite_url"].rstrip("/").split("/")[-1]
    preview = client.get(f"/api/v1/auth/invites/{token}")
    assert preview.status_code == status.HTTP_200_OK, preview.text
    assert preview.json()["email"] == "accept.hire@werco.com"
    assert preview.json()["expires_at"].endswith("Z")

    accept = client.post(f"/api/v1/auth/invites/{token}/accept", json={"password": STRONG})
    assert accept.status_code == status.HTTP_200_OK, accept.text

    reused = client.post(f"/api/v1/auth/invites/{token}/accept", json={"password": STRONG})
    assert reused.status_code == status.HTTP_404_NOT_FOUND

    login = client.post("/api/v1/auth/login", data={"username": "accept.hire@werco.com", "password": STRONG})
    assert login.status_code == status.HTTP_200_OK, login.text
    assert login.json()["user"]["must_change_password"] is False
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = client.get("/api/v1/users/me", headers=headers)
    assert me.status_code == status.HTTP_200_OK, me.text


@pytest.mark.api
def test_temp_password_forces_change_before_other_routes(client: TestClient, admin_headers):
    created = client.post(
        "/api/v1/users/",
        headers=admin_headers,
        json={
            "employee_id": "TMP-1",
            "first_name": "Temp",
            "last_name": "Pass",
            "email": "temp.pass@werco.com",
            "password": STRONG,
            "role": "shipping",
        },
    )
    assert created.status_code == status.HTTP_200_OK, created.text
    assert created.json()["must_change_password"] is True

    login = client.post("/api/v1/auth/login", data={"username": "temp.pass@werco.com", "password": STRONG})
    assert login.status_code == status.HTTP_200_OK, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    blocked = client.get("/api/v1/users/", headers=headers)
    assert blocked.status_code == status.HTTP_403_FORBIDDEN
    me = client.get("/api/v1/users/me", headers=headers)
    assert me.status_code == status.HTTP_200_OK

    changed = client.post(
        "/api/v1/users/change-password",
        headers=headers,
        json={"current_password": STRONG, "new_password": "CedarRiver-2026"},
    )
    assert changed.status_code == status.HTTP_200_OK, changed.text
    me_after = client.get("/api/v1/users/me", headers=headers)
    assert me_after.json()["must_change_password"] is False


@pytest.mark.api
def test_badge_only_operator_is_not_forced_to_change_password(client: TestClient, admin_headers, db_session: Session):
    created = client.post(
        "/api/v1/users/",
        headers=admin_headers,
        json={"employee_id": "BDG-9", "first_name": "Badge", "last_name": "Only", "role": "operator"},
    )
    assert created.status_code == status.HTTP_200_OK, created.text
    assert created.json()["must_change_password"] is False
    db_session.rollback()
    row = db_session.query(User).filter(User.id == created.json()["id"]).one()
    assert row.must_change_password is False


@pytest.mark.api
def test_unknown_invite_token_is_404(client: TestClient):
    response = client.get("/api/v1/auth/invites/not-a-real-token")
    assert response.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.api
def test_password_change_and_reset_expire_open_invites(client: TestClient, admin_headers, db_session: Session):
    """A leftover invite must not stay a second, unauthenticated password-set."""
    created = _create(
        client,
        admin_headers,
        employee_id="INV-EXPIRE",
        email="expire.hire@werco.com",
        password=STRONG,
        invite=False,
    )
    assert created.status_code == status.HTTP_200_OK, created.text
    user_id = created.json()["id"]
    issued = client.post(f"/api/v1/users/{user_id}/invite", headers=admin_headers)
    assert issued.status_code == status.HTTP_200_OK, issued.text
    token = issued.json()["invite_url"].rstrip("/").split("/")[-1]

    login = client.post("/api/v1/auth/login", data={"username": "expire.hire@werco.com", "password": STRONG})
    assert login.status_code == status.HTTP_200_OK, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    changed = client.post(
        "/api/v1/users/change-password",
        headers=headers,
        json={"current_password": STRONG, "new_password": "CedarRiver-2026"},
    )
    assert changed.status_code == status.HTTP_200_OK, changed.text
    assert client.get(f"/api/v1/auth/invites/{token}").status_code == status.HTTP_404_NOT_FOUND
    assert (
        client.post(f"/api/v1/auth/invites/{token}/accept", json={"password": "MapleStreet-2026"}).status_code
        == status.HTTP_404_NOT_FOUND
    )

    reissued = client.post(f"/api/v1/users/{user_id}/invite", headers=admin_headers)
    assert reissued.status_code == status.HTTP_200_OK, reissued.text
    reset_token = reissued.json()["invite_url"].rstrip("/").split("/")[-1]
    reset = client.post(
        f"/api/v1/users/{user_id}/reset-password",
        headers=admin_headers,
        json={"new_password": "OakHarbor-2026"},
    )
    assert reset.status_code == status.HTTP_200_OK, reset.text
    assert client.get(f"/api/v1/auth/invites/{reset_token}").status_code == status.HTTP_404_NOT_FOUND
    db_session.rollback()
    open_rows = (
        db_session.query(UserInvite).filter(UserInvite.user_id == user_id, UserInvite.accepted_at.is_(None)).all()
    )
    assert open_rows
    from datetime import datetime

    assert all(row.expires_at <= datetime.utcnow() for row in open_rows)


@pytest.mark.api
def test_second_accept_cannot_overwrite_the_password(client: TestClient, admin_headers, db_session: Session):
    """Both racers can pass lookup; only the first consume may set the password."""
    from fastapi import HTTPException

    from app.services.user_invite_service import accept_invite, lookup_open_invite

    created = _create(client, admin_headers, employee_id="INV-RACE", email="race.hire@werco.com")
    token = created.json()["invite_url"].rstrip("/").split("/")[-1]
    db_session.rollback()
    invite = lookup_open_invite(db_session, token)
    accept_invite(db_session, invite, STRONG)
    with pytest.raises(HTTPException) as caught:
        accept_invite(db_session, invite, "CedarRiver-2026")
    assert caught.value.status_code == status.HTTP_404_NOT_FOUND
    assert caught.value.detail == "This invite link is invalid or has expired"


@pytest.mark.api
def test_weak_password_accept_does_not_log_the_invite_token(client: TestClient, admin_headers, caplog):
    import logging

    created = _create(client, admin_headers, employee_id="INV-LOG", email="log.hire@werco.com")
    token = created.json()["invite_url"].rstrip("/").split("/")[-1]
    with caplog.at_level(logging.WARNING):
        response = client.post(f"/api/v1/auth/invites/{token}/accept", json={"password": "short"})
    assert response.status_code == 422
    assert token not in caplog.text
    assert "/auth/invites/[REDACTED]" in caplog.text


@pytest.mark.api
def test_reissue_invite_for_unknown_user_is_404(client: TestClient, admin_headers):
    response = client.post("/api/v1/users/999999/invite", headers=admin_headers)
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json()["detail"] == "User not found"


@pytest.mark.api
def test_deactivated_hire_invite_preview_is_404(client: TestClient, admin_headers):
    created = _create(client, admin_headers, employee_id="INV-OFF", email="off.hire@werco.com")
    token = created.json()["invite_url"].rstrip("/").split("/")[-1]
    deactivated = client.delete(f"/api/v1/users/{created.json()['id']}", headers=admin_headers)
    assert deactivated.status_code == status.HTTP_200_OK, deactivated.text
    preview = client.get(f"/api/v1/auth/invites/{token}")
    assert preview.status_code == status.HTTP_404_NOT_FOUND
    assert preview.json()["detail"] == "This invite link is invalid or has expired"


@pytest.mark.api
def test_overlong_invite_token_is_404(client: TestClient):
    response = client.get(f"/api/v1/auth/invites/{'a' * 129}")
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json()["detail"] == "This invite link is invalid or has expired"


@pytest.mark.api
def test_badge_session_skips_the_temporary_password_gate(client: TestClient, admin_headers, db_session: Session):
    created = _create(
        client,
        admin_headers,
        employee_id="INV-BDG",
        email="badge.hire@werco.com",
        role="operator",
    )
    assert created.status_code == status.HTTP_200_OK, created.text
    db_session.rollback()
    row = db_session.query(User).filter(User.id == created.json()["id"]).one()
    assert row.must_change_password is True

    login = client.post("/api/v1/auth/employee-login", json={"employee_id": "INV-BDG"})
    assert login.status_code == status.HTTP_200_OK, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    dashboard = client.get("/api/v1/shop-floor/dashboard", headers=headers)
    assert dashboard.status_code == status.HTTP_200_OK, dashboard.text


@pytest.mark.api
def test_csrf_block_on_invite_accept_does_not_log_the_token(client: TestClient, admin_headers, caplog):
    import logging

    created = _create(client, admin_headers, employee_id="INV-CSRF", email="csrf.hire@werco.com")
    token = created.json()["invite_url"].rstrip("/").split("/")[-1]
    with caplog.at_level(logging.WARNING):
        response = client.post(
            f"/api/v1/auth/invites/{token}/accept",
            json={"password": STRONG},
            headers={"Origin": "https://app.example", "Referer": f"https://app.example/invite/{token}"},
        )
    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert response.json()["detail"] == "Missing required security header"
    assert token not in caplog.text
    assert "/auth/invites/[REDACTED]" in caplog.text


@pytest.mark.api
def test_csrf_block_on_invite_extra_suffix_does_not_log_the_token(client: TestClient, admin_headers, caplog):
    import logging

    created = _create(client, admin_headers, employee_id="INV-CSX", email="csrf.suffix@werco.com")
    token = created.json()["invite_url"].rstrip("/").split("/")[-1]
    with caplog.at_level(logging.WARNING):
        extra = client.post(
            f"/api/v1/auth/invites/{token}/extra",
            json={"password": STRONG},
            headers={"Origin": "https://app.example", "Referer": f"https://app.example/invite/{token}"},
        )
        doubled = client.post(
            f"/api/v1/auth/invites/{token}/accept/accept",
            json={"password": STRONG},
            headers={"Origin": "https://app.example", "Referer": f"https://app.example/invite/{token}"},
        )
    assert extra.status_code == status.HTTP_403_FORBIDDEN
    assert doubled.status_code == status.HTTP_403_FORBIDDEN
    assert token not in caplog.text
    assert "/auth/invites/[REDACTED]/extra" in caplog.text
    assert "/auth/invites/[REDACTED]/accept/accept" in caplog.text


def test_invite_lookup_and_accept_refuse_unusable_tokens(db_session: Session):
    from types import SimpleNamespace

    from fastapi import HTTPException

    from app.services.user_invite_service import accept_invite, expire_open_invites, lookup_open_invite

    with pytest.raises(HTTPException) as empty:
        lookup_open_invite(db_session, "")
    assert empty.value.status_code == status.HTTP_404_NOT_FOUND

    expire_open_invites(db_session, company_id=None, user_id=1)

    orphan = SimpleNamespace(id=1, company_id=1, user_id=999999, accepted_at=None, _user=None)
    with pytest.raises(HTTPException) as missing:
        accept_invite(db_session, orphan, STRONG)
    assert missing.value.status_code == status.HTTP_404_NOT_FOUND
