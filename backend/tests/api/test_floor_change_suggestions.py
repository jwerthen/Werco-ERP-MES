"""Floor suggestions from the kiosk (PR 5a): ``POST /shop-floor/operations/{id}/change-suggestions``.

Drives the real route with the two kiosk credentials and the ones it must refuse:

* **Credentials** -- a crew-station badge token (``scope="kiosk"``) and a badge-only ``/kiosk``
  session both raise a suggestion (201); the same badge token is still fenced off every
  ``/part-change-log`` route (403); an API token is refused 403 before anything is written.
* **Server-derived links** -- the work order, its unit, the part, the operation's component, the
  active laser nest, and the BOM line only when exactly ONE line of the job's PINNED BOM revision
  (not the part's active one) carries the component; a part-less laser job falls back to the
  component, else 409.
* **No side effects** -- the operation's status and an open labor entry are untouched.
* **Integrity** -- a same-person ``request_key`` replay is 200 with nothing written twice, anyone
  else or different text is 409; a failed required audit rolls everything back (503); another
  company's operation is 404; the route is not an MCP tool.

Every name and value here is synthetic (ZZ-100-TEST-A, TU-1000-A, badge 9001).
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

import pytest
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_PART_CHANGE
from app.core.security import create_access_token
from app.main import app
from app.mcp.catalog import EXCLUDED_OPERATIONS, PART_CHANGE_FLOOR_OPERATIONS
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.laser_nest import LaserNest, LaserNestPackage
from app.models.part import Part
from app.models.part_change import PartChangeEntry, PartChangeEvent
from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import User, UserRole
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus, WorkOrderType
from app.services import part_change_service as service
from app.services.audit_service import AuditService, AuditWriteError
from tests.api.kiosk_test_helpers import (
    _next,
    bearer,
    ensure_company,
    make_user,
    make_work_center,
    user_headers,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"
ROUTE = ("POST", f"{API}/shop-floor/operations/{{operation_id}}/change-suggestions")
FENCE_DETAIL = "Kiosk-scoped token cannot access this resource"


def _url(operation_id: int) -> str:
    return f"{API}/shop-floor/operations/{operation_id}/change-suggestions"


def _badge_token(user: User) -> dict:
    """What ``POST /auth/kiosk-badge-token`` mints for a crew-station badge scan."""
    return bearer(
        create_access_token(subject=user.id, company_id=user.company_id, scope="kiosk", auth_methods=["badge"])
    )


def _kiosk_session(user: User) -> dict:
    """What ``POST /auth/employee-login`` mints for a badge-only single-operator kiosk sign-in."""
    return bearer(create_access_token(subject=user.id, company_id=user.company_id, auth_methods=["badge"]))


def _part(db: Session, *, company_id: int = 1, revision: str = "A", deleted: bool = False) -> Part:
    ensure_company(db, company_id)
    n = _next()
    part = Part(
        part_number=f"ZZ-{n:03d}-TEST-A",
        name=f"Test unit {n}",
        part_type="manufactured",
        unit_of_measure="each",
        revision=revision,
        is_active=True,
        is_deleted=deleted,
        company_id=company_id,
    )
    db.add(part)
    db.commit()
    return part


def _bom_line(db: Session, part: Part, component: Part, *, find_number: str) -> BOMItem:
    bom = db.query(BOM).filter(BOM.part_id == part.id).first()
    if bom is None:
        bom = BOM(part_id=part.id, revision="A", status="released", company_id=part.company_id)
        db.add(bom)
        db.flush()
    item = BOMItem(
        bom_id=bom.id,
        component_part_id=component.id,
        item_number=10 + _next(),
        quantity=1,
        item_type="make",
        find_number=find_number,
        company_id=part.company_id,
    )
    db.add(item)
    db.commit()
    return item


def _bom_revision(db: Session, part: Part, revision: str, *, active: bool) -> BOM:
    """One BOM revision of ``part`` (migration 144: one per revision, at most one active)."""
    bom = BOM(part_id=part.id, revision=revision, status="released", is_active=active, company_id=part.company_id)
    db.add(bom)
    db.commit()
    return bom


def _bom_revision_line(db: Session, bom: BOM, component: Part, *, find_number: str) -> BOMItem:
    item = BOMItem(
        bom_id=bom.id,
        component_part_id=component.id,
        item_number=10 + _next(),
        quantity=1,
        item_type="make",
        find_number=find_number,
        company_id=bom.company_id,
    )
    db.add(item)
    db.commit()
    return item


def _pin(db: Session, operation: WorkOrderOperation, bom: BOM) -> None:
    """Pin the operation's work order to ``bom`` -- what ``pin_work_order_bom`` stamps at creation."""
    work_order = db.get(WorkOrder, operation.work_order_id)
    work_order.bom_id = bom.id
    db.commit()


def _job(
    db: Session,
    part: Optional[Part],
    *,
    component: Optional[Part] = None,
    company_id: int = 1,
    unit: Optional[str] = "TU-1000-A",
    op_status: OperationStatus = OperationStatus.IN_PROGRESS,
    deleted: bool = False,
) -> WorkOrderOperation:
    ensure_company(db, company_id)
    work_center = make_work_center(db, company_id=company_id)
    work_order = WorkOrder(
        work_order_number=f"WO-ZZ-{_next():05d}",
        part_id=part.id if part is not None else None,
        # A part-less job can only be a standalone laser job (ck_work_orders_part_required_unless_laser).
        work_order_type=WorkOrderType.PRODUCTION if part is not None else WorkOrderType.LASER_CUTTING,
        quantity_ordered=1,
        status=WorkOrderStatus.IN_PROGRESS,
        priority=3,
        unit_number=unit,
        company_id=company_id,
        is_deleted=deleted,
    )
    db.add(work_order)
    db.flush()
    operation = WorkOrderOperation(
        work_order_id=work_order.id,
        work_center_id=work_center.id,
        sequence=10,
        operation_number="10",
        name="Weld out",
        status=op_status,
        component_part_id=component.id if component is not None else None,
        company_id=company_id,
    )
    db.add(operation)
    db.commit()
    return operation


def _nest(db: Session, operation: WorkOrderOperation, *, deleted: bool = False) -> LaserNest:
    package = LaserNestPackage(
        company_id=operation.company_id,
        child_work_order_id=operation.work_order_id,
        package_name="Pkg",
        import_status="imported",
    )
    db.add(package)
    db.flush()
    nest = LaserNest(
        company_id=operation.company_id,
        package_id=package.id,
        nest_name="Nest 1",
        planned_runs=1,
        work_order_operation_id=operation.id,
        is_deleted=deleted,
    )
    db.add(nest)
    db.commit()
    return nest


def _suggest(client, headers: dict, operation_id: int, **body):
    body.setdefault("description", "Add a chamfer note to the weld prep.")
    return client.post(_url(operation_id), headers=headers, json=body)


def _counts(db: Session):
    db.expire_all()
    return (
        db.query(PartChangeEntry).count(),
        db.query(PartChangeEvent).count(),
        db.query(AuditLog).filter(AuditLog.resource_type == "part_change_entry").count(),
    )


def _audit_rows(db: Session, entry_id: int):
    db.expire_all()
    return (
        db.query(AuditLog)
        .filter(AuditLog.resource_type == "part_change_entry", AuditLog.resource_id == entry_id)
        .order_by(AuditLog.id)
        .all()
    )


# --------------------------------------------------------------------------- credentials


class TestCredentials:
    def test_a_crew_badge_token_raises_a_kiosk_suggestion_with_server_derived_links(self, client, db_session):
        operator = make_user(db_session, role=UserRole.OPERATOR, employee_id="9001")
        part = _part(db_session)
        component = _part(db_session)
        line = _bom_line(db_session, part, component, find_number="7-2")
        operation = _job(db_session, part, component=component)

        response = _suggest(client, _badge_token(operator), operation.id, title="Weld prep")
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["kind"] == "floor_suggestion"
        assert body["status"] == "open"
        assert body["part_id"] == part.id
        assert body["part_revision"] == "A"
        assert body["work_order_id"] == operation.work_order_id
        assert body["unit_number"] == "TU-1000-A"
        assert body["component_part_id"] == component.id
        assert body["bom_item_id"] == line.id
        assert body["find_number"] == "7-2"
        assert body["laser_nest_id"] is None
        assert body["title"] == "Weld prep"

        entry = db_session.get(PartChangeEntry, body["id"])
        assert entry.source == "kiosk"
        assert entry.author_id == operator.id
        rows = _audit_rows(db_session, entry.id)
        assert len(rows) == 1
        extra = rows[0].extra_data
        assert extra["channel"] == "kiosk"
        assert extra["operation_id"] == operation.id
        assert extra["credential_scope"] == "kiosk"
        assert extra["auth_methods"] == ["badge"]
        assert rows[0].user_id == operator.id

    def test_a_badge_only_kiosk_session_may_suggest(self, client, db_session):
        operator = make_user(db_session, role=UserRole.OPERATOR)
        operation = _job(db_session, _part(db_session))
        response = _suggest(client, _kiosk_session(operator), operation.id)
        assert response.status_code == 201, response.text
        rows = _audit_rows(db_session, response.json()["id"])
        assert rows[0].extra_data["credential_scope"] == "session"
        assert rows[0].extra_data["auth_methods"] == ["badge"]

    @pytest.mark.parametrize("role", [UserRole.VIEWER, UserRole.SHIPPING, UserRole.SUPERVISOR])
    def test_any_person_may_suggest(self, client, db_session, role):
        person = make_user(db_session, role=role)
        operation = _job(db_session, _part(db_session))
        assert _suggest(client, user_headers(person), operation.id).status_code == 201

    def test_the_badge_token_stays_fenced_off_the_change_log_while_the_floor_door_opens(self, client, db_session):
        """Fence guard: the crew badge reaches ONLY the new door, never a /part-change-log write or read."""
        supervisor = make_user(db_session, role=UserRole.SUPERVISOR, employee_id="9002")
        part = _part(db_session)
        operation = _job(db_session, part)
        headers = _badge_token(supervisor)

        created = _suggest(client, headers, operation.id)
        assert created.status_code == 201, created.text
        entry_id = created.json()["id"]
        before = _counts(db_session)

        refused = [
            client.post(
                f"{API}/part-change-log",
                headers=headers,
                json={"kind": "floor_suggestion", "part_id": part.id, "description": "x"},
            ),
            client.post(
                f"{API}/part-change-log/{entry_id}/verify",
                headers=headers,
                json={"expected_version": 1, "work_order_id": operation.work_order_id},
            ),
            client.post(f"{API}/part-change-log/{entry_id}/withdraw", headers=headers, json={}),
            client.get(f"{API}/part-change-log/{entry_id}", headers=headers),
            client.post(f"{API}/parts/{part.id}/change-log", headers=headers, json={}),
        ]
        for response in refused:
            assert response.status_code == 403, response.text
            assert response.json()["detail"] == FENCE_DETAIL
        assert _counts(db_session) == before

    def test_an_api_token_is_refused_before_anything_is_written(self, client, db_session):
        admin = make_user(db_session, role=UserRole.ADMIN)
        minted = client.post(
            f"{API}/api-tokens/", json={"user_id": admin.id, "label": "bot"}, headers=user_headers(admin)
        )
        assert minted.status_code == 201, minted.text
        headers = bearer(minted.json()["token"])
        operation = _job(db_session, _part(db_session))
        before = _counts(db_session)
        response = _suggest(client, headers, operation.id)
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == API_TOKEN_PART_CHANGE
        assert _counts(db_session) == before

    def test_the_gate_refuses_a_foreign_scope(self):
        class Principal:
            _api_token_id = None
            _token_scope = "display"

        with pytest.raises(Exception) as caught:
            service.assert_floor_person(Principal())
        assert getattr(caught.value, "status_code", None) == 403

    def test_the_gate_admits_a_badge_token_that_assert_person_writer_refuses(self):
        class Badge:
            _api_token_id = None
            _token_scope = "kiosk"

        service.assert_floor_person(Badge())
        with pytest.raises(Exception) as caught:
            service.assert_person_writer(Badge())
        assert getattr(caught.value, "status_code", None) == 403


# --------------------------------------------------------------------------- derived links


class TestDerivedLinks:
    def test_two_bom_lines_for_the_component_link_no_find_number(self, client, db_session):
        operator = make_user(db_session)
        part = _part(db_session)
        component = _part(db_session)
        _bom_line(db_session, part, component, find_number="3")
        _bom_line(db_session, part, component, find_number="4")
        operation = _job(db_session, part, component=component)
        body = _suggest(client, _badge_token(operator), operation.id).json()
        assert body["component_part_id"] == component.id
        assert body["bom_item_id"] is None
        assert body["find_number"] is None

    def test_a_component_not_on_the_bom_links_the_component_only(self, client, db_session):
        operator = make_user(db_session)
        part = _part(db_session)
        component = _part(db_session)
        operation = _job(db_session, part, component=component)
        body = _suggest(client, _badge_token(operator), operation.id).json()
        assert body["component_part_id"] == component.id
        assert body["bom_item_id"] is None

    def test_a_job_pinned_to_an_older_bom_revision_links_that_revisions_line(self, client, db_session):
        """Migration 144: the job builds from its PINNED BOM, not the part's currently active one."""
        operator = make_user(db_session)
        part = _part(db_session)
        component = _part(db_session)
        pinned = _bom_revision(db_session, part, "A", active=False)
        pinned_line = _bom_revision_line(db_session, pinned, component, find_number="5")
        active = _bom_revision(db_session, part, "B", active=True)
        _bom_revision_line(db_session, active, component, find_number="9")
        operation = _job(db_session, part, component=component)
        _pin(db_session, operation, pinned)

        body = _suggest(client, _badge_token(operator), operation.id).json()
        assert body["component_part_id"] == component.id
        assert body["bom_item_id"] == pinned_line.id
        assert body["find_number"] == "5"

    def test_a_component_only_on_the_active_revision_gets_no_link_on_a_job_pinned_elsewhere(self, client, db_session):
        operator = make_user(db_session)
        part = _part(db_session)
        component = _part(db_session)
        pinned = _bom_revision(db_session, part, "A", active=False)
        _bom_revision_line(db_session, pinned, _part(db_session), find_number="1")
        active = _bom_revision(db_session, part, "B", active=True)
        _bom_revision_line(db_session, active, component, find_number="9")
        operation = _job(db_session, part, component=component)
        _pin(db_session, operation, pinned)

        body = _suggest(client, _badge_token(operator), operation.id).json()
        assert body["component_part_id"] == component.id
        assert body["bom_item_id"] is None
        assert body["find_number"] is None

    def test_a_soft_deleted_pinned_bom_links_no_line(self, client, db_session):
        operator = make_user(db_session)
        part = _part(db_session)
        component = _part(db_session)
        pinned = _bom_revision(db_session, part, "A", active=False)
        _bom_revision_line(db_session, pinned, component, find_number="5")
        pinned.is_deleted = True
        db_session.commit()
        active = _bom_revision(db_session, part, "B", active=True)
        _bom_revision_line(db_session, active, component, find_number="9")
        operation = _job(db_session, part, component=component)
        _pin(db_session, operation, pinned)

        body = _suggest(client, _badge_token(operator), operation.id).json()
        assert body["bom_item_id"] is None
        assert body["find_number"] is None

    def test_a_deleted_component_is_left_off(self, client, db_session):
        operator = make_user(db_session)
        part = _part(db_session)
        operation = _job(db_session, part, component=_part(db_session, deleted=True))
        response = _suggest(client, _badge_token(operator), operation.id)
        assert response.status_code == 201, response.text
        assert response.json()["component_part_id"] is None

    def test_the_operations_live_nest_is_linked_and_a_deleted_one_is_not(self, client, db_session):
        operator = make_user(db_session)
        part = _part(db_session)
        live = _job(db_session, part)
        nest = _nest(db_session, live)
        gone = _job(db_session, part)
        _nest(db_session, gone, deleted=True)
        assert _suggest(client, _badge_token(operator), live.id).json()["laser_nest_id"] == nest.id
        assert _suggest(client, _badge_token(operator), gone.id).json()["laser_nest_id"] is None

    def test_a_part_less_laser_job_uses_the_operation_component(self, client, db_session):
        operator = make_user(db_session)
        component = _part(db_session)
        operation = _job(db_session, None, component=component, unit=None)
        body = _suggest(client, _badge_token(operator), operation.id).json()
        assert body["part_id"] == component.id
        assert body["component_part_id"] is None
        assert body["unit_number"] is None

    def test_a_job_with_no_part_and_no_component_is_409(self, client, db_session):
        operator = make_user(db_session)
        operation = _job(db_session, None, unit=None)
        before = _counts(db_session)
        response = _suggest(client, _badge_token(operator), operation.id)
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == service.FLOOR_NO_PART_DETAIL
        assert _counts(db_session) == before

    def test_a_part_with_no_revision_is_409(self, client, db_session):
        operator = make_user(db_session)
        operation = _job(db_session, _part(db_session, revision=""))
        assert _suggest(client, _badge_token(operator), operation.id).status_code == 409

    def test_a_blank_description_is_422(self, client, db_session):
        operator = make_user(db_session)
        operation = _job(db_session, _part(db_session))
        assert _suggest(client, _badge_token(operator), operation.id, description="   ").status_code == 422

    def test_links_cannot_be_sent(self, client, db_session):
        operator = make_user(db_session)
        operation = _job(db_session, _part(db_session))
        other = _part(db_session)
        response = _suggest(client, _badge_token(operator), operation.id, part_id=other.id)
        assert response.status_code == 422


# --------------------------------------------------------------------------- side effects


class TestNoSideEffects:
    def test_the_operation_and_an_open_labor_entry_are_untouched(self, client, db_session):
        operator = make_user(db_session)
        operation = _job(db_session, _part(db_session), op_status=OperationStatus.IN_PROGRESS)
        clock_in = datetime(2026, 12, 10, 14, 0, 0)
        entry = TimeEntry(
            user_id=operator.id,
            work_order_id=operation.work_order_id,
            operation_id=operation.id,
            work_center_id=operation.work_center_id,
            entry_type=TimeEntryType.RUN,
            clock_in=clock_in,
            source="kiosk",
            company_id=1,
        )
        db_session.add(entry)
        db_session.commit()
        work_order_version = db_session.get(WorkOrder, operation.work_order_id).version
        operation_version = operation.version

        assert _suggest(client, _badge_token(operator), operation.id).status_code == 201

        db_session.expire_all()
        operation = db_session.get(WorkOrderOperation, operation.id)
        assert operation.status == OperationStatus.IN_PROGRESS
        assert operation.version == operation_version
        assert db_session.get(WorkOrder, operation.work_order_id).version == work_order_version
        entry = db_session.get(TimeEntry, entry.id)
        assert entry.clock_out is None
        assert entry.clock_in == clock_in
        assert db_session.query(TimeEntry).filter(TimeEntry.operation_id == operation.id).count() == 1


# --------------------------------------------------------------------------- integrity


class TestIntegrity:
    def test_a_same_person_replay_returns_the_entry_and_writes_nothing(self, client, db_session):
        operator = make_user(db_session)
        operation = _job(db_session, _part(db_session))
        headers = _badge_token(operator)
        first = _suggest(client, headers, operation.id, request_key="floor-key-0001", title="Weld prep")
        assert first.status_code == 201, first.text
        before = _counts(db_session)
        again = _suggest(client, headers, operation.id, request_key="floor-key-0001", title=" Weld prep ")
        assert again.status_code == 200, again.text
        assert again.json()["id"] == first.json()["id"]
        assert _counts(db_session) == before

    def test_a_replay_with_other_text_another_job_or_another_person_is_409(self, client, db_session):
        operator = make_user(db_session)
        other = make_user(db_session)
        part = _part(db_session)
        operation = _job(db_session, part)
        second_job = _job(db_session, part)
        assert _suggest(client, _badge_token(operator), operation.id, request_key="floor-key-0002").status_code == 201
        before = _counts(db_session)
        attempts = [
            _suggest(client, _badge_token(operator), operation.id, request_key="floor-key-0002", description="Other"),
            _suggest(client, _badge_token(operator), second_job.id, request_key="floor-key-0002"),
            _suggest(client, _badge_token(other), operation.id, request_key="floor-key-0002"),
        ]
        for response in attempts:
            assert response.status_code == 409, response.text
            assert response.json()["detail"] == service.REQUEST_KEY_CONFLICT_DETAIL
        assert _counts(db_session) == before

    def test_an_office_entry_key_is_not_replayed_by_the_floor(self, client, db_session):
        admin = make_user(db_session, role=UserRole.ADMIN)
        part = _part(db_session)
        office = client.post(
            f"{API}/part-change-log",
            headers=user_headers(admin),
            json={
                "kind": "floor_suggestion",
                "part_id": part.id,
                "description": "Add a chamfer note to the weld prep.",
                "request_key": "floor-key-0003",
            },
        )
        assert office.status_code == 201, office.text
        operation = _job(db_session, part)
        response = _suggest(client, user_headers(admin), operation.id, request_key="floor-key-0003")
        assert response.status_code == 409

    def test_a_failed_required_audit_rolls_back_everything(self, client, db_session, monkeypatch):
        operator = make_user(db_session)
        operation = _job(db_session, _part(db_session))
        before = _counts(db_session)

        def refuse(self, *args, **kwargs):
            raise AuditWriteError("audit store down")

        monkeypatch.setattr(AuditService, "log_required", refuse)
        response = _suggest(client, _badge_token(operator), operation.id)
        assert response.status_code == 503
        assert _counts(db_session) == before

    def test_another_companys_operation_and_a_deleted_job_are_404(self, client, db_session):
        operator = make_user(db_session)
        foreign = _job(db_session, _part(db_session, company_id=2), company_id=2)
        deleted = _job(db_session, _part(db_session), deleted=True)
        before = _counts(db_session)
        for operation_id in (foreign.id, deleted.id, 999999):
            response = _suggest(client, _badge_token(operator), operation_id)
            assert response.status_code == 404, response.text
            assert response.json()["detail"] == service.OPERATION_NOT_FOUND
        assert _counts(db_session) == before

    def test_a_replay_key_cannot_probe_another_companys_operation(self, client, db_session):
        operator = make_user(db_session)
        operation = _job(db_session, _part(db_session))
        foreign = _job(db_session, _part(db_session, company_id=2), company_id=2)
        assert _suggest(client, _badge_token(operator), operation.id, request_key="floor-key-0004").status_code == 201
        response = _suggest(client, _badge_token(operator), foreign.id, request_key="floor-key-0004")
        assert response.status_code == 404


# --------------------------------------------------------------------------- MCP


class TestMcp:
    def test_the_route_is_excluded_from_the_mcp_catalog(self):
        from app.mcp.catalog import build_catalog
        from app.mcp.convenience import CONVENIENCE_TOOL_NAMES, SHADOWED_OPERATIONS

        assert ROUTE in PART_CHANGE_FLOOR_OPERATIONS
        assert PART_CHANGE_FLOOR_OPERATIONS <= set(EXCLUDED_OPERATIONS)
        paths = app.openapi()["paths"]
        assert "post" in paths[ROUTE[1]]
        tools = {
            (tool.method, tool.path)
            for tool in build_catalog(
                app.openapi(), shadowed=SHADOWED_OPERATIONS, reserved_names=CONVENIENCE_TOOL_NAMES
            )
        }
        assert ROUTE not in tools
