"""The grant verb behind engineering authorization (migration 140, plan decision D17).

``PUT /users/{user_id}/engineering-authorization`` mirrors the export-authorization verb line for
line: Admin only, the platform-principal rule, any API token refused 403 before anything is read,
``engineering_authorized_at`` / ``_by`` stamped on grant and cleared on revoke, required audit
(503 and nothing saved without it), 409 on a no-op, tenant-scoped (404 for another company's
user). Deactivation retires the grant with a required companion row, and reactivation restores
nothing. Both user payloads (``/users/*`` and the login ``Token.user``) carry the fields, and the
route is not an MCP tool.

What the grant WIDENS (the gates) is pinned elsewhere; this file is the grant itself.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Dict, List, Optional

import pytest
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_ENGINEERING_AUTHORIZATION
from app.main import app
from app.mcp.catalog import ENGINEERING_AUTHORIZATION_OPERATIONS, EXCLUDED_OPERATIONS, build_catalog
from app.mcp.convenience import CONVENIENCE_TOOL_NAMES, SHADOWED_OPERATIONS
from app.models.audit_log import AuditLog
from app.models.user import User, UserRole
from app.schemas.user import ENGINEERING_REASON_MAX_LENGTH
from app.schemas.user import UserResponse as TokenUserResponse
from app.services.audit_service import AuditService, AuditWriteError
from tests.api.kiosk_test_helpers import bearer, make_user, user_headers

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"
GRANT = "ENGINEERING_AUTHORIZATION_GRANT"
REVOKE = "ENGINEERING_AUTHORIZATION_REVOKE"

_seq = {"n": 0}


def _next() -> int:
    _seq["n"] += 1
    return _seq["n"]


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    users = {
        "operator": make_user(db_session, role=UserRole.OPERATOR),
        "viewer": make_user(db_session, role=UserRole.VIEWER),
        "shipping": make_user(db_session, role=UserRole.SHIPPING),
        "supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "manager": make_user(db_session, role=UserRole.MANAGER),
        "quality": make_user(db_session, role=UserRole.QUALITY),
        "admin": make_user(db_session, role=UserRole.ADMIN),
        "second_admin": make_user(db_session, role=UserRole.ADMIN),
        "granted_quality": make_user(db_session, role=UserRole.QUALITY),
        "superuser": make_user(db_session, role=UserRole.ADMIN),
        "platform_admin": make_user(db_session, role=UserRole.PLATFORM_ADMIN),
    }
    users["granted_quality"].engineering_authorized = True
    users["superuser"].is_superuser = True
    db_session.commit()
    return users


def _h(people: Dict[str, User], persona: str) -> dict:
    return user_headers(people[persona])


def _authorize(client, headers, user_id, granted=True, reason="Owns the bracket family drawings"):
    return client.put(
        f"{API}/users/{user_id}/engineering-authorization",
        headers=headers,
        json={"engineering_authorized": granted, "reason": reason},
    )


def _audit_rows(db: Session, user_id: int, action: Optional[str] = None) -> List[AuditLog]:
    db.expire_all()
    query = db.query(AuditLog).filter(AuditLog.resource_type == "user", AuditLog.resource_id == user_id)
    if action:
        query = query.filter(AuditLog.action == action)
    return query.order_by(AuditLog.id).all()


def _api_token(client, people: Dict[str, User], persona: str, **extra) -> dict:
    response = client.post(
        f"{API}/api-tokens/",
        headers=_h(people, "admin"),
        json={"user_id": people[persona].id, "label": f"bot {_next()}", **extra},
    )
    assert response.status_code == 201, response.text
    return bearer(response.json()["token"])


def _fail_required_audit(monkeypatch) -> None:
    def refuse(self, *args, **kwargs):
        raise AuditWriteError("audit store down")

    monkeypatch.setattr(AuditService, "log_required", refuse)


class TestGrantVerb:
    def test_grant_stamps_who_and_when_and_revoke_clears_them_both_audited(self, client, db_session, people):
        target = people["operator"]
        admin = people["admin"]
        before = datetime.utcnow() - timedelta(seconds=5)
        granted = _authorize(client, _h(people, "admin"), target.id, reason="  Runs the ECO backlog  ")
        assert granted.status_code == 200, granted.text
        body = granted.json()
        assert body["id"] == target.id and body["engineering_authorized"] is True
        assert body["engineering_authorized_by"] == admin.id
        assert body["engineering_authorized_at"].endswith("Z")
        # The other grant is untouched.
        assert body["export_authorized"] is False
        db_session.expire_all()
        stored = db_session.get(User, target.id)
        assert stored.engineering_authorized is True and stored.engineering_authorized_by == admin.id
        assert stored.engineering_authorized_at >= before
        assert stored.role == UserRole.OPERATOR  # the grant adds; the role is unchanged
        stamped_at = stored.engineering_authorized_at
        (grant_row,) = _audit_rows(db_session, target.id, GRANT)
        assert grant_row.user_id == admin.id
        assert grant_row.old_values == {"engineering_authorized": False}
        assert grant_row.new_values == {"engineering_authorized": True}
        assert grant_row.extra_data["reason"] == "Runs the ECO backlog"

        listed = client.get(f"{API}/users/{target.id}", headers=_h(people, "admin")).json()
        assert listed["engineering_authorized"] is True and listed["engineering_authorized_by"] == admin.id

        revoked = _authorize(client, _h(people, "second_admin"), target.id, granted=False, reason="Moved to welding")
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["engineering_authorized"] is False
        assert revoked.json()["engineering_authorized_at"] is None
        assert revoked.json()["engineering_authorized_by"] is None
        db_session.expire_all()
        stored = db_session.get(User, target.id)
        assert (stored.engineering_authorized, stored.engineering_authorized_at, stored.engineering_authorized_by) == (
            False,
            None,
            None,
        )
        (revoke_row,) = _audit_rows(db_session, target.id, REVOKE)
        assert revoke_row.user_id == people["second_admin"].id
        assert revoke_row.old_values == {"engineering_authorized": True}
        assert revoke_row.new_values == {"engineering_authorized": False}
        assert revoke_row.extra_data["reason"] == "Moved to welding"
        assert revoke_row.extra_data["revoked_grant"]["engineering_authorized_by"] == admin.id
        assert revoke_row.extra_data["revoked_grant"]["engineering_authorized_at"].startswith(
            stamped_at.isoformat()[:19]
        )

    @pytest.mark.parametrize(
        "persona", ["manager", "quality", "supervisor", "operator", "viewer", "shipping", "granted_quality"]
    )
    def test_only_an_admin_may_grant(self, client, db_session, people, persona):
        """A grantee cannot grant either: engineering is not user administration."""
        target = people["viewer"] if persona == "operator" else people["operator"]
        response = _authorize(client, _h(people, persona), target.id)
        assert response.status_code == 403, response.text
        db_session.expire_all()
        assert db_session.get(User, target.id).engineering_authorized is False
        assert _audit_rows(db_session, target.id) == []

    def test_an_admin_may_grant_themselves_and_it_is_attributed_to_them(self, client, db_session, people):
        admin = people["admin"]
        response = _authorize(client, _h(people, "admin"), admin.id, reason="Self-designated")
        assert response.status_code == 200, response.text
        assert response.json()["engineering_authorized_by"] == admin.id
        (row,) = _audit_rows(db_session, admin.id, GRANT)
        assert row.user_id == admin.id

    @pytest.mark.parametrize("target_persona", ["superuser", "platform_admin"])
    def test_a_tenant_admin_may_not_manage_a_platform_account(self, client, db_session, people, target_persona):
        target = people[target_persona]
        response = _authorize(client, _h(people, "admin"), target.id)
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "Only platform administrators can manage platform accounts"
        db_session.expire_all()
        assert db_session.get(User, target.id).engineering_authorized is False
        assert _audit_rows(db_session, target.id) == []

    def test_no_op_grant_and_no_op_revoke_are_409_and_write_nothing(self, client, db_session, people):
        holder = people["granted_quality"]
        again = _authorize(client, _h(people, "admin"), holder.id)
        assert (again.status_code, again.json()["detail"]) == (409, "The user is already engineering-authorized")
        never = _authorize(client, _h(people, "admin"), people["operator"].id, granted=False)
        assert (never.status_code, never.json()["detail"]) == (409, "The user is not engineering-authorized")
        assert _audit_rows(db_session, holder.id) == []
        assert _audit_rows(db_session, people["operator"].id) == []

    @pytest.mark.parametrize(
        "payload",
        [{"engineering_authorized": True, "reason": " "}, {"engineering_authorized": True}, {"reason": "x"}],
        ids=["blank_reason", "no_reason", "no_flag"],
    )
    def test_a_reason_and_the_flag_are_required(self, client, db_session, people, payload):
        target = people["operator"]
        response = client.put(
            f"{API}/users/{target.id}/engineering-authorization", headers=_h(people, "admin"), json=payload
        )
        assert response.status_code == 422, response.text
        db_session.expire_all()
        assert db_session.get(User, target.id).engineering_authorized is False

    @pytest.mark.parametrize("granted", [True, False])
    def test_audit_loss_is_503_and_nothing_is_saved(self, client, db_session, people, monkeypatch, granted):
        target = people["operator"] if granted else people["granted_quality"]
        _fail_required_audit(monkeypatch)
        response = _authorize(client, _h(people, "admin"), target.id, granted=granted)
        assert response.status_code == 503, response.text
        db_session.expire_all()
        stored = db_session.get(User, target.id)
        assert stored.engineering_authorized is (not granted)
        if granted:
            assert stored.engineering_authorized_at is None and stored.engineering_authorized_by is None
        assert _audit_rows(db_session, target.id) == []

    @pytest.mark.parametrize("token", ["full", "read_only", "ai_external"])
    def test_any_api_token_is_refused_403(self, client, db_session, people, token):
        extra = {
            "full": {},
            "read_only": {"scope": "read_only", "ai_external": False},
            "ai_external": {"scope": "read_only"},
        }
        headers = _api_token(client, people, "admin", **extra[token])
        target = people["operator"]
        response = _authorize(client, headers, target.id)
        assert response.status_code == 403, response.text
        if token == "full":
            assert response.json()["detail"] == API_TOKEN_ENGINEERING_AUTHORIZATION
        missing = _authorize(client, headers, 987_654)
        assert missing.status_code == 403
        db_session.expire_all()
        assert db_session.get(User, target.id).engineering_authorized is False
        assert _audit_rows(db_session, target.id) == []

    def test_another_companys_user_is_404_and_untouched(self, client, db_session, people):
        foreign = make_user(db_session, role=UserRole.OPERATOR, company_id=2)
        response = _authorize(client, _h(people, "admin"), foreign.id)
        assert (response.status_code, response.json()["detail"]) == (404, "User not found")
        db_session.expire_all()
        assert db_session.get(User, foreign.id).engineering_authorized is False
        assert _audit_rows(db_session, foreign.id) == []

    def test_an_admin_of_another_company_cannot_grant_a_user_here(self, client, db_session, people):
        foreign_admin = make_user(db_session, role=UserRole.ADMIN, company_id=2)
        target = people["operator"]
        response = _authorize(client, user_headers(foreign_admin), target.id)
        assert (response.status_code, response.json()["detail"]) == (404, "User not found")
        db_session.expire_all()
        assert db_session.get(User, target.id).engineering_authorized is False

    def test_the_users_list_and_me_report_the_authorization(self, client, db_session, people):
        rows = {row["id"]: row for row in client.get(f"{API}/users/", headers=_h(people, "admin")).json()}
        assert rows[people["granted_quality"].id]["engineering_authorized"] is True
        assert rows[people["operator"].id]["engineering_authorized"] is False
        assert {"engineering_authorized_at", "engineering_authorized_by"} <= set(rows[people["operator"].id])
        me = client.get(f"{API}/users/me", headers=_h(people, "granted_quality"))
        assert me.status_code == 200, me.text
        assert me.json()["engineering_authorized"] is True

    def test_the_login_user_payload_carries_the_fields(self, db_session, people):
        """``Token.user`` is a separate model from ``/users/me``; the browser learns the grant from both."""

        # The fixture users carry test-only emails / names the login schema's own validators refuse,
        # so give it a valid identity and read the grant straight off the ORM row (from_attributes).
        class _Row:
            def __init__(self, user: User) -> None:
                for key in TokenUserResponse.model_fields:
                    setattr(self, key, getattr(user, key, None))
                self.email = "engineer@example.com"
                self.first_name = "Dana"
                self.last_name = "Example"
                self.company_name = None

        payload = TokenUserResponse.model_validate(_Row(people["granted_quality"])).model_dump()
        assert payload["engineering_authorized"] is True
        assert {"engineering_authorized_at", "engineering_authorized_by"} <= set(payload)
        assert TokenUserResponse.model_validate(_Row(people["operator"])).engineering_authorized is False

    def test_a_reason_longer_than_the_bound_is_422_and_the_bound_itself_is_accepted(self, client, db_session, people):
        target = people["operator"]
        too_long = _authorize(client, _h(people, "admin"), target.id, reason="x" * (ENGINEERING_REASON_MAX_LENGTH + 1))
        assert too_long.status_code == 422, too_long.text
        db_session.expire_all()
        assert db_session.get(User, target.id).engineering_authorized is False
        assert _audit_rows(db_session, target.id) == []
        at_bound = _authorize(client, _h(people, "admin"), target.id, reason="x" * ENGINEERING_REASON_MAX_LENGTH)
        assert at_bound.status_code == 200, at_bound.text

    def test_a_real_login_returns_the_grant_on_token_user(
        self, client, db_session, people, test_user, test_user_credentials
    ):
        """The browser's first read of the grant is the login response, not ``/users/me``."""
        assert _authorize(client, _h(people, "admin"), test_user.id).status_code == 200
        response = client.post(
            f"{API}/auth/login",
            data={"username": test_user_credentials["email"], "password": test_user_credentials["password"]},
        )
        assert response.status_code == 200, response.text
        user = response.json()["user"]
        assert user["engineering_authorized"] is True
        assert user["engineering_authorized_by"] == people["admin"].id
        assert user["engineering_authorized_at"].endswith("Z")

    def test_the_generic_user_update_cannot_grant_it(self, client, db_session, people):
        """``engineering_authorized`` is not a field of ``PUT /users/{id}``: the reasoned verb is the only door."""
        target = people["operator"]
        response = client.put(
            f"{API}/users/{target.id}",
            headers=_h(people, "admin"),
            json={"first_name": "Renamed", "engineering_authorized": True},
        )
        assert response.status_code in (200, 422), response.text
        db_session.expire_all()
        assert db_session.get(User, target.id).engineering_authorized is False
        assert _audit_rows(db_session, target.id, GRANT) == []


class TestDeactivationRevokesEngineeringAuthorization:
    def _assert_retired(self, db_session, user_id: int, actor_id: int) -> None:
        db_session.expire_all()
        user = db_session.get(User, user_id)
        assert (user.is_active, user.engineering_authorized) == (False, False)
        assert (user.engineering_authorized_at, user.engineering_authorized_by) == (None, None)
        (row,) = _audit_rows(db_session, user_id, REVOKE)
        assert row.user_id == actor_id
        assert (row.old_values, row.new_values) == (
            {"engineering_authorized": True},
            {"engineering_authorized": False},
        )
        assert row.extra_data["reason"] == "user deactivated" and row.extra_data["source"] == "deactivation"
        assert row.extra_data["revoked_grant"]["engineering_authorized_by"] is not None

    def _granted(self, client, people, persona: str) -> User:
        assert _authorize(client, _h(people, "admin"), people[persona].id).status_code == 200
        return people[persona]

    def test_delete_revokes_it_and_reactivation_restores_nothing(self, client, db_session, people):
        user = self._granted(client, people, "operator")
        response = client.delete(f"{API}/users/{user.id}", headers=_h(people, "admin"))
        assert response.status_code == 200, response.text
        assert response.json()["engineering_authorization_revoked"] is True
        assert response.json()["export_authorization_revoked"] is False
        self._assert_retired(db_session, user.id, people["admin"].id)
        reactivated = client.post(f"{API}/users/{user.id}/activate", headers=_h(people, "admin"))
        assert reactivated.status_code == 200, reactivated.text
        db_session.expire_all()
        user = db_session.get(User, user.id)
        assert user.is_active is True and user.engineering_authorized is False

    def test_put_is_active_false_revokes_it_too(self, client, db_session, people):
        user = self._granted(client, people, "supervisor")
        response = client.put(f"{API}/users/{user.id}", headers=_h(people, "admin"), json={"is_active": False})
        assert response.status_code == 200, response.text
        assert response.json()["engineering_authorized"] is False
        self._assert_retired(db_session, user.id, people["admin"].id)
        restored = client.put(f"{API}/users/{user.id}", headers=_h(people, "admin"), json={"is_active": True})
        assert restored.status_code == 200, restored.text
        assert restored.json()["is_active"] is True and restored.json()["engineering_authorized"] is False

    def test_deactivating_a_user_with_no_authorization_writes_no_revoke_row(self, client, db_session, people):
        target = people["operator"]
        response = client.delete(f"{API}/users/{target.id}", headers=_h(people, "admin"))
        assert response.status_code == 200, response.text
        assert response.json()["engineering_authorization_revoked"] is False
        assert _audit_rows(db_session, target.id, REVOKE) == []

    def test_both_grants_are_retired_together(self, client, db_session, people):
        user = self._granted(client, people, "quality")
        export = client.put(
            f"{API}/users/{user.id}/export-authorization",
            headers=_h(people, "admin"),
            json={"export_authorized": True, "reason": "Program lead"},
        )
        assert export.status_code == 200, export.text
        response = client.delete(f"{API}/users/{user.id}", headers=_h(people, "admin"))
        assert response.status_code == 200, response.text
        assert response.json()["engineering_authorization_revoked"] is True
        assert response.json()["export_authorization_revoked"] is True
        db_session.expire_all()
        stored = db_session.get(User, user.id)
        assert (stored.export_authorized, stored.engineering_authorized) == (False, False)
        assert len(_audit_rows(db_session, user.id, REVOKE)) == 1
        assert len(_audit_rows(db_session, user.id, "EXPORT_AUTHORIZATION_REVOKE")) == 1

    def test_a_deactivation_whose_revoke_cannot_be_audited_changes_nothing(
        self, client, db_session, people, monkeypatch
    ):
        user = self._granted(client, people, "operator")
        _fail_required_audit(monkeypatch)
        response = client.delete(f"{API}/users/{user.id}", headers=_h(people, "admin"))
        assert response.status_code == 503, response.text
        db_session.expire_all()
        stored = db_session.get(User, user.id)
        assert (stored.is_active, stored.engineering_authorized) == (True, True)

    def test_a_put_deactivation_whose_revoke_cannot_be_audited_changes_nothing(
        self, client, db_session, people, monkeypatch
    ):
        user = self._granted(client, people, "supervisor")
        _fail_required_audit(monkeypatch)
        response = client.put(f"{API}/users/{user.id}", headers=_h(people, "admin"), json={"is_active": False})
        assert response.status_code == 503, response.text
        db_session.expire_all()
        stored = db_session.get(User, user.id)
        assert (stored.is_active, stored.engineering_authorized) == (True, True)
        assert stored.engineering_authorized_by == people["admin"].id
        assert _audit_rows(db_session, user.id, REVOKE) == []


class TestMcpExclusion:
    @pytest.fixture(scope="class")
    def tools(self):
        return {
            (tool.method, tool.path): tool
            for tool in build_catalog(
                app.openapi(), shadowed=SHADOWED_OPERATIONS, reserved_names=CONVENIENCE_TOOL_NAMES
            )
        }

    def test_the_grant_is_excluded(self, tools):
        assert ENGINEERING_AUTHORIZATION_OPERATIONS == {
            ("PUT", "/api/v1/users/{user_id}/engineering-authorization"),
        }
        assert ENGINEERING_AUTHORIZATION_OPERATIONS <= set(EXCLUDED_OPERATIONS)
        for key in ENGINEERING_AUTHORIZATION_OPERATIONS:
            assert key not in tools, key

    def test_the_grant_is_a_real_route(self):
        """An exclusion naming a route that does not exist would exclude nothing."""
        paths = app.openapi()["paths"]
        for method, path in ENGINEERING_AUTHORIZATION_OPERATIONS:
            assert method.lower() in paths[path], (method, path)

    def test_reading_the_user_record_stays_a_tool(self, tools):
        assert ("GET", "/api/v1/users/{user_id}") in tools
