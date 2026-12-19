from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ValidationError
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.deps import get_audit_service, get_current_company_id, get_current_user, require_role
from app.core.cache import (
    cache_work_centers_list,
    get_cached_work_centers_list,
    invalidate_work_centers_cache,
)
from app.core.realtime import safe_broadcast
from app.core.time_utils import to_utc_iso
from app.core.websocket import broadcast_dashboard_update, broadcast_shop_floor_update
from app.db.database import get_db
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation
from app.schemas.work_center import WorkCenterCreate, WorkCenterResponse, WorkCenterUpdate
from app.services.audit_service import AuditService
from app.services.import_service import ImportFileError, parse_import_file
from app.services.work_center_type_service import get_work_center_types, normalize_work_center_type
from app.services.work_order_state_service import FINISHED_OPERATION_STATUSES, TERMINAL_WO_STATUSES

router = APIRouter()

# Breakdown order for the deactivation refusal message: most-actionable first.
# COMPLETE is the one operation status that never blocks a deactivation.
_LIVE_OPERATION_STATUS_ORDER = (
    OperationStatus.READY,
    OperationStatus.IN_PROGRESS,
    OperationStatus.PENDING,
    OperationStatus.ON_HOLD,
)


def _live_work_refusal(db: Session, company_id: int, work_center: WorkCenter) -> Optional[str]:
    """Refusal detail when live operations still reference the work center, else None.

    Deactivating a work center that still has work parked on it hides that work
    from the dispatch board (columns are active work centers) while the operator
    kiosk keeps serving it -- stranded, invisible to the planner. So deactivation
    is refused until the queue is drained.

    "Live" mirrors the work-order-side filters of the dispatch queue
    (``dispatch_service.queued_operations_query``: non-deleted, non-terminal work
    order) but deliberately counts EVERY incomplete operation status -- PENDING
    and ON_HOLD are off the dispatch queue today, yet they still need this
    machine and would be stranded on it just the same.
    """
    counts = dict(
        db.query(WorkOrderOperation.status, func.count(WorkOrderOperation.id))
        # Onclause pinned -- two FK paths to work_orders since migration 080.
        .join(WorkOrder, WorkOrderOperation.work_order_id == WorkOrder.id)
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
            WorkOrder.status.not_in(TERMINAL_WO_STATUSES),
            WorkOrderOperation.work_center_id == work_center.id,
            WorkOrderOperation.status.notin_(FINISHED_OPERATION_STATUSES),
        )
        .group_by(WorkOrderOperation.status)
        .all()
    )
    total = sum(counts.values())
    if not total:
        return None
    breakdown = ", ".join(
        f"{counts[op_status]} {op_status.value.replace('_', ' ')}"
        for op_status in _LIVE_OPERATION_STATUS_ORDER
        if counts.get(op_status)
    )
    noun, verb, pronoun = ("operation", "has", "it") if total == 1 else ("operations", "have", "them")
    return (
        f"Cannot deactivate {work_center.code}: {total} {noun} still {verb} live work here ({breakdown}). "
        f"Move {pronoun} to another machine (Dispatch Board -> Move to machine) or complete {pronoun} first."
    )


class WorkCenterCsvImportError(BaseModel):
    row: int
    code: Optional[str] = None
    reason: str


class WorkCenterCsvImportResponse(BaseModel):
    imported_count: int
    skipped_count: int
    total_rows: int
    created_ids: List[int]
    errors: List[WorkCenterCsvImportError]
    dry_run: bool = False


def _parse_bool(value: str, default: bool = False) -> bool:
    if value == "":
        return default
    normalized = value.strip().lower()
    if normalized in {"true", "1", "yes", "y", "active"}:
        return True
    if normalized in {"false", "0", "no", "n", "inactive"}:
        return False
    raise ValueError(f"Invalid boolean value '{value}'")


def _parse_float(value: str, field_name: str, default: float = 0.0) -> float:
    if value == "":
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a number") from exc


@router.get("/types")
def list_work_center_types(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """List available work center types"""
    return {"types": get_work_center_types(db, company_id=company_id)}


@router.get("/", response_model=List[WorkCenterResponse])
def list_work_centers(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=5000),
    active_only: bool = True,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """List all work centers (cached for 15 minutes, PER COMPANY)"""
    # Try cache first (only for default parameters). Keyed by the ACTIVE company
    # (invariant #1): the query below is company-scoped, but this cache was keyed
    # install-wide, so whichever tenant warmed it served its machine roster verbatim to
    # every other tenant for the next 15 minutes.
    if skip == 0 and limit == 100 and active_only:
        cached = get_cached_work_centers_list(company_id)
        if cached is not None:
            return cached

    query = db.query(WorkCenter).filter(WorkCenter.company_id == company_id)
    if active_only:
        query = query.filter(WorkCenter.is_active == True)
    # Stable order so skip/limit pages neither skip nor repeat a machine.
    result = query.order_by(WorkCenter.id).offset(skip).limit(limit).all()

    # Cache the result for default parameters
    if skip == 0 and limit == 100 and active_only:
        # Convert to dict for caching - must include ALL fields required by WorkCenterResponse
        cache_data = [
            {
                "id": wc.id,
                "code": wc.code,
                "name": wc.name,
                "work_center_type": wc.work_center_type or "fabrication",
                "description": wc.description or "",
                "hourly_rate": float(wc.hourly_rate) if wc.hourly_rate else 0.0,
                "capacity_hours_per_day": float(wc.capacity_hours_per_day) if wc.capacity_hours_per_day else 8.0,
                "efficiency_factor": float(wc.efficiency_factor) if wc.efficiency_factor else 1.0,
                "availability_rate": float(wc.availability_rate) if wc.availability_rate is not None else 100.0,
                "building": wc.building,
                "area": wc.area,
                "is_active": wc.is_active,
                "current_status": wc.current_status or "available",
                "version": getattr(wc, 'version', 0),
                "created_at": to_utc_iso(wc.created_at),
                "updated_at": to_utc_iso(wc.updated_at),
            }
            for wc in result
        ]
        cache_work_centers_list(cache_data, company_id)

    return result


@router.post("/", response_model=WorkCenterResponse)
def create_work_center(
    work_center_in: WorkCenterCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Create a new work center.

    The CSV importer creates the identical row and has always audited it; this endpoint
    did not -- so a machine added through the UI had no CREATE row while one added by
    spreadsheet did, and an auditor reconstructing the machine roster saw an inconsistent
    trail. The importer's ``extra_data={"source": "import"}`` is what distinguishes the
    two paths, so it is deliberately absent here.
    """
    # Check if code already exists
    if db.query(WorkCenter).filter(WorkCenter.code == work_center_in.code, WorkCenter.company_id == company_id).first():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Work center code already exists")

    work_center = WorkCenter(**work_center_in.model_dump())
    work_center.company_id = company_id
    db.add(work_center)
    # Logged BEFORE the terminal commit so the CREATE row commits atomically with the work
    # center (AuditService.log() only flushes; a call after db.commit() lands in a fresh
    # transaction that get_db teardown rolls back). The flush assigns the PK.
    db.flush()
    audit.log_create("work_center", work_center.id, work_center.code, new_values=work_center)
    db.commit()
    db.refresh(work_center)

    # Invalidate cache
    invalidate_work_centers_cache()

    return work_center


@router.post("/import-csv", response_model=WorkCenterCsvImportResponse)
async def import_work_centers_csv(
    request: Request,
    file: UploadFile = File(...),
    dry_run: bool = Query(False, description="Validate only; no rows are written"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
):
    """Import work centers from CSV or XLSX with row-level errors."""
    content = await file.read()
    # Parse + import are CPU/DB-bound sync work; run them in the threadpool so a
    # large upload can't stall the event loop (the request-scoped Session/audit
    # are used sequentially from one worker thread — same as a sync endpoint).
    try:
        table = await run_in_threadpool(
            parse_import_file, file.filename, content, required_columns={"code", "name", "work_center_type"}
        )
    except ImportFileError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _run_import() -> WorkCenterCsvImportResponse:
        existing_codes = {
            (value or "").strip().upper()
            for (value,) in db.query(WorkCenter.code).filter(WorkCenter.company_id == company_id).all()
        }
        valid_types = set(get_work_center_types(db, company_id=company_id))
        valid_statuses = {"available", "in_use", "maintenance", "offline"}

        audit = AuditService(db, current_user, request)
        errors: List[WorkCenterCsvImportError] = []
        created_ids: List[int] = []
        total_rows = 0
        accepted_count = 0

        for row_number, row in table.iter_rows():
            total_rows += 1
            code = row.get("code", "").upper()
            work_center_type = normalize_work_center_type(row.get("work_center_type", ""))
            current_status = row.get("current_status") or "available"

            try:
                if not code:
                    raise ValueError("code is required")
                if code in existing_codes:
                    raise ValueError("Work center code already exists")
                if work_center_type not in valid_types:
                    raise ValueError(f"Invalid work_center_type '{work_center_type}'")
                if current_status not in valid_statuses:
                    raise ValueError(f"Invalid current_status '{current_status}'")

                work_center_in = WorkCenterCreate(
                    code=code,
                    name=row.get("name", ""),
                    work_center_type=work_center_type,
                    description=row.get("description") or None,
                    hourly_rate=_parse_float(row.get("hourly_rate", ""), "hourly_rate"),
                    capacity_hours_per_day=_parse_float(
                        row.get("capacity_hours_per_day", ""), "capacity_hours_per_day", 8.0
                    ),
                    efficiency_factor=_parse_float(row.get("efficiency_factor", ""), "efficiency_factor", 1.0),
                    building=row.get("building") or None,
                    area=row.get("area") or None,
                )
                is_active = _parse_bool(row.get("is_active", ""), True)
                availability_rate = _parse_float(row.get("availability_rate", ""), "availability_rate", 100.0)
            except (ValueError, ValidationError) as exc:
                errors.append(WorkCenterCsvImportError(row=row_number, code=code or None, reason=str(exc)))
                continue

            if dry_run:
                existing_codes.add(code)
                accepted_count += 1
                continue

            try:
                work_center = WorkCenter(**work_center_in.model_dump())
                work_center.company_id = company_id
                work_center.current_status = current_status
                work_center.is_active = is_active
                work_center.availability_rate = availability_rate
                db.add(work_center)
                db.flush()
                audit.log_create(
                    "work_center",
                    work_center.id,
                    work_center.code,
                    new_values=work_center,
                    extra_data={"source": "import"},
                )
                db.commit()
                db.refresh(work_center)
            except Exception as exc:
                db.rollback()
                errors.append(WorkCenterCsvImportError(row=row_number, code=code, reason=str(exc)))
                continue

            existing_codes.add(work_center.code.upper())
            created_ids.append(work_center.id)
            accepted_count += 1

        if created_ids:
            invalidate_work_centers_cache()

        return WorkCenterCsvImportResponse(
            imported_count=accepted_count,
            skipped_count=len(errors),
            total_rows=total_rows,
            created_ids=created_ids,
            errors=errors,
            dry_run=dry_run,
        )

    return await run_in_threadpool(_run_import)


@router.get("/{work_center_id}", response_model=WorkCenterResponse)
def get_work_center(
    work_center_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get a specific work center"""
    work_center = (
        db.query(WorkCenter).filter(WorkCenter.id == work_center_id, WorkCenter.company_id == company_id).first()
    )
    if not work_center:
        raise HTTPException(status_code=404, detail="Work center not found")
    return work_center


@router.put("/{work_center_id}", response_model=WorkCenterResponse)
def update_work_center(
    work_center_id: int,
    work_center_in: WorkCenterUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Update a work center.

    Flipping ``is_active`` to false here is the same action as DELETE, so the
    same live-work guard applies: refused with a 409 while any live operation
    still references the machine. Reactivation (false -> true) is always allowed.
    """
    work_center = (
        db.query(WorkCenter).filter(WorkCenter.id == work_center_id, WorkCenter.company_id == company_id).first()
    )
    if not work_center:
        raise HTTPException(status_code=404, detail="Work center not found")

    update_data = work_center_in.model_dump(exclude_unset=True)

    # An explicit `"is_active": null` is treated as no-change, never written: the
    # column is a nullable Boolean, and a SQL NULL matches NEITHER board query
    # (active columns filter `== True`, flagged columns `.isnot(True)`) while
    # also slipping past the `is False` deactivation guard below.
    if "is_active" in update_data and update_data["is_active"] is None:
        del update_data["is_active"]

    # Deactivation guard -- checked BEFORE anything mutates, so a refusal leaves
    # the row untouched.
    if update_data.get("is_active") is False and work_center.is_active:
        refusal = _live_work_refusal(db, company_id, work_center)
        if refusal:
            raise HTTPException(status_code=409, detail=refusal)

    # Full-row snapshot BEFORE the setattr loop (mirrors update_work_order): this
    # endpoint previously committed state changes with no audit row at all. The
    # schema's `version` field has no model column, so the setattr below leaves
    # only a transient attribute -- __table__.columns has no `version`, so it
    # cannot leak into the audit diff.
    old_values = {c.key: getattr(work_center, c.key) for c in work_center.__table__.columns}

    for field, value in update_data.items():
        setattr(work_center, field, value)

    # Logged BEFORE the terminal commit so the audit row commits atomically with
    # the change (AuditService.log() only flushes). log_update self-suppresses
    # when nothing actually changed.
    db.flush()
    audit.log_update(
        resource_type="work_center",
        resource_id=work_center.id,
        resource_identifier=work_center.code,
        old_values=old_values,
        new_values=work_center,
    )
    db.commit()
    db.refresh(work_center)

    # Invalidate cache
    invalidate_work_centers_cache(work_center_id)

    return work_center


@router.delete("/{work_center_id}")
def delete_work_center(
    work_center_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Deactivate a work center (``WorkCenter`` has no soft-delete mixin; ``is_active`` is the flag).

    Refused with a 409 while any live operation still references the machine:
    deactivating it would hide that queue from the dispatch board while the
    operator kiosk kept serving it. Drain the queue first (move or complete).
    """
    work_center = (
        db.query(WorkCenter).filter(WorkCenter.id == work_center_id, WorkCenter.company_id == company_id).first()
    )
    if not work_center:
        raise HTTPException(status_code=404, detail="Work center not found")

    refusal = _live_work_refusal(db, company_id, work_center)
    if refusal:
        raise HTTPException(status_code=409, detail=refusal)

    old_values = {"is_active": work_center.is_active}
    work_center.is_active = False
    # Logged BEFORE the terminal commit so the audit row commits atomically with
    # the flip (AuditService.log() only flushes). log_update self-suppresses when
    # the work center was already inactive (empty diff).
    db.flush()
    audit.log_update(
        resource_type="work_center",
        resource_id=work_center.id,
        resource_identifier=work_center.code,
        old_values=old_values,
        new_values={"is_active": work_center.is_active},
        description=f"Deactivated work center {work_center.code}",
    )
    db.commit()

    # Invalidate cache
    invalidate_work_centers_cache(work_center_id)

    return {"message": "Work center deactivated"}


@router.post("/{work_center_id}/status")
def update_work_center_status(
    work_center_id: int,
    status: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Update work center status (available, in_use, maintenance, offline).

    RBAC TIGHTENED (was bare ``get_current_user``). Flipping a machine to
    ``offline``/``maintenance`` changes what the dispatch board and the operator kiosk
    show, and this is the only writer of ``current_status`` outside the CSV importer -- any
    authenticated user in the tenant could do it, with no audit row naming who. The tier
    matches PUT, not DELETE: a status flip is reversible and PUT already lets a Manager
    flip ``is_active``. The frontend status select is gated to the same set so the control
    is not offered to someone the server will refuse.

    ⚠️ The ``status`` PARAMETER SHADOWS the fastapi ``status`` module inside this function,
    so ``status.HTTP_*`` here raises AttributeError on a str AT REQUEST TIME (it type-checks
    and imports clean). Literal int codes only. The param name is part of the API contract
    (the client sends ``?status=``), so it is not renamed.
    """
    valid_statuses = ["available", "in_use", "maintenance", "offline"]
    if status not in valid_statuses:
        raise HTTPException(status_code=400, detail=f"Invalid status. Must be one of: {valid_statuses}")

    work_center = (
        db.query(WorkCenter).filter(WorkCenter.id == work_center_id, WorkCenter.company_id == company_id).first()
    )
    if not work_center:
        raise HTTPException(status_code=404, detail="Work center not found")

    old_status = work_center.current_status
    if old_status == status:
        # Nothing changed: no write, no audit row, no broadcast. ``log_status_change`` does
        # NOT self-suppress the way ``log_update`` does, so a re-statement would otherwise
        # put a meaningless "from available to available" row on the tamper-evident chain.
        return {"message": f"Work center status updated to {status}"}

    work_center.current_status = status
    # BEFORE the terminal commit, for the reason spelled out in create_work_center.
    db.flush()
    audit.log_status_change("work_center", work_center.id, work_center.code, old_status, status)
    db.commit()

    # ``current_status`` is part of the cached list payload, so the 15-minute cache has to
    # be dropped or the board keeps serving the old status.
    invalidate_work_centers_cache(work_center_id)

    # Scoped to the active company: without ``company_id`` these went to every
    # tenant's sockets and refetched other companies' Dashboard and Scheduling screens.
    safe_broadcast(
        broadcast_shop_floor_update,
        work_center_id,
        {
            "event": "work_center_status",
            "work_center_id": work_center_id,
            "status": status,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "work_center_status",
            "work_center_id": work_center_id,
            "status": status,
        },
        company_id=company_id,
    )
    return {"message": f"Work center status updated to {status}"}
