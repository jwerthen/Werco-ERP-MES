"""Smoke tests for changing the part a work order builds.

``POST /api/v1/work-orders/{id}/change-part`` and ``POST /api/v1/work-orders/bulk-change-part``:
the happy path (single and bulk, dry run and commit) and a few refusals. Fictitious part numbers.
"""

from datetime import date

import pytest
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_WORK_ORDER_PART_CHANGE
from app.mcp.catalog import EXCLUDED_OPERATIONS, PART_CHANGE_OPERATIONS
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.routing import Routing, RoutingOperation
from app.models.user import UserRole
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from tests.api.kiosk_test_helpers import COMPANY_A, make_user, make_work_center, user_headers
from tests.api.short_count_helpers import add_entry, fresh, make_part

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

COMPANY_B = 2
BULK_URL = "/api/v1/work-orders/bulk-change-part"
API_TOKENS_URL = "/api/v1/api-tokens/"


def single_url(work_order_id: int) -> str:
    return f"/api/v1/work-orders/{work_order_id}/change-part"


def _draft(db: Session, part, *, company_id: int = COMPANY_A, unit: str = "U-001", ops=None, status=None) -> WorkOrder:
    work_order = WorkOrder(
        work_order_number=f"WO-CP-{part.id}-{unit}-{company_id}",
        part_id=part.id,
        quantity_ordered=2,
        status=status or WorkOrderStatus.DRAFT,
        customer_name="Acme Fixture Co",
        customer_po="PO-TEST-7781",
        unit_number=unit,
        notes="Serials: SN-A1, SN-A2",
        due_date=date(2027, 3, 1),
        company_id=company_id,
    )
    db.add(work_order)
    db.flush()
    for sequence, work_center in ops or []:
        db.add(
            WorkOrderOperation(
                work_order_id=work_order.id,
                sequence=sequence,
                operation_number=str(sequence),
                name=f"Old step {sequence}",
                work_center_id=work_center.id,
                status=OperationStatus.PENDING,
                company_id=company_id,
            )
        )
    db.commit()
    db.refresh(work_order)
    return work_order


def _assembly_with_bom_and_routing(db: Session, work_center):
    """The CORRECT part: an assembly with a two-level BOM and a released routing."""
    assembly = make_part(db, part_type="assembly")
    sub = make_part(db, part_type="manufactured")
    leaf = make_part(db, part_type="purchased")
    top_bom = BOM(part_id=assembly.id, revision="A", is_active=True, company_id=COMPANY_A)
    sub_bom = BOM(part_id=sub.id, revision="A", is_active=True, company_id=COMPANY_A)
    db.add_all([top_bom, sub_bom])
    db.flush()
    db.add_all(
        [
            BOMItem(
                bom_id=top_bom.id,
                component_part_id=sub.id,
                item_number=10,
                quantity=2,
                item_type="make",
                company_id=COMPANY_A,
            ),
            BOMItem(
                bom_id=sub_bom.id,
                component_part_id=leaf.id,
                item_number=10,
                quantity=3,
                item_type="buy",
                company_id=COMPANY_A,
            ),
        ]
    )
    routing = Routing(part_id=assembly.id, status="released", is_active=True, company_id=COMPANY_A)
    db.add(routing)
    db.flush()
    for sequence in (10, 20):
        db.add(
            RoutingOperation(
                routing_id=routing.id,
                sequence=sequence,
                operation_number=str(sequence),
                name=f"Assemble {sequence}",
                work_center_id=work_center.id,
                run_hours_per_unit=0.5,
                is_active=True,
                company_id=COMPANY_A,
            )
        )
    db.commit()
    return assembly, top_bom


def _token(client, admin_headers, user) -> dict:
    issued = client.post(API_TOKENS_URL, json={"user_id": user.id, "label": "part change probe"}, headers=admin_headers)
    assert issued.status_code == 201, issued.text
    return {"Authorization": f"Bearer {issued.json()['token']}", "X-Requested-With": "XMLHttpRequest"}


def _audit_rows(db: Session, work_order_id: int) -> list[AuditLog]:
    db.expire_all()
    return (
        db.query(AuditLog)
        .filter(AuditLog.resource_type == "work_order", AuditLog.resource_id == work_order_id)
        .order_by(AuditLog.id)
        .all()
    )


@pytest.fixture
def manager(db_session: Session):
    return make_user(db_session, role=UserRole.MANAGER)


@pytest.fixture
def setup(db_session: Session):
    work_center = make_work_center(db_session)
    wrong = make_part(db_session)  # the mistyped part: no BOM
    right, bom = _assembly_with_bom_and_routing(db_session, work_center)
    return work_center, wrong, right, bom


class TestSingleChange:
    def test_happy_path_keeps_the_job_and_repins_the_bom(self, client, db_session, manager, setup):
        work_center, wrong, right, bom = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)])
        before_version = wo.version
        resp = client.post(
            single_url(wo.id),
            headers=user_headers(manager),
            json={"version": wo.version, "new_part_id": right.id, "reason": "Part number was mistyped"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["old_part_id"] == wrong.id and body["old_part_number"] == wrong.part_number
        assert body["new_part_id"] == right.id and body["new_part_number"] == right.part_number
        assert body["old_bom_id"] is None and body["new_bom_id"] == bom.id
        assert body["operations_rebuilt"] is False
        assert body["work_order"]["part_id"] == right.id

        stored = fresh(db_session, WorkOrder, wo.id)
        assert stored.part_id == right.id and stored.bom_id == bom.id
        assert stored.version > before_version
        # The job's own identity is untouched.
        assert (stored.customer_po, stored.unit_number, stored.notes, stored.due_date) == (
            "PO-TEST-7781",
            "U-001",
            "Serials: SN-A1, SN-A2",
            date(2027, 3, 1),
        )
        # Steps untouched by default.
        names = [op.name for op in db_session.query(WorkOrderOperation).filter_by(work_order_id=wo.id)]
        assert names == ["Old step 10"]

        rows = _audit_rows(db_session, wo.id)
        change = [r for r in rows if (r.extra_data or {}).get("transition") == "part_changed"]
        assert len(change) == 1
        assert change[0].old_values["part_id"] == wrong.id and change[0].new_values["part_id"] == right.id
        assert change[0].extra_data["reason"] == "Part number was mistyped"

    def test_rebuild_replaces_steps_with_the_new_routing(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center), (20, work_center)])
        resp = client.post(
            single_url(wo.id),
            headers=user_headers(manager),
            json={
                "version": wo.version,
                "new_part_id": right.id,
                "reason": "Rebuild from the assembly routing",
                "rebuild_operations": True,
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["operations_rebuilt"] is True
        db_session.expire_all()
        ops = db_session.query(WorkOrderOperation).filter_by(work_order_id=wo.id).order_by("sequence").all()
        assert [op.name for op in ops] == ["Assemble 10", "Assemble 20"]
        assert all(op.status == OperationStatus.PENDING for op in ops)  # a draft never promotes

    def test_rebuild_on_a_released_job_skips_the_old_steps_and_appends_the_new(
        self, client, db_session, manager, setup
    ):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)], status=WorkOrderStatus.RELEASED)
        resp = client.post(
            single_url(wo.id),
            headers=user_headers(manager),
            json={"version": wo.version, "new_part_id": right.id, "reason": "r", "rebuild_operations": True},
        )
        assert resp.status_code == 200, resp.text
        db_session.expire_all()
        ops = db_session.query(WorkOrderOperation).filter_by(work_order_id=wo.id).order_by("sequence").all()
        # Owner decision 2026-12-14: a released job's old step is never deleted, it is skipped with the
        # reason; the new routing lands after it (sequences above the highest old one).
        assert [(op.name, op.sequence, op.status) for op in ops] == [
            ("Old step 10", 10, OperationStatus.SKIPPED),
            ("Assemble 10", 20, OperationStatus.READY),
            ("Assemble 20", 30, OperationStatus.PENDING),
        ]
        assert ops[0].skip_reason == "r" and ops[0].skipped_by == manager.id and ops[0].skipped_at is not None
        assert fresh(db_session, WorkOrder, wo.id).current_operation_id == ops[1].id

    @pytest.mark.parametrize("status", [WorkOrderStatus.DRAFT, WorkOrderStatus.RELEASED])
    def test_a_step_the_floor_saw_ready_refuses_only_a_draft_rebuild(self, client, db_session, manager, setup, status):
        from app.models.operational_event import OperationalEvent

        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)], status=status)
        op = db_session.query(WorkOrderOperation).filter_by(work_order_id=wo.id).one()
        db_session.add(
            OperationalEvent(
                company_id=COMPANY_A,
                event_type="operation_ready",
                source_module="test",
                work_order_id=wo.id,
                operation_id=op.id,
            )
        )
        db_session.commit()
        body = {"version": wo.version, "new_part_id": right.id, "reason": "r", "rebuild_operations": True}
        resp = client.post(single_url(wo.id), headers=user_headers(manager), json=body)
        if status == WorkOrderStatus.DRAFT:
            # A draft's rebuild deletes the step, and the event refers to it: refused.
            assert resp.status_code == 409, resp.text
            assert any("cannot be rebuilt" in b for b in resp.json()["detail"]["blockers"])
            # Without the rebuild the same job may change part.
            ok = client.post(
                single_url(wo.id), headers=user_headers(manager), json={**body, "rebuild_operations": False}
            )
            assert ok.status_code == 200, ok.text
        else:
            # A released rebuild deletes nothing, so the event keeps pointing at a step that still exists.
            assert resp.status_code == 200, resp.text
            db_session.expire_all()
            kept = db_session.get(WorkOrderOperation, op.id)
            assert kept is not None and kept.status == OperationStatus.SKIPPED
            assert db_session.query(OperationalEvent).filter_by(operation_id=op.id).count() == 1

    def test_stale_version_is_409(self, client, db_session, manager, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        resp = client.post(
            single_url(wo.id),
            headers=user_headers(manager),
            json={"version": wo.version + 5, "new_part_id": right.id, "reason": "x"},
        )
        assert resp.status_code == 409
        assert "modified by someone else" in resp.json()["detail"]

    def test_recorded_work_blocks_with_structured_detail(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)], status=WorkOrderStatus.RELEASED)
        op = db_session.query(WorkOrderOperation).filter_by(work_order_id=wo.id).one()
        add_entry(db_session, make_user(db_session), op)
        resp = client.post(
            single_url(wo.id),
            headers=user_headers(manager),
            json={"version": fresh(db_session, WorkOrder, wo.id).version, "new_part_id": right.id, "reason": "x"},
        )
        assert resp.status_code == 409, resp.text
        detail = resp.json()["detail"]
        assert detail["message"] == "This work order's part cannot be changed"
        assert any("recorded" in b for b in detail["blockers"])
        assert fresh(db_session, WorkOrder, wo.id).part_id == wrong.id

    def test_refusals_part_and_role_and_token(self, client, db_session, manager, admin_headers, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        body = {"version": wo.version, "new_part_id": right.id, "reason": "x"}
        foreign = make_part(db_session, company_id=COMPANY_B)
        assert (
            client.post(single_url(wo.id), headers=user_headers(manager), json={**body, "new_part_id": foreign.id})
        ).status_code == 404
        same = client.post(single_url(wo.id), headers=user_headers(manager), json={**body, "new_part_id": wrong.id})
        assert same.status_code == 409
        blank = client.post(single_url(wo.id), headers=user_headers(manager), json={**body, "reason": "   "})
        assert blank.status_code == 422
        supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
        assert client.post(single_url(wo.id), headers=user_headers(supervisor), json=body).status_code == 403
        token = client.post(single_url(wo.id), headers=_token(client, admin_headers, manager), json=body)
        assert token.status_code == 403 and token.json()["detail"] == API_TOKEN_WORK_ORDER_PART_CHANGE
        assert token.json()["detail"].startswith("Moving a work order onto another part is a person's judgment")
        other = _draft(db_session, make_part(db_session, company_id=COMPANY_B), company_id=COMPANY_B)
        assert client.post(single_url(other.id), headers=user_headers(manager), json=body).status_code == 404


class TestBulkChange:
    def test_dry_run_writes_nothing_and_commit_changes_all(self, client, db_session, manager, setup):
        _, wrong, right, bom = setup
        wos = [_draft(db_session, wrong, unit=f"U-{n:03d}") for n in range(3)]
        ids = [wo.id for wo in wos] + [wos[0].id]  # duplicate ignored
        body = {"work_order_ids": ids, "new_part_id": right.id, "reason": "Fix the mistyped part number"}

        dry = client.post(BULK_URL, headers=user_headers(manager), json={**body, "dry_run": True})
        assert dry.status_code == 200, dry.text
        dry_body = dry.json()
        assert dry_body["dry_run"] is True
        assert [r["work_order_id"] for r in dry_body["results"]] == [wo.id for wo in wos]
        assert dry_body["eligible_count"] == 3 and dry_body["changed_count"] == 0
        assert all(fresh(db_session, WorkOrder, wo.id).part_id == wrong.id for wo in wos)

        real = client.post(BULK_URL, headers=user_headers(manager), json=body)
        assert real.status_code == 200, real.text
        real_body = real.json()
        assert real_body["changed_count"] == 3 and all(r["changed"] for r in real_body["results"])
        db_session.expire_all()
        for wo in wos:
            stored = fresh(db_session, WorkOrder, wo.id)
            assert stored.part_id == right.id and stored.bom_id == bom.id
        batch_ids = {
            (r.extra_data or {}).get("batch_id")
            for wo in wos
            for r in _audit_rows(db_session, wo.id)
            if (r.extra_data or {}).get("transition") == "part_changed"
        }
        assert len(batch_ids) == 1 and None not in batch_ids

    def test_one_blocked_row_changes_nothing(self, client, db_session, manager, setup):
        _, wrong, right, _ = setup
        ok = _draft(db_session, wrong, unit="U-OK")
        done = _draft(db_session, wrong, unit="U-DONE", status=WorkOrderStatus.COMPLETE)
        resp = client.post(
            BULK_URL,
            headers=user_headers(manager),
            json={"work_order_ids": [ok.id, done.id, 99999999], "new_part_id": right.id, "reason": "x"},
        )
        assert resp.status_code == 409, resp.text
        detail = resp.json()["detail"]
        assert detail["message"] == "No work orders were changed: 2 of 3 are not eligible"
        rows = {r["work_order_id"]: r for r in detail["results"]}
        assert rows[ok.id]["eligible"] is True
        assert rows[99999999]["blockers"] == ["Work order not found"]
        assert rows[99999999]["work_order_number"] is None
        assert fresh(db_session, WorkOrder, ok.id).part_id == wrong.id

    def test_no_active_bom_warning_and_token_refusal(self, client, db_session, manager, admin_headers, setup):
        _, wrong, _, _ = setup
        bare = make_part(db_session)
        wo = _draft(db_session, wrong)
        body = {"work_order_ids": [wo.id], "new_part_id": bare.id, "reason": "x", "dry_run": True}
        resp = client.post(BULK_URL, headers=user_headers(manager), json=body)
        assert resp.status_code == 200
        assert [w["code"] for w in resp.json()["warnings"]] == ["no_active_bom"]
        token = client.post(BULK_URL, headers=_token(client, admin_headers, manager), json=body)
        assert token.status_code == 403 and token.json()["detail"] == API_TOKEN_WORK_ORDER_PART_CHANGE
        assert token.json()["detail"].startswith("Moving a work order onto another part is a person's judgment")


def test_part_change_routes_are_not_mcp_tools():
    assert PART_CHANGE_OPERATIONS <= set(EXCLUDED_OPERATIONS)
