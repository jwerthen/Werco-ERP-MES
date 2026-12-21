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
