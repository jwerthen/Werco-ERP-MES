"""Unit & API tests for Active Scheduling & Dispatch Control (#2):
LUMS COR Workload Control (WLC) + ATC/COVERT Dispatch Priority Ranking.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.part import Part, PartType
from app.models.user import UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.services.workload_control_service import (
    DispatchJobInput,
    WlcDraftJobInput,
    WlcDraftStep,
    WlcWorkCenterInput,
    evaluate_lums_cor_pool,
    rank_dispatch_queue_atc_covert,
)
from tests.api.kiosk_test_helpers import make_user, make_work_center, user_headers

# ---------------------------------------------------------------------------
# Pure domain unit tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_lums_cor_holds_congested_bottleneck_and_fires_starvation_trigger():
    now = datetime(2026, 12, 29, 12, 0, 0)
    wcs = [
        # LASER is starving (direct 1.0h < 4.0h threshold)
        WlcWorkCenterInput(
            id=1,
            code="LASER",
            name="Fiber Laser",
            capacity_hours_per_day=8.0,
            direct_load_hours=1.0,
            corrected_aggregate_load_hours=1.0,
            queued_op_count=1,
            upstream_pending_op_count=0,
        ),
        # BRAKE is near its 24h (3-day) norm cap (22.0h already loaded)
        WlcWorkCenterInput(
            id=2,
            code="BRAKE",
            name="Press Brake",
            capacity_hours_per_day=8.0,
            direct_load_hours=12.0,
            corrected_aggregate_load_hours=22.0,
            queued_op_count=3,
            upstream_pending_op_count=2,
        ),
    ]
    drafts = [
        # Job 101 starts at LASER (feeds starving machine) and goes to BRAKE (4h/2 = 2h -> 24h)
        WlcDraftJobInput(
            work_order_id=101,
            work_order_number="WO-101",
            part_number="P-101",
            customer_name="Acme",
            priority=2,
            due_date=now + timedelta(days=3),
            quantity_ordered=10,
            steps=(
                WlcDraftStep(operation_id=1001, sequence=10, work_center_id=1, hours=4.0, position=1),
                WlcDraftStep(operation_id=1002, sequence=20, work_center_id=2, hours=4.0, position=2),
            ),
        ),
        # Job 102 starts at BRAKE (6h directly on congested BRAKE -> 30h > 24h cap -> MUST HOLD!)
        WlcDraftJobInput(
            work_order_id=102,
            work_order_number="WO-102",
            part_number="P-102",
            customer_name="Acme",
            priority=3,
            due_date=now + timedelta(days=5),
            quantity_ordered=20,
            steps=(WlcDraftStep(operation_id=1003, sequence=10, work_center_id=2, hours=6.0, position=1),),
        ),
        # Job 103 runs only on LASER (5h; LASER at 5h + 5h = 10h <= 24h -> RELEASE within norm!)
        WlcDraftJobInput(
            work_order_id=103,
            work_order_number="WO-103",
            part_number="P-103",
            customer_name="Beta",
            priority=3,
            due_date=now + timedelta(days=6),
            quantity_ordered=5,
            steps=(WlcDraftStep(operation_id=1004, sequence=10, work_center_id=1, hours=5.0, position=1),),
        ),
    ]

    result = evaluate_lums_cor_pool(wcs, drafts, now=now, norm_days=3.0, starvation_days=0.5)
    by_wo = {r["work_order_id"]: r for r in result["pre_shop_pool"]}

    assert by_wo[101]["action"] == "release"
    assert by_wo[101]["release_reason"] == "starvation_trigger"
    assert by_wo[102]["action"] == "hold_in_pool"
    assert by_wo[102]["blocking_work_center_code"] == "BRAKE"
    assert by_wo[103]["action"] == "release"
    assert by_wo[103]["release_reason"] == "within_norm"
    assert result["summary"]["starving_work_centers"] == 1
    assert result["summary"]["recommended_release_count"] == 2
    assert result["summary"]["held_in_pool_count"] == 1


@pytest.mark.unit
def test_atc_and_covert_cut_weighted_tardiness_and_respect_plan_blocks():
    now = datetime(2026, 12, 29, 8, 0, 0)
    # Current order puts a huge low-priority job FIRST, delaying two rush short jobs!
    jobs = [
        DispatchJobInput(
            operation_id=1,
            work_order_id=10,
            work_order_number="WO-LONG-LOW",
            operation_name="Laser",
            operation_number="10",
            part_number="P-BIG",
            status="ready",
            priority=5,
            due_date=now + timedelta(days=10),
            processing_hours=16.0,
            remaining_wo_hours=16.0,
            current_position=1,
            current_run_order=1,
            effective_dispatch_rank=None,
        ),
        DispatchJobInput(
            operation_id=2,
            work_order_id=11,
            work_order_number="WO-RUSH-SHORT",
            operation_name="Laser",
            operation_number="10",
            part_number="P-RUSH",
            status="ready",
            priority=1,
            due_date=now + timedelta(hours=12),
            processing_hours=2.0,
            remaining_wo_hours=2.0,
            current_position=2,
            current_run_order=2,
            effective_dispatch_rank=None,
        ),
        DispatchJobInput(
            operation_id=3,
            work_order_id=12,
            work_order_number="WO-HIGH-MED",
            operation_name="Laser",
            operation_number="10",
            part_number="P-MED",
            status="ready",
            priority=2,
            due_date=now + timedelta(hours=24),
            processing_hours=3.0,
            remaining_wo_hours=3.0,
            current_position=3,
            current_run_order=3,
            effective_dispatch_rank=None,
        ),
    ]

    atc = rank_dispatch_queue_atc_covert(jobs, now=now, capacity_hours_per_day=8.0, rule="atc", lookahead_k=2.0)
    assert atc["recommended_operation_ids"] == [2, 3, 1]
    assert atc["kpi_comparison"]["weighted_tardiness_reduction_pct"] > 50.0
    assert (
        atc["kpi_comparison"]["atc"]["weighted_tardiness_hours"]
        < atc["kpi_comparison"]["current"]["weighted_tardiness_hours"]
    )

    covert = rank_dispatch_queue_atc_covert(jobs, now=now, capacity_hours_per_day=8.0, rule="covert")
    assert covert["recommended_operation_ids"][0] == 2


# ---------------------------------------------------------------------------
# End-to-end API tests
# ---------------------------------------------------------------------------


@pytest.mark.api
@pytest.mark.requires_db
def test_lums_cor_release_and_atc_dispatch_apply_api_roundtrip(client: TestClient, db_session: Session):
    manager = make_user(db_session, role=UserRole.MANAGER, first_name="Flow", last_name="Planner")
    operator = make_user(
        db_session, role=UserRole.OPERATOR, first_name="Floor", last_name="Op", company_id=manager.company_id
    )
    mgr_headers = user_headers(manager)
    op_headers = user_headers(operator)

    wc = WorkCenter(
        company_id=manager.company_id,
        code="LSR-WLC",
        name="WLC Laser",
        work_center_type="laser",
        capacity_hours_per_day=8.0,
        is_active=True,
    )
    db_session.add(wc)
    db_session.flush()
    part = Part(
        company_id=manager.company_id,
        part_number="WLC-BRKT-1",
        name="WLC Bracket",
        part_type=PartType.MANUFACTURED,
    )
    db_session.add(part)
    db_session.flush()

    now = datetime.utcnow()
    # Two released jobs queued at LSR-WLC: long low-priority first, urgent short second
    wo_long = WorkOrder(
        company_id=manager.company_id,
        work_order_number="WO-WLC-LONG",
        part_id=part.id,
        quantity_ordered=10,
        status=WorkOrderStatus.RELEASED,
        priority=5,
        due_date=now + timedelta(days=12),
    )
    wo_rush = WorkOrder(
        company_id=manager.company_id,
        work_order_number="WO-WLC-RUSH",
        part_id=part.id,
        quantity_ordered=10,
        status=WorkOrderStatus.RELEASED,
        priority=1,
        due_date=now + timedelta(hours=10),
    )
    # One DRAFT job in pre-shop pool that fits well within norm
    wo_draft = WorkOrder(
        company_id=manager.company_id,
        work_order_number="WO-WLC-DRAFT",
        part_id=part.id,
        quantity_ordered=5,
        status=WorkOrderStatus.DRAFT,
        priority=2,
        due_date=now + timedelta(days=3),
    )
    db_session.add_all([wo_long, wo_rush, wo_draft])
    db_session.flush()

    op_long = WorkOrderOperation(
        company_id=manager.company_id,
        work_order_id=wo_long.id,
        work_center_id=wc.id,
        sequence=10,
        operation_number="10",
        name="Laser Cut Long",
        setup_time_hours=1.0,
        run_time_hours=11.0,
        status=OperationStatus.READY,
        run_order=1,
    )
    op_rush = WorkOrderOperation(
        company_id=manager.company_id,
        work_order_id=wo_rush.id,
        work_center_id=wc.id,
        sequence=10,
        operation_number="10",
        name="Laser Cut Rush",
        setup_time_hours=0.5,
        run_time_hours=1.5,
        status=OperationStatus.READY,
        run_order=2,
    )
    op_draft = WorkOrderOperation(
        company_id=manager.company_id,
        work_order_id=wo_draft.id,
        work_center_id=wc.id,
        sequence=10,
        operation_number="10",
        name="Laser Cut Draft",
        setup_time_hours=0.5,
        run_time_hours=2.0,
        status=OperationStatus.PENDING,
    )
    db_session.add_all([op_long, op_rush, op_draft])
    db_session.commit()

    # 1. GET LUMS COR workload control report
    wlc_resp = client.get("/api/v1/scheduling/workload-control?norm_days=3", headers=mgr_headers)
    assert wlc_resp.status_code == 200, wlc_resp.text
    wlc = wlc_resp.json()
    assert wo_draft.id in wlc["recommended_release_ids"]

    # Operator cannot trigger release (RBAC 403)
    op_denied = client.post(
        "/api/v1/scheduling/workload-control/release-recommended",
        json={"work_order_ids": [wo_draft.id]},
        headers=op_headers,
    )
    assert op_denied.status_code == 403

    # 2. Manager releases recommended DRAFT WO through canonical bulk-release service
    rel_resp = client.post(
        "/api/v1/scheduling/workload-control/release-recommended",
        json={"work_order_ids": [wo_draft.id]},
        headers=mgr_headers,
    )
    assert rel_resp.status_code == 200, rel_resp.text
    assert rel_resp.json()["released_count"] == 1
    db_session.expire_all()
    assert db_session.query(WorkOrder).get(wo_draft.id).status == WorkOrderStatus.RELEASED
    assert db_session.query(WorkOrderOperation).get(op_draft.id).status == OperationStatus.READY

    # 3. GET ATC dispatch ranking for LSR-WLC
    rank_resp = client.get(
        f"/api/v1/scheduling/dispatch-ranking?work_center_id={wc.id}&rule=atc&lookahead_k=2.0",
        headers=mgr_headers,
    )
    assert rank_resp.status_code == 200, rank_resp.text
    wc_rank = rank_resp.json()["work_centers"][0]
    assert wc_rank["recommended_operation_ids"][0] == op_rush.id
    assert wc_rank["kpi_comparison"]["weighted_tardiness_reduction_pct"] > 0

    # 4. Apply ATC dispatch ranking -> persists run_order = 1 on op_rush
    apply_resp = client.post(
        "/api/v1/scheduling/dispatch-ranking/apply",
        json={"work_center_id": wc.id, "rule": "atc", "lookahead_k": 2.0},
        headers=mgr_headers,
    )
    assert apply_resp.status_code == 200, apply_resp.text
    assert apply_resp.json()["applied_operation_ids"][0] == op_rush.id

    db_session.expire_all()
    assert db_session.query(WorkOrderOperation).get(op_rush.id).run_order == 1
