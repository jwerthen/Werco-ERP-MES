"""Rule coverage for changing the part a work order builds.

``POST /api/v1/work-orders/{id}/change-part`` and ``POST /api/v1/work-orders/bulk-change-part``
(``app/services/work_order_part_change_service.py``). The smoke tests live in
``test_work_order_change_part.py``; this file walks every eligibility refusal, every target-part
refusal and warning, the BOM re-pin, the operation rebuild, the required audit row (and its 503),
the fields that must not move, and the role / credential gates. Fictitious names and part numbers.
"""

from datetime import date, datetime

import pytest
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.inventory import InventoryTransaction, TransactionType
from app.models.operational_event import OperationalEvent
from app.models.part_change import PartChangeEntry
from app.models.routing import Routing, RoutingOperation
from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import UserRole
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus, WorkOrderType
from app.models.work_order_material import AllocationStatus, WorkOrderMaterialAllocation
from app.services import work_order_part_change_service as service
from app.services.audit_service import AuditService, AuditWriteError
from tests.api.kiosk_test_helpers import COMPANY_A, make_user, make_work_center, user_headers
from tests.api.short_count_helpers import add_entry, fresh, make_part, tie_material
from tests.api.test_work_order_change_part import (
    BULK_URL,
    COMPANY_B,
    _assembly_with_bom_and_routing,
    _audit_rows,
    _draft,
    _token,
    single_url,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

REASON = "Built on a mistyped part number"


# --------------------------------------------------------------------------- helpers


@pytest.fixture
def manager(db_session: Session):
    return make_user(db_session, role=UserRole.MANAGER)


@pytest.fixture
def setup(db_session: Session):
    work_center = make_work_center(db_session)
    wrong = make_part(db_session)
    right, bom = _assembly_with_bom_and_routing(db_session, work_center)
    return work_center, wrong, right, bom


def _ops(db: Session, work_order_id: int) -> list[WorkOrderOperation]:
    db.expire_all()
    return (
        db.query(WorkOrderOperation)
        .filter(WorkOrderOperation.work_order_id == work_order_id)
        .order_by(WorkOrderOperation.sequence, WorkOrderOperation.id)
        .all()
    )


def _op_snapshot(db: Session, work_order_id: int) -> list[tuple]:
    columns = [c.key for c in WorkOrderOperation.__table__.columns]
    return [tuple(getattr(op, name) for name in columns) for op in _ops(db, work_order_id)]


def _header_snapshot(db: Session, work_order_id: int) -> dict:
    wo = fresh(db, WorkOrder, work_order_id)
    return {c.key: getattr(wo, c.key) for c in WorkOrder.__table__.columns}


def _part_change_rows(db: Session, work_order_id: int) -> list[AuditLog]:
    return [r for r in _audit_rows(db, work_order_id) if (r.extra_data or {}).get("transition") == "part_changed"]


def _audit_count(db: Session) -> int:
    db.expire_all()
    return db.query(AuditLog).count()


def _single(client, user, wo: WorkOrder, new_part_id: int, **extra):
    body = {"version": wo.version, "new_part_id": new_part_id, "reason": REASON, **extra}
    return client.post(single_url(wo.id), headers=user_headers(user), json=body)


def _dry(client, user, ids, new_part_id: int, **extra):
    body = {"work_order_ids": ids, "new_part_id": new_part_id, "reason": REASON, "dry_run": True, **extra}
    return client.post(BULK_URL, headers=user_headers(user), json=body)


def _blockers_for(client, db: Session, user, wo: WorkOrder, new_part_id: int, **extra) -> list[str]:
    """The dry run's blockers AND the single verb's structured 409 must agree; return them."""
    dry = _dry(client, user, [wo.id], new_part_id, **extra)
    assert dry.status_code == 200, dry.text
    row = dry.json()["results"][0]
    assert row["eligible"] is False
    single = _single(client, user, fresh(db, WorkOrder, wo.id), new_part_id, **extra)
    assert single.status_code == 409, single.text
    detail = single.json()["detail"]
    assert detail["message"] == service.INELIGIBLE_MESSAGE
    assert detail["blockers"] == row["blockers"]
    return row["blockers"]


def _assert_unchanged(db: Session, wo: WorkOrder, old_part_id: int, before_header: dict, before_ops: list[tuple]):
    assert _header_snapshot(db, wo.id) == before_header
    assert fresh(db, WorkOrder, wo.id).part_id == old_part_id
    assert _op_snapshot(db, wo.id) == before_ops
    assert _part_change_rows(db, wo.id) == []


def _ledger_row(db: Session, wo: WorkOrder, *, reference_type: str, reference_id: int, user) -> None:
    sheet = make_part(db, part_type="raw_material")
    db.add(
        InventoryTransaction(
            company_id=wo.company_id,
            part_id=sheet.id,
            transaction_type=TransactionType.ISSUE,
            quantity=-1.0,
            reference_type=reference_type,
            reference_id=reference_id,
            reference_number=wo.work_order_number,
            created_by=user.id,
        )
    )
    db.commit()


# --------------------------------------------------------------------------- request validation


class TestRequestValidation:
    @pytest.mark.parametrize("reason", ["", "   ", "\t\n"])
    def test_blank_reason_is_422_on_both_verbs(self, client, db_session, manager, setup, reason):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        single = client.post(
            single_url(wo.id),
            headers=user_headers(manager),
            json={"version": wo.version, "new_part_id": right.id, "reason": reason},
        )
        assert single.status_code == 422
        bulk = client.post(
            BULK_URL,
            headers=user_headers(manager),
            json={"work_order_ids": [wo.id], "new_part_id": right.id, "reason": reason, "dry_run": True},
        )
        assert bulk.status_code == 422
        assert fresh(db_session, WorkOrder, wo.id).part_id == wrong.id

    def test_reason_over_500_characters_is_422(self, client, db_session, manager, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        resp = client.post(
            single_url(wo.id),
            headers=user_headers(manager),
            json={"version": wo.version, "new_part_id": right.id, "reason": "x" * 501},
        )
        assert resp.status_code == 422

    def test_reason_is_trimmed_before_it_is_recorded(self, client, db_session, manager, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        resp = client.post(
            single_url(wo.id),
            headers=user_headers(manager),
            json={"version": wo.version, "new_part_id": right.id, "reason": "  padded reason  "},
        )
        assert resp.status_code == 200, resp.text
        assert _part_change_rows(db_session, wo.id)[0].extra_data["reason"] == "padded reason"

    def test_bulk_cap_is_500_and_an_empty_list_is_422(self, client, db_session, manager, setup):
        _, _, right, _ = setup
        over = client.post(
            BULK_URL,
            headers=user_headers(manager),
            json={"work_order_ids": list(range(1, 502)), "new_part_id": right.id, "reason": REASON, "dry_run": True},
        )
        assert over.status_code == 422
        empty = client.post(
            BULK_URL,
            headers=user_headers(manager),
            json={"work_order_ids": [], "new_part_id": right.id, "reason": REASON, "dry_run": True},
        )
        assert empty.status_code == 422

    def test_exactly_500_ids_is_accepted(self, client, db_session, manager, setup):
        _, _, right, _ = setup
        resp = _dry(client, manager, list(range(900001, 900501)), right.id)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert len(body["results"]) == 500 and body["blocked_count"] == 500
        assert all(r["blockers"] == [service.WORK_ORDER_NOT_FOUND] for r in body["results"])

    def test_unknown_body_field_is_422(self, client, db_session, manager, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        resp = client.post(
            single_url(wo.id),
            headers=user_headers(manager),
            json={"version": wo.version, "new_part_id": right.id, "reason": REASON, "customer_po": "PO-X"},
        )
        assert resp.status_code == 422


# --------------------------------------------------------------------------- happy paths


class TestHappyPaths:
    def test_single_change_leaves_every_other_header_field_alone(self, client, db_session, manager, setup):
        work_center, wrong, right, bom = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)])
        wo.priority = 2
        wo.special_instructions = "Deburr all edges"
        wo.serial_numbers = '["SN-A1", "SN-A2"]'
        wo.po_line_item = "3"
        db_session.commit()
        before = _header_snapshot(db_session, wo.id)
        before_ops = _op_snapshot(db_session, wo.id)

        resp = _single(client, manager, fresh(db_session, WorkOrder, wo.id), right.id)
        assert resp.status_code == 200, resp.text

        after = _header_snapshot(db_session, wo.id)
        moved = {key for key in before if before[key] != after[key]}
        assert {"part_id", "bom_id", "version"} <= moved
        assert moved <= {"part_id", "bom_id", "version", "updated_at"}, moved
        assert after["version"] == before["version"] + 1
        for key in (
            "customer_name",
            "customer_po",
            "po_line_item",
            "unit_number",
            "notes",
            "special_instructions",
            "due_date",
            "priority",
            "serial_numbers",
            "quantity_ordered",
            "status",
        ):
            assert after[key] == before[key], key
        # rebuild_operations false: the steps are byte-identical (ids, names, statuses, versions).
        assert _op_snapshot(db_session, wo.id) == before_ops

    def test_bulk_commit_keeps_request_order_and_stamps_the_batch(self, client, db_session, manager, setup):
        _, wrong, right, bom = setup
        wos = [_draft(db_session, wrong, unit=f"U-B{n}") for n in range(3)]
        requested = [wos[2].id, wos[0].id, wos[2].id, wos[1].id]  # out of id order, one duplicate
        before_audit = _audit_count(db_session)
        resp = client.post(
            BULK_URL,
            headers=user_headers(manager),
            json={"work_order_ids": requested, "new_part_id": right.id, "reason": REASON},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        expected_order = [wos[2].id, wos[0].id, wos[1].id]
        assert [r["work_order_id"] for r in body["results"]] == expected_order
        assert body["dry_run"] is False
        assert (body["eligible_count"], body["blocked_count"], body["changed_count"]) == (3, 0, 3)
        assert all(r["changed"] and r["eligible"] and r["blockers"] == [] for r in body["results"])
        assert [(r["old_part_id"], r["old_part_number"]) for r in body["results"]] == [
            (wrong.id, wrong.part_number)
        ] * 3

        batch_ids = set()
        for index, work_order_id in enumerate(expected_order):
            stored = fresh(db_session, WorkOrder, work_order_id)
            assert stored.part_id == right.id and stored.bom_id == bom.id
            rows = _part_change_rows(db_session, work_order_id)
            assert len(rows) == 1
            extra = rows[0].extra_data
            assert extra["batch_size"] == 3 and extra["batch_index"] == index
            batch_ids.add(extra["batch_id"])
        assert len(batch_ids) == 1
        assert _audit_count(db_session) == before_audit + 3

    def test_dry_run_writes_nothing_at_all(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)], status=WorkOrderStatus.RELEASED)
        before = _header_snapshot(db_session, wo.id)
        before_ops = _op_snapshot(db_session, wo.id)
        before_audit = _audit_count(db_session)
        before_events = db_session.query(OperationalEvent).count()

        resp = _dry(client, manager, [wo.id], right.id, rebuild_operations=True)
        assert resp.status_code == 200, resp.text
        row = resp.json()["results"][0]
        assert row["eligible"] is True and row["changed"] is False
        assert resp.json()["changed_count"] == 0

        _assert_unchanged(db_session, wo, wrong.id, before, before_ops)
        assert _audit_count(db_session) == before_audit
        db_session.expire_all()
        assert db_session.query(OperationalEvent).count() == before_events

    def test_bulk_rows_for_missing_foreign_and_deleted_work_orders(self, client, db_session, manager, setup):
        _, wrong, right, _ = setup
        live = _draft(db_session, wrong, unit="U-LIVE")
        deleted = _draft(db_session, wrong, unit="U-DEL")
        deleted.is_deleted = True
        deleted.deleted_at = datetime.utcnow()
        db_session.commit()
        foreign = _draft(db_session, make_part(db_session, company_id=COMPANY_B), company_id=COMPANY_B)
        resp = _dry(client, manager, [live.id, deleted.id, foreign.id, 98765432], right.id)
        assert resp.status_code == 200, resp.text
        rows = {r["work_order_id"]: r for r in resp.json()["results"]}
        assert rows[live.id]["eligible"] is True
        for missing in (deleted.id, foreign.id, 98765432):
            assert rows[missing]["blockers"] == ["Work order not found"]
            assert rows[missing]["work_order_number"] is None
            assert rows[missing]["old_part_id"] is None and rows[missing]["old_part_number"] is None
        # The foreign row's identity never leaks.
        assert foreign.work_order_number not in resp.text

    def test_single_on_a_deleted_work_order_is_404(self, client, db_session, manager, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        wo.is_deleted = True
        db_session.commit()
        resp = _single(client, manager, wo, right.id)
        assert resp.status_code == 404 and resp.json()["detail"] == "Work order not found"
        assert fresh(db_session, WorkOrder, wo.id).part_id == wrong.id

    def test_bulk_all_or_nothing_writes_no_audit_and_changes_nothing(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        good = [_draft(db_session, wrong, unit=f"U-G{n}") for n in range(2)]
        held = _draft(db_session, wrong, unit="U-HELD", status=WorkOrderStatus.ON_HOLD)
        before = {wo.id: _header_snapshot(db_session, wo.id) for wo in (*good, held)}
        before_audit = _audit_count(db_session)
        resp = client.post(
            BULK_URL,
            headers=user_headers(manager),
            json={"work_order_ids": [good[0].id, held.id, good[1].id], "new_part_id": right.id, "reason": REASON},
        )
        assert resp.status_code == 409, resp.text
        detail = resp.json()["detail"]
        assert detail["message"] == "No work orders were changed: 1 of 3 are not eligible"
        assert [r["work_order_id"] for r in detail["results"]] == [good[0].id, held.id, good[1].id]
        assert [r["eligible"] for r in detail["results"]] == [True, False, True]
        assert not any(r["changed"] for r in detail["results"])
        for work_order_id, snapshot in before.items():
            assert _header_snapshot(db_session, work_order_id) == snapshot
        assert _audit_count(db_session) == before_audit


# --------------------------------------------------------------------------- eligibility


class TestEligibilityRefusals:
    @pytest.mark.parametrize(
        "status",
        [
            WorkOrderStatus.IN_PROGRESS,
            WorkOrderStatus.ON_HOLD,
            WorkOrderStatus.COMPLETE,
            WorkOrderStatus.CLOSED,
            WorkOrderStatus.CANCELLED,
        ],
    )
    def test_only_draft_or_released(self, client, db_session, manager, setup, status):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong, status=status)
        before = _header_snapshot(db_session, wo.id)
        blockers = _blockers_for(client, db_session, manager, wo, right.id)
        assert blockers == [
            f"Only a draft or released work order can change part; this one is {status.value}."
        ], blockers
        assert _header_snapshot(db_session, wo.id) == before

    @pytest.mark.parametrize("status", [WorkOrderStatus.DRAFT, WorkOrderStatus.RELEASED])
    def test_draft_and_released_are_eligible(self, client, db_session, manager, setup, status):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong, status=status)
        assert _single(client, manager, wo, right.id).status_code == 200

    @pytest.mark.parametrize(
        "fields",
        [
            {"status": OperationStatus.IN_PROGRESS},
            {"status": OperationStatus.COMPLETE},
            {"quantity_complete": 1.0},
            {"quantity_scrapped": 1.0},
            {"actual_start": datetime(2026, 12, 1, 8, 0)},
        ],
        ids=["in_progress", "complete", "good", "scrap", "actual_start"],
    )
    def test_a_step_with_recorded_work_blocks(self, client, db_session, manager, setup, fields):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center), (20, work_center)], status=WorkOrderStatus.RELEASED)
        op = _ops(db_session, wo.id)[1]
        for name, value in fields.items():
            setattr(op, name, value)
        db_session.commit()
        before = _header_snapshot(db_session, wo.id)
        blockers = _blockers_for(client, db_session, manager, wo, right.id)
        assert any("Work has been recorded on 1 of its steps" in b for b in blockers), blockers
        assert _header_snapshot(db_session, wo.id) == before

    def test_labor_on_a_step_blocks(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)], status=WorkOrderStatus.RELEASED)
        add_entry(db_session, make_user(db_session), _ops(db_session, wo.id)[0])
        blockers = _blockers_for(client, db_session, manager, wo, right.id)
        assert any("Work has been recorded" in b for b in blockers), blockers

    def test_labor_on_the_work_order_itself_blocks(self, client, db_session, manager, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong, status=WorkOrderStatus.RELEASED)
        operator = make_user(db_session)
        db_session.add(
            TimeEntry(
                user_id=operator.id,
                work_order_id=wo.id,
                operation_id=None,
                entry_type=TimeEntryType.RUN,
                clock_in=datetime(2026, 12, 1, 8, 0),
                clock_out=datetime(2026, 12, 1, 9, 0),
                duration_hours=1.0,
                company_id=COMPANY_A,
            )
        )
        db_session.commit()
        assert _blockers_for(client, db_session, manager, wo, right.id) == [
            "Labor has been recorded on this work order."
        ]

    @pytest.mark.parametrize("field", ["quantity_complete", "quantity_scrapped"])
    def test_header_quantities_block(self, client, db_session, manager, setup, field):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong, status=WorkOrderStatus.RELEASED)
        setattr(wo, field, 1.0)
        db_session.commit()
        assert _blockers_for(client, db_session, manager, wo, right.id) == [
            "The work order already reports completed or scrapped quantity."
        ]

    @pytest.mark.parametrize(
        "reference_type",
        ["work_order", "work_order_backflush", "work_order_operation", "work_order_receipt_correction"],
    )
    def test_any_ledger_shape_blocks(self, client, db_session, manager, setup, reference_type):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)], status=WorkOrderStatus.RELEASED)
        reference_id = _ops(db_session, wo.id)[0].id if reference_type == "work_order_operation" else wo.id
        _ledger_row(db_session, wo, reference_type=reference_type, reference_id=reference_id, user=manager)
        assert _blockers_for(client, db_session, manager, wo, right.id) == [
            "Material has moved on the inventory ledger for this work order."
        ]

    def test_another_work_orders_ledger_row_does_not_block(self, client, db_session, manager, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong, unit="U-MINE")
        other = _draft(db_session, wrong, unit="U-OTHER")
        _ledger_row(db_session, other, reference_type="work_order", reference_id=other.id, user=manager)
        assert _single(client, manager, wo, right.id).status_code == 200

    def test_a_live_material_tie_blocks_and_a_cancelled_one_does_not(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)])
        tie_material(db_session, wo, _ops(db_session, wo.id)[0])
        blockers = _blockers_for(client, db_session, manager, wo, right.id)
        assert blockers == [
            "Material is tied to this work order (1 tie(s), with any lot pins and reservations): cancel the ties "
            "first."
        ]
        tie = db_session.query(WorkOrderMaterialAllocation).filter_by(work_order_id=wo.id).one()
        tie.status = AllocationStatus.CANCELLED
        db_session.commit()
        # A cancelled tie is a record of the step: it still refuses a REBUILD ...
        rebuild = _blockers_for(client, db_session, manager, wo, right.id, rebuild_operations=True)
        assert any("material ties (cancelled ones included)" in b for b in rebuild), rebuild
        # ... but not a plain part change.
        assert _single(client, manager, fresh(db_session, WorkOrder, wo.id), right.id).status_code == 200

    def test_a_laser_work_order_is_refused(self, client, db_session, manager, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong, status=WorkOrderStatus.RELEASED)
        wo.work_order_type = WorkOrderType.LASER_CUTTING.value
        db_session.commit()
        assert _blockers_for(client, db_session, manager, wo, right.id) == [
            "Laser nest work orders build nests, not a part; their part cannot be changed."
        ]

    def test_a_live_laser_child_blocks_and_a_deleted_one_does_not(self, client, db_session, manager, setup):
        _, wrong, right, _ = setup
        parent = _draft(db_session, wrong, unit="U-PARENT")
        child = WorkOrder(
            work_order_number=f"WO-CP-LASER-{parent.id}",
            part_id=None,
            quantity_ordered=1,
            status=WorkOrderStatus.RELEASED,
            work_order_type=WorkOrderType.LASER_CUTTING.value,
            parent_work_order_id=parent.id,
            company_id=COMPANY_A,
        )
        db_session.add(child)
        db_session.commit()
        assert _blockers_for(client, db_session, manager, parent, right.id) == [
            "A laser nest work order is attached to this job; its nests were cut for the current part."
        ]
        child.is_deleted = True
        db_session.commit()
        assert _single(client, manager, fresh(db_session, WorkOrder, parent.id), right.id).status_code == 200

    def test_the_same_part_is_a_bulk_row_blocker_and_a_single_409(self, client, db_session, manager, setup):
        _, wrong, _, _ = setup
        wo = _draft(db_session, wrong)
        dry = _dry(client, manager, [wo.id], wrong.id)
        assert dry.status_code == 200
        assert dry.json()["results"][0]["blockers"] == [service.SAME_PART]
        single = _single(client, manager, wo, wrong.id)
        assert single.status_code == 409 and single.json()["detail"] == service.SAME_PART

    def test_a_part_change_log_reference_blocks(self, client, db_session, manager, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        db_session.add(
            PartChangeEntry(
                company_id=COMPANY_A,
                part_id=wrong.id,
                part_revision="A",
                kind="engineering_change",
                status="recorded",
                description="Fictitious change verified on this job.",
                legacy_initials="tst",
                occurred_on=date(2026, 12, 10),
                work_order_id=wo.id,
            )
        )
        db_session.commit()
        assert _blockers_for(client, db_session, manager, wo, right.id) == [
            "The part change log records a change made or verified on this work order for its current part."
        ]

    def test_every_failed_rule_is_reported(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)], status=WorkOrderStatus.ON_HOLD)
        wo.quantity_complete = 1.0
        db_session.commit()
        tie_material(db_session, wo, _ops(db_session, wo.id)[0])
        blockers = _blockers_for(client, db_session, manager, wo, right.id)
        assert len(blockers) == 3, blockers
        assert blockers[0].startswith("Only a draft or released work order")
        assert blockers[1] == "The work order already reports completed or scrapped quantity."
        assert blockers[2].startswith("Material is tied to this work order")

    def test_another_companys_work_order_is_404_on_the_single_verb(self, client, db_session, manager, setup):
        _, _, right, _ = setup
        foreign = _draft(db_session, make_part(db_session, company_id=COMPANY_B), company_id=COMPANY_B)
        before = _header_snapshot(db_session, foreign.id)
        resp = _single(client, manager, foreign, right.id)
        assert resp.status_code == 404 and resp.json()["detail"] == "Work order not found"
        assert _header_snapshot(db_session, foreign.id) == before


# --------------------------------------------------------------------------- target part


class TestTargetPart:
    def _wo(self, db_session, setup):
        _, wrong, _, _ = setup
        return _draft(db_session, wrong)

    def test_another_companys_part_is_404_on_both_verbs(self, client, db_session, manager, setup):
        wo = self._wo(db_session, setup)
        foreign = make_part(db_session, company_id=COMPANY_B)
        assert _single(client, manager, wo, foreign.id).json()["detail"] == "Part not found"
        dry = _dry(client, manager, [wo.id], foreign.id)
        assert dry.status_code == 404 and dry.json()["detail"] == "Part not found"

    def test_a_deleted_part_is_404(self, client, db_session, manager, setup):
        wo = self._wo(db_session, setup)
        target = make_part(db_session)
        target.is_deleted = True
        db_session.commit()
        resp = _single(client, manager, wo, target.id)
        assert resp.status_code == 404 and resp.json()["detail"] == "Part not found"
        assert _dry(client, manager, [wo.id], target.id).status_code == 404

    def test_an_inactive_part_is_409(self, client, db_session, manager, setup):
        wo = self._wo(db_session, setup)
        target = make_part(db_session)
        target.is_active = False
        db_session.commit()
        resp = _single(client, manager, wo, target.id)
        assert resp.status_code == 409 and resp.json()["detail"] == service.TARGET_INACTIVE
        dry = _dry(client, manager, [wo.id], target.id)
        assert dry.status_code == 409 and dry.json()["detail"] == service.TARGET_INACTIVE

    @pytest.mark.parametrize("part_type", ["purchased", "raw_material"])
    def test_a_bought_part_is_409(self, client, db_session, manager, setup, part_type):
        wo = self._wo(db_session, setup)
        target = make_part(db_session, part_type=part_type)
        resp = _single(client, manager, wo, target.id)
        assert resp.status_code == 409
        assert resp.json()["detail"] == service.TARGET_WRONG_TYPE.format(part_type=part_type)
        assert _dry(client, manager, [wo.id], target.id).status_code == 409
        assert fresh(db_session, WorkOrder, wo.id).part_id == setup[1].id

    def test_uom_and_customer_warnings(self, client, db_session, manager, setup):
        _, wrong, _, _ = setup
        wrong.customer_name = "Acme Fixture Co"
        target = make_part(db_session)
        target.unit_of_measure = "feet"
        target.customer_name = "Globex Brackets"
        db_session.commit()
        wo = _draft(db_session, wrong)
        dry = _dry(client, manager, [wo.id], target.id)
        assert dry.status_code == 200, dry.text
        body = dry.json()
        assert [w["code"] for w in body["warnings"]] == ["no_active_bom"]
        assert [w["code"] for w in body["results"][0]["warnings"]] == ["uom_differs", "customer_differs"]
        assert body["results"][0]["eligible"] is True  # warnings never block

        single = _single(client, manager, wo, target.id)
        assert single.status_code == 200, single.text
        assert [w["code"] for w in single.json()["warnings"]] == ["uom_differs", "customer_differs", "no_active_bom"]
        recorded = _part_change_rows(db_session, wo.id)[0].extra_data["warnings"]
        assert [w["code"] for w in recorded] == ["uom_differs", "customer_differs", "no_active_bom"]

    def test_same_customer_and_unit_raise_no_pair_warning(self, client, db_session, manager, setup):
        _, wrong, right, _ = setup
        wrong.customer_name = "Acme Fixture Co"
        right.customer_name = "  acme fixture co "
        db_session.commit()
        wo = _draft(db_session, wrong)
        dry = _dry(client, manager, [wo.id], right.id)
        assert dry.json()["results"][0]["warnings"] == []
        assert dry.json()["warnings"] == []


# --------------------------------------------------------------------------- version


class TestVersion:
    def test_stale_version_changes_nothing_and_writes_no_audit(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)])
        stale = wo.version
        wo.notes = "edited by someone else"
        db_session.commit()
        before = _header_snapshot(db_session, wo.id)
        before_ops = _op_snapshot(db_session, wo.id)
        resp = client.post(
            single_url(wo.id),
            headers=user_headers(manager),
            json={"version": stale, "new_part_id": right.id, "reason": REASON, "rebuild_operations": True},
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == service.WORK_ORDER_VERSION_CONFLICT
        _assert_unchanged(db_session, wo, wrong.id, before, before_ops)


# --------------------------------------------------------------------------- BOM re-pin


class TestBomRepin:
    def test_bom_id_moves_to_the_new_parts_active_bom_ignoring_inactive_ones(self, client, db_session, manager, setup):
        _, wrong, right, bom = setup
        db_session.add(BOM(part_id=right.id, revision="Z", is_active=False, company_id=COMPANY_A))
        db_session.commit()
        wo = _draft(db_session, wrong)
        resp = _single(client, manager, wo, right.id)
        assert resp.status_code == 200
        assert resp.json()["new_bom_id"] == bom.id
        assert fresh(db_session, WorkOrder, wo.id).bom_id == bom.id

    def test_bom_id_becomes_null_when_the_new_part_has_none(self, client, db_session, manager, setup):
        _, _, right, bom = setup
        wo = _draft(db_session, right)
        wo.bom_id = bom.id
        db_session.commit()
        bare = make_part(db_session)
        resp = _single(client, manager, fresh(db_session, WorkOrder, wo.id), bare.id)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["old_bom_id"] == bom.id and body["new_bom_id"] is None
        assert [w["code"] for w in body["warnings"]] == ["no_active_bom"]
        assert fresh(db_session, WorkOrder, wo.id).bom_id is None
        row = _part_change_rows(db_session, wo.id)[0]
        assert row.old_values["bom_id"] == bom.id and row.new_values["bom_id"] is None

    def test_component_quantities_are_re_derived_from_the_new_bom(self, client, db_session, manager, setup):
        work_center, wrong, right, bom = setup
        sub_line = db_session.query(BOMItem).filter_by(bom_id=bom.id).one()
        wo = _draft(db_session, wrong, ops=[(10, work_center)])
        op = _ops(db_session, wo.id)[0]
        op.component_part_id = sub_line.component_part_id
        op.component_quantity = 99.0
        db_session.commit()
        resp = _single(client, manager, fresh(db_session, WorkOrder, wo.id), right.id)
        assert resp.status_code == 200, resp.text
        stored = _ops(db_session, wo.id)[0]
        # 2 sub-assemblies per assembly x 2 ordered.
        assert stored.component_quantity == pytest.approx(4.0)


# --------------------------------------------------------------------------- rebuild


class TestRebuild:
    def test_nothing_to_rebuild_from_is_409_and_changes_nothing(self, client, db_session, manager, setup):
        work_center, wrong, _, _ = setup
        bare = make_part(db_session)
        wo = _draft(db_session, wrong, ops=[(10, work_center)])
        before = _header_snapshot(db_session, wo.id)
        before_ops = _op_snapshot(db_session, wo.id)
        resp = _single(client, manager, wo, bare.id, rebuild_operations=True)
        assert resp.status_code == 409 and resp.json()["detail"] == service.NO_ROUTING_TO_REBUILD
        dry = _dry(client, manager, [wo.id], bare.id, rebuild_operations=True)
        assert dry.status_code == 409 and dry.json()["detail"] == service.NO_ROUTING_TO_REBUILD
        _assert_unchanged(db_session, wo, wrong.id, before, before_ops)

    def test_a_draft_routing_is_not_something_to_rebuild_from(self, client, db_session, manager, setup):
        work_center, wrong, _, _ = setup
        target = make_part(db_session)
        routing = Routing(part_id=target.id, status="draft", is_active=True, company_id=COMPANY_A)
        db_session.add(routing)
        db_session.flush()
        db_session.add(
            RoutingOperation(
                routing_id=routing.id,
                sequence=10,
                operation_number="10",
                name="Cut",
                work_center_id=work_center.id,
                is_active=True,
                company_id=COMPANY_A,
            )
        )
        db_session.commit()
        wo = _draft(db_session, wrong)
        resp = _single(client, manager, wo, target.id, rebuild_operations=True)
        assert resp.status_code == 409 and resp.json()["detail"] == service.NO_ROUTING_TO_REBUILD

    def test_rebuild_audit_carries_the_operation_lists(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center), (20, work_center)])
        old_ids = [op.id for op in _ops(db_session, wo.id)]
        resp = _single(client, manager, wo, right.id, rebuild_operations=True)
        assert resp.status_code == 200, resp.text
        new_ops = _ops(db_session, wo.id)
        assert [op.name for op in new_ops] == ["Assemble 10", "Assemble 20"]
        # (SQLite reuses freed ids, so the old steps are identified by name, not id.)
        assert len(new_ops) == 2
        extra = _part_change_rows(db_session, wo.id)[0].extra_data
        assert extra["rebuild_operations"] is True
        assert [o["id"] for o in extra["operations_before"]] == old_ids
        assert [o["name"] for o in extra["operations_before"]] == ["Old step 10", "Old step 20"]
        assert [o["id"] for o in extra["operations_after"]] == [op.id for op in new_ops]
        assert extra["promoted_operation_ids"] == []  # a draft never promotes

    def test_no_rebuild_audit_has_no_operation_lists(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)])
        assert _single(client, manager, wo, right.id).status_code == 200
        extra = _part_change_rows(db_session, wo.id)[0].extra_data
        assert extra["rebuild_operations"] is False
        assert "operations_before" not in extra and "operations_after" not in extra

    def test_released_parallel_job_promotes_every_step(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)], status=WorkOrderStatus.RELEASED)
        wo.sequential_operations = False
        db_session.commit()
        resp = _single(client, manager, fresh(db_session, WorkOrder, wo.id), right.id, rebuild_operations=True)
        assert resp.status_code == 200, resp.text
        ops = _ops(db_session, wo.id)
        assert [op.status for op in ops] == [OperationStatus.SKIPPED, OperationStatus.READY, OperationStatus.READY]
        extra = _part_change_rows(db_session, wo.id)[0].extra_data
        assert sorted(extra["promoted_operation_ids"]) == sorted(op.id for op in ops[1:])
        # The promotion emits the floor's operation_ready events, like every other seam (the old,
        # skipped step was PENDING and never had one).
        events = (
            db_session.query(OperationalEvent)
            .filter(OperationalEvent.event_type == "operation_ready", OperationalEvent.work_order_id == wo.id)
            .count()
        )
        assert events == 2

    @pytest.mark.parametrize(
        "kind",
        ["time_entry_on_other_job", "blocker"],
    )
    def test_rebuild_blockers_name_the_referring_record(self, client, db_session, manager, setup, kind):
        from app.models.work_order_blocker import WorkOrderBlocker

        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)])
        op = _ops(db_session, wo.id)[0]
        if kind == "blocker":
            fields = {
                "company_id": COMPANY_A,
                "work_order_id": wo.id,
                "operation_id": op.id,
                "title": "Waiting on fictitious sheet stock",
                "status": "resolved",
            }
            db_session.add(WorkOrderBlocker(**fields))
            db_session.commit()
            expected = "blockers (open or resolved)"
        else:
            # Labor on the step is ALSO eligibility rule 4; the rebuild probe names it too.
            add_entry(db_session, make_user(db_session), op)
            expected = "labor entries"
        blockers = _blockers_for(client, db_session, manager, wo, right.id, rebuild_operations=True)
        assert any(expected in b for b in blockers), blockers


# --------------------------------------------------------------------------- released rebuild


class TestReleasedRebuild:
    """Owner decision 2026-12-14: a released job's old steps are skipped with the reason, never deleted."""

    def test_old_steps_are_skipped_never_deleted_and_the_new_ones_come_after(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(
            db_session,
            wrong,
            ops=[(10, work_center), (20, work_center), (30, work_center)],
            status=WorkOrderStatus.RELEASED,
        )
        op10, op20, op30 = _ops(db_session, wo.id)
        op10.status = OperationStatus.READY
        op20.status = OperationStatus.SKIPPED
        op20.skip_reason = "Skipped earlier for another reason"
        db_session.commit()
        old_ids = [op10.id, op20.id, op30.id]

        resp = _single(client, manager, fresh(db_session, WorkOrder, wo.id), right.id, rebuild_operations=True)
        assert resp.status_code == 200, resp.text

        ops = _ops(db_session, wo.id)
        assert [op.id for op in ops[:3]] == old_ids  # nothing deleted
        assert [(op.sequence, op.status) for op in ops] == [
            (10, OperationStatus.SKIPPED),
            (20, OperationStatus.SKIPPED),
            (30, OperationStatus.SKIPPED),
            (40, OperationStatus.READY),
            (50, OperationStatus.PENDING),
        ]
        assert [op.name for op in ops[3:]] == ["Assemble 10", "Assemble 20"]
        assert (ops[0].skip_reason, ops[0].skipped_by) == (REASON, manager.id)
        assert (ops[2].skip_reason, ops[2].skipped_by) == (REASON, manager.id)
        assert ops[1].skip_reason == "Skipped earlier for another reason"  # an earlier skip is left alone

        extra = _part_change_rows(db_session, wo.id)[0].extra_data
        assert extra["old_operations"] == "skipped"
        assert extra["skipped_operation_ids"] == [op10.id, op30.id]
        assert [o["id"] for o in extra["operations_before"]] == old_ids
        assert [o["id"] for o in extra["operations_after"]] == [op.id for op in ops]
        assert extra["promoted_operation_ids"] == [ops[3].id]
        assert extra["estimates_not_rederived"]["job_cost_records"] == 0
        assert set(extra["linked_records_unchanged"]) == {
            "mrp_supply_links",
            "mrp_actions",
            "quotes",
            "quote_lines",
            "documents",
        }
        # The step summary is wide enough to tell what the traveler said.
        assert {"setup_instructions", "run_time_hours", "requires_inspection", "process_sheet_sources"} <= set(
            extra["operations_before"][0]
        )

    def test_a_draft_rebuild_records_deleted_and_no_estimate_note(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)])
        assert _single(client, manager, wo, right.id, rebuild_operations=True).status_code == 200
        extra = _part_change_rows(db_session, wo.id)[0].extra_data
        assert extra["old_operations"] == "deleted" and extra["skipped_operation_ids"] == []
        assert "estimates_not_rederived" not in extra

    def test_a_held_step_blocks_a_released_rebuild_only(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)], status=WorkOrderStatus.RELEASED)
        op = _ops(db_session, wo.id)[0]
        op.status = OperationStatus.ON_HOLD
        db_session.commit()
        blockers = _blockers_for(client, db_session, manager, wo, right.id, rebuild_operations=True)
        assert any("only a step that has not started can be skipped" in b for b in blockers), blockers
        dry = _dry(client, manager, [wo.id], right.id)
        assert dry.json()["results"][0]["eligible"] is True

    @pytest.mark.parametrize("status", [WorkOrderStatus.DRAFT, WorkOrderStatus.RELEASED])
    def test_the_apply_backstop_refuses_a_rebuild_that_creates_no_step_and_changes_nothing(
        self, client, db_session, manager, setup, monkeypatch, status
    ):
        """``assert_rebuild_possible`` refuses this before any mutation; the apply-time check is the backstop.

        ``apply_part_change`` raises without rolling back itself -- the route does, so nothing it
        flushed (a draft's deleted steps, a released job's skips) survives.
        """
        import app.api.endpoints.work_orders as work_orders_router

        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)], status=status)
        other = _draft(db_session, wrong, ops=[(10, work_center)], status=status, unit="U-002")
        before = _header_snapshot(db_session, wo.id)
        before_ops = _op_snapshot(db_session, wo.id)
        other_before_ops = _op_snapshot(db_session, other.id)
        monkeypatch.setattr(work_orders_router, "create_routing_operations_for_work_order", lambda *a, **k: [])

        resp = _single(client, manager, wo, right.id, rebuild_operations=True)
        assert resp.status_code == 409, resp.text
        assert resp.json()["detail"] == service.REBUILD_NO_STEPS.format(work_order=wo.work_order_number)
        _assert_unchanged(db_session, wo, wrong.id, before, before_ops)

        bulk = client.post(
            BULK_URL,
            headers=user_headers(manager),
            json={
                "work_order_ids": [other.id, wo.id],
                "new_part_id": right.id,
                "reason": REASON,
                "rebuild_operations": True,
            },
        )
        assert bulk.status_code == 409, bulk.text
        _assert_unchanged(db_session, wo, wrong.id, before, before_ops)
        assert fresh(db_session, WorkOrder, other.id).part_id == wrong.id
        assert _op_snapshot(db_session, other.id) == other_before_ops

    def test_skipped_old_steps_keep_their_component_part_and_quantity(self, client, db_session, manager, setup):
        """The component reconcile passes SKIPPED steps by: no new BOM rewrites or re-infers them."""
        work_center, wrong, right, bom = setup
        sub_line = db_session.query(BOMItem).filter_by(bom_id=bom.id).one()
        sub = fresh(db_session, type(right), sub_line.component_part_id)
        wo = _draft(
            db_session,
            wrong,
            ops=[(10, work_center), (20, work_center)],
            status=WorkOrderStatus.RELEASED,
        )
        op10, op20 = _ops(db_session, wo.id)
        # Not started: the rebuild skips it. Its stored figures are what it was planned for.
        op10.component_part_id = sub.id
        op10.component_quantity = 99.0
        # Skipped earlier, with a name the reconcile would otherwise infer a component from.
        op20.status = OperationStatus.SKIPPED
        op20.name = f"{sub.part_number} - Old weld"
        op20.component_part_id = None
        op20.component_quantity = 7.0
        db_session.commit()

        resp = _single(client, manager, fresh(db_session, WorkOrder, wo.id), right.id, rebuild_operations=True)
        assert resp.status_code == 200, resp.text

        by_id = {op.id: op for op in _ops(db_session, wo.id)}
        assert by_id[op10.id].status == OperationStatus.SKIPPED
        assert (by_id[op10.id].component_part_id, by_id[op10.id].component_quantity) == (sub.id, 99.0)
        assert (by_id[op20.id].component_part_id, by_id[op20.id].component_quantity) == (None, 7.0)

    def test_a_skipped_step_keeps_its_figures_on_a_change_without_a_rebuild(self, client, db_session, manager, setup):
        work_center, wrong, right, bom = setup
        sub_line = db_session.query(BOMItem).filter_by(bom_id=bom.id).one()
        wo = _draft(db_session, wrong, ops=[(10, work_center), (20, work_center)], status=WorkOrderStatus.RELEASED)
        op10, op20 = _ops(db_session, wo.id)
        for op in (op10, op20):
            op.component_part_id = sub_line.component_part_id
            op.component_quantity = 99.0
        op20.status = OperationStatus.SKIPPED
        db_session.commit()

        resp = _single(client, manager, fresh(db_session, WorkOrder, wo.id), right.id)
        assert resp.status_code == 200, resp.text
        by_id = {op.id: op for op in _ops(db_session, wo.id)}
        assert by_id[op10.id].component_quantity == pytest.approx(4.0)  # live step re-derived
        assert by_id[op20.id].component_quantity == 99.0  # skipped step left alone


class TestRebuildPossible:
    """``assert_rebuild_possible`` counts the ACTIVE operations the rebuild would copy and the sheets they use."""

    @staticmethod
    def _released_routing(db: Session, part, work_center, *, active: bool, process_sheet_id=None) -> Routing:
        routing = Routing(part_id=part.id, status="released", is_active=True, company_id=COMPANY_A)
        db.add(routing)
        db.flush()
        for sequence in (10, 20):
            db.add(
                RoutingOperation(
                    routing_id=routing.id,
                    sequence=sequence,
                    operation_number=str(sequence),
                    name=f"Step {sequence}",
                    work_center_id=work_center.id,
                    is_active=active,
                    process_sheet_id=process_sheet_id,
                    company_id=COMPANY_A,
                )
            )
        db.commit()
        return routing

    def _assert_refused_everywhere(self, client, db_session, manager, wrong, work_center, target_id, detail):
        draft = _draft(db_session, wrong, ops=[(10, work_center)])
        released = _draft(db_session, wrong, ops=[(10, work_center)], status=WorkOrderStatus.RELEASED, unit="U-002")
        snapshots = {
            wo.id: (_header_snapshot(db_session, wo.id), _op_snapshot(db_session, wo.id)) for wo in (draft, released)
        }
        audit_before = _audit_count(db_session)
        for wo in (draft, released):
            resp = _single(client, manager, fresh(db_session, WorkOrder, wo.id), target_id, rebuild_operations=True)
            assert resp.status_code == 409, resp.text
            assert resp.json()["detail"] == detail
        dry = _dry(client, manager, [draft.id, released.id], target_id, rebuild_operations=True)
        assert dry.status_code == 409 and dry.json()["detail"] == detail
        bulk = client.post(
            BULK_URL,
            headers=user_headers(manager),
            json={
                "work_order_ids": [draft.id, released.id],
                "new_part_id": target_id,
                "reason": REASON,
                "rebuild_operations": True,
            },
        )
        assert bulk.status_code == 409 and bulk.json()["detail"] == detail
        for wo in (draft, released):
            header, ops = snapshots[wo.id]
            _assert_unchanged(db_session, wo, wrong.id, header, ops)
        assert _audit_count(db_session) == audit_before

    def test_a_routing_with_only_inactive_operations_is_409_for_draft_and_released(
        self, client, db_session, manager, setup
    ):
        work_center, wrong, _, _ = setup
        target = make_part(db_session)
        self._released_routing(db_session, target, work_center, active=False)
        self._assert_refused_everywhere(
            client, db_session, manager, wrong, work_center, target.id, service.NO_ROUTING_TO_REBUILD
        )

    def test_an_assembly_whose_component_and_own_routings_are_all_inactive_is_409(
        self, client, db_session, manager, setup
    ):
        work_center, wrong, right, bom = setup
        # Own routing: every operation inactive.
        db_session.query(RoutingOperation).filter(
            RoutingOperation.routing_id.in_(db_session.query(Routing.id).filter(Routing.part_id == right.id))
        ).update({RoutingOperation.is_active: False}, synchronize_session=False)
        # The BOM component has a released routing too, also with no active operation.
        sub_line = db_session.query(BOMItem).filter_by(bom_id=bom.id).one()
        sub = fresh(db_session, type(right), sub_line.component_part_id)
        db_session.commit()
        self._released_routing(db_session, sub, work_center, active=False)
        self._assert_refused_everywhere(
            client, db_session, manager, wrong, work_center, right.id, service.NO_ROUTING_TO_REBUILD
        )

    def test_an_active_component_routing_is_enough_for_an_assembly(self, client, db_session, manager, setup):
        work_center, wrong, right, bom = setup
        db_session.query(RoutingOperation).filter(
            RoutingOperation.routing_id.in_(db_session.query(Routing.id).filter(Routing.part_id == right.id))
        ).update({RoutingOperation.is_active: False}, synchronize_session=False)
        sub_line = db_session.query(BOMItem).filter_by(bom_id=bom.id).one()
        sub = fresh(db_session, type(right), sub_line.component_part_id)
        db_session.commit()
        self._released_routing(db_session, sub, work_center, active=True)
        wo = _draft(db_session, wrong, ops=[(10, work_center)])
        resp = _single(client, manager, wo, right.id, rebuild_operations=True)
        assert resp.status_code == 200, resp.text
        assert [op.name for op in _ops(db_session, wo.id)] == [
            f"{sub.part_number} - Step 10",
            f"{sub.part_number} - Step 20",
        ]

    def test_a_process_sheet_with_no_released_revision_is_refused_before_any_change(
        self, client, db_session, manager, setup
    ):
        from app.models.process_sheet import ProcessSheet

        work_center, wrong, _, _ = setup
        sheet = ProcessSheet(
            sheet_number="PS-CP-000901",
            title="Fictitious traveler",
            revision="A",
            status="draft",
            is_active=True,
            company_id=COMPANY_A,
        )
        db_session.add(sheet)
        db_session.commit()
        target = make_part(db_session)
        self._released_routing(db_session, target, work_center, active=True, process_sheet_id=sheet.id)
        detail = service.REBUILD_SHEET_UNAVAILABLE.format(operation="10", sheet_number="PS-CP-000901")
        self._assert_refused_everywhere(client, db_session, manager, wrong, work_center, target.id, detail)

        # Without a rebuild the routing (and its sheet) are never read: the change itself goes through.
        wo = _draft(db_session, wrong, unit="U-003")
        assert _single(client, manager, wo, target.id).status_code == 200


# --------------------------------------------------------------------------- quality and shipping records


def _record(db: Session, kind: str, wo: WorkOrder, part, *, deleted: bool = False) -> None:
    from app.models.customer_complaint import CustomerComplaint, ReturnMaterialAuthorization
    from app.models.quality import FirstArticleInspection, NCRSource, NonConformanceReport
    from app.models.shipping import CertificateOfConformance, Shipment

    tag = f"{kind}-{wo.id}"
    if kind == "fai":
        db.add(
            FirstArticleInspection(fai_number=f"FAI-{tag}", part_id=part.id, work_order_id=wo.id, company_id=COMPANY_A)
        )
    elif kind == "ncr":
        ncr = NonConformanceReport(
            ncr_number=f"NCR-{tag}",
            source=NCRSource.IN_PROCESS,
            title="Burr on edge",
            description="Fictitious finding",
            work_order_id=wo.id,
            company_id=COMPANY_A,
        )
        if deleted:
            ncr.is_deleted = True
        db.add(ncr)
    elif kind in ("shipment", "coc"):
        shipment = Shipment(shipment_number=f"SH-{tag}", work_order_id=wo.id, company_id=COMPANY_A)
        if deleted:
            shipment.is_deleted = True
        db.add(shipment)
        db.flush()
        if kind == "coc":
            db.add(
                CertificateOfConformance(
                    coc_number=f"COC-{tag}", shipment_id=shipment.id, work_order_id=wo.id, company_id=COMPANY_A
                )
            )
    elif kind == "complaint":
        db.add(
            CustomerComplaint(
                complaint_number=f"CC-{tag}",
                customer_name="Acme Fixture Co",
                title="Wrong hole size",
                description="Fictitious complaint",
                work_order_id=wo.id,
                company_id=COMPANY_A,
            )
        )
    elif kind == "rma":
        db.add(
            ReturnMaterialAuthorization(
                rma_number=f"RMA-{tag}",
                customer_name="Acme Fixture Co",
                quantity=1,
                reason="Fictitious return",
                replacement_wo_id=wo.id,
                company_id=COMPANY_A,
            )
        )
    db.commit()


class TestRecordBlockers:
    @pytest.mark.parametrize(
        "kind, label",
        [
            ("fai", "first article inspection(s)"),
            ("ncr", "NCR(s)"),
            ("shipment", "shipment(s)"),
            ("coc", "certificate(s) of conformance"),
            ("complaint", "customer complaint(s)"),
            ("rma", "RMA(s) naming it as the replacement job"),
        ],
    )
    def test_a_quality_or_shipping_record_blocks(self, client, db_session, manager, setup, kind, label):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        _record(db_session, kind, wo, wrong)
        blockers = _blockers_for(client, db_session, manager, wo, right.id)
        assert any(b.startswith("1 " + label + " refer to this work order") for b in blockers), blockers

    @pytest.mark.parametrize("kind", ["ncr", "shipment"])
    def test_a_soft_deleted_ncr_or_shipment_does_not_block(self, client, db_session, manager, setup, kind):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        _record(db_session, kind, wo, wrong, deleted=True)
        assert _dry(client, manager, [wo.id], right.id).json()["results"][0]["eligible"] is True


# --------------------------------------------------------------------------- kept-steps warning


class TestOperationsFromPreviousPartWarning:
    @staticmethod
    def _codes(warnings) -> list[str]:
        return [w["code"] for w in warnings]

    def test_a_kept_inspection_step_warns_on_both_verbs_and_in_the_audit(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)])
        op = _ops(db_session, wo.id)[0]
        op.requires_inspection = True
        db_session.commit()
        dry = _dry(client, manager, [wo.id], right.id)
        assert "operations_from_previous_part" in self._codes(dry.json()["results"][0]["warnings"])
        # Not when the steps are rebuilt.
        rebuilt = _dry(client, manager, [wo.id], right.id, rebuild_operations=True)
        assert "operations_from_previous_part" not in self._codes(rebuilt.json()["results"][0]["warnings"])
        resp = _single(client, manager, fresh(db_session, WorkOrder, wo.id), right.id)
        assert resp.status_code == 200, resp.text
        warning = next(w for w in resp.json()["warnings"] if w["code"] == "operations_from_previous_part")
        assert "1 require an inspection set for the old part" in warning["message"]
        audited = _part_change_rows(db_session, wo.id)[0].extra_data["warnings"]
        assert "operations_from_previous_part" in self._codes(audited)

    def test_a_component_not_on_the_new_bom_warns(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        stray = make_part(db_session)
        wo = _draft(db_session, wrong, ops=[(10, work_center)])
        op = _ops(db_session, wo.id)[0]
        op.component_part_id = stray.id
        db_session.commit()
        row = _dry(client, manager, [wo.id], right.id).json()["results"][0]
        warning = next(w for w in row["warnings"] if w["code"] == "operations_from_previous_part")
        assert f"not on {right.part_number}'s BOM" in warning["message"]

    def test_components_with_no_bom_on_the_new_part_warn_that_quantities_are_stale(
        self, client, db_session, manager, setup
    ):
        work_center, wrong, _, _ = setup
        target = make_part(db_session)  # no BOM
        component = make_part(db_session)
        wo = _draft(db_session, wrong, ops=[(10, work_center)])
        op = _ops(db_session, wo.id)[0]
        op.component_part_id = component.id
        op.component_quantity = 6
        db_session.commit()
        row = _dry(client, manager, [wo.id], target.id).json()["results"][0]
        warning = next(w for w in row["warnings"] if w["code"] == "operations_from_previous_part")
        assert "has no active BOM, so their component quantities are left as they were" in warning["message"]

    def test_clean_kept_steps_raise_no_warning(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)])
        row = _dry(client, manager, [wo.id], right.id).json()["results"][0]
        assert "operations_from_previous_part" not in self._codes(row["warnings"])


# --------------------------------------------------------------------------- audit


class TestAudit:
    def test_exactly_one_audit_row_with_old_and_new_values(self, client, db_session, manager, setup):
        _, wrong, right, bom = setup
        wo = _draft(db_session, wrong)
        before_version = wo.version
        assert _single(client, manager, wo, right.id).status_code == 200
        rows = _part_change_rows(db_session, wo.id)
        assert len(rows) == 1
        row = rows[0]
        assert row.user_id == manager.id
        assert row.resource_identifier == wo.work_order_number
        assert row.old_values == {"part_id": wrong.id, "part_number": wrong.part_number, "bom_id": None}
        assert row.new_values == {"part_id": right.id, "part_number": right.part_number, "bom_id": bom.id}
        assert row.extra_data["reason"] == REASON
        assert row.extra_data["previous_version"] == before_version
        assert row.extra_data["work_order_status"] == "draft"
        assert "batch_id" not in row.extra_data
        # Every other audit row written for this WO by the request: none.
        assert len(_audit_rows(db_session, wo.id)) == 1

    def test_the_change_appears_on_the_job_timeline(self, client, db_session, manager, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        assert _single(client, manager, wo, right.id).status_code == 200
        row = _part_change_rows(db_session, wo.id)[0]
        timeline = client.get(
            f"/api/v1/work-orders/{wo.id}/timeline", headers=user_headers(manager), params={"category": "audit"}
        )
        assert timeline.status_code == 200, timeline.text
        items = [i for i in timeline.json()["items"] if i["source_label"] == f"Audit #{row.id}"]
        assert len(items) == 1
        assert items[0]["category"] == "audit"
        assert items[0]["detail"] == "Updated part id"
        assert items[0]["actor_id"] == manager.id

    def test_a_deleted_steps_audited_history_stays_on_the_timeline(self, client, db_session, manager, setup):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        added = client.post(
            f"/api/v1/work-orders/{wo.id}/operations",
            headers=user_headers(manager),
            json={"work_center_id": work_center.id, "sequence": 10, "name": "Deburr"},
        )
        assert added.status_code == 200, added.text
        old_op_id = added.json()["id"]
        # A higher id on another job, so the engine cannot hand the deleted step's id to a new one.
        _draft(db_session, wrong, ops=[(10, work_center)], unit="U-SPACER")
        created = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "work_order_operation", AuditLog.resource_id == old_op_id)
            .one()
        )

        resp = _single(client, manager, fresh(db_session, WorkOrder, wo.id), right.id, rebuild_operations=True)
        assert resp.status_code == 200, resp.text
        assert old_op_id not in [op.id for op in _ops(db_session, wo.id)]  # the step is gone

        timeline = client.get(
            f"/api/v1/work-orders/{wo.id}/timeline",
            headers=user_headers(manager),
            params={"category": "audit", "limit": 100},
        )
        assert timeline.status_code == 200, timeline.text
        labels = [i["source_label"] for i in timeline.json()["items"]]
        assert f"Audit #{created.id}" in labels

    def test_audit_failure_is_503_and_nothing_is_saved(self, client, db_session, manager, setup, monkeypatch):
        work_center, wrong, right, _ = setup
        wo = _draft(db_session, wrong, ops=[(10, work_center)])
        before = _header_snapshot(db_session, wo.id)
        before_ops = _op_snapshot(db_session, wo.id)
        before_audit = _audit_count(db_session)

        def refuse(self, *args, **kwargs):
            raise AuditWriteError("audit store down")

        monkeypatch.setattr(AuditService, "log_required", refuse)
        resp = _single(client, manager, wo, right.id, rebuild_operations=True)
        assert resp.status_code == 503, resp.text
        assert resp.json()["detail"] == service.PART_CHANGE_AUDIT_UNAVAILABLE
        _assert_unchanged(db_session, wo, wrong.id, before, before_ops)
        assert _audit_count(db_session) == before_audit

    def test_bulk_audit_failure_is_503_and_nothing_is_saved(self, client, db_session, manager, setup, monkeypatch):
        _, wrong, right, _ = setup
        wos = [_draft(db_session, wrong, unit=f"U-F{n}") for n in range(2)]
        before = {wo.id: _header_snapshot(db_session, wo.id) for wo in wos}
        calls = {"n": 0}
        real = AuditService.log_required

        def fail_second(self, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise AuditWriteError("audit store down")
            return real(self, *args, **kwargs)

        monkeypatch.setattr(AuditService, "log_required", fail_second)
        resp = client.post(
            BULK_URL,
            headers=user_headers(manager),
            json={"work_order_ids": [wo.id for wo in wos], "new_part_id": right.id, "reason": REASON},
        )
        assert resp.status_code == 503, resp.text
        assert resp.json()["detail"] == service.PART_CHANGE_AUDIT_UNAVAILABLE
        for wo in wos:
            assert _header_snapshot(db_session, wo.id) == before[wo.id]
            assert _part_change_rows(db_session, wo.id) == []


# --------------------------------------------------------------------------- roles and credentials


class TestRoles:
    @pytest.mark.parametrize(
        "role", [UserRole.SUPERVISOR, UserRole.OPERATOR, UserRole.QUALITY, UserRole.VIEWER, UserRole.SHIPPING]
    )
    def test_roles_below_manager_are_403_on_both_verbs(self, client, db_session, setup, role):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        user = make_user(db_session, role=role)
        assert _single(client, user, wo, right.id).status_code == 403
        assert _dry(client, user, [wo.id], right.id).status_code == 403
        assert fresh(db_session, WorkOrder, wo.id).part_id == wrong.id

    def test_admin_may_change(self, client, db_session, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        admin = make_user(db_session, role=UserRole.ADMIN)
        assert _single(client, admin, wo, right.id).status_code == 200

    def test_an_admins_api_token_is_refused_on_both_verbs_dry_run_included(
        self, client, db_session, admin_headers, setup
    ):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        admin = make_user(db_session, role=UserRole.ADMIN)
        headers = _token(client, admin_headers, admin)
        single = client.post(
            single_url(wo.id), headers=headers, json={"version": wo.version, "new_part_id": right.id, "reason": REASON}
        )
        assert single.status_code == 403
        bulk = client.post(
            BULK_URL,
            headers=headers,
            json={"work_order_ids": [wo.id], "new_part_id": right.id, "reason": REASON, "dry_run": True},
        )
        assert bulk.status_code == 403
        assert fresh(db_session, WorkOrder, wo.id).part_id == wrong.id
