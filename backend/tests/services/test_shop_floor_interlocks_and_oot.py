"""Unit & API tests for Shop-Floor Truth & Qualification/Calibration Interlocks (#1):
- Server-side qualification & calibration hard interlocks (opt-in per company)
- AS9100D Out-of-Tolerance (OOT) gauge impact query (direct step records + station exposure)
- Immutable raw_clock_in / raw_clock_out timestamps & raw-vs-adjusted labor integrity report
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.calibration import CalibrationRecord, CalibrationStatus, Equipment
from app.models.operator_certification import (
    CertificationStatus,
    CertificationType,
    OperatorCertification,
    SkillMatrix,
)
from app.models.part import Part, PartType
from app.models.process_sheet import OperationStepRecord, ProcessSheet, WOOperationStep
from app.models.quality import NCRSource, NonConformanceReport
from app.models.time_entry import TimeEntry
from app.models.user import UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from tests.api.kiosk_test_helpers import make_user, user_headers


def _setup_wc_and_op(db: Session, company_id: int, *, wc_code: str, req_cert=None):
    wc = WorkCenter(
        company_id=company_id,
        code=wc_code,
        name=f"Station {wc_code}",
        work_center_type="welding",
        capacity_hours_per_day=8.0,
        is_active=True,
        required_certification_type=req_cert,
    )
    part = Part(
        company_id=company_id,
        part_number=f"PN-{wc_code}",
        name=f"Part {wc_code}",
        part_type=PartType.MANUFACTURED,
    )
    db.add_all([wc, part])
    db.flush()

    wo = WorkOrder(
        company_id=company_id,
        work_order_number=f"WO-{wc_code}-1",
        part_id=part.id,
        customer_name="AeroPrime Corp",
        lot_number=f"LOT-{wc_code}-99",
        quantity_ordered=10,
        status=WorkOrderStatus.RELEASED,
        priority=2,
    )
    db.add(wo)
    db.flush()

    op = WorkOrderOperation(
        company_id=company_id,
        work_order_id=wo.id,
        work_center_id=wc.id,
        sequence=10,
        operation_number="10",
        name="Weld & Inspect",
        setup_time_hours=0.5,
        run_time_hours=2.0,
        status=OperationStatus.READY,
    )
    db.add(op)
    db.commit()
    return wc, wo, op


@pytest.mark.api
@pytest.mark.requires_db
def test_qualification_and_calibration_hard_interlocks_block_and_unblock(client: TestClient, db_session: Session):
    admin = make_user(db_session, role=UserRole.ADMIN, first_name="Qual", last_name="Admin")
    op_user = make_user(
        db_session, role=UserRole.OPERATOR, first_name="Floor", last_name="Welder", company_id=admin.company_id
    )
    admin_headers = user_headers(admin)
    op_headers = user_headers(op_user)

    wc, wo, op = _setup_wc_and_op(
        db_session,
        admin.company_id,
        wc_code="WLD-INT1",
        req_cert=CertificationType.WELDING,
    )

    # Add an OVERDUE gauge located at WLD-INT1
    gauge = Equipment(
        company_id=admin.company_id,
        equipment_id="CAL-WLD-01",
        name="Digital Caliper 6in",
        equipment_type="Caliper",
        location="WLD-INT1",
        last_calibration_date=date.today() - timedelta(days=400),
        next_calibration_date=date.today() - timedelta(days=35),
        status=CalibrationStatus.OVERDUE,
        is_active=True,
    )
    db_session.add(gauge)
    db_session.commit()

    # 1. Default policy is OFF
    pol = client.get("/api/v1/shop-floor/interlock-policy", headers=admin_headers)
    assert pol.status_code == 200
    assert pol.json()["enforce_qualification_interlock"] is False
    assert pol.json()["enforce_calibration_interlock"] is False

    # Operator cannot update policy (403)
    denied_pol = client.put(
        "/api/v1/shop-floor/interlock-policy",
        json={"enforce_qualification_interlock": True, "enforce_calibration_interlock": True},
        headers=op_headers,
    )
    assert denied_pol.status_code == 403

    # Admin enables both hard interlocks
    upd = client.put(
        "/api/v1/shop-floor/interlock-policy",
        json={"enforce_qualification_interlock": True, "enforce_calibration_interlock": True},
        headers=admin_headers,
    )
    assert upd.status_code == 200
    assert upd.json()["enforce_qualification_interlock"] is True
    assert upd.json()["enforce_calibration_interlock"] is True

    # 2. Unqualified operator attempting clock-in -> 403 qualification_interlock_blocked & ZERO mutation!
    blocked_q = client.post(
        "/api/v1/shop-floor/clock-in",
        json={"work_order_id": wo.id, "operation_id": op.id, "work_center_id": wc.id},
        headers=op_headers,
    )
    assert blocked_q.status_code == 403, blocked_q.text
    assert blocked_q.json()["detail"]["code"] == "qualification_interlock_blocked"
    db_session.expire_all()
    assert db_session.query(WorkOrderOperation).get(op.id).status == OperationStatus.READY
    assert db_session.query(TimeEntry).filter(TimeEntry.operation_id == op.id).count() == 0
    assert (
        db_session.query(AuditLog)
        .filter(AuditLog.action == "SHOP_FLOOR_INTERLOCK_BLOCKED", AuditLog.resource_id == op.id)
        .count()
        == 1
    )

    # 3. Qualify the operator (SkillMatrix level 3 + active WELDING cert) -> now hits CALIBRATION interlock!
    db_session.add(
        SkillMatrix(
            company_id=admin.company_id,
            user_id=op_user.id,
            work_center_id=wc.id,
            skill_level=3,
            is_active=True,
        )
    )
    db_session.add(
        OperatorCertification(
            company_id=admin.company_id,
            user_id=op_user.id,
            certification_type=CertificationType.WELDING,
            certification_name="AWS D17.1 TIG",
            status=CertificationStatus.ACTIVE,
            expiration_date=date.today() + timedelta(days=180),
        )
    )
    db_session.commit()

    blocked_c = client.post(
        "/api/v1/shop-floor/clock-in",
        json={"work_order_id": wo.id, "operation_id": op.id, "work_center_id": wc.id},
        headers=op_headers,
    )
    assert blocked_c.status_code == 403, blocked_c.text
    assert blocked_c.json()["detail"]["code"] == "calibration_interlock_blocked"
    assert blocked_c.json()["detail"]["exceptions"][0]["equipment_tag"] == "CAL-WLD-01"
    db_session.expire_all()
    assert db_session.query(WorkOrderOperation).get(op.id).status == OperationStatus.READY

    # 4. Calibrate the gauge (active, due next year) -> clock-in now SUCCEEDS and stamps immutable raw_clock_in!
    gauge.status = CalibrationStatus.ACTIVE
    gauge.last_calibration_date = date.today()
    gauge.next_calibration_date = date.today() + timedelta(days=365)
    db_session.commit()

    ok_in = client.post(
        "/api/v1/shop-floor/clock-in",
        json={"work_order_id": wo.id, "operation_id": op.id, "work_center_id": wc.id},
        headers=op_headers,
    )
    assert ok_in.status_code == 200, ok_in.text
    te_id = ok_in.json()["id"]

    # 5. Clock out -> stamps immutable raw_clock_out; supervisor edits clock_out +45m -> raw_clock_out unchanged!
    ok_out = client.post(
        f"/api/v1/shop-floor/clock-out/{te_id}",
        json={"quantity_produced": 5, "quantity_scrapped": 0},
        headers=op_headers,
    )
    assert ok_out.status_code == 200, ok_out.text

    db_session.expire_all()
    te = db_session.query(TimeEntry).get(te_id)
    assert te.raw_clock_in is not None
    assert te.raw_clock_out is not None
    orig_raw_out = te.raw_clock_out

    # Simulate supervisor adjusting clock_out by +45 min
    te.clock_out = orig_raw_out + timedelta(minutes=45)
    db_session.commit()

    integrity = client.get("/api/v1/shop-floor/labor-integrity?days=7", headers=admin_headers)
    assert integrity.status_code == 200, integrity.text
    rep = integrity.json()
    assert rep["summary"]["entries_with_raw_punches"] >= 1
    assert rep["summary"]["adjusted_entry_count"] >= 1
    assert any(
        item["time_entry_id"] == te_id and item["total_drift_minutes"] >= 44.0 for item in rep["large_drift_entries"]
    )


@pytest.mark.api
@pytest.mark.requires_db
def test_oot_impact_traces_direct_step_records_station_exposure_and_ncrs(client: TestClient, db_session: Session):
    admin = make_user(db_session, role=UserRole.ADMIN, first_name="Qual", last_name="Eng")
    headers = user_headers(admin)

    wc, wo_direct, op_direct = _setup_wc_and_op(db_session, admin.company_id, wc_code="CMM-01")
    # Second WO with station exposure only (TimeEntry at CMM-01, no direct step record)
    wo_station = WorkOrder(
        company_id=admin.company_id,
        work_order_number="WO-STATION-2",
        part_id=wo_direct.part_id,
        customer_name="Orbital Dynamics",
        lot_number="LOT-STN-2",
        quantity_ordered=5,
        status=WorkOrderStatus.IN_PROGRESS,
        priority=3,
    )
    db_session.add(wo_station)
    db_session.flush()

    gauge = Equipment(
        company_id=admin.company_id,
        equipment_id="CMM-PROBE-07",
        name="Zeiss CMM Probe",
        equipment_type="CMM",
        location="CMM-01",
        last_calibration_date=date.today() - timedelta(days=90),
        next_calibration_date=date.today() - timedelta(days=1),
        status=CalibrationStatus.OUT_OF_SERVICE,
        is_active=True,
    )
    db_session.add(gauge)
    db_session.flush()

    # Passing calibration 90 days ago, failing calibration today
    db_session.add_all(
        [
            CalibrationRecord(
                company_id=admin.company_id,
                equipment_id=gauge.id,
                calibration_date=date.today() - timedelta(days=90),
                due_date=date.today() + timedelta(days=275),
                result="pass",
                as_found="In tolerance",
                as_left="In tolerance",
            ),
            CalibrationRecord(
                company_id=admin.company_id,
                equipment_id=gauge.id,
                calibration_date=date.today(),
                due_date=date.today(),
                result="fail",
                as_found="Drifted +0.004 in out of tolerance",
                as_left="Quarantined",
            ),
        ]
    )

    sheet = ProcessSheet(
        company_id=admin.company_id,
        sheet_number="PS-OOT-1",
        title="CMM Inspection Sheet",
        revision="A",
        status="released",
        created_by=admin.id,
    )
    db_session.add(sheet)
    db_session.flush()

    step = WOOperationStep(
        company_id=admin.company_id,
        work_order_operation_id=op_direct.id,
        source_sheet_id=sheet.id,
        source_sheet_revision="A",
        sequence=1,
        label="Verify bore diameter",
        step_type="measurement",
    )
    db_session.add(step)
    db_session.flush()

    db_session.add(
        OperationStepRecord(
            company_id=admin.company_id,
            wo_operation_step_id=step.id,
            work_order_operation_id=op_direct.id,
            serial_number="SN-10042",
            value_numeric=1.2505,
            is_conforming=True,
            recorded_by=admin.id,
            recorded_at=datetime.utcnow() - timedelta(days=10),
            equipment_id=gauge.id,
        )
    )
    db_session.add(
        TimeEntry(
            company_id=admin.company_id,
            user_id=admin.id,
            work_order_id=wo_station.id,
            work_center_id=wc.id,
            clock_in=datetime.utcnow() - timedelta(days=5),
            raw_clock_in=datetime.utcnow() - timedelta(days=5),
        )
    )
    db_session.add(
        NonConformanceReport(
            company_id=admin.company_id,
            ncr_number="NCR-OOT-1",
            source=NCRSource.IN_PROCESS,
            work_order_id=wo_direct.id,
            part_id=wo_direct.part_id,
            title="OOT gauge containment",
            description="Quarantined due to CMM-PROBE-07 OOT",
        )
    )
    db_session.commit()

    resp = client.get(f"/api/v1/calibration/equipment/{gauge.id}/oot-impact", headers=headers)
    assert resp.status_code == 200, resp.text
    oot = resp.json()
    assert oot["equipment"]["equipment_id"] == "CMM-PROBE-07"
    assert oot["summary"]["direct_affected_work_order_count"] == 1
    assert oot["summary"]["station_exposed_work_order_count"] == 1
    assert oot["summary"]["total_exposed_work_order_count"] == 2
    assert oot["summary"]["work_orders_with_ncr"] == 1
    assert oot["summary"]["ncr_coverage_pct"] == 50.0
    assert "SN-10042" in oot["affected_serials"]
    assert "AeroPrime Corp" in oot["affected_customers"]
    assert "Orbital Dynamics" in oot["affected_customers"]
