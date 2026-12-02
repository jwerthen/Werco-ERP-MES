"""
Integration tests for user management endpoints.
Tests user CRUD operations and role-based access.
"""

import json
from datetime import datetime, timedelta

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import get_password_hash
from app.models.audit_log import AuditLog
from app.models.company import Company
from app.models.user import User, UserRole
from app.schemas.user import validate_password_strength
from app.services.user_identity import MAX_IDENTIFIER_CANDIDATES, SYNTHETIC_EMAIL_DOMAIN


def _committed_user_audit_rows(db: Session, *, resource_id: int, action: str):
    """Return COMMITTED AuditLog rows for a user resource (mirrors the
    tests/api/test_qms_soft_delete_audit.py gold-standard pattern).

    The ``client`` fixture overrides ``get_db`` to yield the one shared, never
    -closed ``db_session``, so the endpoint and the test live in the same open
    transaction. ``AuditService.log()`` only ``flush()``es; the handler owns the
    ``commit()``. Rolling back BEFORE querying discards any flushed-but-uncommitted
    row while a truly COMMITTED audit row survives — so this proves the endpoint
    committed the audit entry, not merely staged it.
    """
    db.rollback()
    return (
        db.query(AuditLog)
        .filter(
            AuditLog.resource_type == "user",
            AuditLog.resource_id == resource_id,
            AuditLog.action == action,
        )
        .order_by(AuditLog.sequence_number.desc())
        .all()
    )


def _seed_every_minted_spelling(db: Session, employee_id: str, *, company_id: int = 1) -> None:
    """Commit users occupying every synthetic address the mint can reach for ``employee_id``.

    ``emp-<badge>@users.werco.com`` plus ``-2`` ... up to the walk's cap -- i.e. the whole
    candidate set, so the walk exhausts for REAL reasons rather than through a patched
    predicate. The importer dedups against a preloaded PER-COMPANY set, so these rows have
    to sit in the importing admin's company to be seen at all.

    They never authenticate, so they carry a literal hash rather than paying bcrypt a
    hundred times.
    """
    local = employee_id.lower()
    spellings = [f"emp-{local}@{SYNTHETIC_EMAIL_DOMAIN}"] + [
        f"emp-{local}-{n}@{SYNTHETIC_EMAIL_DOMAIN}" for n in range(2, MAX_IDENTIFIER_CANDIDATES + 1)
    ]
    assert len(spellings) == MAX_IDENTIFIER_CANDIDATES
    db.add_all(
        [
            User(
                email=address,
                employee_id=f"MINTHOLD-{index:05d}",
                first_name="Address",
                last_name="Holder",
                hashed_password="$2b$12$abcdefghijklmnopqrstuv",
                role=UserRole.OPERATOR,
                is_active=True,
                is_superuser=False,
                company_id=company_id,
                failed_login_attempts=0,
            )
            for index, address in enumerate(spellings)
        ]
    )
    db.commit()


@pytest.mark.api
class TestUsersAPI:
    """Test user management API endpoints."""

    def test_get_current_user(self, client: TestClient, auth_headers, test_user_credentials):
        """Test getting current user info."""
        response = client.get("/api/v1/users/me", headers=auth_headers)
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["email"] == test_user_credentials["email"]
        assert "hashed_password" not in data

    def test_list_users_as_admin(self, client: TestClient, admin_headers):
        """Test admin can list all users."""
        response = client.get("/api/v1/users/", headers=admin_headers)
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert isinstance(data, list) or "items" in data

    def test_list_users_forbidden_for_operator(self, client: TestClient, operator_headers):
        """Test operator cannot list users."""
        response = client.get("/api/v1/users/", headers=operator_headers)
        # Either 403 or limited results
        assert response.status_code in [status.HTTP_403_FORBIDDEN, status.HTTP_200_OK]

    def test_pending_approvals_only_inactive_viewers(self, client: TestClient, admin_headers, db_session):
        """Pending approvals are inactive viewer accounts from public signup."""
        pending = User(
            email="pending-approval@werco.com",
            employee_id="EMP-PENDING-001",
            first_name="Pending",
            last_name="Approval",
            hashed_password=get_password_hash("SecureP@ss123!"),
            role=UserRole.VIEWER,
            is_active=False,
            company_id=1,
        )
        inactive_operator = User(
            email="inactive-operator@werco.com",
            employee_id="EMP-INACTIVE-OP",
            first_name="Inactive",
            last_name="Operator",
            hashed_password=get_password_hash("SecureP@ss123!"),
            role=UserRole.OPERATOR,
            is_active=False,
            company_id=1,
        )
        db_session.add_all([pending, inactive_operator])
        db_session.commit()

        response = client.get("/api/v1/users/pending-approvals", headers=admin_headers)
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert [user["email"] for user in data] == ["pending-approval@werco.com"]

        summary_response = client.get("/api/v1/users/pending-approvals/summary", headers=admin_headers)
        assert summary_response.status_code == status.HTTP_200_OK
        assert summary_response.json()["count"] == 1

    def test_approve_pending_user_assigns_role_and_activates(self, client: TestClient, admin_headers, db_session):
        """Admin can approve a self-registered user in one action."""
        pending = User(
            email="approve-me@werco.com",
            employee_id="EMP-APPROVE-001",
            first_name="Approve",
            last_name="Me",
            hashed_password=get_password_hash("SecureP@ss123!"),
            role=UserRole.VIEWER,
            is_active=False,
            company_id=1,
        )
        db_session.add(pending)
        db_session.commit()
        db_session.refresh(pending)

        response = client.post(
            f"/api/v1/users/{pending.id}/approve",
            headers=admin_headers,
            json={"role": "quality", "department": "Quality"},
        )
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["is_active"] is True
        assert data["role"] == "quality"
        assert data["department"] == "Quality"

    def test_approve_pending_user_forbidden_for_manager(self, client: TestClient, manager_headers, db_session):
        """Managers can view users but cannot approve pending accounts."""
        pending = User(
            email="manager-cannot-approve@werco.com",
            employee_id="EMP-MGR-NOAPPROVE",
            first_name="No",
            last_name="Approve",
            hashed_password=get_password_hash("SecureP@ss123!"),
            role=UserRole.VIEWER,
            is_active=False,
            company_id=1,
        )
        db_session.add(pending)
        db_session.commit()
        db_session.refresh(pending)

        response = client.post(
            f"/api/v1/users/{pending.id}/approve",
            headers=manager_headers,
            json={"role": "operator"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_get_user_by_id(self, client: TestClient, admin_headers, created_user):
        """Test getting user by ID."""
        response = client.get(f"/api/v1/users/{created_user['id']}", headers=admin_headers)
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["id"] == created_user["id"]

    def test_get_nonexistent_user(self, client: TestClient, admin_headers):
        """Test getting non-existent user returns 404."""
        response = client.get("/api/v1/users/99999", headers=admin_headers)
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_update_user_as_admin(self, client: TestClient, admin_headers, created_user):
        """Test admin can update users."""
        update_data = {"first_name": "Updated", "department": "Quality", "version": created_user.get("version", 0)}
        response = client.put(f"/api/v1/users/{created_user['id']}", headers=admin_headers, json=update_data)
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["first_name"] == "Updated"

    def test_update_own_profile(self, client: TestClient, auth_headers):
        """Test user can update own profile."""
        # First get current user
        me_response = client.get("/api/v1/users/me", headers=auth_headers)
        user_id = me_response.json()["id"]
        version = me_response.json().get("version", 0)

        update_data = {"department": "Quality", "version": version}
        response = client.put(f"/api/v1/users/{user_id}", headers=auth_headers, json=update_data)
        # User may or may not be able to update themselves depending on implementation
        assert response.status_code in [status.HTTP_200_OK, status.HTTP_403_FORBIDDEN]

    def test_import_users_csv_success(self, client: TestClient, admin_headers):
        """Test admin can import multiple users from CSV."""
        csv_content = (
            "employee_id,first_name,last_name,role,department\n"
            "EMP-CSV-001,Jane,Doe,operator,Production\n"
            "EMP-CSV-002,John,Smith,supervisor,production\n"
        )
        response = client.post(
            "/api/v1/users/import-csv",
            headers=admin_headers,
            files={"file": ("users.csv", csv_content, "text/csv")},
            data={"default_password": "SecureP@ss123!"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["total_rows"] == 2
        assert data["created_count"] == 2
        assert data["skipped_count"] == 0
        assert len(data["created_ids"]) == 2
        assert data["errors"] == []

        users_response = client.get("/api/v1/users/", headers=admin_headers)
        assert users_response.status_code == status.HTTP_200_OK
        users = users_response.json()
        imported_user = next(u for u in users if u["employee_id"] == "EMP-CSV-001")
        assert imported_user["email"].endswith("@users.werco.com")

    def test_import_users_csv_partial_success_with_errors(
        self,
        client: TestClient,
        admin_headers,
    ):
        """Test CSV import creates valid rows and skips invalid rows."""
        csv_content = (
            "employee_id,first_name,last_name,email,password,role\n"
            "EMP-ADMIN-001,Dup,User,dup@werco.com,SecureP@ss123!,operator\n"
            "EMP-CSV-003,No,Password,nopassword@werco.com,,operator\n"
            "EMP-CSV-004,Bad,Role,badrole@werco.com,SecureP@ss123!,not-a-role\n"
            "EMP-CSV-005,Needs,Password,manager@werco.com,,manager\n"
            "EMP-CSV-006,Valid,User,valid@werco.com,SecureP@ss123!,operator\n"
        )
        response = client.post(
            "/api/v1/users/import-csv",
            headers=admin_headers,
            files={"file": ("users.csv", csv_content, "text/csv")},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["total_rows"] == 5
        assert data["created_count"] == 2
        assert data["skipped_count"] == 3
        assert len(data["errors"]) == 3

    def test_import_users_csv_operator_without_password_allowed(self, client: TestClient, admin_headers):
        """Operators can be imported without a password for employee-ID login."""
        csv_content = "employee_id,first_name,last_name,role\n" "EMP-CSV-777,Floor,Operator,operator\n"
        response = client.post(
            "/api/v1/users/import-csv",
            headers=admin_headers,
            files={"file": ("users.csv", csv_content, "text/csv")},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["total_rows"] == 1
        assert data["created_count"] == 1
        assert data["skipped_count"] == 0

    def test_import_users_csv_forbidden_for_manager(self, client: TestClient, manager_headers):
        """Test non-admin cannot import CSV users."""
        csv_content = "employee_id,first_name,last_name\nEMP-CSV-900,Jane,Doe\n"
        response = client.post(
            "/api/v1/users/import-csv",
            headers=manager_headers,
            files={"file": ("users.csv", csv_content, "text/csv")},
            data={"default_password": "SecureP@ss123!"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_import_users_csv_rejects_platform_admin_role(self, client: TestClient, admin_headers, db_session):
        """A company admin must not be able to mint a cross-company platform
        admin from a spreadsheet row — rejected as a row-level error."""
        csv_content = (
            "employee_id,first_name,last_name,password,role\n"
            "EMP-CSV-PA1,Eve,Escalator,SecureP@ss123!,platform_admin\n"
            "EMP-CSV-PA2,Norm,Operator,SecureP@ss123!,operator\n"
        )
        response = client.post(
            "/api/v1/users/import-csv",
            headers=admin_headers,
            files={"file": ("users.csv", csv_content, "text/csv")},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["created_count"] == 1  # the operator row still imports
        assert len(data["errors"]) == 1
        assert data["errors"][0]["reason"] == "role 'platform_admin' cannot be assigned via import"
        assert db_session.query(User).filter_by(employee_id="EMP-CSV-PA1").count() == 0
        assert db_session.query(User).filter_by(employee_id="EMP-CSV-PA2").count() == 1

    def test_import_users_csv_invalid_role_error_does_not_advertise_platform_admin(
        self, client: TestClient, admin_headers
    ):
        """The 'valid roles' hint must not list platform_admin."""
        csv_content = "employee_id,first_name,last_name,password,role\n" "EMP-CSV-BR1,Bad,Role,SecureP@ss123!,wizard\n"
        response = client.post(
            "/api/v1/users/import-csv",
            headers=admin_headers,
            files={"file": ("users.csv", csv_content, "text/csv")},
        )
        assert response.status_code == status.HTTP_200_OK
        reason = response.json()["errors"][0]["reason"]
        assert "Invalid role" in reason
        assert "platform_admin" not in reason


@pytest.mark.api
class TestUserRoles:
    """Test role-based access control."""

    def test_admin_has_full_access(self, client: TestClient, admin_headers):
        """Test admin role has full access."""
        response = client.get("/api/v1/users/", headers=admin_headers)
        assert response.status_code == status.HTTP_200_OK

    def test_manager_can_view_users(self, client: TestClient, manager_headers):
        """Test manager can view users."""
        response = client.get("/api/v1/users/", headers=manager_headers)
        assert response.status_code == status.HTTP_200_OK

    def test_role_in_token(self, client: TestClient, auth_headers):
        """Test user role is included in response."""
        response = client.get("/api/v1/users/me", headers=auth_headers)
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert "role" in data


@pytest.mark.api
class TestUserValidation:
    """Test user input validation."""

    def test_invalid_email_format(self, client: TestClient, admin_headers, fake_data):
        """Test registration with invalid email format."""
        user_data = {
            "email": "invalid-email",
            "employee_id": f"EMP-{fake_data.pyint(min_value=1000, max_value=9999)}",
            "first_name": "Test",
            "last_name": "User",
            "password": "SecureP@ss123!",
            "role": "operator",
        }
        response = client.post("/api/v1/auth/register", headers=admin_headers, json=user_data)
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_weak_password_rejected(self, client: TestClient, admin_headers, fake_data):
        """Test weak password is rejected."""
        user_data = {
            "email": fake_data.email(),
            "employee_id": f"EMP-{fake_data.pyint(min_value=1000, max_value=9999)}",
            "first_name": "Test",
            "last_name": "User",
            "password": "weak",  # Too short, no complexity
            "role": "operator",
        }
        response = client.post("/api/v1/auth/register", headers=admin_headers, json=user_data)
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_invalid_role_rejected(self, client: TestClient, admin_headers, fake_data):
        """Test invalid role is rejected."""
        user_data = {
            "email": fake_data.email(),
            "employee_id": f"EMP-{fake_data.pyint(min_value=1000, max_value=9999)}",
            "first_name": "Test",
            "last_name": "User",
            "password": "SecureP@ss123!",
            "role": "invalid_role",
        }
        response = client.post("/api/v1/auth/register", headers=admin_headers, json=user_data)
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def _valid_user_payload(**overrides) -> dict:
    """A schema-valid POST /users/ body; override any field per test."""
    payload = {
        "email": "new-user@werco.com",
        "employee_id": "EMP-NEW-001",
        "first_name": "New",
        "last_name": "User",
        "password": "SecureP@ss123!",
        "role": "operator",
    }
    payload.update(overrides)
    return payload


@pytest.mark.api
class TestUserManagementRBAC:
    """RBAC gating on the write endpoints (create/update are Admin-only).

    These pin the core coverage gap: managers can VIEW users (users:view) but
    must not be able to CREATE or UPDATE them, and supervisors have no users:*
    access at all. The role fixtures are explicit — the suite has a wart where
    ``auth_headers``/``manager_headers`` both resolve to the same MANAGER user,
    so we never lean on ``auth_headers`` for a low-privilege assertion.
    """

    # --- Manager: read allowed, writes forbidden ---------------------------

    def test_create_user_forbidden_for_manager(self, client: TestClient, manager_headers):
        """A manager cannot create users (POST /users/ is Admin-only)."""
        response = client.post(
            "/api/v1/users/",
            headers=manager_headers,
            json=_valid_user_payload(email="mgr-create@werco.com", employee_id="EMP-MGR-CR"),
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_update_user_forbidden_for_manager(self, client: TestClient, manager_headers, created_user):
        """A manager cannot update users (PUT /users/{id} is Admin-only)."""
        response = client.put(
            f"/api/v1/users/{created_user['id']}",
            headers=manager_headers,
            json={"first_name": "Renamed"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    # --- Supervisor: no users:* at all -------------------------------------

    def test_list_users_forbidden_for_supervisor(self, client: TestClient, supervisor_headers):
        """A supervisor cannot list users (GET /users/ is Admin/Manager-only)."""
        response = client.get("/api/v1/users/", headers=supervisor_headers)
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_create_user_forbidden_for_supervisor(self, client: TestClient, supervisor_headers):
        """A supervisor cannot create users."""
        response = client.post(
            "/api/v1/users/",
            headers=supervisor_headers,
            json=_valid_user_payload(email="sup-create@werco.com", employee_id="EMP-SUP-CR"),
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_update_user_forbidden_for_supervisor(self, client: TestClient, supervisor_headers, created_user):
        """A supervisor cannot update users."""
        response = client.put(
            f"/api/v1/users/{created_user['id']}",
            headers=supervisor_headers,
            json={"first_name": "Renamed"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    # --- Admin: the happy path still works ----------------------------------

    def test_create_user_as_admin_succeeds(self, client: TestClient, admin_headers):
        """An admin can create a normal (operator) user."""
        response = client.post(
            "/api/v1/users/",
            headers=admin_headers,
            json=_valid_user_payload(email="admin-created@werco.com", employee_id="EMP-ADM-CR"),
        )
        assert response.status_code == status.HTTP_200_OK, response.text
        data = response.json()
        assert data["email"] == "admin-created@werco.com"
        assert data["role"] == "operator"
        assert "hashed_password" not in data

    def test_admin_can_create_admin_role(self, client: TestClient, admin_headers):
        """Assigning role=admin is legitimate per the RBAC matrix (only
        platform_admin is blocked from this tenant-scoped path)."""
        response = client.post(
            "/api/v1/users/",
            headers=admin_headers,
            json=_valid_user_payload(email="new-admin@werco.com", employee_id="EMP-ADM-NEW", role="admin"),
        )
        assert response.status_code == status.HTTP_200_OK, response.text
        assert response.json()["role"] == "admin"

    def test_update_user_as_admin_succeeds(self, client: TestClient, admin_headers, created_user):
        """An admin can update another user's ordinary fields."""
        response = client.put(
            f"/api/v1/users/{created_user['id']}",
            headers=admin_headers,
            json={"first_name": "Renamed", "department": "Quality"},
        )
        assert response.status_code == status.HTTP_200_OK, response.text
        data = response.json()
        assert data["first_name"] == "Renamed"
        assert data["department"] == "Quality"


@pytest.mark.api
class TestUserRoleGuards:
    """platform_admin assignment guard + self role-escalation guard."""

    def test_create_platform_admin_rejected(self, client: TestClient, admin_headers):
        """A tenant admin cannot mint a cross-company platform_admin via create."""
        response = client.post(
            "/api/v1/users/",
            headers=admin_headers,
            json=_valid_user_payload(email="pa@werco.com", employee_id="EMP-PA-1", role="platform_admin"),
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.json()["detail"] == "Platform admin role cannot be assigned"

    def test_update_to_platform_admin_rejected(self, client: TestClient, admin_headers, created_user):
        """A tenant admin cannot promote anyone to platform_admin via update."""
        response = client.put(
            f"/api/v1/users/{created_user['id']}",
            headers=admin_headers,
            json={"role": "platform_admin"},
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.json()["detail"] == "Platform admin role cannot be assigned"

    def test_admin_cannot_change_own_role(self, client: TestClient, admin_headers, admin_user):
        """Self role-escalation guard: an admin cannot change their OWN role."""
        response = client.put(
            f"/api/v1/users/{admin_user.id}",
            headers=admin_headers,
            json={"role": "manager"},
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.json()["detail"] == "You cannot change your own role"

    def test_admin_can_update_own_other_fields(self, client: TestClient, admin_headers, admin_user):
        """Editing one's OWN name/other fields (no role change) stays allowed."""
        response = client.put(
            f"/api/v1/users/{admin_user.id}",
            headers=admin_headers,
            json={"first_name": "SelfEdited"},
        )
        assert response.status_code == status.HTTP_200_OK, response.text
        data = response.json()
        assert data["first_name"] == "SelfEdited"
        assert data["role"] == "admin"  # unchanged

    def test_admin_resubmitting_own_same_role_is_allowed(self, client: TestClient, admin_headers, admin_user):
        """The self-role guard only trips on an ACTUAL change — re-sending the
        admin's current role alongside another edit is fine."""
        response = client.put(
            f"/api/v1/users/{admin_user.id}",
            headers=admin_headers,
            json={"role": "admin", "first_name": "StillAdmin"},
        )
        assert response.status_code == status.HTTP_200_OK, response.text
        assert response.json()["first_name"] == "StillAdmin"

    def test_admin_can_change_another_users_role(self, client: TestClient, admin_headers, created_user):
        """An admin CAN change ANOTHER user's role (operator -> manager)."""
        response = client.put(
            f"/api/v1/users/{created_user['id']}",
            headers=admin_headers,
            json={"role": "manager"},
        )
        assert response.status_code == status.HTTP_200_OK, response.text
        assert response.json()["role"] == "manager"


@pytest.mark.api
class TestUserAuditLogging:
    """State changes on users must land in the tamper-evident audit log."""

    def test_create_user_emits_create_audit(self, client: TestClient, admin_headers, db_session):
        """POST /users/ emits a COMMITTED CREATE audit row for the new user,
        tagged with the caller's company. Secrets are never logged."""
        response = client.post(
            "/api/v1/users/",
            headers=admin_headers,
            json=_valid_user_payload(email="audited-create@werco.com", employee_id="EMP-AUD-CR"),
        )
        assert response.status_code == status.HTTP_200_OK, response.text
        new_id = response.json()["id"]

        rows = _committed_user_audit_rows(db_session, resource_id=new_id, action="CREATE")
        assert len(rows) == 1, "expected exactly one committed CREATE audit row for the new user"
        row = rows[0]
        assert row.resource_type == "user"
        assert row.resource_id == new_id
        assert row.company_id == 1
        # create deliberately passes NO new_values, so new_values is empty here.
        # (A ``"hashed_password" not in new_values`` check would be vacuous — the
        # real secret-exclusion coverage lives in the update/reset tests below,
        # where values ARE passed.)
        assert row.new_values in (None, {})

    def test_update_user_emits_update_audit(self, client: TestClient, admin_headers, created_user, db_session):
        """PUT /users/{id} that changes a field emits a COMMITTED UPDATE audit row.

        update passes the full model as new_values, so this is where the secret
        -exclusion guarantee is actually meaningful: hashed_password must not
        appear in old_values / new_values / the computed changes diff.
        """
        response = client.put(
            f"/api/v1/users/{created_user['id']}",
            headers=admin_headers,
            json={"first_name": "AuditedRename"},
        )
        assert response.status_code == status.HTTP_200_OK, response.text

        rows = _committed_user_audit_rows(db_session, resource_id=created_user["id"], action="UPDATE")
        assert len(rows) >= 1, "expected at least one committed UPDATE audit row for the user"
        row = rows[0]
        assert row.resource_type == "user"
        assert row.company_id == 1
        # The model carries hashed_password, yet _model_to_dict drops it on BOTH
        # sides — prove it never reaches old_values/new_values or the changes diff.
        assert "hashed_password" not in (row.old_values or {})
        assert "hashed_password" not in (row.new_values or {})
        assert "hashed_password" not in (row.extra_data or {}).get("changes", {})
        # first_name IS the change we made.
        assert "first_name" in (row.extra_data or {}).get("changes", {})

    def test_approve_user_emits_audit(self, client: TestClient, admin_headers, db_session):
        """POST /users/{id}/approve emits a committed 'approve' audit row that
        captures the role grant + activation transition."""
        pending = User(
            email="approve-audit@werco.com",
            employee_id="EMP-APV-AUD",
            first_name="Approve",
            last_name="Audit",
            hashed_password=get_password_hash("SecureP@ss123!"),
            role=UserRole.VIEWER,
            is_active=False,
            company_id=1,
        )
        db_session.add(pending)
        db_session.commit()
        db_session.refresh(pending)

        response = client.post(
            f"/api/v1/users/{pending.id}/approve",
            headers=admin_headers,
            json={"role": "operator"},
        )
        assert response.status_code == status.HTTP_200_OK, response.text

        # log_update records the custom verb uppercased.
        rows = _committed_user_audit_rows(db_session, resource_id=pending.id, action="APPROVE")
        assert len(rows) == 1, "expected exactly one committed approve audit row"
        row = rows[0]
        assert row.resource_type == "user"
        assert row.company_id == 1
        changes = (row.extra_data or {}).get("changes", {})
        # The role grant (viewer -> operator) and activation (False -> True) are both captured.
        assert "role" in changes and changes["role"]["old"] != changes["role"]["new"]
        assert "is_active" in changes and changes["is_active"]["old"] != changes["is_active"]["new"]
        # No secret on either side of the diff.
        assert "hashed_password" not in (row.old_values or {})
        assert "hashed_password" not in (row.new_values or {})

    def test_reset_password_emits_audit_without_any_secret(
        self, client: TestClient, admin_headers, created_user, db_session
    ):
        """POST /users/{id}/reset-password emits a committed PASSWORD_CHANGE row,
        and neither the new password nor its hash appears ANYWHERE in the row's
        value fields (this endpoint deliberately passes no values, so the
        assertion is meaningful, not vacuous)."""
        # NOT "BrandNewP@ssw0rd!42" -- the 2026-07-29 blocklist expansion added
        # "p@ssw0rd", so that literal is now a 422 and would break this audit test
        # for a reason that has nothing to do with auditing.
        new_password = "BrandNewSecret!42"
        response = client.post(
            f"/api/v1/users/{created_user['id']}/reset-password",
            headers=admin_headers,
            json={"new_password": new_password},
        )
        assert response.status_code == status.HTTP_200_OK, response.text

        rows = _committed_user_audit_rows(db_session, resource_id=created_user["id"], action="PASSWORD_CHANGE")
        assert len(rows) == 1, "expected exactly one committed PASSWORD_CHANGE audit row"
        row = rows[0]
        assert row.resource_type == "user"
        assert row.company_id == 1

        # The stored hash is durable after the endpoint's commit (survives the
        # rollback in the helper); grab it to assert it is NOT in the audit row.
        stored_hash = db_session.query(User).filter(User.id == created_user["id"]).first().hashed_password

        # old_values / new_values / changes / extra_data must ALL be clear of the
        # plaintext password AND its hash.
        assert row.old_values in (None, {})
        assert row.new_values in (None, {})
        assert "changes" not in (row.extra_data or {})
        value_blob = json.dumps({"old": row.old_values, "new": row.new_values, "extra": row.extra_data})
        assert new_password not in value_blob
        assert stored_hash not in value_blob
        assert "hashed_password" not in value_blob

    def test_change_own_password_emits_audit_without_any_secret(
        self, client: TestClient, auth_headers, test_user, test_user_credentials, db_session
    ):
        """POST /users/change-password (self-service) emits a committed
        PASSWORD_CHANGE row tagged source=self_service, and neither the new
        password nor its hash appears ANYWHERE in the row's value fields.

        Mirrors ``test_reset_password_emits_audit_without_any_secret`` for the
        admin-reset path; this pins the NEW self-service audit event."""
        # NOT "BrandNewP@ssw0rd!42" -- the 2026-07-29 blocklist expansion added
        # "p@ssw0rd", so that literal is now a 422 and would break this audit test
        # for a reason that has nothing to do with auditing.
        new_password = "BrandNewSecret!42"
        response = client.post(
            "/api/v1/users/change-password",
            headers=auth_headers,
            json={"current_password": test_user_credentials["password"], "new_password": new_password},
        )
        assert response.status_code == status.HTTP_200_OK, response.text

        rows = _committed_user_audit_rows(db_session, resource_id=test_user.id, action="PASSWORD_CHANGE")
        assert len(rows) == 1, "expected exactly one committed PASSWORD_CHANGE audit row"
        row = rows[0]
        assert row.resource_type == "user"
        assert row.company_id == 1
        # The self-service source tag distinguishes this from the admin reset path.
        assert (row.extra_data or {}).get("source") == "self_service"

        # The new hash is durable after the endpoint's commit; grab it to assert it
        # is NOT in the audit row.
        stored_hash = db_session.query(User).filter(User.id == test_user.id).first().hashed_password

        # old_values / new_values / changes / extra_data must ALL be clear of the
        # plaintext password AND its hash.
        assert row.old_values in (None, {})
        assert row.new_values in (None, {})
        assert "changes" not in (row.extra_data or {})
        value_blob = json.dumps({"old": row.old_values, "new": row.new_values, "extra": row.extra_data})
        assert new_password not in value_blob
        assert test_user_credentials["password"] not in value_blob
        assert stored_hash not in value_blob
        assert "hashed_password" not in value_blob

    def test_deactivate_user_emits_status_change_audit(
        self, client: TestClient, admin_headers, created_user, db_session
    ):
        """DELETE /users/{id} emits a committed STATUS_CHANGE row: active -> inactive."""
        response = client.delete(f"/api/v1/users/{created_user['id']}", headers=admin_headers)
        assert response.status_code == status.HTTP_200_OK, response.text

        rows = _committed_user_audit_rows(db_session, resource_id=created_user["id"], action="STATUS_CHANGE")
        assert len(rows) == 1, "expected exactly one committed STATUS_CHANGE audit row"
        row = rows[0]
        assert row.resource_type == "user"
        assert row.company_id == 1
        assert row.old_values == {"status": "active"}
        assert row.new_values == {"status": "inactive"}

    def test_activate_user_emits_status_change_audit(
        self, client: TestClient, admin_headers, inactive_user, db_session
    ):
        """POST /users/{id}/activate emits a committed STATUS_CHANGE row: inactive -> active."""
        response = client.post(f"/api/v1/users/{inactive_user.id}/activate", headers=admin_headers)
        assert response.status_code == status.HTTP_200_OK, response.text

        rows = _committed_user_audit_rows(db_session, resource_id=inactive_user.id, action="STATUS_CHANGE")
        assert len(rows) == 1, "expected exactly one committed STATUS_CHANGE audit row"
        row = rows[0]
        assert row.resource_type == "user"
        assert row.company_id == 1
        assert row.old_values == {"status": "inactive"}
        assert row.new_values == {"status": "active"}


# A password satisfying the policy: >= 12 characters and no blocklisted substring.
# It also happens to mix case/digit/punctuation, which the policy no longer
# REQUIRES -- see NEWLY_VALID_PASSWORDS below for the proof that it doesn't.
STRONG_PASSWORD = "Zephyr9!Quill"

# Values that the four character-class rules used to REJECT and the current policy
# ACCEPTS. Pinned as accept-cases (not merely as deleted reject-cases) so that
# silently reinstating a composition rule fails loudly here instead of quietly
# narrowing what a shop user is allowed to choose.
#
# The last entry is the concrete example from the validator's docstring: a long,
# high-entropy passphrase the old rules refused because it has no digit, no
# uppercase and no special character (the special-character class did not even
# include the space).
NEWLY_VALID_PASSWORDS = {
    "no_digit": "Zephyr!Quills",
    "no_special_character": "Zephyr9Quills",
    "no_uppercase": "zephyr9!quills",
    "no_lowercase": "ZEPHYR9!QUILLS",
    "passphrase_letters_and_spaces_only": "correct horse battery staple",
}

# A sample of the entries ADDED to _COMMON_PASSWORD_PATTERNS on 2026-07-29. Each
# violator is >= 12 characters so the blocklist rule is the SOLE cause of failure,
# and each covers a different family of the expansion.
NEW_BLOCKLIST_SAMPLES = {
    "top100_word": "Thundering-dragon-42",
    "local_shop_name": "Quiet-werco-morning",
    "keyboard_walk": "Silver-qazwsx-lantern",
    "top100_phrase": "Amber-trustno1-harbor",
    "leetspeak_password": "Copper-passw0rd-vault",
}


@pytest.mark.unit
class TestPasswordStrengthPolicy:
    """Unit coverage for the canonical ``validate_password_strength`` policy.

    The policy is exactly TWO rules -- at least 12 characters, and no blocklisted
    substring -- following NIST SP 800-63B 5.1.1.2. The four character-class rules
    (uppercase / lowercase / digit / special) were REMOVED on 2026-07-29; the tests
    that asserted them were deleted rather than inverted, and are replaced by the
    accept-cases in ``NEWLY_VALID_PASSWORDS`` so the relaxation is pinned in BOTH
    directions.

    Every violator string below breaks EXACTLY one rule (all blocklist violators
    are >= 12 characters), so the asserted message is the sole cause and not an
    incidental co-failure. ``test_reports_every_failure_together`` is the one
    deliberate exception, and says so.
    """

    def test_accepts_strong_password(self):
        """A compliant password passes and is returned unchanged."""
        assert validate_password_strength(STRONG_PASSWORD) == STRONG_PASSWORD

    # --- length rule (UNCHANGED by the 2026-07-29 relaxation) ---------------

    def test_rejects_too_short(self):
        """< 12 characters is rejected (the blocklist rule is satisfied)."""
        with pytest.raises(ValueError, match="at least 12 characters"):
            validate_password_strength("Ab1!xyz")

    def test_rejects_eleven_characters(self):
        """The length floor still holds at the boundary: 11 characters is rejected.

        Pinned explicitly because the relaxation deliberately kept the 12-character
        minimum -- it is the rule the blocklist trade depends on.
        """
        eleven = "Zephyrquill"
        assert len(eleven) == 11
        with pytest.raises(ValueError, match="at least 12 characters"):
            validate_password_strength(eleven)

    def test_accepts_exactly_twelve_characters(self):
        """12 characters is accepted -- letters only, no character-class rules."""
        twelve = "Zephyrquills"
        assert len(twelve) == 12
        assert validate_password_strength(twelve) == twelve

    # --- character-class rules are GONE ------------------------------------

    @pytest.mark.parametrize("label,password", sorted(NEWLY_VALID_PASSWORDS.items()))
    def test_accepts_password_missing_a_character_class(self, label, password):
        """A password missing a character class the old policy demanded is ACCEPTED.

        This is the behavior change: these five strings were all 422s before
        2026-07-29 and are valid now.
        """
        assert validate_password_strength(password) == password, label

    # --- blocklist rule (EXPANDED by the same change) -----------------------

    def test_rejects_common_pattern(self):
        """An original-six weak substring (``password``) is still rejected."""
        with pytest.raises(ValueError, match="common word or pattern"):
            validate_password_strength("Password1234!")

    @pytest.mark.parametrize("label,password", sorted(NEW_BLOCKLIST_SAMPLES.items()))
    def test_rejects_expanded_blocklist_entry(self, label, password):
        """A sample of the NEWLY added blocklist entries is rejected.

        The blocklist expansion is what makes dropping the composition rules a
        trade rather than a net weakening, so it needs its own coverage: without
        these, shrinking ``_COMMON_PASSWORD_PATTERNS`` back to six would pass.
        """
        assert len(password) >= 12, f"{label}: violator must isolate the blocklist rule"
        with pytest.raises(ValueError, match="common word or pattern"):
            validate_password_strength(password)

    def test_blocklist_is_case_insensitive(self):
        """The blocklist matches regardless of case -- upper-casing is not an escape."""
        for variant in ("Thundering-DRAGON-42", "thundering-dragon-42", "ThUnDeRiNg-DrAgOn-42"):
            with pytest.raises(ValueError, match="common word or pattern"):
                validate_password_strength(variant)

    def test_blocklist_matches_as_a_substring_not_a_whole_string(self):
        """A blocklisted term buried mid-password still fails (substring match)."""
        with pytest.raises(ValueError, match="common word or pattern"):
            validate_password_strength("xxxxtrustno1xxxxx")

    def test_accepts_password_that_merely_resembles_a_blocklist_entry(self):
        """A near-miss is NOT rejected -- the check is substring, not fuzzy.

        Negative control for the expansion: it must not have become so broad that
        ordinary words are refused.
        """
        for allowed in ("Zephyr-lantern-quill", "Thundering-wagon-42"):
            assert validate_password_strength(allowed) == allowed

    # --- message shape ------------------------------------------------------

    def test_reports_every_failure_together(self):
        """Both rules failing yields both messages, joined -- not just the first.

        The ONLY test here whose violator breaks more than one rule, on purpose:
        ``"dragon42"`` is 8 characters AND blocklisted.
        """
        with pytest.raises(ValueError) as exc:
            validate_password_strength("dragon42")
        message = str(exc.value)
        assert "at least 12 characters" in message
        assert "common word or pattern" in message


@pytest.mark.api
class TestPasswordPolicyEnforcement:
    """The strength policy is enforced on every password-accepting endpoint.

    Each write path (admin create, admin reset, self-service change, and the
    user-supplied CSV-import password) must reject a weak password and accept a
    strong one — so a weak credential cannot enter through any door.
    """

    # --- fixture hygiene ----------------------------------------------------

    def test_shared_fixture_password_satisfies_the_policy(self, test_user_credentials):
        """The suite-wide ``conftest.TEST_PASSWORD`` must itself pass the policy.

        It is only ever hashed or sent as a login / ``current_password`` value, and
        none of those run the validator — so a non-compliant fixture password works
        fine right up until someone reuses it as a ``new_password`` or in a create
        payload, and then fails for a reason that looks nothing like the cause. The
        2026-07-29 blocklist expansion is exactly the kind of change that can make a
        long-standing fixture non-compliant overnight; this asserts it did not.
        """
        password = test_user_credentials["password"]
        assert validate_password_strength(password) == password

    # --- POST /users/ (create, Admin-only) ---------------------------------

    def test_create_user_weak_password_rejected(self, client: TestClient, admin_headers, db_session):
        """A weak password on create is a 422 and writes NO user row."""
        response = client.post(
            "/api/v1/users/",
            headers=admin_headers,
            json=_valid_user_payload(email="weak-create@werco.com", employee_id="EMP-WEAK-CR", password="weak"),
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        assert db_session.query(User).filter_by(employee_id="EMP-WEAK-CR").count() == 0

    def test_create_user_strong_password_succeeds(self, client: TestClient, admin_headers):
        """A compliant password on create succeeds (secret never echoed)."""
        response = client.post(
            "/api/v1/users/",
            headers=admin_headers,
            json=_valid_user_payload(
                email="strong-create@werco.com", employee_id="EMP-STRONG-CR", password=STRONG_PASSWORD
            ),
        )
        assert response.status_code == status.HTTP_200_OK, response.text
        assert "hashed_password" not in response.json()

    # --- POST /users/{id}/reset-password (Admin-only) ----------------------

    def test_reset_password_weak_rejected(self, client: TestClient, admin_headers, created_user):
        """Admin reset must meet the same policy — a weak new password is 422."""
        response = client.post(
            f"/api/v1/users/{created_user['id']}/reset-password",
            headers=admin_headers,
            json={"new_password": "weak"},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_reset_password_strong_succeeds(self, client: TestClient, admin_headers, created_user):
        """A compliant new password resets successfully."""
        response = client.post(
            f"/api/v1/users/{created_user['id']}/reset-password",
            headers=admin_headers,
            json={"new_password": STRONG_PASSWORD},
        )
        assert response.status_code == status.HTTP_200_OK, response.text

    # --- POST /users/change-password (self-service, any authed user) -------

    def test_change_password_weak_rejected(self, client: TestClient, auth_headers, test_user_credentials):
        """Self-service change with a weak new password is 422 even when the
        current password is correct (strength is validated before the endpoint
        verifies the current password)."""
        response = client.post(
            "/api/v1/users/change-password",
            headers=auth_headers,
            json={"current_password": test_user_credentials["password"], "new_password": "weak"},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_change_password_strong_succeeds(self, client: TestClient, auth_headers, test_user_credentials):
        """Correct current password + a compliant new password succeeds."""
        response = client.post(
            "/api/v1/users/change-password",
            headers=auth_headers,
            json={"current_password": test_user_credentials["password"], "new_password": STRONG_PASSWORD},
        )
        assert response.status_code == status.HTTP_200_OK, response.text

    # --- CSV import (POST /users/import-csv, Admin-only) --------------------

    def test_import_users_csv_weak_password_row_rejected(self, client: TestClient, admin_headers, db_session):
        """A user-SUPPLIED weak password fails per-row (row skipped), while an
        operator row with NO password still imports — its password is
        auto-generated and policy-compliant by construction, so it is exempt from
        re-validation."""
        csv_content = (
            "employee_id,first_name,last_name,role,password\n"
            "EMP-WEAK-Q1,Quality,Weak,quality,weak\n"
            "EMP-OP-NOPW,Floor,Operator,operator,\n"
        )
        response = client.post(
            "/api/v1/users/import-csv",
            headers=admin_headers,
            files={"file": ("users.csv", csv_content, "text/csv")},
        )
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["created_count"] == 1  # only the auto-generated operator row
        assert len(data["errors"]) == 1
        err = data["errors"][0]
        assert err["employee_id"] == "EMP-WEAK-Q1"
        assert "Weak password" in err["reason"]
        # The weak non-operator row is NOT created; the operator row IS.
        assert db_session.query(User).filter_by(employee_id="EMP-WEAK-Q1").count() == 0
        assert db_session.query(User).filter_by(employee_id="EMP-OP-NOPW").count() == 1

    def test_import_users_csv_weak_password_rejected_in_dry_run(self, client: TestClient, admin_headers, db_session):
        """Weak user-supplied passwords are caught in dry_run too — flagged as a
        per-row error, and nothing is written."""
        csv_content = "employee_id,first_name,last_name,role,password\n" "EMP-WEAK-Q2,Quality,Weak,quality,weak\n"
        response = client.post(
            "/api/v1/users/import-csv?dry_run=true",
            headers=admin_headers,
            files={"file": ("users.csv", csv_content, "text/csv")},
        )
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["dry_run"] is True
        assert data["created_count"] == 0
        assert data["created_ids"] == []
        assert len(data["errors"]) == 1
        assert "Weak password" in data["errors"][0]["reason"]
        assert db_session.query(User).filter_by(employee_id="EMP-WEAK-Q2").count() == 0

    def test_import_users_csv_row_whose_email_cannot_be_minted_is_ONE_BAD_ROW(
        self, client: TestClient, admin_headers, db_session
    ):
        """A badge whose every synthetic address is taken fails its ROW -- not the import.

        A row carrying no email gets one minted (``emp-<badge>@users.werco.com``), and the
        mint is a BOUNDED walk: when every spelling it can reach is already held it raises
        ``IdentifierDerivationExhausted`` rather than handing the insert a colliding
        address. Uncaught, that exception escapes the row loop and 500s the whole request --
        abandoning the rows the loop has ALREADY COMMITTED (each accepted row commits
        individually) with no response naming what landed and what did not, which is the one
        thing an operator re-running a partial import needs.

        So the ORDER of the CSV is the assertion: the unservable row comes FIRST, and the
        good row after it must still be created. A test with the rows the other way round
        would pass against a build that aborts.
        """
        _seed_every_minted_spelling(db_session, "MINTLOOP")
        csv_content = (
            "employee_id,first_name,last_name,role,password\n"
            "MINTLOOP,Mint,Loop,operator,\n"
            "EMP-AFTER-LOOP,After,Row,operator,\n"
        )

        response = client.post(
            "/api/v1/users/import-csv",
            headers=admin_headers,
            files={"file": ("users.csv", csv_content, "text/csv")},
        )

        assert response.status_code == status.HTTP_200_OK, response.text
        data = response.json()
        assert data["total_rows"] == 2
        assert data["created_count"] == 1, "the import must finish, not abort on the unservable row"
        assert len(data["errors"]) == 1
        error = data["errors"][0]
        assert error["employee_id"] == "MINTLOOP"
        assert error["reason"] == "Could not derive a unique email address for this employee ID"

        # The row that could not be served wrote nothing; the row after it did.
        assert db_session.query(User).filter_by(employee_id="MINTLOOP").count() == 0
        assert db_session.query(User).filter_by(employee_id="EMP-AFTER-LOOP").count() == 1


@pytest.mark.api
class TestUserUnlock:
    """POST /users/{id}/unlock — Admin-only clear of the failed-login lockout.

    The auth endpoints lock an account for 30 minutes after 5 failed logins and
    tell the user to "contact administrator"; this endpoint is what that
    administrator actually uses. It must be Admin-only, tenant-scoped, audited
    when it changes state, and idempotent (no fabricated audit rows).
    """

    @staticmethod
    def _make_locked_user(
        db_session: Session,
        *,
        email: str,
        employee_id: str,
        company_id: int = 1,
        failed_login_attempts: int = 5,
        lock_minutes_from_now: "int | None" = 30,
    ) -> User:
        """A user with failed-login state (default: 5 attempts, 30-min lock in force).

        ``lock_minutes_from_now`` may be negative (an EXPIRED lock) or None (no lock —
        residual failed attempts only)."""
        locked_until = (
            None if lock_minutes_from_now is None else datetime.utcnow() + timedelta(minutes=lock_minutes_from_now)
        )
        user = User(
            email=email,
            employee_id=employee_id,
            first_name="Locked",
            last_name="Out",
            hashed_password=get_password_hash(STRONG_PASSWORD),
            role=UserRole.OPERATOR,
            is_active=True,
            company_id=company_id,
            failed_login_attempts=failed_login_attempts,
            locked_until=locked_until,
        )
        db_session.add(user)
        db_session.commit()
        db_session.refresh(user)
        return user

    def test_unlock_forbidden_for_manager(self, client: TestClient, manager_headers, db_session):
        """A manager (users:view, no writes) cannot unlock — 403, lock untouched."""
        locked = self._make_locked_user(db_session, email="mgr-unlock@werco.com", employee_id="EMP-LOCK-MGR")

        response = client.post(f"/api/v1/users/{locked.id}/unlock", headers=manager_headers)
        assert response.status_code == status.HTTP_403_FORBIDDEN

        db_session.refresh(locked)
        assert locked.failed_login_attempts == 5
        assert locked.locked_until is not None

    def test_unlock_forbidden_for_supervisor(self, client: TestClient, supervisor_headers, db_session):
        """A supervisor has no users:* access at all — 403."""
        locked = self._make_locked_user(db_session, email="sup-unlock@werco.com", employee_id="EMP-LOCK-SUP")

        response = client.post(f"/api/v1/users/{locked.id}/unlock", headers=supervisor_headers)
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_unlock_cross_tenant_user_is_404(self, client: TestClient, admin_headers, db_session):
        """An admin in company 1 cannot unlock (or even see) a company-2 user."""
        other_company = Company(id=2, name="Other Manufacturing", slug="other-mfg", is_active=True)
        db_session.add(other_company)
        db_session.commit()
        locked = self._make_locked_user(
            db_session, email="other-tenant@other.com", employee_id="EMP-LOCK-OTHER", company_id=2
        )

        response = client.post(f"/api/v1/users/{locked.id}/unlock", headers=admin_headers)
        assert response.status_code == status.HTTP_404_NOT_FOUND
        # The endpoint's own 404, not a missing route's default "Not Found" —
        # this discriminates the tenant-scope refusal from a routing typo.
        assert response.json()["detail"] == "User not found"

        db_session.refresh(locked)
        assert locked.failed_login_attempts == 5
        assert locked.locked_until is not None

    def test_unlock_missing_user_is_404(self, client: TestClient, admin_headers):
        response = client.post("/api/v1/users/99999/unlock", headers=admin_headers)
        assert response.status_code == status.HTTP_404_NOT_FOUND
        # The endpoint's own 404 body, not the router default "Not Found".
        assert response.json()["detail"] == "User not found"

    def test_unlock_clears_lock_audits_and_login_succeeds(self, client: TestClient, admin_headers, db_session):
        """The full remediation path: locked login refused -> admin unlock (200,
        both fields cleared, committed STATUS_CHANGE audit row) -> login works."""
        locked = self._make_locked_user(db_session, email="locked-op@werco.com", employee_id="EMP-LOCK-001")

        # The lock is real: even the CORRECT password is refused while locked.
        blocked_login = client.post(
            "/api/v1/auth/login",
            data={"username": "locked-op@werco.com", "password": STRONG_PASSWORD},
        )
        assert blocked_login.status_code == status.HTTP_403_FORBIDDEN

        # The admin user-management read exposes the lock state for the UI to key off.
        detail = client.get(f"/api/v1/users/{locked.id}", headers=admin_headers)
        assert detail.status_code == status.HTTP_200_OK
        assert detail.json()["locked_until"] is not None

        response = client.post(f"/api/v1/users/{locked.id}/unlock", headers=admin_headers)
        assert response.status_code == status.HTTP_200_OK, response.text

        db_session.rollback()  # only COMMITTED state may satisfy the assertions below
        db_session.refresh(locked)
        assert locked.failed_login_attempts == 0
        assert locked.locked_until is None

        rows = _committed_user_audit_rows(db_session, resource_id=locked.id, action="STATUS_CHANGE")
        assert len(rows) == 1, "expected exactly one committed STATUS_CHANGE audit row for the unlock"
        row = rows[0]
        assert row.resource_type == "user"
        assert row.company_id == 1
        assert row.old_values == {"status": "locked"}
        assert row.new_values == {"status": "unlocked"}
        # The prior lock state rides along for the investigation trail.
        assert (row.extra_data or {}).get("failed_login_attempts") == 5
        assert (row.extra_data or {}).get("locked_until") is not None

        # And the operator can log in again with the correct password.
        login = client.post(
            "/api/v1/auth/login",
            data={"username": "locked-op@werco.com", "password": STRONG_PASSWORD},
        )
        assert login.status_code == status.HTTP_200_OK, login.text
        assert login.json()["access_token"]

    def test_unlock_not_locked_user_is_idempotent_and_writes_no_audit(
        self, client: TestClient, admin_headers, created_user, db_session
    ):
        """Unlocking a user with no lock state is 200 and fabricates NO audit
        row at all — an audit trail of unlocks that never happened would be
        noise in a tamper-evident log."""
        response = client.post(f"/api/v1/users/{created_user['id']}/unlock", headers=admin_headers)
        assert response.status_code == status.HTTP_200_OK, response.text

        rows = _committed_user_audit_rows(db_session, resource_id=created_user["id"], action="STATUS_CHANGE")
        assert rows == []
        assert _committed_user_audit_rows(db_session, resource_id=created_user["id"], action="UPDATE") == []

    def test_unlock_residual_attempts_only_audits_update_not_status_change(
        self, client: TestClient, admin_headers, db_session
    ):
        """A user with failed attempts but NO lock (never reached 5) still gets
        cleared, but the audit row is an UPDATE of the fields — not a fabricated
        'locked' -> 'unlocked' status change for a user who was never locked out."""
        residual = self._make_locked_user(
            db_session,
            email="residual-op@werco.com",
            employee_id="EMP-LOCK-RES",
            failed_login_attempts=3,
            lock_minutes_from_now=None,
        )

        response = client.post(f"/api/v1/users/{residual.id}/unlock", headers=admin_headers)
        assert response.status_code == status.HTTP_200_OK, response.text

        db_session.rollback()
        db_session.refresh(residual)
        assert residual.failed_login_attempts == 0
        assert residual.locked_until is None

        assert _committed_user_audit_rows(db_session, resource_id=residual.id, action="STATUS_CHANGE") == []
        rows = _committed_user_audit_rows(db_session, resource_id=residual.id, action="UPDATE")
        assert len(rows) == 1, "expected exactly one committed UPDATE audit row for the residual clear"
        row = rows[0]
        assert row.company_id == 1
        assert row.old_values["failed_login_attempts"] == 3
        assert row.old_values["locked_until"] is None
        assert row.new_values["failed_login_attempts"] == 0

    def test_unlock_expired_lock_clears_state_and_audits_update(self, client: TestClient, admin_headers, db_session):
        """A lock that expired between page load and click: unlock still 200s and
        clears the residual attempts (one more failure would re-lock instantly),
        but records an UPDATE — the account was no longer locked, so a
        'locked' -> 'unlocked' STATUS_CHANGE would be untruthful."""
        expired = self._make_locked_user(
            db_session,
            email="expired-op@werco.com",
            employee_id="EMP-LOCK-EXP",
            failed_login_attempts=5,
            lock_minutes_from_now=-5,
        )

        response = client.post(f"/api/v1/users/{expired.id}/unlock", headers=admin_headers)
        assert response.status_code == status.HTTP_200_OK, response.text

        db_session.rollback()
        db_session.refresh(expired)
        assert expired.failed_login_attempts == 0
        assert expired.locked_until is None

        assert _committed_user_audit_rows(db_session, resource_id=expired.id, action="STATUS_CHANGE") == []
        rows = _committed_user_audit_rows(db_session, resource_id=expired.id, action="UPDATE")
        assert len(rows) == 1
        assert rows[0].old_values["failed_login_attempts"] == 5
        assert rows[0].old_values["locked_until"] is not None


@pytest.mark.api
class TestBadgeOnlyEmployeeCreate:
    """An admin can create a production employee from a name and an employee ID alone.

    Asserts on the CREATED ROW, not just the response: the email column is NOT NULL, so a
    badge-only account must land with the minted placeholder, and that placeholder must be
    one every sender already refuses to deliver to.
    """

    def _create(self, client: TestClient, headers: dict, **overrides):
        payload = {"employee_id": "4417", "first_name": "Floor", "last_name": "Worker", "role": "operator"}
        payload.update(overrides)
        return client.post("/api/v1/users/", headers=headers, json=payload)

    def test_operator_with_only_employee_id(self, client: TestClient, admin_headers, db_session):
        from app.services.user_identity import is_synthetic_email

        response = self._create(client, admin_headers)
        assert response.status_code == status.HTTP_200_OK, response.text
        data = response.json()
        assert data["employee_id"] == "4417"
        assert data["email"] == f"emp-4417@{SYNTHETIC_EMAIL_DOMAIN}"

        db_session.rollback()
        row = db_session.query(User).filter(User.id == data["id"]).one()
        assert row.company_id == 1
        assert row.is_active is True
        assert row.role == UserRole.OPERATOR
        assert is_synthetic_email(row.email)
        # A real (unknown) password hash, never blank.
        assert row.hashed_password and row.hashed_password.startswith("$2")

        rows = _committed_user_audit_rows(db_session, resource_id=data["id"], action="CREATE")
        assert len(rows) == 1
        assert rows[0].extra_data["password_generated"] is True
        assert rows[0].extra_data["email"] == row.email

    def test_blank_strings_are_treated_as_absent(self, client: TestClient, admin_headers):
        response = self._create(client, admin_headers, employee_id="4418", email="", password="  ")
        assert response.status_code == status.HTTP_200_OK, response.text
        assert response.json()["email"] == f"emp-4418@{SYNTHETIC_EMAIL_DOMAIN}"

    def test_badge_only_employee_can_sign_in_by_badge(self, client: TestClient, admin_headers):
        created = self._create(client, admin_headers, employee_id="4419")
        assert created.status_code == status.HTTP_200_OK, created.text

        login = client.post("/api/v1/auth/employee-login", json={"employee_id": "4419"})
        assert login.status_code == status.HTTP_200_OK, login.text
        assert login.json()["user"]["employee_id"] == "4419"

    def test_no_email_with_password_signs_in_by_employee_id(self, client: TestClient, admin_headers):
        created = self._create(client, admin_headers, employee_id="4420", password="SecureP@ss123!")
        assert created.status_code == status.HTTP_200_OK, created.text

        login = client.post("/api/v1/auth/login", data={"username": "4420", "password": "SecureP@ss123!"})
        assert login.status_code == status.HTTP_200_OK, login.text

    def test_explicit_password_is_not_marked_generated(self, client: TestClient, admin_headers, db_session):
        created = self._create(client, admin_headers, employee_id="4421", password="SecureP@ss123!")
        assert created.status_code == status.HTTP_200_OK, created.text
        rows = _committed_user_audit_rows(db_session, resource_id=created.json()["id"], action="CREATE")
        assert len(rows) == 1
        assert "password_generated" not in rows[0].extra_data

    @pytest.mark.parametrize("role", ["supervisor", "manager", "quality", "shipping", "viewer", "admin"])
    def test_non_operator_still_needs_a_password(self, client: TestClient, admin_headers, db_session, role):
        response = self._create(client, admin_headers, employee_id=f"NP-{role}", role=role)
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "password is required" in response.json()["detail"].lower()
        db_session.rollback()
        assert db_session.query(User).filter(User.employee_id == f"NP-{role}").first() is None

    def test_non_operator_without_email_but_with_password(self, client: TestClient, admin_headers):
        response = self._create(
            client, admin_headers, employee_id="SUP-77", role="supervisor", password="SecureP@ss123!"
        )
        assert response.status_code == status.HTTP_200_OK, response.text
        assert response.json()["email"] == f"emp-sup-77@{SYNTHETIC_EMAIL_DOMAIN}"

    def test_second_placeholder_walks_past_a_taken_one(self, client: TestClient, admin_headers, db_session):
        # Someone already holds the address the mint would pick first (a different badge).
        db_session.add(
            User(
                email=f"emp-4422@{SYNTHETIC_EMAIL_DOMAIN}",
                employee_id="OTHER-1",
                first_name="Address",
                last_name="Holder",
                hashed_password="$2b$12$abcdefghijklmnopqrstuv",
                role=UserRole.OPERATOR,
                is_active=True,
                is_superuser=False,
                company_id=1,
                failed_login_attempts=0,
            )
        )
        db_session.commit()
        response = self._create(client, admin_headers, employee_id="4422")
        assert response.status_code == status.HTTP_200_OK, response.text
        assert response.json()["email"] == f"emp-4422-2@{SYNTHETIC_EMAIL_DOMAIN}"

    def test_exhausted_placeholder_walk_is_409_and_creates_nothing(self, client: TestClient, admin_headers, db_session):
        _seed_every_minted_spelling(db_session, "4423")
        response = self._create(client, admin_headers, employee_id="4423")
        assert response.status_code == status.HTTP_409_CONFLICT
        db_session.rollback()
        assert db_session.query(User).filter(User.employee_id == "4423").first() is None

    def test_duplicate_employee_id_still_refused(self, client: TestClient, admin_headers):
        assert self._create(client, admin_headers, employee_id="4424").status_code == status.HTTP_200_OK
        again = self._create(client, admin_headers, employee_id="4424")
        assert again.status_code == status.HTTP_400_BAD_REQUEST
        assert again.json()["detail"] == "Employee ID already exists"

    @pytest.mark.parametrize("bad", ["", "   ", "a@b", "has space"])
    def test_employee_id_must_be_a_usable_sign_in(self, client: TestClient, admin_headers, bad):
        response = self._create(client, admin_headers, employee_id=bad)
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_weak_supplied_password_still_rejected(self, client: TestClient, admin_headers):
        response = self._create(client, admin_headers, employee_id="4425", password="short")
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_auth_register_also_accepts_a_blank_email(self, client: TestClient, admin_headers):
        response = client.post(
            "/api/v1/auth/register",
            headers=admin_headers,
            json={
                "employee_id": "4426",
                "first_name": "Floor",
                "last_name": "Worker",
                "password": "SecureP@ss123!",
                "role": "operator",
            },
        )
        assert response.status_code == status.HTTP_200_OK, response.text
        assert response.json()["email"] == f"emp-4426@{SYNTHETIC_EMAIL_DOMAIN}"


class TestLegacyEmployeeTabPlaceholder:
    """``employee-<4 digits>@werco.com`` (the old Admin Settings Employees tab invention) is a placeholder."""

    @pytest.mark.parametrize(
        "address", ["employee-0042@werco.com", "Employee-1234@WERCO.COM", " employee-9999@werco.com "]
    )
    def test_recognised(self, address):
        from app.services.user_identity import is_synthetic_email

        assert is_synthetic_email(address)

    @pytest.mark.parametrize(
        "address",
        [
            "jon@werco.com",
            "employee-12345@werco.com",
            "employee-123@werco.com",
            "employee-1234@werco.com.example.org",
            "xemployee-1234@werco.com",
            "employee-1234@other.com",
        ],
    )
    def test_real_addresses_stay_deliverable(self, address):
        from app.services.user_identity import is_synthetic_email

        assert not is_synthetic_email(address)
