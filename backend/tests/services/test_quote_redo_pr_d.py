"""Tests for Quoting Reconstruction PR D: Commercial Layer (persisted quantity
and lead-time tiers, RFQ type, win/loss disposition), Load-Aware + Contingent
RFQ Due-Date Promising, Commercial Analytics, and Migration 161."""

from datetime import date
from decimal import Decimal

import pytest

from app.fabrication_quote.due_date_promising import (
    add_business_days,
    compute_due_date_promise,
    normalize_process_family,
)
from app.models.fabrication_quote_commercial import (
    FabricationQuoteCommercial,
    commercial_security_ddl,
)
from app.models.part import Part, PartType
from app.models.user import UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.services.audit_service import AuditService, AuditWriteError
from tests.api.test_receiving_compliance import headers_for, make_user
from tests.services.test_fabrication_quote_engine import REVIEW, operation, plan

BASE = "/api/v1/fabrication-quotes"


# =============================================================================
# 1. Pure Engine Unit Tests (Business Days, Load-Aware + Contingent Promising)
# =============================================================================


@pytest.mark.unit
def test_business_day_calendar_skips_weekends():
    # 2026-12-25 is a Friday; +1 business day is Monday 2026-12-28
    assert add_business_days(date(2026, 12, 25), 1) == date(2026, 12, 28)
    assert add_business_days(date(2026, 12, 25), 5) == date(2027, 1, 1)


@pytest.mark.unit
def test_due_date_promising_detects_contingent_rfq_congestion_and_surcharge_tiers():
    result = compute_due_date_promise(
        quote_process_hours={"laser": 6.0, "brake": 4.0},
        committed_backlog_hours={"laser": 60.0, "brake": 24.0},
        contingent_rfq_hours={"laser": 40.0, "brake": 16.0},
        daily_capacity_by_family={"laser": 10.0, "brake": 8.0},
        as_of=date(2026, 12, 28),
        engineering_days=1,
        material_procurement_days=2,
        outside_service_days=3,
        include_contingent_rfq=True,
        buffer_factor=1.15,
        base_selling_price=Decimal("1000.00"),
        currency="USD",
    )
    comp = result["comparison"]
    assert comp["at_risk_if_fixed_promise"] is True
    assert comp["load_and_contingent_days"] > comp["committed_only_days"]
    assert comp["contingent_rfq_delta_days"] > 0

    tiers = {t["tier_code"]: t for t in result["lead_time_tiers"]}
    assert tiers["standard"]["selling_price"] == "1000.000000"
    assert tiers["expedite"]["selling_price"] == "1150.000000"
    assert tiers["rush"]["selling_price"] == "1300.000000"
    assert tiers["rush"]["business_days"] <= tiers["expedite"]["business_days"] <= tiers["standard"]["business_days"]


@pytest.mark.unit
def test_unconfigured_work_center_emits_explicit_uncalibrated_warning():
    result = compute_due_date_promise(
        quote_process_hours={"weld": 8.0},
        committed_backlog_hours={},
        contingent_rfq_hours={},
        daily_capacity_by_family={},
        as_of=date(2026, 12, 28),
    )
    assert result["bottlenecks"][0]["capacity_source"] == "uncalibrated_default"
    assert any("uncalibrated default" in w for w in result["warnings"])
    assert normalize_process_family("Fiber Laser 6kW") == "laser"
    assert normalize_process_family("Press Brake 150T") == "brake"


@pytest.mark.unit
def test_postgres_security_ddl_enables_rls_and_revokes_roles():
    stmts = commercial_security_ddl("postgresql")
    joined = "\n".join(stmts)
    assert "ENABLE ROW LEVEL SECURITY" in joined
    assert "REVOKE ALL ON TABLE fabrication_quote_commercial FROM PUBLIC" in joined
    assert "anon" in joined and "authenticated" in joined
    assert commercial_security_ddl("sqlite") == []


# =============================================================================
# 2. FastAPI Integration Tests (Commercial CRUD, Quantity Tiers, Live Load, Analytics)
# =============================================================================


def _priced_plan(qty: str = "10", process: str = "laser", run_seconds: str = "1800") -> dict:
    p = plan(qty)
    p["parts"][0]["costing_complete"] = True
    p["parts"][0]["evidence"] = REVIEW
    p["operations"] = [
        operation(
            id="op-laser",
            process=process,
            setup_labor_seconds="3600",
            setup_machine_seconds="3600",
            labor_rate_per_hour="100",
            machine_rate_per_hour="100",
            recipe={
                "kind": "manual",
                "labor_seconds": run_seconds,
                "machine_seconds": run_seconds,
            },
        )
    ]
    p["target_margin"] = "0.25"
    return p


def test_commercial_crud_quantity_tiers_live_due_date_and_analytics(client, db_session):
    db = db_session
    mgr = make_user(db, role=UserRole.MANAGER, company_id=1)
    viewer = make_user(db, role=UserRole.VIEWER, company_id=1)
    other = make_user(db, role=UserRole.MANAGER, company_id=2)
    h1, hv, h2 = headers_for(mgr), headers_for(viewer), headers_for(other)

    # Seed work center (10 h/day effective) + active work order backlog (80 h remaining)
    wc_laser = WorkCenter(
        company_id=1,
        code="LSR-01",
        name="Fiber Laser 1",
        work_center_type="laser",
        capacity_hours_per_day=10.0,
        efficiency_factor=1.0,
        availability_rate=100.0,
        is_active=True,
    )
    part = Part(
        company_id=1,
        part_number="P-BACKLOG-1",
        name="Backlog Panel",
        part_type=PartType.MANUFACTURED,
    )
    db.add_all([wc_laser, part])
    db.flush()

    wo = WorkOrder(
        company_id=1,
        work_order_number="WO-PR-D-1",
        part_id=part.id,
        quantity_ordered=20,
        status=WorkOrderStatus.RELEASED,
        priority=5,
    )
    db.add(wo)
    db.flush()
    db.add(
        WorkOrderOperation(
            company_id=1,
            work_order_id=wo.id,
            work_center_id=wc_laser.id,
            sequence=10,
            operation_number="10",
            name="Laser Cut Backlog",
            operation_group="LASER",
            setup_time_hours=2.0,
            run_time_hours=88.0,
            actual_setup_hours=2.0,
            actual_run_hours=8.0,
            status=OperationStatus.READY,
        )
    )
    db.commit()

    # Create primary quote + a second open contingent quote (40 h laser @ 80% win prob = 32 contingent h)
    q1 = client.post(BASE, json={"title": "Primary Panel RFQ", "plan": _priced_plan("10")}, headers=h1)
    assert q1.status_code == 200
    q1_id = q1.json()["id"]

    q2 = client.post(BASE, json={"title": "Big Open Contingent RFQ", "plan": _priced_plan("80")}, headers=h1)
    assert q2.status_code == 200
    q2_id = q2.json()["id"]

    # Set q2 win_probability = 0.80 so contingent load is substantial
    r_q2 = client.put(
        f"{BASE}/{q2_id}/commercial",
        json={"rfq_type": "firm", "win_probability": 0.8, "disposition": "open"},
        headers=h1,
    )
    assert r_q2.status_code == 200

    # 1. GET commercial defaults + tenant isolation
    g = client.get(f"{BASE}/{q1_id}/commercial", headers=h1)
    assert g.status_code == 200
    assert g.json()["persisted"] is False
    assert client.get(f"{BASE}/{q1_id}/commercial", headers=h2).status_code == 404

    # 2. Compute quantity tiers (1, 10, 50) -> unit price drops as setup amortizes
    tiers_res = client.post(
        f"{BASE}/{q1_id}/quantity-tiers/compute",
        json={"quantities": ["1", "10", "50"]},
        headers=h1,
    )
    assert tiers_res.status_code == 200
    tiers = tiers_res.json()["quantity_tiers"]
    assert [t["quantity"] for t in tiers] == ["1", "10", "50"]
    assert Decimal(tiers[0]["unit_price"]) > Decimal(tiers[1]["unit_price"]) > Decimal(tiers[2]["unit_price"])

    # 3. Live due-date promise WITH vs WITHOUT contingent RFQ load
    p_with = client.post(
        f"{BASE}/{q1_id}/due-date-promise",
        json={"include_contingent_rfq": True, "as_of": "2026-12-28"},
        headers=h1,
    )
    assert p_with.status_code == 200
    pw = p_with.json()
    assert pw["contingent_open_rfq_count"] == 1
    assert pw["bottlenecks"][0]["committed_backlog_hours"] == pytest.approx(80.0)
    assert pw["bottlenecks"][0]["contingent_rfq_hours"] > 20.0
    assert pw["comparison"]["contingent_rfq_delta_days"] >= 2
    assert pw["comparison"]["at_risk_if_fixed_promise"] is True

    p_without = client.post(
        f"{BASE}/{q1_id}/due-date-promise",
        json={"include_contingent_rfq": False, "as_of": "2026-12-28"},
        headers=h1,
    )
    assert p_without.status_code == 200
    assert p_without.json()["recommended_standard_days"] < pw["recommended_standard_days"]

    # 4. Validation: viewer forbidden (403); lost without loss_reason rejected (422)
    assert client.put(f"{BASE}/{q1_id}/commercial", json={"disposition": "won"}, headers=hv).status_code == 403
    assert client.put(f"{BASE}/{q1_id}/commercial", json={"disposition": "lost"}, headers=h1).status_code == 422

    # 5. Save commercial terms with quantity tiers + lead-time tiers + lost disposition
    std_tier = pw["lead_time_tiers"][0]
    saved = client.put(
        f"{BASE}/{q1_id}/commercial",
        json={
            "rfq_type": "repeat",
            "win_probability": 0.5,
            "disposition": "lost",
            "loss_reason": "price",
            "competitor_name": "Competitor X",
            "price_delta_pct": 11.5,
            "disposition_note": "Customer cited 11.5% lower bid",
            "payment_terms": "Net 45",
            "valid_days": 45,
            "quantity_tiers": tiers,
            "lead_time_tiers": pw["lead_time_tiers"],
            "promised_lead_time_days": std_tier["business_days"],
            "promised_due_date": std_tier["promised_date"],
            "due_date_snapshot": pw,
        },
        headers=h1,
    )
    assert saved.status_code == 200
    s_body = saved.json()
    assert s_body["version"] == 1
    assert s_body["disposition"] == "lost"
    assert s_body["loss_reason"] == "price"
    assert len(s_body["quantity_tiers"]) == 3
    assert len(s_body["lead_time_tiers"]) == 3

    # 6. Stale expected_version returns 409
    stale = client.put(
        f"{BASE}/{q1_id}/commercial",
        json={"expected_version": 99, "disposition": "won"},
        headers=h1,
    )
    assert stale.status_code == 409

    # 7. Commercial analytics summary (company-scoped)
    summary = client.get(f"{BASE}/analytics/commercial-summary", headers=h1)
    assert summary.status_code == 200
    sm = summary.json()
    assert sm["total_quotes"] == 2
    assert sm["by_disposition"]["lost"] == 1
    assert sm["by_disposition"]["open"] == 1
    assert sm["loss_reason_counts"] == {"price": 1}
    assert sm["avg_lost_price_delta_pct"] == pytest.approx(11.5)
    assert sm["total_contingent_rfq_hours"] > 20.0

    # Other company sees zero quotes
    summary_other = client.get(f"{BASE}/analytics/commercial-summary", headers=h2)
    assert summary_other.status_code == 200
    assert summary_other.json()["total_quotes"] == 0


def test_commercial_save_rolls_back_on_audit_write_error(client, db_session, monkeypatch):
    db = db_session
    mgr = make_user(db, role=UserRole.MANAGER, company_id=1)
    h1 = headers_for(mgr)
    created = client.post(BASE, json={"title": "Audit Rollback Commercial"}, headers=h1)
    qid = created.json()["id"]

    def boom(*args, **kwargs):
        raise AuditWriteError("audit down")

    monkeypatch.setattr(AuditService, "log_required", boom)
    res = client.put(f"{BASE}/{qid}/commercial", json={"rfq_type": "expedite"}, headers=h1)
    assert res.status_code == 503
    db.expire_all()
    assert db.query(FabricationQuoteCommercial).filter(FabricationQuoteCommercial.quote_id == qid).first() is None
