"""Canonical commit-free production and hold commands shared by ERP and Hank."""

import math
from datetime import date, datetime
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import and_
from sqlalchemy.orm import joinedload

from app.core.time_utils import to_utc_iso
from app.models.quality import NCRSource, NonConformanceReport
from app.models.time_entry import TimeEntry, TimeEntrySource, TimeEntryType
from app.models.user import User
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.models.work_order_blocker import WorkOrderBlockerCategory, WorkOrderBlockerSeverity
from app.schemas.work_order_blocker import WorkOrderBlockerCreate
from app.services import dispatch_service, process_sheet_service
from app.services.completion_cost_service import apply_completion_cost_rollup
from app.services.completion_inventory_service import (
    apply_completion_inventory_effects,
    apply_operation_completion_inventory_effects,
)
from app.services.completion_signal_service import emit_operation_completed_event
from app.services.laser_nest_service import active_laser_nest, sync_laser_nest_from_operation
from app.services.operation_action_gates import API_TOKEN_SCRAP, api_token_declares_scrap, ceiling_exceeded_message
from app.services.operational_event_service import OperationalEventService, redact_event_payload
from app.services.production_receipt_service import find_production_replay, record_production_receipt
from app.services.scheduling_service import SchedulingService
from app.services.scrap_reason_service import resolve_scrap_reason_code_or_http
from app.services.work_order_blocker_service import WorkOrderBlockerService
from app.services.work_order_state_service import (
    QTY_EPSILON,
    TERMINAL_WO_STATUSES,
    active_work_order_operations,
    finalize_operation_completion,
    floor_operation_quantity_at_evidence,
    is_operation_finished,
    operation_accounting,
    operation_target_quantity,
    sync_work_order_quantity_complete,
)

HOLD_REFUSED_WHEN_REPORT_COMPLETES = (
    "This report reaches the required good quantity and will complete the operation. "
    "A completed operation cannot be held. Report the pieces without a hold, or report a short count and then hold."
)

_FORBIDDEN_CLIENT_LABOR_SOURCES = frozenset({TimeEntrySource.IMPORT})


def _resolve_labor_source(current_user: User, client_source: Optional[TimeEntrySource]) -> Optional[str]:
    """Resolve the adoption-telemetry channel to record on a labor write.

    Trust model (labor twin of ``_record_source`` for process-sheet records):

    * A kiosk-scoped credential (a badge-minted crew-station operator token,
      ``_token_scope == "kiosk"``) is AUTHORITATIVE -- it always records KIOSK
      regardless of any client hint, so a crew station can never be tricked into
      stamping ``backfill``/``import`` (or anything else) onto its labor.
    * Otherwise the client's declared channel is stored verbatim, EXCEPT the
      loader-reserved channels (``IMPORT``), which a normal request may never
      claim -- rejected with HTTP 422 so the write mutates nothing.
    * Omitted -> ``None`` (NULL): the server never guesses a channel.
    """
    if getattr(current_user, "_token_scope", None) == "kiosk":
        return TimeEntrySource.KIOSK.value
    if client_source in _FORBIDDEN_CLIENT_LABOR_SOURCES:
        raise HTTPException(
            status_code=422,
            detail=(
                f"source '{client_source.value}' cannot be set on an interactive labor entry; "
                "it is reserved for the bulk-import loaders"
            ),
        )
    return client_source.value if client_source else None


def report_production_command(db, current_user, company_id, operation_id, production_data, audit_service):
    """Apply canonical production evidence without commit or realtime I/O."""
    replay = find_production_replay(db, company_id, current_user.id, operation_id, production_data)
    if replay is not None:
        return replay

    operation = (
        db.query(WorkOrderOperation)
        .options(joinedload(WorkOrderOperation.work_order).joinedload(WorkOrder.part))
        .filter(
            WorkOrderOperation.id == operation_id,
            WorkOrderOperation.company_id == company_id,
        )
        .first()
    )

    if not operation:
        raise HTTPException(status_code=404, detail="Operation not found")

    work_order = operation.work_order
    if not work_order:
        raise HTTPException(status_code=404, detail="Work order not found for this operation")

    if operation.status != OperationStatus.IN_PROGRESS:
        raise HTTPException(status_code=400, detail="Operation must be in progress to add completed quantity")

    active_entry = (
        db.query(TimeEntry)
        .filter(
            and_(
                TimeEntry.user_id == current_user.id,
                TimeEntry.operation_id == operation_id,
                TimeEntry.clock_out.is_(None),
                TimeEntry.company_id == company_id,
            )
        )
        .first()
    )
    if not active_entry:
        raise HTTPException(status_code=400, detail="You must be clocked in to add completed quantity")

    good_delta = production_data.quantity_complete_delta
    scrap_delta = production_data.quantity_scrapped_delta
    if math.isnan(good_delta) or math.isinf(good_delta) or math.isnan(scrap_delta) or math.isinf(scrap_delta):
        raise HTTPException(status_code=400, detail="Quantity must be a valid number")
    if good_delta < 0 or scrap_delta < 0:
        raise HTTPException(status_code=400, detail="Quantity cannot be negative")
    if good_delta == 0 and scrap_delta == 0:
        raise HTTPException(status_code=400, detail="Enter a completed or scrap quantity")
    # Owner decision 2026-11-07: a standing API token may not declare scrap. Refused here,
    # in the one command both /production and the Hank production task run, before the
    # scrap code is resolved, before any lock, write, NCR or audit row. A token's good-only
    # report is unchanged, and a crew-station badge token is a person.
    if api_token_declares_scrap(current_user, scrap_delta):
        raise HTTPException(status_code=403, detail=API_TOKEN_SCRAP)
    # Scrap -> NCR (Kiosk Foundry redesign): an NCR documents scrap, so filing one
    # from a report that carries none is a client bug -- refuse before any mutation.
    if production_data.open_ncr and scrap_delta <= 0:
        raise HTTPException(
            status_code=400,
            detail="open_ncr requires a scrap quantity: report quantity_scrapped_delta greater than 0",
        )

    # A0.1 adoption-telemetry channel (kiosk-token forcing + import guard) resolved
    # before any mutation so a disallowed 'import' 422s without touching the entry.
    recorded_source = _resolve_labor_source(current_user, production_data.source)

    # Lean Phase 1: resolve the structured scrap reason code BEFORE any mutation
    # (404 unknown/cross-tenant, 422 inactive). None passes through untouched.
    scrap_code = resolve_scrap_reason_code_or_http(db, company_id, production_data.scrap_reason_code_id)

    # SFI-1: lock the operation row before the over-completion read-modify-write
    # so concurrent producers serialize on quantity_complete instead of losing
    # updates. Re-read the freshest committed quantity off the locked row rather
    # than reusing the stale in-session value for the guard.
    operation = (
        db.query(WorkOrderOperation)
        .filter(
            WorkOrderOperation.id == operation_id,
            WorkOrderOperation.company_id == company_id,
        )
        .with_for_update()
        .first()
    )
    if not operation:
        raise HTTPException(status_code=404, detail="Operation not found")

    # SFI-1: ALSO re-fetch the parent WO under a row lock (consistent lock order:
    # OPERATION first, then WORK ORDER -- same as complete_operation). The rollup
    # write below sets work_order.quantity_complete; two producers on different
    # operations of the same WO would otherwise race last-writer-wins on that
    # column. Locking the parent serializes the rollup. Tenant-scoped and
    # soft-delete-aware, against the freshest committed row.
    work_order = (
        db.query(WorkOrder)
        .filter(
            WorkOrder.id == operation.work_order_id,
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
        )
        .with_for_update()
        .first()
    )
    if not work_order:
        raise HTTPException(status_code=404, detail="Work order not found for this operation")

    target_qty = operation_target_quantity(operation, work_order)
    next_complete_qty = float(operation.quantity_complete or 0) + good_delta
    if target_qty > 0 and next_complete_qty > target_qty:
        raise HTTPException(
            status_code=400, detail=f"Quantity ({next_complete_qty}) cannot exceed quantity ordered ({target_qty})"
        )
    # Owner ruling 1: nor above the CEILING -- the target less units an upstream close in
    # this operation's chain declared short (the same cap clock-out applies). Uncredited
    # chains read the target, so this adds no query there.
    acct = operation_accounting(work_order, operation)
    if target_qty > 0 and next_complete_qty > acct.ceiling + QTY_EPSILON:
        raise HTTPException(status_code=400, detail=ceiling_exceeded_message(operation, next_complete_qty, acct))

    # /production is an ADDITIVE verb: floor the incremented total at durable
    # TimeEntry evidence and cap at target so additive and absolute writes converge
    # on the same invariant (DUP-3 / SFI-5). The over-completion guard above already
    # rejected a delta that would exceed target.
    operation.quantity_complete = floor_operation_quantity_at_evidence(db, operation, next_complete_qty, target_qty)
    operation.quantity_scrapped = float(operation.quantity_scrapped or 0) + scrap_delta
    # Lean Phase 1: categorize the operation's scrap when THIS report carries both
    # scrap and a code (a code-less report never clears a recorded one).
    if scrap_code is not None and scrap_delta > 0:
        operation.scrap_reason_code_id = scrap_code.id
    # Lean Phase 1 (FPY): produced quantity reported while clocked into a REWORK
    # entry is re-processed work -- track it for first-pass yield.
    if active_entry.entry_type == TimeEntryType.REWORK and good_delta > 0:
        operation.quantity_reworked = float(operation.quantity_reworked or 0) + good_delta
    # Kiosk telemetry (LAST REPORT tile): stamp THIS report as the operation's most
    # recent production evidence -- the deltas of this single report, not totals.
    # Always at least one of the two is > 0 (both-zero was refused above).
    operation.last_reported_at = datetime.utcnow()
    operation.last_reported_good = good_delta
    operation.last_reported_scrapped = scrap_delta
    operation.updated_at = datetime.utcnow()
    sync_laser_nest_from_operation(operation)

    active_entry.quantity_produced = float(active_entry.quantity_produced or 0) + good_delta
    active_entry.quantity_scrapped = float(active_entry.quantity_scrapped or 0) + scrap_delta
    if production_data.notes:
        active_entry.notes = (
            f"{active_entry.notes}\n{production_data.notes}" if active_entry.notes else production_data.notes
        )
    # A0.3: structured scrap reason -- persisted onto the active entry like clock-out's,
    # but only when this report actually carries scrap; an omitted/None reason never
    # clobbers a reason recorded by an earlier in-shift report.
    scrap_reason = production_data.scrap_reason if (production_data.scrap_reason and scrap_delta > 0) else None
    if scrap_reason:
        active_entry.scrap_reason = scrap_reason
    # Lean Phase 1: same semantics for the structured code.
    if scrap_code is not None and scrap_delta > 0:
        active_entry.scrap_reason_code_id = scrap_code.id
    # A0.1 adoption telemetry: record the reporting channel when this write carries one
    # (a kiosk-scoped token always resolves to KIOSK); omitted on a normal session ->
    # keep whatever channel the entry already carries (never guessed).
    if recorded_source:
        active_entry.source = recorded_source
    active_entry.updated_at = datetime.utcnow()

    sync_work_order_quantity_complete(work_order, operation, all_operations_complete=False)
    work_order.updated_at = datetime.utcnow()

    auto_complete = _auto_complete_production_if_full_good(
        db, current_user, company_id, work_order, operation, audit_service, recorded_source
    )

    audit_service.log(
        action="REPORT_OPERATION_PRODUCTION",
        resource_type="work_order_operation",
        resource_id=operation_id,
        description=(
            f"Reported production on operation {operation.operation_number} for WO {work_order.work_order_number}. "
            f"Added good: {good_delta}, scrap: {scrap_delta}. "
            f"Qty: {operation.quantity_complete}/{target_qty}"
            + (f". Scrap reason: {scrap_reason}" if scrap_reason else "")
            + (f". Scrap reason code: {scrap_code.code}" if (scrap_code and scrap_delta > 0) else "")
            + (f". Notes: {production_data.notes}" if production_data.notes else "")
        ),
    )

    # Scrap -> NCR (Kiosk Foundry redesign): file the NCR in the SAME transaction
    # as the production write, following the create_quality_hold pattern (number
    # generation, audit log_create, ncr_created event) -- but deliberately with NO
    # blocker and NO hold: the machine keeps running, Quality is notified through
    # the NCR + high-severity operational event.
    ncr_payload: Optional[dict] = None
    if production_data.open_ncr:
        # Service->endpoint edge kept function-local on purpose (create_quality_hold
        # precedent): quality.py owns the canonical company-scoped NCR number
        # generator and importing it beats a third copy drifting.
        from app.services.quality_numbering import generate_ncr_number

        scrap_reason_text = (production_data.scrap_reason or "").strip()
        if not scrap_reason_text and scrap_code is not None:
            scrap_reason_text = f"{scrap_code.code} — {scrap_code.name}"
        ncr_description = (production_data.ncr_description or "").strip() or (
            f"Operator scrap report on WO {work_order.work_order_number} "
            f"op {operation.operation_number}: {scrap_delta} scrapped. Reason: {scrap_reason_text}"
        )
        ncr = NonConformanceReport(
            ncr_number=generate_ncr_number(db, company_id),
            part_id=work_order.part_id,
            work_order_id=work_order.id,
            lot_number=work_order.lot_number,
            quantity_affected=scrap_delta,
            source=NCRSource.IN_PROCESS,
            title=(f"Operator scrap report — WO {work_order.work_order_number} op {operation.operation_number}")[:255],
            description=ncr_description,
            detected_by=current_user.id,
            detected_date=date.today(),
        )
        ncr.company_id = company_id
        db.add(ncr)
        db.flush()
        audit_service.log_create(
            "ncr",
            ncr.id,
            ncr.ncr_number,
            new_values=ncr,
            description=(
                f"NCR {ncr.ncr_number} filed from an operator scrap report on "
                f"WO {work_order.work_order_number} op {operation.operation_number}"
            ),
            extra_data={
                "work_order_id": work_order.id,
                "work_order_operation_id": operation.id,
                "quantity_scrapped_delta": scrap_delta,
                "scrap_reason": scrap_reason,
                "scrap_reason_code": scrap_code.code if scrap_code else None,
                "source": recorded_source,
            },
        )
        OperationalEventService(db).emit_best_effort(
            company_id=company_id,
            event_type="ncr_created",
            source_module="shop_floor",
            entity_type="ncr",
            entity_id=ncr.id,
            work_order_id=work_order.id,
            operation_id=operation.id,
            user_id=current_user.id,
            severity="high",
            event_payload={
                "ncr_number": ncr.ncr_number,
                "title": ncr.title,
                "source": NCRSource.IN_PROCESS.value,
                "quantity_affected": scrap_delta,
                "scrap_reason": scrap_reason,
                "scrap_reason_code": scrap_code.code if scrap_code else None,
            },
        )
        ncr_payload = {"id": ncr.id, "ncr_number": ncr.ncr_number}

    response = {
        "message": "Production quantity added",
        "operation": {
            "id": operation.id,
            "status": operation.status.value,
            "quantity_complete": operation.quantity_complete,
            "quantity_scrapped": operation.quantity_scrapped,
            "quantity_ordered": target_qty,
        },
        "active_time_entry": {
            "id": active_entry.id,
            "quantity_produced": active_entry.quantity_produced,
            "quantity_scrapped": active_entry.quantity_scrapped,
            "clock_out": to_utc_iso(active_entry.clock_out),
        },
        # Scrap -> NCR: the NCR this report filed (open_ncr=true), else null. The
        # kiosk success toast quotes the real ncr_number from here.
        "ncr": ncr_payload,
        "operation_completed": bool(auto_complete.get("operation_completed")),
        "closed_time_entries": auto_complete.get("closed_time_entries") or [],
        "steps_incomplete": auto_complete.get("steps_incomplete"),
        "affected_work_centers": auto_complete.get("affected_work_centers") or [],
    }
    record_production_receipt(db, company_id, current_user.id, operation_id, active_entry.id, production_data, response)

    db.flush()
    return response


def _auto_complete_production_if_full_good(
    db, current_user, company_id, work_order, operation, audit_service, recorded_source
):
    """Finish the operation when recorded GOOD pieces reach the hard ceiling.

    Scrap never triggers this. A short count stays open. Required process-sheet
    steps withhold the COMPLETE flip the same way clock-out does. Replay of the
    original request_id returns the receipt written after this ran, so a retry
    cannot complete twice or add the pieces again.
    """
    empty = {
        "operation_completed": False,
        "closed_time_entries": [],
        "steps_incomplete": None,
        "affected_work_centers": [],
    }
    if work_order.status in TERMINAL_WO_STATUSES or operation.status == OperationStatus.COMPLETE:
        return empty
    acct = operation_accounting(work_order, operation)
    if not acct.is_full_count:
        return empty
    missing_steps = process_sheet_service.missing_required_steps(db, company_id, operation, work_order)
    if missing_steps:
        return {**empty, "steps_incomplete": {"code": "STEPS_INCOMPLETE", "missing": missing_steps}}

    old_status = operation.status.value if operation.status else None
    operation.status = OperationStatus.COMPLETE
    operation.actual_end = datetime.utcnow()
    operation.completed_by = current_user.id
    if not operation.actual_start:
        operation.actual_start = operation.actual_end
    affected = finalize_operation_completion(db, work_order, operation)

    now = datetime.utcnow()
    open_entries = (
        db.query(TimeEntry)
        .filter(
            TimeEntry.operation_id == operation.id,
            TimeEntry.company_id == company_id,
            TimeEntry.clock_out.is_(None),
        )
        .all()
    )
    closed = []
    for entry in open_entries:
        entry.clock_out = now
        entry.clock_out_source = "operation_complete"
        if entry.clock_in:
            entry.duration_hours = (now - entry.clock_in).total_seconds() / 3600.0
        if recorded_source and entry.source is None:
            entry.source = recorded_source
        closed.append(
            {
                "time_entry_id": entry.id,
                "user_id": entry.user_id,
                "operator_name": None,
            }
        )

    audit_service.log_status_change(
        resource_type="work_order_operation",
        resource_id=operation.id,
        resource_identifier=operation.operation_number,
        old_status=old_status,
        new_status=OperationStatus.COMPLETE.value,
        description=(
            f"Completed operation {operation.operation_number} on WO "
            f"{work_order.work_order_number} via production report"
        ),
    )
    emit_operation_completed_event(
        db,
        company_id=company_id,
        work_order=work_order,
        operation=operation,
        user_id=current_user.id,
        source_module="shop_floor",
        source=recorded_source,
    )
    db.flush()
    return {
        "operation_completed": True,
        "closed_time_entries": closed,
        "steps_incomplete": None,
        "affected_work_centers": list(affected),
    }


def production_report_completion_plan(db, company_id, work_order, operation, good_delta, scrap_delta):
    """Predict whether this additive report will auto-finish, without writing.

    Uses the same full-good rule and process-sheet withhold as
    ``_auto_complete_production_if_full_good``, including the evidence floor the
    production command applies before that check. Scrap is included only so the
    proposed accounting matches the write; scrap never makes ``is_full_count``.
    """
    plan = {"will_complete_operation": False, "will_complete_work_order": False}
    if work_order.status in TERMINAL_WO_STATUSES or operation.status == OperationStatus.COMPLETE:
        return plan
    target_qty = operation_target_quantity(operation, work_order)
    proposed_good = float(operation.quantity_complete or 0) + float(good_delta or 0)
    next_good = floor_operation_quantity_at_evidence(db, operation, proposed_good, target_qty)
    next_scrap = float(operation.quantity_scrapped or 0) + float(scrap_delta or 0)
    acct = operation_accounting(work_order, operation, good=next_good, scrapped=next_scrap)
    if not acct.is_full_count:
        return plan
    if process_sheet_service.missing_required_steps(db, company_id, operation, work_order):
        return plan
    others_open = any(
        row.id != operation.id and not is_operation_finished(row.status)
        for row in active_work_order_operations(work_order)
    )
    return {"will_complete_operation": True, "will_complete_work_order": not others_open}


def apply_production_completion_side_effects(
    db, work_order, operation, *, user_id, company_id, audit, affected_work_centers
):
    """Inventory, cost, and scheduling effects after a production report auto-completes.

    The one implementation used by ``POST /shop-floor/operations/{id}/production``
    and Hank ``report_production``. Does not commit and does not invalidate the
    work-center cache; the caller does both after the commit succeeds.
    """
    db.flush()
    apply_operation_completion_inventory_effects(
        db, work_order, operation, user_id=user_id, company_id=company_id, audit=audit
    )
    if work_order.status == WorkOrderStatus.COMPLETE:
        apply_completion_inventory_effects(db, work_order, user_id=user_id, company_id=company_id, audit=audit)
        apply_completion_cost_rollup(db, work_order, company_id=company_id, user_id=user_id, audit=audit)
    SchedulingService(db, company_id).update_availability_rates(
        work_center_ids=[wc_id for wc_id in (affected_work_centers or []) if wc_id],
        horizon_days=90,
        commit=False,
    )


def hold_operation_command(db, current_user, company_id, operation_id, hold_data, audit, andon: bool = False):
    """Apply the existing hold, closing the operation crew, without commit or realtime I/O."""
    operation = (
        db.query(WorkOrderOperation)
        .options(joinedload(WorkOrderOperation.work_order), joinedload(WorkOrderOperation.laser_nest))
        .filter(WorkOrderOperation.id == operation_id, WorkOrderOperation.company_id == company_id)
        .first()
    )

    if not operation:
        raise HTTPException(status_code=404, detail="Operation not found")

    if operation.status == OperationStatus.COMPLETE:
        raise HTTPException(status_code=400, detail="Cannot put completed operation on hold")
    if operation.status == OperationStatus.SKIPPED:
        # A skipped step is off the route; holding it would bring it back (hold_blockers twin).
        raise HTTPException(status_code=409, detail="Cannot put a skipped operation on hold")

    # A stale screen can still name an operation whose nest was cancelled.
    # Accepting Hold here promises a reversible pause, but Resume correctly
    # refuses that deleted nest. Apply the same cancellation fence before
    # changing status, stopping labor or recording a successful hold.
    if dispatch_service.operation_has_cancelled_nest(db, company_id, operation.id):
        raise HTTPException(
            status_code=409, detail="This nest was cancelled. Restore the nest before putting it on hold."
        )

    # A0.1 adoption-telemetry channel of THIS hold write (kiosk-token forcing + import
    # guard). Resolved before any mutation so a disallowed 'import' 422s without changing
    # operation state or closing any entry.
    hold_source = _resolve_labor_source(current_user, hold_data.source if hold_data else None)
    # A nest hold is a reversible pause. Its reason belongs to the hold itself;
    # recording that reason must not also create a separately resolvable blocker.
    is_nest_hold = active_laser_nest(operation) is not None
    has_hold_reason = bool(hold_data and (hold_data.note or hold_data.category != WorkOrderBlockerCategory.OTHER))
    hold_details = (
        {
            "category": hold_data.category.value if hold_data else WorkOrderBlockerCategory.OTHER.value,
            "severity": hold_data.severity.value if hold_data else WorkOrderBlockerSeverity.MEDIUM.value,
            "note": hold_data.note if hold_data else None,
        }
        if is_nest_hold and has_hold_reason
        else {}
    )

    operation.status = OperationStatus.ON_HOLD
    operation.updated_at = datetime.utcnow()

    # Close any open time entries for this operation
    open_entries = (
        db.query(TimeEntry)
        .filter(
            and_(
                TimeEntry.operation_id == operation_id,
                TimeEntry.company_id == company_id,
                TimeEntry.clock_out.is_(None),
            )
        )
        .all()
    )
    now = datetime.utcnow()
    for entry in open_entries:
        entry.clock_out = now
        entry.clock_out_source = "operation_hold"  # TimeEntryClockOutSource (provenance)
        if entry.clock_in:
            entry.duration_hours = (now - entry.clock_in).total_seconds() / 3600.0
        # A0.1 adoption telemetry: a hold auto-closes OTHER operators' open entries
        # too, so only FILL a missing channel -- never overwrite an entry's own
        # recorded clock-in channel with the holder's channel (same as /complete).
        if hold_source and entry.source is None:
            entry.source = hold_source

    # Create audit log (request-scoped service -- carries ip/user_agent)
    audit.log(
        action="HOLD_OPERATION",
        resource_type="work_order_operation",
        resource_id=operation_id,
        description=f"Put operation {operation.operation_number} on hold",
        extra_data=redact_event_payload(hold_details) if hold_details else None,
    )
    if work_order := operation.work_order:
        if not is_nest_hold and has_hold_reason:
            WorkOrderBlockerService(db).create_blocker(
                company_id=company_id,
                user=current_user,
                work_order_id=work_order.id,
                data=WorkOrderBlockerCreate(
                    operation_id=operation.id,
                    category=hold_data.category,
                    severity=hold_data.severity,
                    note=hold_data.note,
                    put_operation_on_hold=False,
                ),
                source=hold_source,
                audit=audit,
                andon=andon,
            )
        else:
            OperationalEventService(db).emit_best_effort(
                company_id=company_id,
                event_type="operation_hold",
                source_module="shop_floor",
                entity_type="work_order_operation",
                entity_id=operation.id,
                work_order_id=work_order.id,
                operation_id=operation.id,
                user_id=current_user.id,
                severity=hold_details.get("severity", "medium"),
                event_payload={
                    "work_order_number": work_order.work_order_number,
                    "operation_name": operation.name,
                    # A0.1 adoption telemetry: client channel (None = not reported).
                    "source": hold_source,
                    **hold_details,
                },
            )

    db.flush()
    return operation
