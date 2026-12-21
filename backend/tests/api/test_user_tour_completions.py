"""Self-scoped tour completion is tenant-isolated, audited, and kiosk-reachable."""

from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.user import User, UserRole
from app.models.user_tour_completion import UserTourCompletion

URL = "/api/v1/users/me/tour-completions"


def _headers(user: User, *, scope=None) -> dict:
    token = create_access_token(subject=user.id, company_id=user.company_id, scope=scope)
    return {"Authorization": f"Bearer {token}", "X-Requested-With": "XMLHttpRequest"}


def test_list_starts_empty_and_requires_auth(client, operator_headers):
    assert client.get(URL).status_code == 401
    response = client.get(URL, headers=operator_headers)
    assert response.status_code == 200, response.text
    assert response.json() == {"completed": []}


def test_complete_is_idempotent_audited_and_self_scoped(
    client, operator_headers, operator_user, test_user, auth_headers, db_session
):
    first = client.put(f"{URL}/operator-first-shift", headers=operator_headers)
    assert first.status_code == 200, first.text
    body = first.json()
    assert [row["tour_id"] for row in body["completed"]] == ["operator-first-shift"]
    assert body["completed"][0]["completed_at"].endswith("Z")

    again = client.put(f"{URL}/operator-first-shift", headers=operator_headers)
    assert again.status_code == 200, again.text
    assert len(again.json()["completed"]) == 1
    assert db_session.query(UserTourCompletion).count() == 1
    audits = db_session.query(AuditLog).filter_by(resource_type="user_tour_completion").all()
    assert len(audits) == 1
    assert audits[0].extra_data["tour_id"] == "operator-first-shift"

    other = client.get(URL, headers=auth_headers)
    assert other.status_code == 200
    assert other.json() == {"completed": []}
    assert db_session.query(UserTourCompletion).filter_by(user_id=operator_user.id).count() == 1
    assert db_session.query(UserTourCompletion).filter_by(user_id=test_user.id).count() == 0


def test_unknown_tour_is_rejected(client, operator_headers, db_session):
    response = client.put(f"{URL}/not-a-real-tour", headers=operator_headers)
    assert response.status_code == 422
    assert db_session.query(UserTourCompletion).count() == 0


def test_reset_clears_only_the_caller(client, operator_headers, auth_headers, db_session):
    assert client.put(f"{URL}/getting-started", headers=operator_headers).status_code == 200
    assert client.put(f"{URL}/shop-floor", headers=auth_headers).status_code == 200
    reset = client.delete(URL, headers=operator_headers)
    assert reset.status_code == 200, reset.text
    assert reset.json() == {"completed": []}
    remaining = client.get(URL, headers=auth_headers)
    assert [row["tour_id"] for row in remaining.json()["completed"]] == ["shop-floor"]
    assert db_session.query(AuditLog).filter_by(resource_type="user_tour_completion", action="DELETE").count() == 1


def test_kiosk_token_can_persist_own_tour_but_not_read_profile(client, operator_user, db_session):
    headers = _headers(operator_user, scope="kiosk")
    listed = client.get(URL, headers=headers)
    assert listed.status_code == 200, listed.text
    saved = client.put(f"{URL}/operator-first-shift", headers=headers)
    assert saved.status_code == 200, saved.text
    assert client.get("/api/v1/users/me", headers=headers).status_code == 403
    assert db_session.query(UserTourCompletion).filter_by(user_id=operator_user.id).count() == 1


def test_second_company_cannot_see_or_overwrite_another_tenants_row(client, operator_user, db_session):
    from app.models.company import Company

    other_company = Company(name="Other Co", slug="other-co-tours", is_active=True)
    db_session.add(other_company)
    db_session.commit()
    db_session.refresh(other_company)
    stranger = User(
        email="other-op@werco.com",
        employee_id="EMP-OTHER-001",
        first_name="Other",
        last_name="Operator",
        hashed_password=operator_user.hashed_password,
        role=UserRole.OPERATOR,
        is_active=True,
        company_id=other_company.id,
    )
    db_session.add(stranger)
    db_session.commit()
    db_session.refresh(stranger)

    owner_headers = _headers(operator_user)
    stranger_headers = _headers(stranger)
    assert client.put(f"{URL}/operator-first-shift", headers=owner_headers).status_code == 200
    listed = client.get(URL, headers=stranger_headers)
    assert listed.status_code == 200
    assert listed.json() == {"completed": []}
    assert client.put(f"{URL}/operator-first-shift", headers=stranger_headers).status_code == 200
    rows = db_session.query(UserTourCompletion).all()
    assert {(row.company_id, row.user_id) for row in rows} == {
        (operator_user.company_id, operator_user.id),
        (stranger.company_id, stranger.id),
    }
