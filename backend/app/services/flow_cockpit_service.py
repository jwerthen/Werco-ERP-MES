"""Flow Cockpit reads and draft-triage writes.

Reads never reconcile. Writes reuse the existing cancel (status ``cancelled``)
and archive (soft delete) patterns: tenant-scoped, audited, FKs left intact.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Iterable, List, Literal, Optional, Sequence, Tuple

from fastapi import HTTPException, Request
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session, joinedload

from app.models.part import Part
from app.models.user import User
from app.models.work_center import WorkCenter
from app.models.work_order import WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.models.work_order_blocker import UNRESOLVED_BLOCKER_STATUSES, WorkOrderBlocker
from app.schemas.flow_cockpit import (
    AT_RISK_HORIZON_DAYS,
    BULK_TRIAGE_MAX,
    DEFAULT_STALE_DRAFT_AGE,
    FlowCockpitAssembly,
    FlowCockpitDraftRow,
    FlowCockpitKpis,
    FlowCockpitLateRiskRow,
    FlowCockpitResponse,
    WorkOrderBulkTriageResponse,
    WorkOrderBulkTriageResult,
)
from app.services.audit_service import AuditService
from app.services.company_time import company_today
from app.services.material_consumption_service import cancel_open_allocations_for_work_order
from app.services.work_order_browse_service import (
    LATE_STATUSES,
    _assembly_part_clause,
    _nest_assembly_search_clause,
    held_or_blocked_clause,
    late_promise_date,
    late_work_order_clause,
)
from app.services.work_order_state_service import is_operation_finished

STALE_KPI_DAYS = 14
LATE_RISK_CAP = 500
DRAFT_PAGE_MAX = 100


def _age_days(created_at: Optional[datetime], now: datetime) -> int:
    if created_at is None:
        return 0
    delta = now - created_at
    return max(0, delta.days)


def _promise_date(wo: WorkOrder) -> Optional[date]:
    return wo.must_ship_by or wo.due_date


def _current_operation(wo: WorkOrder) -> Optional[WorkOrderOperation]:
    operations = sorted(wo.operations or [], key=lambda op: op.sequence)
    return next((op for op in operations if not is_operation_finished(op.status)), None)


def _search_clause(company_id: int, search: str):
    pattern = "%" + search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    return or_(
        *[
            column.ilike(pattern, escape="\\")
            for column in (
                WorkOrder.work_order_number,
                WorkOrder.customer_name,
                WorkOrder.customer_po,
                WorkOrder.lot_number,
                WorkOrder.unit_number,
                Part.part_number,
                Part.name,
            )
        ],
        _nest_assembly_search_clause(company_id, pattern),
    )


def _draft_query(
    db: Session,
    company_id: int,
    *,
    stale_age: str,
    search: Optional[str],
    customer: Optional[str],
    assembly_part_id: Optional[int],
    now: datetime,
):
    query = (
        db.query(WorkOrder)
        .outerjoin(Part, and_(Part.id == WorkOrder.part_id, Part.company_id == company_id))
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted.is_(False),
            WorkOrder.status == WorkOrderStatus.DRAFT,
        )
    )
    if stale_age != "all":
        cutoff = now - timedelta(days=int(stale_age))
        query = query.filter(WorkOrder.created_at <= cutoff)
    if search and search.strip():
        query = query.filter(_search_clause(company_id, search))
    if customer:
        query = query.filter(WorkOrder.customer_name == customer)
    if assembly_part_id is not None:
        query = query.filter(_assembly_part_clause(company_id, assembly_part_id))
    return query


def _kpi_counts(db: Session, company_id: int, today: date, now: datetime) -> FlowCockpitKpis:
    live = and_(WorkOrder.company_id == company_id, WorkOrder.is_deleted.is_(False))
    stale_cutoff = now - timedelta(days=STALE_KPI_DAYS)
    stale_drafts = (
        db.query(func.count(WorkOrder.id))
        .filter(live, WorkOrder.status == WorkOrderStatus.DRAFT, WorkOrder.created_at <= stale_cutoff)
        .scalar()
        or 0
    )
    overdue = db.query(func.count(WorkOrder.id)).filter(live, late_work_order_clause(today)).scalar() or 0
    blocked = (
        db.query(func.count(WorkOrder.id))
        .filter(live, WorkOrder.status.in_(LATE_STATUSES), held_or_blocked_clause(company_id))
        .scalar()
        or 0
    )
    horizon = today + timedelta(days=AT_RISK_HORIZON_DAYS)
    promise = late_promise_date()
    at_risk = (
        db.query(func.count(WorkOrder.id))
        .filter(
            live,
            WorkOrder.status.in_(LATE_STATUSES),
            ~late_work_order_clause(today),
            ~held_or_blocked_clause(company_id),
            promise.isnot(None),
            promise >= today,
            promise <= horizon,
        )
        .scalar()
        or 0
    )
    return FlowCockpitKpis(
        stale_drafts=int(stale_drafts),
        overdue=int(overdue),
        at_risk=int(at_risk),
        blocked=int(blocked),
    )


def _blocker_map(db: Session, company_id: int, work_order_ids: Sequence[int]) -> dict:
    if not work_order_ids:
        return {}
    rows = (
        db.query(WorkOrderBlocker)
        .filter(
            WorkOrderBlocker.company_id == company_id,
            WorkOrderBlocker.work_order_id.in_(list(work_order_ids)),
            WorkOrderBlocker.status.in_(UNRESOLVED_BLOCKER_STATUSES),
        )
        .order_by(WorkOrderBlocker.id)
        .all()
    )
    mapped = {}
    for row in rows:
        mapped.setdefault(row.work_order_id, row)
    return mapped


def load_flow_cockpit(
    db: Session,
    company_id: int,
    *,
    stale_age: str = DEFAULT_STALE_DRAFT_AGE,
    search: Optional[str] = None,
    customer: Optional[str] = None,
    assembly_part_id: Optional[int] = None,
    skip: int = 0,
    limit: int = 50,
) -> FlowCockpitResponse:
    today = company_today(db, company_id)
    now = datetime.utcnow()
    limit = min(max(limit, 1), DRAFT_PAGE_MAX)
    skip = max(skip, 0)

    draft_query = _draft_query(
        db,
        company_id,
        stale_age=stale_age,
        search=search,
        customer=customer,
        assembly_part_id=assembly_part_id,
        now=now,
    )
    stale_total = draft_query.with_entities(func.count(WorkOrder.id)).scalar() or 0
    if skip >= stale_total and stale_total:
        skip = max(0, ((stale_total - 1) // limit) * limit)
    drafts = (
        draft_query.options(joinedload(WorkOrder.part), joinedload(WorkOrder.operations))
        .order_by(WorkOrder.created_at.asc(), WorkOrder.id.asc())
        .offset(skip)
        .limit(limit)
        .all()
    )

    customers = [
        name
        for (name,) in (
            db.query(WorkOrder.customer_name)
            .filter(
                WorkOrder.company_id == company_id,
                WorkOrder.is_deleted.is_(False),
                WorkOrder.status == WorkOrderStatus.DRAFT,
                WorkOrder.customer_name.isnot(None),
                WorkOrder.customer_name != "",
            )
            .distinct()
            .order_by(WorkOrder.customer_name)
            .limit(1000)
            .all()
        )
    ]
    assembly_rows = (
        db.query(Part.id, Part.part_number, Part.name)
        .join(WorkOrder, and_(WorkOrder.part_id == Part.id, WorkOrder.company_id == company_id))
        .filter(
            Part.company_id == company_id,
            WorkOrder.is_deleted.is_(False),
            WorkOrder.status == WorkOrderStatus.DRAFT,
        )
        .distinct()
        .order_by(Part.part_number)
        .limit(500)
        .all()
    )

    live_active = and_(
        WorkOrder.company_id == company_id,
        WorkOrder.is_deleted.is_(False),
        WorkOrder.status.in_(LATE_STATUSES),
    )
    horizon = today + timedelta(days=AT_RISK_HORIZON_DAYS)
    promise = late_promise_date()
    late_risk_query = (
        db.query(WorkOrder)
        .options(
            joinedload(WorkOrder.part),
            joinedload(WorkOrder.operations).joinedload(WorkOrderOperation.work_center),
        )
        .filter(
            live_active,
            or_(
                late_work_order_clause(today),
                held_or_blocked_clause(company_id),
                and_(promise.isnot(None), promise >= today, promise <= horizon),
            ),
        )
    )
    late_risk_wos = late_risk_query.limit(LATE_RISK_CAP).all()
    blockers = _blocker_map(db, company_id, [wo.id for wo in late_risk_wos])

    late_risk_rows: List[FlowCockpitLateRiskRow] = []
    for wo in late_risk_wos:
        promise_date = _promise_date(wo)
        days_late = (today - promise_date).days if promise_date and promise_date < today else 0
        days_until = (promise_date - today).days if promise_date else None
        blocker = blockers.get(wo.id)
        on_hold = wo.status == WorkOrderStatus.ON_HOLD
        blocked = on_hold or blocker is not None
        overdue = promise_date is not None and promise_date < today
        if overdue:
            risk: Literal["overdue", "at_risk", "blocked"] = "overdue"
        elif blocked:
            risk = "blocked"
        else:
            risk = "at_risk"
        current = _current_operation(wo)
        work_center: Optional[WorkCenter] = current.work_center if current is not None else None
        late_risk_rows.append(
            FlowCockpitLateRiskRow(
                id=wo.id,
                work_order_number=wo.work_order_number,
                part_number=wo.part.part_number if wo.part else None,
                part_name=wo.part.name if wo.part else None,
                customer_name=wo.customer_name,
                status=wo.status,
                priority=wo.priority,
                due_date=wo.due_date,
                promise_date=promise_date,
                days_late=days_late,
                days_until_due=days_until,
                risk=risk,
                current_operation=current.name if current else None,
                current_operation_status=(
                    current.status.value
                    if current and hasattr(current.status, "value")
                    else (current.status if current else None)
                ),
                work_center_id=work_center.id if work_center else (current.work_center_id if current else None),
                work_center_code=work_center.code if work_center else None,
                work_center_name=work_center.name if work_center else None,
                blocker_status=blocker.status if blocker else None,
                blocker_title=blocker.title if blocker else None,
                on_hold=on_hold,
            )
        )

    def _urgency(row: FlowCockpitLateRiskRow) -> Tuple:
        # Overdue first (most days late), then blocked, then soonest due.
        bucket = 0 if row.risk == "overdue" else 1 if row.risk == "blocked" else 2
        return (
            bucket,
            -row.days_late,
            row.days_until_due if row.days_until_due is not None else 9999,
            row.priority,
            row.work_order_number,
        )

    late_risk_rows.sort(key=_urgency)

    draft_rows = [
        FlowCockpitDraftRow(
            id=wo.id,
            version=wo.version,
            work_order_number=wo.work_order_number,
            part_id=wo.part_id,
            part_number=wo.part.part_number if wo.part else None,
            part_name=wo.part.name if wo.part else None,
            customer_name=wo.customer_name,
            customer_po=wo.customer_po,
            status=wo.status,
            priority=wo.priority,
            quantity_ordered=float(wo.quantity_ordered or 0),
            due_date=wo.due_date,
            created_at=wo.created_at,
            age_days=_age_days(wo.created_at, now),
            operation_count=len(wo.operations or []),
        )
        for wo in drafts
    ]

    return FlowCockpitResponse(
        today=today,
        stale_age=stale_age,  # type: ignore[arg-type]
        kpis=_kpi_counts(db, company_id, today, now),
        stale_drafts=draft_rows,
        stale_drafts_total=int(stale_total),
        stale_drafts_skip=skip,
        stale_drafts_limit=limit,
        late_risk=late_risk_rows,
        customers=customers,
        assemblies=[FlowCockpitAssembly(id=pid, part_number=number, name=name) for pid, number, name in assembly_rows],
    )


def _dedupe_ids(work_order_ids: Iterable[int]) -> List[int]:
    seen = set()
    ordered = []
    for work_order_id in work_order_ids:
        if work_order_id in seen:
            continue
        seen.add(work_order_id)
        ordered.append(work_order_id)
    return ordered


def _live_numbers(db: Session, company_id: int, ids: Sequence[int]) -> dict:
    rows = (
        db.query(WorkOrder.id, WorkOrder.work_order_number)
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted.is_(False),
            WorkOrder.id.in_(list(ids)),
        )
        .all()
    )
    return {row.id: row.work_order_number for row in rows}


def bulk_cancel_drafts(
    db: Session,
    *,
    work_order_ids: Sequence[int],
    company_id: int,
    current_user: User,
    request: Request,
) -> WorkOrderBulkTriageResponse:
    ids = _dedupe_ids(work_order_ids)
    if not ids or len(ids) > BULK_TRIAGE_MAX:
        raise HTTPException(status_code=422, detail="Provide 1-50 work order ids")
    numbers = _live_numbers(db, company_id, ids)
    audit = AuditService(db, current_user, request)
    results: List[WorkOrderBulkTriageResult] = []
    succeeded = 0
    for work_order_id in ids:
        number = numbers.get(work_order_id)
        if number is None:
            results.append(
                WorkOrderBulkTriageResult(
                    work_order_id=work_order_id,
                    work_order_number=None,
                    status="error",
                    detail="Work order not found",
                )
            )
            continue
        nested = db.begin_nested()
        try:
            work_order = (
                db.query(WorkOrder)
                .filter(
                    WorkOrder.id == work_order_id,
                    WorkOrder.company_id == company_id,
                    WorkOrder.is_deleted.is_(False),
                )
                .with_for_update()
                .first()
            )
            if work_order is None:
                nested.rollback()
                results.append(
                    WorkOrderBulkTriageResult(
                        work_order_id=work_order_id,
                        work_order_number=None,
                        status="error",
                        detail="Work order not found",
                    )
                )
                continue
            if work_order.status != WorkOrderStatus.DRAFT:
                nested.rollback()
                results.append(
                    WorkOrderBulkTriageResult(
                        work_order_id=work_order_id,
                        work_order_number=work_order.work_order_number,
                        status="error",
                        detail="Only draft work orders can be cancelled from Flow Cockpit",
                    )
                )
                continue
            old_status = work_order.status.value if hasattr(work_order.status, "value") else str(work_order.status)
            work_order.status = WorkOrderStatus.CANCELLED
            db.flush()
            audit.log_status_change(
                resource_type="work_order",
                resource_id=work_order.id,
                resource_identifier=work_order.work_order_number,
                old_status=old_status,
                new_status=WorkOrderStatus.CANCELLED.value,
                description=f"Cancelled draft work order {work_order.work_order_number} from Flow Cockpit",
                extra_data={"source": "flow_cockpit", "transition": "draft_cancelled"},
            )
            nested.commit()
            succeeded += 1
            results.append(
                WorkOrderBulkTriageResult(
                    work_order_id=work_order.id,
                    work_order_number=work_order.work_order_number,
                    status="cancelled",
                    detail=None,
                )
            )
        except Exception:
            nested.rollback()
            results.append(
                WorkOrderBulkTriageResult(
                    work_order_id=work_order_id,
                    work_order_number=number,
                    status="error",
                    detail="Work order could not be cancelled. Refresh and try again.",
                )
            )
    return WorkOrderBulkTriageResponse(
        results=results,
        succeeded_count=succeeded,
        error_count=len(results) - succeeded,
    )


def bulk_archive_drafts(
    db: Session,
    *,
    work_order_ids: Sequence[int],
    company_id: int,
    current_user: User,
    request: Request,
) -> WorkOrderBulkTriageResponse:
    ids = _dedupe_ids(work_order_ids)
    if not ids or len(ids) > BULK_TRIAGE_MAX:
        raise HTTPException(status_code=422, detail="Provide 1-50 work order ids")
    numbers = _live_numbers(db, company_id, ids)
    audit = AuditService(db, current_user, request)
    results: List[WorkOrderBulkTriageResult] = []
    succeeded = 0
    for work_order_id in ids:
        number = numbers.get(work_order_id)
        if number is None:
            results.append(
                WorkOrderBulkTriageResult(
                    work_order_id=work_order_id,
                    work_order_number=None,
                    status="error",
                    detail="Work order not found",
                )
            )
            continue
        nested = db.begin_nested()
        try:
            work_order = (
                db.query(WorkOrder)
                .filter(
                    WorkOrder.id == work_order_id,
                    WorkOrder.company_id == company_id,
                    WorkOrder.is_deleted.is_(False),
                )
                .with_for_update()
                .first()
            )
            if work_order is None:
                nested.rollback()
                results.append(
                    WorkOrderBulkTriageResult(
                        work_order_id=work_order_id,
                        work_order_number=None,
                        status="error",
                        detail="Work order not found",
                    )
                )
                continue
            if work_order.status != WorkOrderStatus.DRAFT:
                nested.rollback()
                results.append(
                    WorkOrderBulkTriageResult(
                        work_order_id=work_order_id,
                        work_order_number=work_order.work_order_number,
                        status="error",
                        detail="Only draft work orders can be archived from Flow Cockpit",
                    )
                )
                continue
            work_order.soft_delete(current_user.id)
            cancel_open_allocations_for_work_order(db, work_order=work_order, company_id=company_id, audit=audit)
            audit.log_delete(
                "work_order",
                work_order.id,
                work_order.work_order_number,
                soft_delete=True,
                extra_data={"source": "flow_cockpit"},
            )
            nested.commit()
            succeeded += 1
            results.append(
                WorkOrderBulkTriageResult(
                    work_order_id=work_order.id,
                    work_order_number=work_order.work_order_number,
                    status="archived",
                    detail=None,
                )
            )
        except Exception:
            nested.rollback()
            results.append(
                WorkOrderBulkTriageResult(
                    work_order_id=work_order_id,
                    work_order_number=number,
                    status="error",
                    detail="Work order could not be archived. Refresh and try again.",
                )
            )
    return WorkOrderBulkTriageResponse(
        results=results,
        succeeded_count=succeeded,
        error_count=len(results) - succeeded,
    )
