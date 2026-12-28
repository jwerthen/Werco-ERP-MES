"""PR #3 tests: Quote-to-Work-Order variance bridge, shadow calibration summary, and hidden-factory yield metrics."""

from datetime import date, datetime, timedelta

import pytest

from app.models.job_costing import JobCost
from app.models.part import Part
from app.models.quote import Quote, QuoteLine
from app.models.scrap_reason import ScrapReasonCode
from app.models.time_entry import TimeEntry, TimeEntrySource, TimeEntryType
from app.models.user import UserRole
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.services.quality_yield_service import get_fpy_rty
from tests.api.test_fabrication_quotes import (
    BASE,
    approve,
    create,
    customer,
    observation,
)
from tests.api.test_receiving_compliance import headers_for, make_user


def _make_part(db, company_id: int, part_number: str) -> Part:
    part = Part(
        company_id=company_id,
        part_number=part_number,
        name=f"Part {part_number}",
        part_type="manufactured",
        unit_of_measure="each",
        standard_cost=10.0,
        is_active=True,
    )
    db.add(part)
    db.commit()
    db.refresh(part)
    return part


@pytest.mark.api
@pytest.mark.requires_db
def test_quote_variance_bridges_handoff_wo_live_labor_job_cost_and_manual_actuals(client, db_session):
    admin = make_user(db_session, role=UserRole.ADMIN, company_id=1)
    headers = headers_for(admin)
    cid = customer(db_session, company_id=1)

    approved = approve(client, headers, create(client, headers, customer_id=cid))
    handed = client.post(
        f"{BASE}/{approved['id']}/handoff",
        headers=headers,
        json={"expected_revision": approved["revision"]},
    )
    assert handed.status_code == 200, handed.text
    erp_quote_id = handed.json()["erp_quote_id"]

    # Link a WorkOrder to the ERP quote line (normal conversion path)
    part = _make_part(db_session, company_id=1, part_number="BRIDGE-P1")
    wo = WorkOrder(
        company_id=1,
        work_order_number="WO-BRIDGE-001",
        part_id=part.id,
        quantity_ordered=2,
        quantity_complete=2,
        status=WorkOrderStatus.COMPLETE,
    )
    db_session.add(wo)
    db_session.flush()
    line = db_session.query(QuoteLine).filter(QuoteLine.quote_id == erp_quote_id).one()
    line.work_order_id = wo.id
    erp_quote = db_session.get(Quote, erp_quote_id)
    assert erp_quote is not None

    # Seed live labor (run + rework) AND a backfill entry that must be excluded from live baseline
    t0 = datetime(2026, 9, 15, 8, 0, 0)
    db_session.add_all(
        [
            TimeEntry(
                company_id=1,
                user_id=admin.id,
                work_order_id=wo.id,
                entry_type=TimeEntryType.RUN,
                clock_in=t0,
                clock_out=t0 + timedelta(hours=1.5),
                duration_hours=1.5,
                source=TimeEntrySource.KIOSK.value,
            ),
            TimeEntry(
                company_id=1,
                user_id=admin.id,
                work_order_id=wo.id,
                entry_type=TimeEntryType.REWORK,
                clock_in=t0 + timedelta(hours=2),
                clock_out=t0 + timedelta(hours=2.5),
                duration_hours=0.5,
                source=TimeEntrySource.KIOSK.value,
            ),
            TimeEntry(
                company_id=1,
                user_id=admin.id,
                work_order_id=wo.id,
                entry_type=TimeEntryType.RUN,
                clock_in=t0 + timedelta(hours=3),
                clock_out=t0 + timedelta(hours=7),
                duration_hours=4.0,
                source=TimeEntrySource.BACKFILL.value,
            ),
        ]
    )
    db_session.add(
        JobCost(
            company_id=1,
            work_order_id=wo.id,
            actual_material_cost=70.0,
            actual_labor_cost=20.0,
            actual_overhead_cost=10.0,
            actual_subcontract_cost=0.0,
            actual_total_cost=100.0,
        )
    )
    db_session.commit()

    # Also record a manual FabricationQuoteActual observation on the approved revision
    act_resp = client.post(
        f"{BASE}/{approved['id']}/actuals",
        headers=headers,
        json=observation(approved["approved_revision"]),
    )
    assert act_resp.status_code == 200, act_resp.text

    resp = client.get(f"{BASE}/{approved['id']}/variance", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["shadow_only"] is True
    assert body["erp_quote_id"] == erp_quote_id
    assert len(body["linked_work_orders"]) == 1
    assert body["linked_work_orders"][0]["work_order_number"] == "WO-BRIDGE-001"

    prod = body["actual_production"]
    assert prod["live_time_entries_count"] == 2
    assert prod["run_hours"] == pytest.approx(1.5)
    assert prod["rework_hours"] == pytest.approx(0.5)
    assert prod["total_live_labor_hours"] == pytest.approx(2.0)
    assert prod["hidden_factory_rework_pct"] == pytest.approx(25.0)
    assert prod["excluded_backfill_import_hours"] == pytest.approx(4.0)
    assert prod["job_cost"]["total_cost"] == pytest.approx(100.0)

    # Estimated total_cost for ready_plan is 84.40 -> actual 100.00 -> delta +15.60
    assert body["estimated"]["total_cost"] == pytest.approx(84.4)
    assert body["variance"]["total_cost_delta"] == pytest.approx(15.6)
    assert body["variance"]["margin_leakage_pct_pts"] > 0.0
    assert body["data_completeness"]["calibration_eligible"] is True

    # Operation variance joins manual actuals (15+140=155s actual vs 120s estimated)
    op_var = body["operation_variances"][0]
    assert op_var["operation_id"] == "finish"
    assert op_var["actual_labor_seconds"] == pytest.approx(155.0)
    assert op_var["labor_ratio"] == pytest.approx(155.0 / 120.0, rel=1e-3)

    # Cross-tenant isolation: tenant 2 gets 404 on variance and sees 0 pairs in calibration summary
    other_headers = headers_for(make_user(db_session, role=UserRole.ADMIN, company_id=2))
    assert client.get(f"{BASE}/{approved['id']}/variance", headers=other_headers).status_code == 404
    other_cal = client.get(f"{BASE}/analytics/calibration-summary", headers=other_headers)
    assert other_cal.status_code == 200
    assert other_cal.json()["overall_paired_operations"] == 0
    assert other_cal.json()["handed_off_quotes_count"] == 0

    # Tenant 1 calibration summary reports shadow-only EB ratio and insufficient_data gate (n=1 < 20)
    cal_resp = client.get(f"{BASE}/analytics/calibration-summary", headers=headers)
    assert cal_resp.status_code == 200, cal_resp.text
    cal = cal_resp.json()
    assert cal["shadow_only"] is True
    assert cal["overall_paired_operations"] == 1
    assert cal["overall_readiness_status"] == "insufficient_data"
    assert cal["quotes_with_linked_work_orders_count"] == 1
    assert len(cal["by_process"]) == 1
    proc = cal["by_process"][0]
    assert proc["sample_count"] == 1
    assert proc["data_readiness_status"] == "insufficient_data"
    assert proc["shadow_eb_multiplier"] > 1.0
    assert len(proc["recent_analogs"]) == 1


@pytest.mark.unit
@pytest.mark.requires_db
def test_fpy_rty_exposes_hidden_factory_rework_hours_and_scrap_coding_rate(db_session):
    user = make_user(db_session, role=UserRole.ADMIN, company_id=1)
    part = _make_part(db_session, company_id=1, part_number="HF-P1")
    code = ScrapReasonCode(company_id=1, code="BEND-CRACK", name="Bend crack", category="forming", is_active=True)
    db_session.add(code)
    db_session.flush()

    wo = WorkOrder(
        company_id=1,
        work_order_number="WO-HF-001",
        part_id=part.id,
        quantity_ordered=10,
        status=WorkOrderStatus.IN_PROGRESS,
    )
    db_session.add(wo)
    db_session.flush()

    base = datetime(2026, 9, 15, 15, 0, 0)
    db_session.add_all(
        [
            TimeEntry(
                company_id=1,
                user_id=user.id,
                work_order_id=wo.id,
                entry_type=TimeEntryType.RUN,
                clock_in=base,
                clock_out=base + timedelta(hours=3.0),
                duration_hours=3.0,
                quantity_scrapped=3.0,
                scrap_reason_code_id=code.id,
                source=TimeEntrySource.KIOSK.value,
            ),
            TimeEntry(
                company_id=1,
                user_id=user.id,
                work_order_id=wo.id,
                entry_type=TimeEntryType.REWORK,
                clock_in=base + timedelta(hours=3.0),
                clock_out=base + timedelta(hours=4.0),
                duration_hours=1.0,
                quantity_scrapped=1.0,
                scrap_reason_code_id=None,  # uncoded scrap
                source=TimeEntrySource.KIOSK.value,
            ),
            TimeEntry(
                company_id=1,
                user_id=user.id,
                work_order_id=wo.id,
                entry_type=TimeEntryType.DOWNTIME,
                clock_in=base + timedelta(hours=4.0),
                clock_out=base + timedelta(hours=4.5),
                duration_hours=0.5,
                source=TimeEntrySource.KIOSK.value,
            ),
            # Backfill entry must NOT pollute productive/rework baseline
            TimeEntry(
                company_id=1,
                user_id=user.id,
                work_order_id=wo.id,
                entry_type=TimeEntryType.REWORK,
                clock_in=base + timedelta(hours=5.0),
                clock_out=base + timedelta(hours=9.0),
                duration_hours=4.0,
                source=TimeEntrySource.IMPORT.value,
            ),
        ]
    )
    db_session.commit()

    fpy = get_fpy_rty(db_session, company_id=1, start=date(2026, 9, 15), end=date(2026, 9, 15))
    assert fpy.productive_labor_hours == pytest.approx(3.0)
    assert fpy.rework_labor_hours == pytest.approx(1.0)
    assert fpy.downtime_labor_hours == pytest.approx(0.5)
    assert fpy.hidden_factory_rework_pct == pytest.approx(25.0)
    assert fpy.excluded_backfill_import_hours == pytest.approx(4.0)
    # 3 of 4 live scrapped units carried a structured reason code -> 75.0%
    assert fpy.scrap_reason_coded_pct == pytest.approx(75.0)
