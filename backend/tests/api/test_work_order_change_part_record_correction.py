"""The change-part record correction (``correct_recorded_work``, owner decision 2026-12-14).

A job that has already started may have its part number corrected when the floor built the right
part and only the record named the wrong one. Admin only, never with a rebuild, and every piece of
recorded work stays where it is. ``app/services/work_order_part_change_service.py``. Fictitious
names and part numbers only.
"""

from datetime import datetime

import pytest
from sqlalchemy.orm import Session

from app.models.bom import BOMItem
from app.models.inventory import InventoryTransaction, TransactionType
from app.models.production_receipt import ProductionReceipt
from app.models.time_entry import TimeEntry
from app.models.user import UserRole
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderStatus
from app.models.work_order_material import WorkOrderMaterialAllocation
from app.services import work_order_part_change_service as service
from tests.api.kiosk_test_helpers import make_user, make_work_center, user_headers
from tests.api.short_count_helpers import add_entry, fresh, make_part, tie_material
from tests.api.test_work_order_change_part import BULK_URL, _assembly_with_bom_and_routing, _draft, single_url
from tests.api.test_work_order_change_part_rules import (
    REASON,
    _audit_count,
    _header_snapshot,
    _op_snapshot,
    _ops,
    _part_change_rows,
    _record,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

FLAG = {"correct_recorded_work": True}


@pytest.fixture
def setup(db_session: Session):
    work_center = make_work_center(db_session)
    wrong = make_part(db_session)
    right, bom = _assembly_with_bom_and_routing(db_session, work_center)
    return work_center, wrong, right, bom


@pytest.fixture
def admin(db_session: Session):
    return make_user(db_session, role=UserRole.ADMIN)


@pytest.fixture
def manager(db_session: Session):
    return make_user(db_session, role=UserRole.MANAGER)


def _single(client, user, wo: WorkOrder, new_part_id: int, **extra):
    body = {"version": wo.version, "new_part_id": new_part_id, "reason": REASON, **extra}
    return client.post(single_url(wo.id), headers=user_headers(user), json=body)


def _bulk(client, user, ids, new_part_id: int, *, dry_run: bool, **extra):
    body = {"work_order_ids": ids, "new_part_id": new_part_id, "reason": REASON, "dry_run": dry_run, **extra}
    return client.post(BULK_URL, headers=user_headers(user), json=body)


def _ledger_count(db: Session, company_id: int) -> int:
    db.expire_all()
    return db.query(InventoryTransaction).filter(InventoryTransaction.company_id == company_id).count()


def _time_entries(db: Session, wo_id: int) -> list[tuple]:
    db.expire_all()
    columns = [c.key for c in TimeEntry.__table__.columns]
    rows = db.query(TimeEntry).filter(TimeEntry.work_order_id == wo_id).order_by(TimeEntry.id).all()
    return [tuple(getattr(row, name) for name in columns) for row in rows]


def _ledger_snapshot(db: Session, company_id: int) -> list[tuple]:
    db.expire_all()
    columns = [c.key for c in InventoryTransaction.__table__.columns]
    rows = (
        db.query(InventoryTransaction)
        .filter(InventoryTransaction.company_id == company_id)
        .order_by(InventoryTransaction.id)
        .all()
    )
    return [tuple(getattr(row, name) for name in columns) for row in rows]


def _started_job(db: Session, setup_tuple, user, *, unit: str = "U-RC1") -> WorkOrder:
    """An IN_PROGRESS job on the wrong part with every kind of recorded work the correction waives.

    Step 10 COMPLETE (good 2, a time entry, a consumed tie, a component ledger row, stale component
    figures); step 20 IN_PROGRESS (a time entry); step 30 PENDING and un-worked (stale component
    figures the correction re-derives). Header: 1 scrapped.
    """
    work_center, wrong, right, bom = setup_tuple
    wo = _draft(
        db,
        wrong,
        unit=unit,
        ops=[(10, work_center), (20, work_center), (30, work_center)],
        status=WorkOrderStatus.IN_PROGRESS,
    )
    sub_id = db.query(BOMItem).filter_by(bom_id=bom.id).one().component_part_id
    done, running, waiting = _ops(db, wo.id)
    done.status = OperationStatus.COMPLETE
    done.quantity_complete = 2.0
    done.actual_start = datetime(2026, 12, 1, 8, 0)
    done.component_part_id = sub_id
    done.component_quantity = 99.0
    running.status = OperationStatus.IN_PROGRESS
    running.actual_start = datetime(2026, 12, 2, 8, 0)
    waiting.component_part_id = sub_id
    waiting.component_quantity = 77.0
    wo.quantity_scrapped = 1.0
    db.commit()
    add_entry(db, make_user(db), done, produced=2.0)
    add_entry(db, make_user(db), running)
    sheet = tie_material(db, wo, done)
    tie = db.query(WorkOrderMaterialAllocation).filter_by(work_order_id=wo.id).one()
    tie.qty_consumed = 2.0
    db.add(
        InventoryTransaction(
            company_id=wo.company_id,
            part_id=sheet.id,
            transaction_type=TransactionType.ISSUE,
            quantity=-2.0,
            reference_type="work_order_operation",
            reference_id=done.id,
            reference_number=wo.work_order_number,
            allocation_id=tie.id,
            created_by=user.id,
        )
    )
    db.commit()
    db.refresh(wo)
    return wo


def _fg_row(db: Session, wo: WorkOrder, user) -> None:
    db.add(
        InventoryTransaction(
            company_id=wo.company_id,
            part_id=wo.part_id,
            transaction_type=TransactionType.RECEIVE,
            quantity=1.0,
            reference_type="work_order",
            reference_id=wo.id,
            reference_number=wo.work_order_number,
            created_by=user.id,
        )
    )
    db.commit()


def _dry_row(client, user, wo: WorkOrder, new_part_id: int, **extra) -> dict:
    resp = _bulk(client, user, [wo.id], new_part_id, dry_run=True, **extra)
    assert resp.status_code == 200, resp.text
    return resp.json()["results"][0]


# --------------------------------------------------------------------------- request level


class TestRequestLevel:
    def test_a_manager_is_403_with_the_flag_on_both_verbs_dry_run_included(self, client, db_session, manager, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        single = _single(client, manager, wo, right.id, **FLAG)
        assert single.status_code == 403
        assert single.json()["detail"] == service.RECORD_CORRECTION_ADMIN_ONLY
        for dry_run in (True, False):
            bulk = _bulk(client, manager, [wo.id], right.id, dry_run=dry_run, **FLAG)
            assert bulk.status_code == 403
            assert bulk.json()["detail"] == service.RECORD_CORRECTION_ADMIN_ONLY
        assert fresh(db_session, WorkOrder, wo.id).part_id == wrong.id
        # The same manager without the flag still changes a draft as before.
        assert _single(client, manager, fresh(db_session, WorkOrder, wo.id), right.id).status_code == 200

    def test_rebuild_with_the_flag_is_409_on_both_verbs(self, client, db_session, admin, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        single = _single(client, admin, wo, right.id, rebuild_operations=True, **FLAG)
        assert single.status_code == 409
        assert single.json()["detail"] == service.RECORD_CORRECTION_NO_REBUILD
        for dry_run in (True, False):
            bulk = _bulk(client, admin, [wo.id], right.id, dry_run=dry_run, rebuild_operations=True, **FLAG)
            assert bulk.status_code == 409
            assert bulk.json()["detail"] == service.RECORD_CORRECTION_NO_REBUILD
        assert fresh(db_session, WorkOrder, wo.id).part_id == wrong.id

    def test_a_superuser_passes_the_admin_check(self, client, db_session, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        superuser = make_user(db_session, role=UserRole.MANAGER)
        superuser.is_superuser = True
        db_session.commit()
        row = _dry_row(client, superuser, wo, right.id, **FLAG)
        assert row["eligible"] is True


# --------------------------------------------------------------------------- the started job


class TestStartedJob:
    def test_dry_run_is_eligible_with_the_kept_warning_and_writes_nothing(self, client, db_session, admin, setup):
        _, wrong, right, _ = setup
        wo = _started_job(db_session, setup, admin)
        before_header = _header_snapshot(db_session, wo.id)
        before_ops = _op_snapshot(db_session, wo.id)
        audits = _audit_count(db_session)
        row = _dry_row(client, admin, wo, right.id, **FLAG)
        assert row["eligible"] is True, row["blockers"]
        kept = [w for w in row["warnings"] if w["code"] == "recorded_work_kept"]
        assert kept == [
            {
                "code": "recorded_work_kept",
                "message": "Recorded work stays as it is: 2 step(s) with work, 2 time entries, 1 ledger row(s), "
                "1 material tie(s), 0 complete and 1 scrapped on the work order. It was recorded under the old "
                "part number.",
            }
        ]
        assert _header_snapshot(db_session, wo.id) == before_header
        assert _op_snapshot(db_session, wo.id) == before_ops
        assert _audit_count(db_session) == audits

    def test_without_the_flag_the_same_job_is_blocked_with_todays_texts(self, client, db_session, admin, setup):
        _, wrong, right, _ = setup
        wo = _started_job(db_session, setup, admin)
        expected = [
            "Only a draft or released work order can change part; this one is in_progress.",
            "Work has been recorded on 2 of its steps (a start, pieces or labor); a job that has started building "
            "its part cannot switch to another.",
            "The work order already reports completed or scrapped quantity.",
            "Material has moved on the inventory ledger for this work order.",
            "Material is tied to this work order (1 tie(s), with any lot pins and reservations): cancel the ties "
            "first.",
        ]
        row = _dry_row(client, admin, wo, right.id)
        assert row["blockers"] == expected
        assert not any(w["code"] == "recorded_work_kept" for w in row["warnings"])
        single = _single(client, admin, wo, right.id)
        assert single.status_code == 409
        assert single.json()["detail"]["blockers"] == expected

    def test_commit_changes_the_part_and_keeps_every_record(self, client, db_session, admin, setup):
        _, wrong, right, bom = setup
        wo = _started_job(db_session, setup, admin)
        ops_before = {op.id: op for op in _ops(db_session, wo.id)}
        fixed_before = {
            op_id: (op.status, op.quantity_complete, op.quantity_scrapped, op.component_quantity, op.actual_start)
            for op_id, op in ops_before.items()
        }
        entries_before = _time_entries(db_session, wo.id)
        ledger_before = _ledger_snapshot(db_session, wo.company_id)
        header_before = _header_snapshot(db_session, wo.id)

        resp = _single(client, admin, wo, right.id, **FLAG)
        assert resp.status_code == 200, resp.text
        assert any(w["code"] == "recorded_work_kept" for w in resp.json()["warnings"])

        stored = fresh(db_session, WorkOrder, wo.id)
        assert stored.part_id == right.id and stored.bom_id == bom.id
        assert stored.status == WorkOrderStatus.IN_PROGRESS
        assert stored.quantity_scrapped == header_before["quantity_scrapped"]
        assert stored.quantity_complete == header_before["quantity_complete"]
        done, running, waiting = _ops(db_session, wo.id)
        # Worked / finished steps: status, counts, start and component figures untouched.
        for op in (done, running):
            assert (
                op.status,
                op.quantity_complete,
                op.quantity_scrapped,
                op.component_quantity,
                op.actual_start,
            ) == fixed_before[op.id]
        assert done.component_quantity == pytest.approx(99.0)
        # The un-worked step is re-derived from the new BOM: 2 per assembly x 2 ordered.
        assert waiting.status == OperationStatus.PENDING
        assert waiting.component_quantity == pytest.approx(4.0)
        assert _time_entries(db_session, wo.id) == entries_before
        assert _ledger_snapshot(db_session, wo.company_id) == ledger_before
        assert db_session.query(WorkOrderMaterialAllocation).filter_by(work_order_id=wo.id).one().status == "open"

        rows = _part_change_rows(db_session, wo.id)
        assert len(rows) == 1
        extra = rows[0].extra_data
        assert extra["record_correction"] is True
        recorded = extra["recorded_work"]
        assert recorded["operations"] == [
            {
                "id": done.id,
                "operation_number": "10",
                "status": "complete",
                "quantity_complete": 2.0,
                "quantity_scrapped": 0.0,
                "component_part_id": done.component_part_id,
                "component_quantity": 99.0,
            },
            {
                "id": running.id,
                "operation_number": "20",
                "status": "in_progress",
                "quantity_complete": 0.0,
                "quantity_scrapped": 0.0,
                "component_part_id": None,
                "component_quantity": 0.0,
            },
        ]
        assert recorded["work_order_time_entries"] == 0
        assert recorded["operation_time_entries"] == 2
        assert recorded["ledger_rows"] == 1
        assert recorded["material_ties"] == 1
        assert recorded["ledger_part_ids"] == sorted(
            r.part_id for r in db_session.query(InventoryTransaction).filter_by(reference_id=done.id)
        )
        assert len(recorded["ledger_part_ids"]) == 1
        assert recorded["step_values_captured"] == 0
        assert recorded["inspection_sign_offs"] == 0
        assert recorded["production_receipts"] == 0
        assert recorded["header_quantity_complete"] == 0.0
        assert recorded["header_quantity_scrapped"] == 1.0
        assert rows[0].old_values["part_id"] == wrong.id and rows[0].new_values["part_id"] == right.id

    def test_a_plain_change_carries_no_record_correction_keys(self, client, db_session, admin, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        assert _single(client, admin, wo, right.id).status_code == 200
        extra = _part_change_rows(db_session, wo.id)[0].extra_data
        assert "record_correction" not in extra and "recorded_work" not in extra

    def test_a_flagged_change_on_a_clean_draft_has_no_kept_warning(self, client, db_session, admin, setup):
        _, wrong, right, _ = setup
        wo = _draft(db_session, wrong)
        resp = _single(client, admin, wo, right.id, **FLAG)
        assert resp.status_code == 200, resp.text
        assert not any(w["code"] == "recorded_work_kept" for w in resp.json()["warnings"])
        extra = _part_change_rows(db_session, wo.id)[0].extra_data
        assert extra["record_correction"] is True and extra["recorded_work"]["operations"] == []


# --------------------------------------------------------------------------- still blocked


class TestStillBlocked:
    def test_finished_goods_of_the_current_part_block(self, client, db_session, admin, setup):
        _, _, right, _ = setup
        wo = _started_job(db_session, setup, admin)
        _fg_row(db_session, wo, admin)
        row = _dry_row(client, admin, wo, right.id, **FLAG)
        assert row["blockers"] == [service.FG_OF_CURRENT_PART]
        single = _single(client, admin, wo, right.id, **FLAG)
        assert single.status_code == 409
        assert single.json()["detail"]["blockers"] == [service.FG_OF_CURRENT_PART]
        assert fresh(db_session, WorkOrder, wo.id).part_id == wo.part_id

    def test_a_production_receipt_no_longer_blocks_and_is_counted(self, client, db_session, admin, setup):
        """``/production`` replay receipts name an operation, not a part (coordinator ruling)."""
        _, _, right, _ = setup
        wo = _started_job(db_session, setup, admin)
        done = _ops(db_session, wo.id)[0]
        entry = db_session.query(TimeEntry).filter(TimeEntry.operation_id == done.id).first()
        db_session.add(
            ProductionReceipt(
                request_id="req-rc-1",
                request_hash="0" * 64,
                operator_id=entry.user_id,
                operation_id=done.id,
                time_entry_id=entry.id,
                response={},
                company_id=wo.company_id,
            )
        )
        db_session.commit()
        row = _dry_row(client, admin, wo, right.id, **FLAG)
        assert row["eligible"] is True, row["blockers"]
        assert _single(client, admin, wo, right.id, **FLAG).status_code == 200
        assert _part_change_rows(db_session, wo.id)[0].extra_data["recorded_work"]["production_receipts"] == 1

    @pytest.mark.parametrize("on", ["work_order", "operation"])
    def test_an_spc_measurement_blocks(self, client, db_session, admin, setup, on):
        from app.models.spc import SPCCharacteristic, SPCMeasurement

        _, wrong, right, _ = setup
        wo = _started_job(db_session, setup, admin)
        characteristic = SPCCharacteristic(
            part_id=wrong.id, name="Bore diameter", characteristic_type="dimensional", company_id=wo.company_id
        )
        db_session.add(characteristic)
        db_session.flush()
        measurement = SPCMeasurement(
            characteristic_id=characteristic.id,
            subgroup_number=1,
            sample_number=1,
            measurement_value=1.001,
            company_id=wo.company_id,
        )
        if on == "work_order":
            measurement.work_order_id = wo.id
        else:
            measurement.operation_id = _ops(db_session, wo.id)[0].id
        db_session.add(measurement)
        db_session.commit()
        row = _dry_row(client, admin, wo, right.id, **FLAG)
        assert row["blockers"] == [service.SPC_MEASUREMENTS_RECORDED.format(n=1)]
        assert _single(client, admin, fresh(db_session, WorkOrder, wo.id), right.id, **FLAG).status_code == 409
        assert fresh(db_session, WorkOrder, wo.id).part_id == wrong.id

    def test_an_unfinished_worked_step_with_a_differing_quantity_is_refused(self, client, db_session, admin, setup):
        _, wrong, right, bom = setup
        wo = _started_job(db_session, setup, admin)
        sub_id = db_session.query(BOMItem).filter_by(bom_id=bom.id).one().component_part_id
        running = _ops(db_session, wo.id)[1]
        running.component_part_id = sub_id
        running.component_quantity = 9.0
        db_session.commit()
        row = _dry_row(client, admin, wo, right.id, **FLAG)
        assert len(row["blockers"]) == 1, row["blockers"]
        blocker = row["blockers"][0]
        assert blocker.startswith("Op 20 has recorded work and is not finished")
        assert "Op 20: 9 now, 4 from the BOM" in blocker and right.part_number in blocker
        single = _single(client, admin, fresh(db_session, WorkOrder, wo.id), right.id, **FLAG)
        assert single.status_code == 409
        assert single.json()["detail"]["blockers"] == [blocker]
        assert fresh(db_session, WorkOrder, wo.id).part_id == wrong.id

    def test_an_unfinished_worked_step_whose_quantity_already_matches_is_allowed(
        self, client, db_session, admin, setup
    ):
        _, _, right, bom = setup
        wo = _started_job(db_session, setup, admin)
        sub_id = db_session.query(BOMItem).filter_by(bom_id=bom.id).one().component_part_id
        running = _ops(db_session, wo.id)[1]
        running.component_part_id = sub_id
        running.component_quantity = 4.0
        db_session.commit()
        assert _dry_row(client, admin, wo, right.id, **FLAG)["eligible"] is True

    def test_an_unfinished_worked_step_whose_component_is_not_on_the_new_bom_is_refused(
        self, client, db_session, admin, setup
    ):
        _, _, right, _ = setup
        wo = _started_job(db_session, setup, admin)
        stray = make_part(db_session, part_type="purchased")
        running = _ops(db_session, wo.id)[1]
        running.component_part_id = stray.id
        running.component_quantity = 3.0
        db_session.commit()
        blockers = _dry_row(client, admin, wo, right.id, **FLAG)["blockers"]
        assert len(blockers) == 1 and "Op 20: its component is not on the BOM" in blockers[0]

    @pytest.mark.parametrize(
        "kind, label", [("fai", "first article inspection(s)"), ("ncr", "NCR(s)"), ("shipment", "shipment(s)")]
    )
    def test_quality_and_shipping_records_still_block(self, client, db_session, admin, setup, kind, label):
        _, wrong, right, _ = setup
        wo = _started_job(db_session, setup, admin)
        _record(db_session, kind, wo, wrong)
        row = _dry_row(client, admin, wo, right.id, **FLAG)
        assert any(b.startswith("1 " + label + " refer to this work order") for b in row["blockers"]), row
        assert _single(client, admin, wo, right.id, **FLAG).status_code == 409
        assert fresh(db_session, WorkOrder, wo.id).part_id == wrong.id

    @pytest.mark.parametrize("status", [WorkOrderStatus.ON_HOLD, WorkOrderStatus.COMPLETE])
    def test_on_hold_and_complete_stay_blocked(self, client, db_session, admin, setup, status):
        _, wrong, right, _ = setup
        wo = _started_job(db_session, setup, admin)
        wo.status = status
        db_session.commit()
        row = _dry_row(client, admin, wo, right.id, **FLAG)
        assert row["blockers"] == [service.CORRECTION_STATUS_BLOCKER.format(status=status.value)]
        assert _single(client, admin, fresh(db_session, WorkOrder, wo.id), right.id, **FLAG).status_code == 409
        assert fresh(db_session, WorkOrder, wo.id).part_id == wrong.id


# --------------------------------------------------------------------------- bulk


class TestBulk:
    def test_bulk_is_all_or_nothing_with_the_flag(self, client, db_session, admin, setup):
        _, wrong, right, _ = setup
        good = _started_job(db_session, setup, admin, unit="U-RC-A")
        bad = _started_job(db_session, setup, admin, unit="U-RC-B")
        _fg_row(db_session, bad, admin)
        audits = _audit_count(db_session)
        resp = _bulk(client, admin, [good.id, bad.id], right.id, dry_run=False, **FLAG)
        assert resp.status_code == 409, resp.text
        results = resp.json()["detail"]["results"]
        assert [r["eligible"] for r in results] == [True, False]
        assert fresh(db_session, WorkOrder, good.id).part_id == wrong.id
        assert fresh(db_session, WorkOrder, bad.id).part_id == wrong.id
        assert _audit_count(db_session) == audits

    def test_bulk_commit_changes_every_started_job(self, client, db_session, admin, setup):
        _, wrong, right, _ = setup
        first = _started_job(db_session, setup, admin, unit="U-RC-C")
        second = _started_job(db_session, setup, admin, unit="U-RC-D")
        ledger = _ledger_count(db_session, first.company_id)
        resp = _bulk(client, admin, [first.id, second.id], right.id, dry_run=False, **FLAG)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["changed_count"] == 2
        for row in body["results"]:
            assert row["changed"] is True and row["old_part_id"] == wrong.id
            assert any(w["code"] == "recorded_work_kept" for w in row["warnings"])
        for wo in (first, second):
            assert fresh(db_session, WorkOrder, wo.id).part_id == right.id
            rows = _part_change_rows(db_session, wo.id)
            assert len(rows) == 1 and rows[0].extra_data["record_correction"] is True
            assert rows[0].extra_data["batch_size"] == 2
        assert _ledger_count(db_session, first.company_id) == ledger
        # Steps of both jobs keep their status.
        for wo in (first, second):
            statuses = [op.status for op in _ops(db_session, wo.id)]
            assert statuses == [OperationStatus.COMPLETE, OperationStatus.IN_PROGRESS, OperationStatus.PENDING]


# --------------------------------------------------------------------------- the reconciling read


def _get(client, user, wo_id: int):
    resp = client.get(f"/api/v1/work-orders/{wo_id}", headers=user_headers(user))
    assert resp.status_code == 200, resp.text
    return resp


class TestReadPathReconcile:
    """``_reconcile_operation_component_quantities`` never rewrites ``component_quantity`` on a COMPLETE
    or worked step -- for every caller, so the figures a record correction keeps survive the next GET."""

    def test_the_get_after_a_correction_keeps_the_worked_steps_figures(self, client, db_session, admin, setup):
        _, _, right, _ = setup
        wo = _started_job(db_session, setup, admin)
        assert _single(client, admin, wo, right.id, **FLAG).status_code == 200
        _get(client, admin, wo.id)
        done, _, waiting = _ops(db_session, wo.id)
        assert done.component_quantity == pytest.approx(99.0)
        assert waiting.component_quantity == pytest.approx(4.0)

    def test_an_unworked_step_on_a_normal_job_still_heals_on_get(self, client, db_session, admin, setup):
        work_center, _, right, bom = setup
        sub_id = db_session.query(BOMItem).filter_by(bom_id=bom.id).one().component_part_id
        wo = _draft(
            db_session,
            right,
            unit="U-HEAL",
            ops=[(10, work_center), (20, work_center), (30, work_center)],
            status=WorkOrderStatus.RELEASED,
        )
        wo.bom_id = bom.id
        finished, worked, open_step = _ops(db_session, wo.id)
        for op in (finished, worked, open_step):
            op.component_part_id = sub_id
            op.component_quantity = 55.0
        finished.status = OperationStatus.COMPLETE
        db_session.commit()
        add_entry(db_session, make_user(db_session), worked)

        _get(client, admin, wo.id)
        finished, worked, open_step = _ops(db_session, wo.id)
        # 2 sub-assemblies per assembly x 2 ordered.
        assert open_step.component_quantity == pytest.approx(4.0)
        assert finished.component_quantity == pytest.approx(55.0)
        assert worked.component_quantity == pytest.approx(55.0)

    def test_an_unworked_step_with_no_component_link_is_still_linked_by_name(self, client, db_session, admin, setup):
        work_center, _, right, bom = setup
        sub = db_session.query(BOMItem).filter_by(bom_id=bom.id).one().component_part
        wo = _draft(db_session, right, unit="U-LINK", ops=[(10, work_center)], status=WorkOrderStatus.RELEASED)
        wo.bom_id = bom.id
        op = _ops(db_session, wo.id)[0]
        op.name = f"{sub.part_number} - Weld"
        db_session.commit()
        _get(client, admin, wo.id)
        op = _ops(db_session, wo.id)[0]
        assert op.component_part_id == sub.id and op.component_quantity == pytest.approx(4.0)


# --------------------------------------------------------------------------- credentials, tenancy, audit


class TestGuards:
    def test_an_admins_api_token_with_the_flag_gets_the_api_token_403(
        self, client, db_session, admin_headers, admin, setup
    ):
        from app.core.credentials import API_TOKEN_WORK_ORDER_PART_CHANGE
        from tests.api.test_work_order_change_part import _token

        _, wrong, right, _ = setup
        wo = _started_job(db_session, setup, admin)
        headers = _token(client, admin_headers, admin)
        single = client.post(
            single_url(wo.id),
            headers=headers,
            json={"version": wo.version, "new_part_id": right.id, "reason": REASON, **FLAG},
        )
        assert single.status_code == 403
        assert single.json()["detail"] == API_TOKEN_WORK_ORDER_PART_CHANGE
        bulk = client.post(
            BULK_URL,
            headers=headers,
            json={"work_order_ids": [wo.id], "new_part_id": right.id, "reason": REASON, "dry_run": True, **FLAG},
        )
        assert bulk.status_code == 403
        assert bulk.json()["detail"] == API_TOKEN_WORK_ORDER_PART_CHANGE
        assert fresh(db_session, WorkOrder, wo.id).part_id == wrong.id

    def test_audit_failure_is_503_and_nothing_is_saved(self, client, db_session, admin, setup, monkeypatch):
        from app.services.audit_service import AuditService, AuditWriteError

        _, wrong, right, _ = setup
        wo = _started_job(db_session, setup, admin)
        before_header = _header_snapshot(db_session, wo.id)
        before_ops = _op_snapshot(db_session, wo.id)
        audits = _audit_count(db_session)

        def refuse(self, *args, **kwargs):
            raise AuditWriteError("audit store down")

        monkeypatch.setattr(AuditService, "log_required", refuse)
        resp = _single(client, admin, wo, right.id, **FLAG)
        assert resp.status_code == 503, resp.text
        assert resp.json()["detail"] == service.PART_CHANGE_AUDIT_UNAVAILABLE
        bulk = _bulk(client, admin, [wo.id], right.id, dry_run=False, **FLAG)
        assert bulk.status_code == 503, bulk.text
        assert _header_snapshot(db_session, wo.id) == before_header
        assert _op_snapshot(db_session, wo.id) == before_ops
        assert fresh(db_session, WorkOrder, wo.id).part_id == wrong.id
        assert _audit_count(db_session) == audits

    def test_another_companys_work_order_is_404(self, client, db_session, admin, setup):
        from tests.api.test_work_order_change_part import COMPANY_B

        _, _, right, _ = setup
        foreign_part = make_part(db_session, company_id=COMPANY_B)
        foreign = _draft(db_session, foreign_part, company_id=COMPANY_B, status=WorkOrderStatus.IN_PROGRESS)
        resp = _single(client, admin, foreign, right.id, **FLAG)
        assert resp.status_code == 404
        assert resp.json()["detail"] == service.WORK_ORDER_NOT_FOUND
        row = _dry_row(client, admin, foreign, right.id, **FLAG)
        assert row["blockers"] == [service.WORK_ORDER_NOT_FOUND] and row["work_order_number"] is None
        assert fresh(db_session, WorkOrder, foreign.id).part_id == foreign_part.id
