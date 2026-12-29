"""Shop-floor qualification & calibration interlocks, AS9100D Out-of-Tolerance (OOT)
impact analysis, and raw-vs-adjusted labor integrity analytics (Wave 2 #1).

Safety & backward-compatibility invariants:
- Both hard interlock flags (``Company.enforce_qualification_interlock`` and
  ``Company.enforce_calibration_interlock``) default OFF so existing tenants keep
  warn-and-record behavior until explicitly opted in by an Admin/Manager/Quality user.
- When enabled, violations block operation start / clock-in with HTTP 403 BEFORE any
  TimeEntry or operation status mutation, and write a tamper-evident audit row.
- Every query is strictly tenant-scoped (``company_id``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.models.calibration import CalibrationRecord, CalibrationStatus, Equipment
from app.models.company import Company
from app.models.process_sheet import OperationStepRecord
from app.models.quality import NonConformanceReport
from app.models.time_entry import TimeEntry
from app.models.user import User
from app.models.work_center import WorkCenter
from app.models.work_order import WorkOrder, WorkOrderOperation
from app.services.audit_service import AuditService
from app.services.company_time import company_today, company_window
from app.services.operator_qualification_service import evaluate_operator_qualification

INTERLOCK_BLOCKED_AUDIT_ACTION = "SHOP_FLOOR_INTERLOCK_BLOCKED"


@dataclass(frozen=True)
class CalibrationInterlockException:
    code: str
    severity: str
    message: str
    equipment_db_id: int
    equipment_tag: str
    equipment_name: str
    effective_status: str
    next_calibration_date: Optional[str]
    days_overdue: Optional[int]

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "reference_type": "equipment",
            "reference_id": self.equipment_db_id,
            "equipment_tag": self.equipment_tag,
            "equipment_name": self.equipment_name,
            "effective_status": self.effective_status,
            "next_calibration_date": self.next_calibration_date,
            "days_overdue": self.days_overdue,
        }


def effective_equipment_status(eq: Equipment, *, today: Optional[date] = None) -> tuple[str, Optional[int]]:
    """Derive live calibration status from stored status + ``next_calibration_date``."""
    ref = today or date.today()
    raw_status = eq.status.value if hasattr(eq.status, "value") else str(eq.status or "active")
    if raw_status in (CalibrationStatus.OUT_OF_SERVICE.value, CalibrationStatus.RETIRED.value):
        days_over = (
            (ref - eq.next_calibration_date).days
            if eq.next_calibration_date and eq.next_calibration_date < ref
            else None
        )
        return raw_status, days_over
    if eq.next_calibration_date is not None:
        if eq.next_calibration_date < ref:
            return CalibrationStatus.OVERDUE.value, (ref - eq.next_calibration_date).days
        if eq.next_calibration_date <= ref + timedelta(days=30):
            return CalibrationStatus.DUE.value, None
    if raw_status == CalibrationStatus.OVERDUE.value:
        return CalibrationStatus.OVERDUE.value, None
    return raw_status, None


def _tokens_match_work_center(field_value: Optional[str], wc: WorkCenter) -> bool:
    if not field_value or not field_value.strip():
        return False
    norm = field_value.strip().lower()
    code = (wc.code or "").strip().lower()
    name = (wc.name or "").strip().lower()
    if code and (norm == code or code in norm.split()):
        return True
    if name and len(name) >= 3 and name in norm:
        return True
    return False


def evaluate_calibration_interlock(
    db: Session,
    *,
    company_id: int,
    work_center_id: Optional[int],
    today: Optional[date] = None,
) -> list[CalibrationInterlockException]:
    """Detect any active calibration gauge assigned to ``work_center_id`` that is OVERDUE
    or OUT_OF_SERVICE. Read-only and tenant-scoped."""
    if work_center_id is None:
        return []
    wc = db.query(WorkCenter).filter(WorkCenter.id == work_center_id, WorkCenter.company_id == company_id).first()
    if wc is None:
        return []

    gauges = (
        db.query(Equipment).filter(Equipment.company_id == company_id, Equipment.is_active == True).all()  # noqa: E712
    )
    violations: list[CalibrationInterlockException] = []
    for eq in gauges:
        if not (_tokens_match_work_center(eq.location, wc) or _tokens_match_work_center(eq.assigned_to, wc)):
            continue
        eff_status, days_over = effective_equipment_status(eq, today=today)
        if eff_status in (CalibrationStatus.OVERDUE.value, CalibrationStatus.OUT_OF_SERVICE.value):
            violations.append(
                CalibrationInterlockException(
                    code=(
                        "equipment_calibration_overdue"
                        if eff_status == CalibrationStatus.OVERDUE.value
                        else "equipment_out_of_service"
                    ),
                    severity="high",
                    message=(
                        f"Gauge {eq.equipment_id} ({eq.name}) at {wc.code} is {eff_status.replace('_', ' ')}"
                        + (f" by {days_over} day(s)." if days_over is not None else ".")
                    ),
                    equipment_db_id=eq.id,
                    equipment_tag=eq.equipment_id,
                    equipment_name=eq.name,
                    effective_status=eff_status,
                    next_calibration_date=eq.next_calibration_date.isoformat() if eq.next_calibration_date else None,
                    days_overdue=days_over,
                )
            )
    return violations


def enforce_start_interlocks_if_enabled(
    db: Session,
    *,
    company_id: int,
    user: User,
    operation: WorkOrderOperation,
    work_center_id: Optional[int],
    audit: AuditService,
    source: str,
) -> list[CalibrationInterlockException]:
    """Check company hard-interlock switches BEFORE mutating operation/TimeEntry state.

    - If ``enforce_qualification_interlock`` is True and operator lacks required skill/cert ->
      records tamper-evident ``SHOP_FLOOR_INTERLOCK_BLOCKED`` audit row and raises HTTP 403.
    - If ``enforce_calibration_interlock`` is True and any gauge assigned to the work center
      is OVERDUE or OUT_OF_SERVICE -> records audit row and raises HTTP 403.
    - Always returns any detected calibration exceptions so callers can surface advisory warnings
      even when hard enforcement is OFF.
    """
    flags = (
        db.query(Company.enforce_qualification_interlock, Company.enforce_calibration_interlock)
        .filter(Company.id == company_id)
        .first()
    )
    enforce_qual = bool(flags[0]) if flags else False
    enforce_cal = bool(flags[1]) if flags else False

    cal_exceptions = evaluate_calibration_interlock(db, company_id=company_id, work_center_id=work_center_id)

    if enforce_qual and work_center_id is not None:
        qual_exceptions = evaluate_operator_qualification(
            db,
            user_id=user.id,
            work_center_id=work_center_id,
            company_id=company_id,
        )
        if qual_exceptions:
            payload = [exc.as_dict() for exc in qual_exceptions]
            audit.log(
                action=INTERLOCK_BLOCKED_AUDIT_ACTION,
                resource_type="work_order_operation",
                resource_id=operation.id,
                description=f"Blocked {source} on op {operation.id}: operator qualification interlock",
                extra_data={"interlock": "qualification", "source": source, "exceptions": payload},
            )
            db.commit()
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "qualification_interlock_blocked",
                    "message": qual_exceptions[0].message,
                    "exceptions": payload,
                },
            )

    if enforce_cal and cal_exceptions:
        payload = [exc.as_dict() for exc in cal_exceptions]
        audit.log(
            action=INTERLOCK_BLOCKED_AUDIT_ACTION,
            resource_type="work_order_operation",
            resource_id=operation.id,
            description=f"Blocked {source} on op {operation.id}: calibration interlock",
            extra_data={"interlock": "calibration", "source": source, "exceptions": payload},
        )
        db.commit()
        raise HTTPException(
            status_code=403,
            detail={
                "code": "calibration_interlock_blocked",
                "message": cal_exceptions[0].message,
                "exceptions": payload,
            },
        )

    return cal_exceptions


# ---------------------------------------------------------------------------
# AS9100D Out-of-Tolerance (OOT) Impact Analysis
# ---------------------------------------------------------------------------


def compute_oot_impact_report(
    db: Session,
    *,
    company_id: int,
    equipment_db_id: int,
    window_start_override: Optional[date] = None,
    window_end_override: Optional[date] = None,
) -> dict[str, Any]:
    """Trace every work order, lot, serial, and customer potentially affected by an
    out-of-tolerance or overdue calibration gauge since its last passing calibration."""
    eq = db.query(Equipment).filter(Equipment.id == equipment_db_id, Equipment.company_id == company_id).first()
    if eq is None:
        raise HTTPException(404, "Equipment not found")

    records = (
        db.query(CalibrationRecord)
        .filter(CalibrationRecord.company_id == company_id, CalibrationRecord.equipment_id == eq.id)
        .order_by(CalibrationRecord.calibration_date.desc(), CalibrationRecord.id.desc())
        .all()
    )
    latest_fail = next((r for r in records if (r.result or "").lower() == "fail"), None)
    last_pass = next(
        (
            r
            for r in records
            if (r.result or "").lower() in ("pass", "adjusted")
            and (latest_fail is None or r.calibration_date <= latest_fail.calibration_date)
        ),
        None,
    )

    today = company_today(db, company_id)
    win_end_date = window_end_override or (latest_fail.calibration_date if latest_fail else today)
    win_start_date = (
        window_start_override
        or (last_pass.calibration_date if last_pass else None)
        or eq.last_calibration_date
        or (win_end_date - timedelta(days=365))
    )
    win_start_dt, win_end_dt = company_window(db, company_id, win_start_date, win_end_date)

    eff_status, days_over = effective_equipment_status(eq, today=today)

    # 1. Direct gauge measurement evidence via OperationStepRecord.equipment_id
    step_records = (
        db.query(OperationStepRecord)
        .options(
            joinedload(OperationStepRecord.work_order_operation)
            .joinedload(WorkOrderOperation.work_order)
            .joinedload(WorkOrder.part)
        )
        .filter(
            OperationStepRecord.company_id == company_id,
            OperationStepRecord.equipment_id == eq.id,
            OperationStepRecord.recorded_at >= win_start_dt,
            OperationStepRecord.recorded_at < win_end_dt,
        )
        .order_by(OperationStepRecord.recorded_at.desc())
        .all()
    )

    direct_by_wo: dict[int, dict[str, Any]] = {}
    affected_customers: set[str] = set()
    affected_lots: set[str] = set()
    affected_serials: set[str] = set()

    for rec in step_records:
        op = rec.work_order_operation
        wo = op.work_order if op else None
        if wo is None or wo.is_deleted:
            continue
        if wo.customer_name:
            affected_customers.add(wo.customer_name)
        if wo.lot_number:
            affected_lots.add(wo.lot_number)
        if rec.serial_number:
            affected_serials.add(rec.serial_number)
        entry = direct_by_wo.setdefault(
            wo.id,
            {
                "work_order_id": wo.id,
                "work_order_number": wo.work_order_number,
                "part_number": wo.part.part_number if wo.part else None,
                "customer_name": wo.customer_name,
                "lot_number": wo.lot_number,
                "status": wo.status.value if hasattr(wo.status, "value") else str(wo.status),
                "exposure_type": "direct_step_record",
                "measurement_count": 0,
                "serial_numbers": [],
                "operations": [],
                "latest_recorded_at": None,
            },
        )
        entry["measurement_count"] += 1
        if rec.serial_number and rec.serial_number not in entry["serial_numbers"]:
            entry["serial_numbers"].append(rec.serial_number)
        op_label = f"{op.operation_number or op.sequence} ({op.name})"
        if op_label not in entry["operations"]:
            entry["operations"].append(op_label)
        ts_iso = rec.recorded_at.isoformat() if rec.recorded_at else None
        if ts_iso and (entry["latest_recorded_at"] is None or ts_iso > entry["latest_recorded_at"]):
            entry["latest_recorded_at"] = ts_iso

    # 2. Station-level exposure: WOs processed at any WorkCenter matching equipment location/assigned_to
    matching_wcs = [
        wc
        for wc in db.query(WorkCenter).filter(WorkCenter.company_id == company_id).all()
        if _tokens_match_work_center(eq.location, wc) or _tokens_match_work_center(eq.assigned_to, wc)
    ]
    station_by_wo: dict[int, dict[str, Any]] = {}
    if matching_wcs:
        wc_ids = [wc.id for wc in matching_wcs]
        wc_code_by_id = {wc.id: wc.code for wc in matching_wcs}
        time_rows = (
            db.query(TimeEntry)
            .options(joinedload(TimeEntry.work_order).joinedload(WorkOrder.part))
            .filter(
                TimeEntry.company_id == company_id,
                TimeEntry.work_center_id.in_(wc_ids),
                TimeEntry.clock_in >= win_start_dt,
                TimeEntry.clock_in < win_end_dt,
                TimeEntry.work_order_id.isnot(None),
            )
            .all()
        )
        for te in time_rows:
            wo = te.work_order
            if wo is None or wo.is_deleted or wo.id in direct_by_wo:
                continue
            if wo.customer_name:
                affected_customers.add(wo.customer_name)
            if wo.lot_number:
                affected_lots.add(wo.lot_number)
            s_entry = station_by_wo.setdefault(
                wo.id,
                {
                    "work_order_id": wo.id,
                    "work_order_number": wo.work_order_number,
                    "part_number": wo.part.part_number if wo.part else None,
                    "customer_name": wo.customer_name,
                    "lot_number": wo.lot_number,
                    "status": wo.status.value if hasattr(wo.status, "value") else str(wo.status),
                    "exposure_type": "station_location_exposure",
                    "work_center_code": wc_code_by_id.get(te.work_center_id),
                    "time_entry_count": 0,
                    "latest_clock_in": None,
                },
            )
            s_entry["time_entry_count"] += 1
            ts_iso = te.clock_in.isoformat() if te.clock_in else None
            if ts_iso and (s_entry["latest_clock_in"] is None or ts_iso > s_entry["latest_clock_in"]):
                s_entry["latest_clock_in"] = ts_iso

    all_wo_ids = sorted(set(direct_by_wo.keys()) | set(station_by_wo.keys()))
    ncr_wo_ids: set[int] = set()
    if all_wo_ids:
        ncr_rows = (
            db.query(NonConformanceReport.work_order_id)
            .filter(
                NonConformanceReport.company_id == company_id,
                NonConformanceReport.work_order_id.in_(all_wo_ids),
            )
            .distinct()
            .all()
        )
        ncr_wo_ids = {r[0] for r in ncr_rows if r[0] is not None}

    for mapping in (direct_by_wo, station_by_wo):
        for wid, item in mapping.items():
            item["has_ncr"] = wid in ncr_wo_ids

    ncr_cov = round((len(ncr_wo_ids) / len(all_wo_ids)) * 100.0, 1) if all_wo_ids else 100.0

    return {
        "equipment": {
            "id": eq.id,
            "equipment_id": eq.equipment_id,
            "name": eq.name,
            "equipment_type": eq.equipment_type,
            "location": eq.location,
            "assigned_to": eq.assigned_to,
            "effective_status": eff_status,
            "days_overdue": days_over,
            "last_calibration_date": eq.last_calibration_date.isoformat() if eq.last_calibration_date else None,
            "next_calibration_date": eq.next_calibration_date.isoformat() if eq.next_calibration_date else None,
        },
        "exposure_window": {
            "start_date": win_start_date.isoformat(),
            "end_date": win_end_date.isoformat(),
            "last_passing_calibration_date": last_pass.calibration_date.isoformat() if last_pass else None,
            "latest_failed_calibration_date": latest_fail.calibration_date.isoformat() if latest_fail else None,
            "latest_as_found": latest_fail.as_found if latest_fail else None,
        },
        "summary": {
            "direct_affected_work_order_count": len(direct_by_wo),
            "station_exposed_work_order_count": len(station_by_wo),
            "total_exposed_work_order_count": len(all_wo_ids),
            "direct_measurement_count": len(step_records),
            "affected_customer_count": len(affected_customers),
            "affected_lot_count": len(affected_lots),
            "affected_serial_count": len(affected_serials),
            "work_orders_with_ncr": len(ncr_wo_ids),
            "ncr_coverage_pct": ncr_cov,
        },
        "affected_customers": sorted(affected_customers),
        "affected_lots": sorted(affected_lots),
        "affected_serials": sorted(affected_serials),
        "direct_affected_work_orders": sorted(direct_by_wo.values(), key=lambda x: x["work_order_number"]),
        "station_exposed_work_orders": sorted(station_by_wo.values(), key=lambda x: x["work_order_number"]),
    }


# ---------------------------------------------------------------------------
# Raw vs. Adjusted Labor Truth Analytics
# ---------------------------------------------------------------------------


def compute_labor_integrity_report(
    db: Session,
    *,
    company_id: int,
    days: int = 30,
) -> dict[str, Any]:
    """Compare immutable raw floor punches (``raw_clock_in``/``raw_clock_out``) against
    effective supervisor-adjusted timestamps, plus scrap-reason coding completeness."""
    cutoff = datetime.utcnow() - timedelta(days=days)
    entries = (
        db.query(TimeEntry)
        .filter(
            TimeEntry.company_id == company_id,
            TimeEntry.clock_in >= cutoff,
        )
        .order_by(TimeEntry.clock_in.desc())
        .limit(2000)
        .all()
    )

    total = len(entries)
    with_raw = 0
    adjusted_count = 0
    large_drift_entries: list[dict[str, Any]] = []
    total_abs_drift_minutes = 0.0
    scrap_entries = 0
    coded_scrap_entries = 0

    for te in entries:
        if (te.quantity_scrapped or 0.0) > 0:
            scrap_entries += 1
            if te.scrap_reason_code_id is not None or (te.scrap_reason and te.scrap_reason.strip()):
                coded_scrap_entries += 1

        if te.raw_clock_in is None and te.raw_clock_out is None:
            continue
        with_raw += 1
        in_drift = (
            abs((te.clock_in - te.raw_clock_in).total_seconds()) / 60.0 if te.clock_in and te.raw_clock_in else 0.0
        )
        out_drift = (
            abs((te.clock_out - te.raw_clock_out).total_seconds()) / 60.0 if te.clock_out and te.raw_clock_out else 0.0
        )
        drift_min = round(in_drift + out_drift, 1)
        if drift_min >= 1.0:
            adjusted_count += 1
            total_abs_drift_minutes += drift_min
            if drift_min >= 15.0 and len(large_drift_entries) < 50:
                large_drift_entries.append(
                    {
                        "time_entry_id": te.id,
                        "work_order_id": te.work_order_id,
                        "operation_id": te.operation_id,
                        "user_id": te.user_id,
                        "raw_clock_in": te.raw_clock_in.isoformat() if te.raw_clock_in else None,
                        "effective_clock_in": te.clock_in.isoformat() if te.clock_in else None,
                        "raw_clock_out": te.raw_clock_out.isoformat() if te.raw_clock_out else None,
                        "effective_clock_out": te.clock_out.isoformat() if te.clock_out else None,
                        "total_drift_minutes": drift_min,
                        "clock_out_source": te.clock_out_source,
                    }
                )

    avg_drift = round(total_abs_drift_minutes / adjusted_count, 1) if adjusted_count else 0.0
    scrap_coding_pct = round((coded_scrap_entries / scrap_entries) * 100.0, 1) if scrap_entries else 100.0

    # Also surface total count of entries in DB with raw timestamps for adoption visibility
    total_raw_all_time = (
        db.query(func.count(TimeEntry.id))
        .filter(TimeEntry.company_id == company_id, TimeEntry.raw_clock_in.isnot(None))
        .scalar()
        or 0
    )

    return {
        "window_days": days,
        "summary": {
            "total_time_entries": total,
            "entries_with_raw_punches": with_raw,
            "all_time_raw_punch_count": int(total_raw_all_time),
            "adjusted_entry_count": adjusted_count,
            "adjusted_rate_pct": round((adjusted_count / with_raw) * 100.0, 1) if with_raw else 0.0,
            "total_abs_drift_hours": round(total_abs_drift_minutes / 60.0, 2),
            "mean_drift_minutes_when_adjusted": avg_drift,
            "scrap_entry_count": scrap_entries,
            "scrap_coding_coverage_pct": scrap_coding_pct,
        },
        "large_drift_entries": large_drift_entries,
    }
