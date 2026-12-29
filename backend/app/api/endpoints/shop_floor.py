import hashlib
import json
import logging
import math
import os
from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime, timezone
from typing import List, Literal, Optional, Sequence, Union

from fastapi import APIRouter, Body, Depends, File, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, aliased, defaultload, joinedload, selectinload
from sqlalchemy.orm.exc import StaleDataError

from app.api.audit_guard import required_audit
from app.api.deps import (
    KioskReadPrincipal,
    WallboardPrincipal,
    get_audit_service,
    get_current_company_id,
    get_current_user,
    get_display_or_user,
    get_kiosk_or_user,
    get_kiosk_station,
    require_role,
)
from app.core.cache import invalidate_work_centers_cache
from app.core.config import settings
from app.core.credentials import (
    API_TOKEN_INSPECTION_SIGN_OFF,
    KIOSK_TOKEN_SCOPE,
    is_api_token_credential,
    is_interactive_person,
    is_narrowed_api_token,
)
from app.core.observability import report_absorbed_exception
from app.core.realtime import safe_broadcast
from app.core.time_utils import CENTRAL_TIME_ZONE, to_utc_iso
from app.core.websocket import (
    broadcast_dashboard_update,
    broadcast_shop_floor_update,
    broadcast_work_order_update,
    manager,
)
from app.db.database import get_db
from app.db.locks import is_lost_lock_race
from app.db.session import reset_session_after_failure
from app.db.tenant_filter import tenant_query
from app.models.audit_log import AuditLog
from app.models.document import Document, DocumentType
from app.models.kiosk_station import KioskStation
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart
from app.models.scrap_reason import ScrapReasonCode
from app.models.spc import SPCCharacteristic
from app.models.time_entry import TimeEntry, TimeEntrySource, TimeEntryType
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.models.work_order_blocker import (
    WorkOrderBlocker,
    WorkOrderBlockerStatus,
)
from app.schemas.clock_prompt import ClockPromptAnswer, ClockPromptAnswerResponse
from app.schemas.dispatch import (
    DispatchBoardColumn,
    DispatchBoardResponse,
    DispatchChangeKind,
    DispatchWorkOrderBoardResponse,
    DispatchWorkOrderLane,
    OperationOrderUpdateRequest,
    RunOrderUpdateRequest,
    WorkOrderOrderUpdateRequest,
)
from app.schemas.kiosk_station import (
    KioskStationCreate,
    KioskStationInfo,
    KioskStationListResponse,
    KioskStationLoginRequest,
    KioskStationLoginResponse,
    KioskStationResetPinRequest,
    KioskStationResponse,
    KioskWorkCenterListResponse,
    KioskWorkCenterSelection,
)
from app.schemas.labor_review import (
    BulkApproveRequest,
    BulkApproveResponse,
    BulkApproveResult,
    LaborAiActivityFilter,
    LaborAiVerdictLiteral,
    LaborReviewFlag,
    LaborReviewListResponse,
    LaborReviewView,
    SetClockOutRequest,
    SetClockOutResponse,
    TimeEntryApprovalRequest,
)
from app.schemas.process_sheet import (
    OperationStepRecordCreate,
    OperationStepRecordResponse,
    OperationStepRecordSupersede,
    OperationStepsViewResponse,
    QualityHoldRequest,
    QualityHoldResponse,
    StepAttachmentResponse,
)
from app.schemas.shop_floor_commands import (
    OperationCompleteRequest,
    OperationHoldRequest,
    OperationInspectionRequest,
    OperationInspectionResponse,
    ProductionReportRequest,
)
from app.schemas.time_entry import ClockIn, ClockOut, ProductionReductionRequest, TimeEntryResponse
from app.schemas.wallboard import WallboardResponse
from app.services import (
    clock_prompt_service,
    dispatch_plan_service,
    dispatch_service,
    kiosk_station_service,
    labor_review_service,
    operation_hold_view,
    process_sheet_service,
)
from app.services.audit_service import AuditService, AuditWriteError
from app.services.company_time import company_today
from app.services.completion_cost_service import (
    apply_completion_cost_rollup,
    rollup_labor_hours_for_closed_entries,
    rollup_labor_hours_from_evidence,
)
from app.services.completion_inventory_service import (
    apply_completion_inventory_effects,
    apply_operation_completion_inventory_effects,
)
from app.services.completion_quality_service import (
    evaluate_and_record_labor_data_quality,
    record_reconcile_labor_data_quality,
)
from app.services.completion_signal_service import (
    emit_operation_completed_event,
    emit_work_order_completed_event,
    enqueue_work_order_completion_signals,
    record_parent_children_complete,
)
from app.services.document_access import (
    can_view_document,
    visible_document_ids,
    visible_document_or_404,
    visible_documents_clause,
)
from app.services.floor_refusal_view import (
    floor_refusal_fields_for_operations,
    qualification_alerts_for_viewer,
    viewer_sees_qualification_details,
)
from app.services.labor_cost_service import is_labor_cost_rollup_enabled
from app.services.labor_review_service import (
    LABOR_JUDGMENT_API_TOKEN_DETAIL,
    LABOR_REVIEW_KIOSK_DETAIL,
    LABOR_REVIEW_ROLES,
    SET_CLOCK_OUT_ROLES,
)
from app.services.laser_nest_parts_read_service import floor_nest_part_lines
from app.services.laser_nest_service import active_laser_nest, sync_laser_nest_from_operation
from app.services.laser_nest_units_service import attach_operation_nest_units
from app.services.material_tie_view import MaterialTieView, tie_views_for_operations
from app.services.operation_action_gates import (
    API_TOKEN_SCRAP,
    API_TOKEN_SHORT_CLOSE,
    CLOCK_IN_ALLOWED_STATUSES,
    COMPLETION_AUDIT_UNAVAILABLE,
    MSG_ALREADY_IN_PROGRESS,
    MSG_NO_LABOR_RECORDED,
    MSG_OPERATION_ON_HOLD_NO_START,
    MSG_OPERATION_SKIPPED,
    MSG_PREDECESSORS_INCOMPLETE,
    MSG_REOPEN_IS_OFFICE_ONLY,
    MSG_SCRAP_REASON_OR_CODE_REQUIRED,
    MSG_WRONG_WORK_CENTER,
    accounting_strand_message,
    api_token_changes_scrap_reason,
    api_token_declares_scrap,
    approved_open_entry_message,
    ceiling_exceeded_message,
    completed_operation_clock_out_message,
    exceeds_recorded_message,
    get_open_time_entry,
    good_above_ceiling_message,
    lock_operation_for_start,
    operation_blocked_by_predecessors,
    operation_has_labor_evidence,
    others_clocked_in_message,
    scrap_overdeclare_message,
    serialized_short_message,
    short_count_message,
    work_order_start_blocker,
)
from app.services.operation_hold_view import HoldBlockerView, HoldContext
from app.services.operational_event_service import OperationalEventService
from app.services.operator_qualification_service import evaluate_and_record_operator_qualification
from app.services.part_change_floor_view import (
    FloorChangeFlag,
    flags_payload,
    split_by_target,
    unverified_changes_for_operations,
)
from app.services.production_calendar import ProductionCalendar, current_production_day, production_day_window_utc
from app.services.production_calendar_service import load_production_calendar
from app.services.production_receipt_service import find_production_replay
from app.services.production_reduction_service import (
    approved_produced_total,
    assert_reduction_credential_or_http,
    eligible_reduction_entries,
    load_operation_for_reduction_or_http,
    perform_production_reduction,
)
from app.services.quality_gate_service import (
    QualityException,
    evaluate_and_record_completion_quality_exceptions,
    record_reconcile_inspection_exception,
)
from app.services.scheduling_service import SchedulingService
from app.services.scrap_reason_service import resolve_scrap_reason_code_or_http
from app.services.shop_floor_commands import (
    _resolve_labor_source,
    apply_production_completion_side_effects,
    hold_operation_command,
    report_production_command,
)
from app.services.shop_floor_interlock_service import enforce_start_interlocks_if_enabled
from app.services.storage_service import is_s3_ref, open_ref_stream, ref_exists
from app.services.wallboard_service import (
    LABOR_ENTRY_TYPES,
    build_wallboard_payload,
    operation_counts_by_work_center,
    operator_display_name,
)
from app.services.work_order_batch_status import batch_status_for_work_order, batch_status_for_work_orders
from app.services.work_order_blocker_service import blocker_default_title
from app.services.work_order_state_service import (
    FINISHED_OPERATION_STATUSES,
    QTY_EPSILON,
    TERMINAL_WO_STATUSES,
    OperationAccounting,
    StatusTransition,
    WorkOrderStateError,
    accounting_change_strands,
    accounting_extra_data,
    active_work_order_operations,
    begin_operation_progress,
    finalize_operation_completion,
    find_parent_to_advance,
    floor_operation_quantity_at_evidence,
    is_operation_finished,
    operation_accounting,
    operation_target_quantity,
    promote_ready_operations,
    reconcile_work_orders_from_completion_evidence,
    record_short_declaration,
    report_reconcile_leg_failure,
    resolve_absolute_operation_quantity,
    sync_work_order_quantity_complete,
    uncredited_upstream_by_operation,
    upstream_figures_by_operation,
    validate_operation_quantity,
)

router = APIRouter()

logger = logging.getLogger(__name__)


def _emit_reconcile_events(
    db: Session,
    company_id: int,
    current_user: User,
    transitions: list[StatusTransition],
) -> None:
    """Emit the in-process completion OperationalEvent for each reconcile transition.

    EVT-4: reconcile-on-read materializes operation/WO completions from durable
    TimeEntry evidence. Those transitions must produce the SAME in-process signal as
    the live completion paths -- ``operation_completed`` / ``work_order_completed`` --
    so AI/realtime consumers aren't blind to reconcile-driven completions. The outbound
    completion-SIGNAL job (``enqueue_work_order_completion_signals``) is deliberately not
    enqueued from a GET/reconcile path (rank 12 will move reconcile to a debounced ARQ job,
    at which point it can move with it). NOTIFICATIONS are not suppressed, though:
    ``OperationalEventService.emit`` tees every notification-catalog source event into the
    transactional outbox, and both of these are sources (``wo.completed`` is in-app + email
    by default), so they are delivered when the read commits, attributed to the reader --
    an API token's user included (docs/EXPORT_CONTROL_AI_EGRESS.md, section 9). Best-effort
    and tenant-scoped (``emit`` validates the WO/op belong to ``company_id``); a signal
    failure must never 500 a read, so this is wrapped.
    """
    if not transitions:
        return
    try:
        event_service = OperationalEventService(db)
        for tr in transitions:
            event_type = "operation_completed" if tr.resource_type == "work_order_operation" else "work_order_completed"
            try:
                event_service.emit(
                    company_id=company_id,
                    event_type=event_type,
                    source_module="reconcile_on_read",
                    entity_type=tr.resource_type,
                    entity_id=tr.resource_id,
                    work_order_id=tr.work_order_id,
                    operation_id=tr.resource_id if tr.resource_type == "work_order_operation" else None,
                    user_id=current_user.id,
                    severity="info",
                    event_payload={
                        "work_order_number": tr.work_order_number,
                        "source": "reconcile_on_read",
                        "time_entry_ids": tr.time_entry_ids,
                    },
                )
            except ValueError:
                # emit() raises ValueError if the WO/op isn't in this company; a
                # reconcile transition for another tenant must be skipped, not 500.
                continue
        # G1 ADVANCE on the reconcile path: for any WO this reconcile drove to COMPLETE
        # that is a laser child, surface a signal on its parent iff every laser child is
        # now terminal. Attributed to the requesting user, source="reconcile_on_read".
        # FULLY best-effort: a parent-advance failure must never 500 a GET. Same
        # no-double-fire reasoning as the live paths -- all-children-terminal becomes
        # true exactly once, and a terminal child is never re-flipped on read.
        _emit_reconcile_parent_advance(db, company_id, current_user, transitions)
    except Exception as exc:  # reads must never 500 on an event-emit failure -- but it must be seen
        report_reconcile_leg_failure(
            logger, "events", exc, company_id=company_id, user=current_user, transitions=transitions
        )


def _emit_reconcile_parent_advance(
    db: Session,
    company_id: int,
    current_user: User,
    transitions: list[StatusTransition],
) -> None:
    """Record the G1 parent-children-complete signal for reconcile-driven WO completions.

    Mirrors the live-completion-path advance, on the read/reconcile path. For each
    ``work_order`` -> COMPLETE transition, load the WO (company-scoped, not
    soft-deleted) and, if it has a parent whose last laser child just completed, leave
    the tamper-evident audit row + ``child_work_orders_complete`` event. Best-effort:
    the whole block is wrapped so it can never 500 a GET, joined to this read's unit of
    work (the caller commits) and tenant-scoped via ``company_id``.
    """
    completed_wo_ids = {tr.resource_id for tr in transitions if tr.resource_type == "work_order"}
    if not completed_wo_ids:
        return
    try:
        audit = AuditService(db, current_user)
        completed_work_orders = (
            db.query(WorkOrder)
            .filter(
                WorkOrder.id.in_(completed_wo_ids),
                WorkOrder.company_id == company_id,
                WorkOrder.is_deleted == False,  # noqa: E712
                WorkOrder.parent_work_order_id.isnot(None),
            )
            .all()
        )
        for child in completed_work_orders:
            parent = find_parent_to_advance(db, child, company_id)
            if parent is not None:
                record_parent_children_complete(
                    db,
                    parent_work_order=parent,
                    child_work_order=child,
                    company_id=company_id,
                    user_id=current_user.id,
                    audit=audit,
                    source="reconcile_on_read",
                )
    except Exception as exc:  # reads must never 500 on a parent-advance failure -- but it must be seen
        report_reconcile_leg_failure(
            logger, "parent_advance", exc, company_id=company_id, user=current_user, transitions=transitions
        )


def _refresh_reconcile_scheduling(db: Session, company_id: int, transitions: list[StatusTransition]) -> None:
    """Refresh cached work-center availability for reconcile-driven WO completions (MS-2).

    A reconcile-on-read WO -> COMPLETE drops its ops out of the scheduled-load query,
    so the persisted ``work_center.availability_rate`` would otherwise stay understated.
    ``StatusTransition.work_center_ids`` carries the affected WCs for each WO transition.
    Tenant-scoped (``SchedulingService(db, company_id)``); ``commit=False`` so the
    refresh joins THIS read's unit of work and is committed/rolled back atomically by
    the caller (it must not commit independently on a read path). Best-effort: a
    scheduling-refresh failure must never 500 a GET.
    """
    work_center_ids = sorted({wc for tr in transitions for wc in tr.work_center_ids if wc})
    if not work_center_ids:
        return
    try:
        SchedulingService(db, company_id).update_availability_rates(
            work_center_ids=work_center_ids, horizon_days=90, commit=False
        )
    except Exception as exc:  # reads must never 500 on a scheduling refresh -- but it must be seen
        report_reconcile_leg_failure(
            logger, "scheduling", exc, company_id=company_id, user=None, transitions=transitions
        )


def _apply_reconcile_inventory_effects(
    db: Session,
    company_id: int,
    current_user: User,
    work_orders: list[WorkOrder],
    transitions: list[StatusTransition],
) -> None:
    """FG receipt + gated backflush for reconcile-driven WO completions (Batch 6 / rank 9).

    A reconcile-on-read WO -> COMPLETE must move inventory the SAME way the live
    completion paths do (INV-1/INV-2), otherwise a WO that completes implicitly on a
    GET would never produce finished-good stock or backflush components. This is
    deliberately READ-SAFE / best-effort: the whole block is wrapped so an inventory
    or audit-write failure can never 500 a dashboard/list/detail GET, and the writes
    are IDEMPOTENT (a prior WO RECEIVE / component ISSUE short-circuits them) so a
    later live completion or another read can't double-receive / double-issue. Joined
    to THIS read's unit of work (the caller commits) and tenant-scoped via
    ``company_id``. (rank 12 will move reconcile off the read path; the same audit/
    attribution caveat as the events applies -- attributed here to the requesting
    user.)
    """
    completed_wo_ids = {tr.resource_id for tr in transitions if tr.resource_type == "work_order"}
    if not completed_wo_ids:
        return
    try:
        audit = AuditService(db, current_user)
        for work_order in work_orders:
            if work_order.id in completed_wo_ids:
                # The returned BackflushResult is intentionally not inspected here: a
                # backflush shortage is now recorded tamper-evidently INSIDE the service
                # (a BACKFLUSH_SHORTAGE audit_log row + a backflush_shortage
                # OperationalEvent), so it is captured on this read path too -- atomic
                # with the reconcile's unit of work and inside this read-safe guard.
                apply_completion_inventory_effects(
                    db, work_order, user_id=current_user.id, company_id=company_id, audit=audit
                )
    except Exception as exc:  # reads must never 500 on an inventory-effect failure -- but it must be seen
        report_reconcile_leg_failure(
            logger, "inventory_effects", exc, company_id=company_id, user=current_user, transitions=transitions
        )


def _apply_reconcile_cost_rollup(
    db: Session,
    company_id: int,
    current_user: User,
    work_orders: list[WorkOrder],
    transitions: list[StatusTransition],
) -> None:
    """Labor hour + cost + JobCost rollup for reconcile-driven WO completions (Batch 7).

    COST-4: a WO that completes implicitly on a GET (reconcile-on-read) must roll labor
    hours/cost the SAME way the live completion paths do. ALL of the Batch-7 rollup -- the
    evidence-sourced HOUR rollup AND the cost/JobCost rollup -- is gated behind
    ``LABOR_COST_ROLLUP_ENABLED`` so the OPT-IN flag governs cost/hours surfacing
    consistently across the live and reconcile paths: flag-OFF, a reconcile completion
    surfaces NO computed Batch-7 hours/cost (the live paths also gate their hour rollup);
    flag-ON, both roll up identically and monotonic-up. (The pre-existing clock_out hour
    accumulation is a separate mechanism and is unaffected.) READ-SAFE: the whole block is
    wrapped so an error can never 500 a GET; joined to this read's unit of work (the caller
    commits) and tenant-scoped. (rank 12 will move reconcile off the read path;
    re-attribute to a system actor then -- same caveat as the events.)
    """
    completed_wo_ids = {tr.resource_id for tr in transitions if tr.resource_type == "work_order"}
    if not completed_wo_ids:
        return
    try:
        # Savepoint: a flag-table error must not abort the read transaction.
        with db.begin_nested():
            rollup_enabled = is_labor_cost_rollup_enabled(company_id, db=db)
        audit = AuditService(db, current_user)
        for work_order in work_orders:
            if work_order.id in completed_wo_ids:
                # The Batch-7 hour rollup is now flag-gated on the reconcile path too (it
                # was previously unconditional). apply_completion_cost_rollup is itself a
                # no-op when the flag is OFF, but we hoist the same guard so the NEW hour
                # rollup never runs flag-OFF either -- keeping cost/hours surfacing
                # consistent between the live and reconcile paths.
                if rollup_enabled:
                    rollup_labor_hours_from_evidence(db, work_order)
                    apply_completion_cost_rollup(
                        db, work_order, company_id=company_id, user_id=current_user.id, audit=audit
                    )
                # no_labor_recorded data-quality signal on the read path (read-safe,
                # flag-independent).
                record_reconcile_labor_data_quality(
                    db, work_order=work_order, company_id=company_id, audit=audit, user=current_user
                )
    except Exception as exc:  # reads must never 500 on a cost-rollup failure -- but it must be seen
        report_reconcile_leg_failure(
            logger, "cost_rollup", exc, company_id=company_id, user=current_user, transitions=transitions
        )


def _audit_reconcile_transitions(
    db: Session,
    current_user: User,
    transitions: list[StatusTransition],
    company_id: Optional[int] = None,
) -> None:
    """Emit a tamper-evident status-change audit row per reconcile-driven transition.

    AUD-3: reconcile-on-read drives operations/WOs to COMPLETE from durable
    TimeEntry evidence; those transitions were previously unaudited and could not
    even be attributed (the reconcile has no actor). We now thread the requesting
    user in and write one ``log_status_change`` per transition, attributed to that
    user, with the contributing TimeEntry ids in ``extra_data``. ``AuditService.log``
    already swallows its own failures and only flushes (never commits), so a single
    bad audit write cannot 500 the read; this whole block is additionally wrapped so
    the GET stays resilient even on an unexpected error.
    """
    if not transitions:
        return
    try:
        audit = AuditService(db, current_user)
        unaudited: list[StatusTransition] = []
        for tr in transitions:
            entry = audit.log_status_change(
                resource_type=tr.resource_type,
                resource_id=tr.resource_id,
                resource_identifier=tr.resource_identifier or str(tr.resource_id),
                old_status=tr.old_status or "",
                new_status=tr.new_status,
                description=(
                    f"Reconciled {tr.resource_type} "
                    f"{tr.resource_identifier or tr.resource_id} to {tr.new_status} "
                    "from durable completion evidence"
                ),
                extra_data={
                    "source": "reconcile_on_read",
                    "work_order_number": tr.work_order_number,
                    "time_entry_ids": tr.time_entry_ids,
                    # Owner ruling 1 (INT3): an operation transition carries the
                    # {target, received, upstream_quantity_short} it was decided on.
                    **tr.extra_data,
                },
            )
            # ``AuditService.log`` absorbs most failures and returns None (e.g. a
            # ``sequence_number`` collision that outlasts its savepoint retries); only a
            # transaction-aborting DB error raises into the ``except`` below. Collect a None.
            if entry is None:
                unaudited.append(tr)
            # QG-4: a completion can happen on a GET via reconcile. The same
            # warn-and-record gate must flag it. To keep the read path cheap and
            # 500-safe we record at MINIMUM the inspection_incomplete exception
            # (no extra query -- the operation row is already loaded in-session).
            # PARTIAL COVERAGE by design: the NCR/FAI/open-blocker gates (which
            # need extra queries) are NOT evaluated on the read path; they are
            # caught on the next live completion / WO-complete. Flagged in the
            # report and the module docstring.
            if tr.resource_type == "work_order_operation":
                record_reconcile_inspection_exception(db, operation_id=tr.resource_id, audit=audit, user=current_user)
        if unaudited:
            report_reconcile_leg_failure(
                logger,
                "audit",
                AuditWriteError(f"{len(unaudited)} reconcile status-change audit row(s) could not be written"),
                company_id=company_id,
                user=current_user,
                transitions=unaudited,
                summary=(
                    "Reconcile-on-read audit leg: AuditService could not write every status-change row "
                    "(it absorbed the failure); the read continues"
                ),
            )
    except Exception as exc:  # reads must never 500 on an audit failure -- but it must be seen
        report_reconcile_leg_failure(
            logger, "audit", exc, company_id=company_id, user=current_user, transitions=transitions
        )
    # KNOWN GAP (invariant 2). Follow-up: write these rows with ``AuditService.log_required``
    # inside a savepoint and let a failure abort the whole reconcile. Until then the caller
    # commits AFTER this leg returns, so a status flip can commit with its audit row missing
    # in two ways:
    #   * ``AuditService.log`` absorbed the failure (the ``unaudited`` report above). Its
    #     savepoint keeps the session usable after a sequence collision, so the commit
    #     succeeds without the row;
    #   * a non-database exception raised in this leg (e.g. by the inspection-exception
    #     hook) ended the loop early, and the flips commit without the rows not yet written.
    # Only a failure that leaves the session unusable rolls the flips back with their audit
    # rows (the commit then fails). Each case above is reported; that report is the only trace.


def _reconcile_and_commit(db: Session, work_orders: list[WorkOrder], current_user: User, company_id: int) -> None:
    """Reconcile operation rows from completion evidence and commit, tolerating
    ANY failure of that best-effort write on a READ/dashboard path.

    ``reconcile_work_orders_from_completion_evidence`` mutates version-mapped
    operation rows; committing that mutation can raise ``StaleDataError`` when
    another transaction bumped the same rows' version first. On a read that
    conflict is BENIGN -- the reconcile is idempotent and the other writer
    already persisted the truth -- so we roll the reconcile back (NOT a 409) and
    serve the read against the freshest committed state.

    Reconcile-on-read is a best-effort optimization, so this intentionally
    swallows ALL of its own commit failures, not just the version race. AUD-3:
    a write in one of the side-effect legs can fail in a way that leaves the session
    unusable (a database error inside a flush that no savepoint contains), so the
    subsequent ``db.commit()`` here raises ``PendingRollbackError`` /
    ``InvalidRequestError`` / ``IntegrityError`` rather than ``StaleDataError``. We
    catch ``SQLAlchemyError`` broadly, roll back, expire, and serve the read normally
    so a poisoned session can never turn a GET into a 500. Because the reconcile
    mutation and its audit rows share one unit of work, the rollback drops BOTH
    atomically -- no orphaned state change, no unaudited transition -- and the next
    read retries.

    That atomicity covers only a failure that leaves the session UNUSABLE. Two kinds of
    failure never reach this rollback, so the commit below still runs -- with whatever
    was written and without the rest: a non-database exception inside a side-effect leg
    (absorbed by the leg itself, logged + reported to Sentry via
    ``report_reconcile_leg_failure``), and an audit row ``AuditService.log`` failed to
    write -- it writes each row under a savepoint and absorbs its own failures, so a
    ``sequence_number`` collision that outlasts its retries no longer poisons the session
    and the flip commits without its row. See the KNOWN GAP note in
    ``_audit_reconcile_transitions``.

    (The root ``sequence_number`` race is a separately-tracked follow-up; this
    guard only guarantees reads never 500.)

    READ-ONLY MEANS READ-ONLY (lead decision, Claude-plugin brief build 2026-11-15): a
    narrowed API token -- read-only, AI-external, or both (``is_narrowed_api_token``) --
    never reconciles. Its GET serves the STORED state and writes nothing: no status flip,
    no audit row, no OperationalEvent (so no outbox notification), no inventory movement,
    no cost or scheduling rollup, all of which would otherwise be recorded as the token's
    user. People, full API tokens and kiosk / display credentials are unchanged, and the
    next read by one of them reconciles exactly as before (the reconcile is idempotent).
    """
    if is_narrowed_api_token(current_user):
        return
    transitions: list[StatusTransition] = []
    try:
        if reconcile_work_orders_from_completion_evidence(db, work_orders, transitions):
            _audit_reconcile_transitions(db, current_user, transitions, company_id)
            # EVT-4: emit the in-process completion events for the materialized
            # transitions (no completion-signal job on a read; notifications DO go out
            # through the outbox -- see helper).
            _emit_reconcile_events(db, company_id, current_user, transitions)
            # MS-2: refresh cached work-center availability for reconcile-driven WO
            # completions, joined to this read's unit of work (commit=False).
            _refresh_reconcile_scheduling(db, company_id, transitions)
            # Batch 6 / rank 9 (INV-1/INV-2): FG receipt + gated backflush for any WO
            # this reconcile drove to COMPLETE, joined to this read's unit of work.
            # Read-safe (best-effort) + idempotent -- see helper.
            _apply_reconcile_inventory_effects(db, company_id, current_user, work_orders, transitions)
            # Batch 7 / rank 10 (COST-4): labor hour rollup (monotonic-up, always) +
            # OPT-IN cost/JobCost rollup + no_labor_recorded signal for reconcile-driven
            # completions. Read-safe + idempotent -- see helper.
            _apply_reconcile_cost_rollup(db, company_id, current_user, work_orders, transitions)
            db.commit()
            # PERF-5: _refresh_reconcile_scheduling ran with commit=False (joined to
            # this read's unit of work), so it SKIPPED the in-service WC cache
            # invalidation -- without this the cache would serve a stale
            # availability_rate after a reconcile-driven WO completion. Invalidate
            # only when scheduling was actually refreshed (a WO->COMPLETE transition
            # carried a non-falsy work_center_id) and only on the post-commit success
            # path (never in the rollback branch). This matches _refresh_reconcile_scheduling's
            # own refresh condition exactly. A cache invalidate cannot 500 a read.
            if any(wc for tr in transitions for wc in tr.work_center_ids):
                invalidate_work_centers_cache()
    except SQLAlchemyError:
        # Best-effort reconcile lost a version race OR its commit failed on a
        # poisoned session (audit INSERT collision). Either way, drop our
        # redundant mutation + its audit rows and serve the read with the
        # freshest data; expire so subsequent reads reload from the DB.
        db.rollback()
        db.expire_all()


def _is_open_time_entry_violation(exc: IntegrityError) -> bool:
    """True only when an IntegrityError is the open-time-entry unique violation.

    The partial unique index ``uq_open_time_entry`` (one open clock-in per
    user/operation) is what backs the "already clocked in" 400. Other integrity
    failures (FK violations, a different unique constraint, NOT NULL) must NOT be
    masked as a duplicate clock-in -- they should surface as their own error.
    Inspect the driver-level original exception text for the constraint name.
    """
    orig = getattr(exc, "orig", None)
    haystack = str(orig) if orig is not None else str(exc)
    return "uq_open_time_entry" in haystack


# Adoption-telemetry channels a client may NOT self-assert on an interactive labor
# write. IMPORT is reserved for the bulk-migration loaders, which write TimeEntry
# rows directly (never through these HTTP endpoints); an operator/desktop request
# claiming it would corrupt import provenance -- so the loaders' channel can only
# ever come from the loaders. Rejected with 422. (KIOSK/DESKTOP/SCANNER/BACKFILL
# stay client-settable: A0.1's contract is "store the declared channel, never
# guess", and the shipped /kiosk OperatorKiosk station self-reports "kiosk" on a
# normal session -- see the A0.1 source-tagging tests.)


def _operation_check_in_state(db: Session, operation: WorkOrderOperation) -> dict:
    """The desk/phone check-in hints for one operation row.

    ``start_blocked_reason`` is the WORK-ORDER half of the start gate
    (``operation_action_gates.work_order_start_blocker``): the exact text the start verbs
    and clock-in 409 with when the work order is DRAFT ("release first"), ON_HOLD
    ("Resume Work Order") or terminal -- so the screen can show WHY instead of the
    predecessor copy. ``None`` is not a claim the row is startable; the write verb still
    decides at the moment of the action. ``work_order_status`` is the input it was
    computed from, for the client's chip label. No extra query: every caller has the
    work order loaded.
    """
    blocked = operation_blocked_by_predecessors(db, operation)
    work_order = operation.work_order
    start_blocked_reason = work_order_start_blocker(work_order) if work_order is not None else None
    can_check_in = (
        operation.status
        in [
            OperationStatus.PENDING,
            OperationStatus.READY,
            OperationStatus.IN_PROGRESS,
            OperationStatus.ON_HOLD,
        ]
        and not blocked
        and start_blocked_reason is None
    )
    return {
        "can_check_in": can_check_in,
        "blocked_by_previous_operations": blocked,
        "start_blocked_reason": start_blocked_reason,
        "work_order_status": (
            getattr(work_order.status, "value", work_order.status) if work_order is not None else None
        ),
    }


def _laser_nest_payload(operation: WorkOrderOperation, viewer: Optional[User]) -> Optional[dict]:
    """The operation's live laser nest for the floor payloads, or None.

    ``viewer`` is the person reading (``None`` for an unattended crew-station tablet, which
    sees ``standard`` documents only). A nest PDF the viewer may not open
    (``app.services.document_access``) is reported as no PDF at all: ``document_id`` /
    ``document_file_name`` null and ``has_document`` false, the same as a nest without one.
    """
    sync_laser_nest_from_operation(operation)
    # Soft-delete guard: a soft-deleted manual nest must never surface in the
    # operator queue / kiosk payloads (active_laser_nest returns None for it).
    nest = active_laser_nest(operation)
    if not nest:
        return None
    document_visible = bool(nest.document_id) and can_view_document(viewer, nest.document)
    return {
        "id": nest.id,
        "nest_name": nest.nest_name,
        "cnc_file_name": nest.cnc_file_name,
        "cnc_file_path": nest.cnc_file_path,
        "planned_runs": nest.planned_runs,
        "completed_runs": nest.completed_runs,
        "remaining_runs": nest.remaining_runs,
        # The nest's revision label (A, B, ...), advanced by each replacement (migration 138).
        "revision": nest.revision or "A",
        "material": nest.material,
        "thickness": nest.thickness,
        "sheet_size": nest.sheet_size,
        # Manual-entry + per-nest PDF fields (mirrors manual_nest_response_dict's
        # document access pattern; .document is the same lazy-load on LaserNest).
        "cnc_number": nest.cnc_number,
        "document_id": nest.document_id if document_visible else None,
        "has_document": document_visible,
        "document_file_name": nest.document.file_name if document_visible else None,
        # PR 6b (owner decision Q1, 2026-12-10): the parts this program cuts -- CONFIRMED links
        # only, controlled part number / name and the printed quantities, never the raw PDF
        # reference text, and only when this viewer may open the nest PDF they were read from
        # (``document_visible`` above). [] otherwise. See KIOSK.md -> "Nest parts lines".
        "parts": floor_nest_part_lines(nest, document_visible),
        "nest_units": getattr(nest, "nest_units", None) or [],
    }


def _material_ties_payload(ties: Optional[Sequence[MaterialTieView]]) -> list[dict]:
    """Serialize an operation's open material ties for the KIOSK payloads.

    ``[]`` for an untied operation -- the kiosk renders nothing at all for it
    (no placeholder, no "not tied" nag), the surface half of the invariant that
    an untied work order looks byte-identical to its pre-feature self.

    Rides the queue/active-job payloads on purpose. The tie API
    (``/work-orders/{id}/material-allocations``) sits OUTSIDE the kiosk path
    fence (``deps.py`` allowlists ``/api/v1/shop-floor`` only), so a
    badge-minted ``scope="kiosk"`` token is 403 there. This is the same
    precedent the scrap reason codes set below: carry the data on an
    already-authorized, already-tenant-scoped read rather than widening the
    fence.

    ``qty_consumed`` is a CACHE (the ledger is authoritative) and the numbers
    here describe what happens when THIS OPERATION completes -- which, on a
    kiosk COMPLETE screen, is the action the operator is about to fire. It is
    still never per run: reporting production on a still-open operation posts
    nothing, because an ``IN_PROGRESS`` operation is still reducible and
    consumption never auto-reverses.

    Deliberately omits ``pinned_inventory_item_id``: the lot NUMBER is what an
    operator reads off a tag, and the kiosk has no verb that takes the id.
    """
    if not ties:
        return []
    return [
        {
            "allocation_id": tie.allocation_id,
            "part_id": tie.part_id,
            "part_number": tie.part_number,
            "part_name": tie.part_name,
            "unit_of_measure": tie.unit_of_measure,
            # Raw: NULL means "not run-scaled" (reads as 1.0), which is not the
            # same fact as an explicit 1 -- the client decides how to show it.
            "qty_per_run": tie.qty_per_run,
            "qty_planned": tie.qty_planned,
            "qty_consumed": tie.qty_consumed,
            "qty_remaining": tie.qty_remaining,
            "on_hand": tie.on_hand,
            # Advisory only: a shortage warns, it never blocks production.
            "short_by": tie.short_by,
            "pinned_lot_number": tie.pinned_lot_number,
        }
        for tie in ties
    ]


def _last_report_payload(operation: Optional[WorkOrderOperation]) -> Optional[dict]:
    """Kiosk LAST REPORT tile: the operation's most recent production-evidence
    report (deltas from that single report, stamped by /production and by a
    quantity-carrying clock-out). None until the first report lands
    (correct-forward -- historical rows are never backfilled)."""
    if operation is None or operation.last_reported_at is None:
        return None
    return {
        "at": to_utc_iso(operation.last_reported_at),
        "good": operation.last_reported_good,
        "scrap": operation.last_reported_scrapped,
    }


def _guidance_text(value: Optional[str]) -> Optional[str]:
    """Normalize ONE stored guidance string for the kiosk payloads.

    Whitespace-only -> ``None``, so no client ever has to decide whether ``""``
    counts as a note. The kiosk hides an empty field rather than rendering a
    labeled row with nothing under it, and "" vs None is not a distinction the
    floor can act on -- a planner who typed a space did not write an instruction.

    Anything else is returned **verbatim** -- the original string, deliberately
    NOT the stripped copy. Leading indentation and internal blank lines are how a
    multi-line work instruction is laid out, and re-flowing that would be this
    layer editing a controlled instruction on its way to the machine. Nothing
    here strips, escapes, or rewrites the text: this system has no ingest-time
    sanitizer on purpose (CLAUDE.md -- "store request bytes verbatim, escape at
    the sink"), the sink that needs escaping is reportlab, and the kiosk renders
    these as text, not HTML.
    """
    if value is None:
        return None
    return value if value.strip() else None


def _job_guidance_fields(
    work_order: Optional[WorkOrder],
    operation: Optional[WorkOrderOperation],
) -> dict:
    """The written guidance for ONE job -- work-order level AND operation level.

    ONE builder feeding BOTH kiosk surfaces -- :func:`_kiosk_job_row` (the queue
    and, through :func:`_held_job_row`, the held list) and
    ``GET /shop-floor/my-active-job`` (the running-job panel an operator actually
    stares at after clocking in). The five keys are therefore one contract the
    client reads identically on either payload, rather than two hand-built dicts
    that drift apart the first time somebody adds a sixth field to one of them.

    Each value is the raw stored text or ``None`` (see :func:`_guidance_text`).
    The client hides the empty ones and LABELS the rest, which is the whole
    point: an operator reading "Unit #7" has to know it came from the work
    order's notes and not from this operation's run instructions -- same text,
    very different authority.

    DISCLOSURE -- READ BEFORE "FIXING" THIS IN EITHER DIRECTION.

    These five fields ARE sent to a STATION principal: the shared-PIN crew
    station, an unattended, PIN-unlocked tablet with no operator identity and no
    idle logout. That is deliberate, and it is the OWNER'S DECISION (2026-08-14).
    The entire request was that an operator at the weld crew station can read the
    planning notes somebody typed for that job -- the motivating case was a
    "Unit #" typed into a work order's Notes that the floor could not see -- and
    the crew station is precisely the screen that could not see them. Sending
    them only to an identified user session would leave the reported bug unfixed.

    This is NOT a general precedent that free text reaches a station, and it does
    NOT supersede :func:`_hold_blocker_payload`, which withholds a BLOCKER's
    ``note``/``title`` from that same principal (keys absent, not blanked). The
    two are different text with different authors and different audiences:

    * a blocker note is written by an operator MID-INCIDENT, about a problem, and
      reads like "NCR-1042 cracked welds, ACME rejected lot" -- customer names
      and quality findings, the exact class ``wallboard_service`` withholds from
      unattended screens;
    * these five are PLANNING text an office user wrote in advance specifically
      to be read at the machine, by whoever is running the job.

    So: do not extend the blocker's withholding to these fields, and do not relax
    the blocker's withholding on the grounds that these are sent. Both rules are
    intentional and they are about different content.
    """
    return {
        "work_order_notes": _guidance_text(work_order.notes if work_order else None),
        "work_order_special_instructions": _guidance_text(work_order.special_instructions if work_order else None),
        "operation_description": _guidance_text(operation.description if operation else None),
        "operation_setup_instructions": _guidance_text(operation.setup_instructions if operation else None),
        "operation_run_instructions": _guidance_text(operation.run_instructions if operation else None),
    }


def _short_count_fields(
    operation: Optional[WorkOrderOperation],
    work_order: Optional[WorkOrder],
    acct: Optional[OperationAccounting],
) -> dict:
    """The short-count keys every floor job payload carries (owner ruling 1).

    * ``upstream_quantity_short`` -- units of this operation's target that never reached it,
      because an upstream close in its chain declared them short (0 almost everywhere);
    * ``quantity_good_ceiling`` -- the most good the server will accept here;
    * ``quantity_unaccounted`` -- received units recorded neither good nor scrapped: what a
      Complete must still account for (record the pieces, or report them as scrap);
    * ``upstream_short_uncredited`` -- on a PARALLEL work order, units an earlier whole-order
      operation already declared short. Not credited (no accounting change), so the client
      warns not to scrap them again and to have sequencing turned on instead.

    ``acct`` comes from ONE ``upstream_figures_by_operation`` read per poll. Without it the
    figures are the operation's own counts with no upstream credit -- exact for every
    uncredited chain; callers on a credited path pass ``acct``. ``quantity_ordered`` keeps
    its meaning (the target); a client derives received as ``quantity_ordered -
    upstream_quantity_short``.
    """
    if acct is None:
        if operation is None or work_order is None:
            return {
                "upstream_quantity_short": 0.0,
                "quantity_good_ceiling": None,
                "quantity_unaccounted": None,
                "upstream_short_uncredited": 0.0,
            }
        acct = OperationAccounting(
            target=operation_target_quantity(operation, work_order),
            good=float(operation.quantity_complete or 0),
            scrapped=float(operation.quantity_scrapped or 0),
        )
    return {
        "upstream_quantity_short": acct.upstream_short,
        "quantity_good_ceiling": acct.ceiling,
        "quantity_unaccounted": acct.unaccounted,
        # A PARALLEL work order's earlier whole-order stage declared these short; they are NOT
        # credited here (owner decision), so the floor must not scrap them a second time.
        "upstream_short_uncredited": acct.uncredited_upstream,
    }


def _kiosk_job_row(
    operation: WorkOrderOperation,
    *,
    viewer: Optional[User],
    run_order: Optional[int],
    roster: list[dict],
    step_counts: dict,
    ties: Optional[Sequence[MaterialTieView]],
    acct: Optional[OperationAccounting] = None,
    changes: Optional[Sequence[FloorChangeFlag]] = None,
    batch: Optional[dict] = None,
    refusal: Optional[dict] = None,
) -> dict:
    """ONE job card, as the kiosk knows it -- shared by the queue and the held list.

    Extracted so a held operation's identity is the SAME identity a queued one
    has (work order, part, operation number/name, quantities, nest, ties,
    roster, step counts). The two lists differ in WHICH operations they carry
    and in what rides ON TOP of the row -- never in the shape of the row itself,
    which is what would drift if the held list rebuilt these keys by hand.

    ``run_order`` is passed in rather than read off the model: a queued row gets
    its gap-free display position, and a held row gets ``None`` because it is not
    in the ranked queue at all (``display_positions`` is computed over queued
    operations only, and a held operation must never take a rank).

    ``acct`` is this operation's short-count accounting from the poll's ONE
    ``upstream_figures_by_operation`` read (see :func:`_short_count_fields`).

    ``changes`` is this operation's unverified engineering changes from the poll's ONE
    ``unverified_changes_for_operations`` read (the D19 "changed -- verify" badge).
    """
    work_order = operation.work_order
    return {
        "operation_id": operation.id,
        "work_order_id": work_order.id,
        "work_order_number": work_order.work_order_number,
        # 083. Build IDENTITY, not guidance -- it rides here beside work_order_number
        # rather than inside _job_guidance_fields, whose five-key contract carries its
        # own recorded station disclosure. Free: the work order is already joinedloaded.
        "unit_number": work_order.unit_number,
        "part_number": work_order.part.part_number if work_order.part else None,
        "part_name": work_order.part.name if work_order.part else None,
        # Kiosk job card / viewer title: the part's revision letter (REV chip).
        "part_revision": work_order.part.revision if work_order.part else None,
        "operation_number": operation.operation_number,
        "operation_name": operation.name,
        # THE COMPONENT'S OWN NUMBER, read LIVE from the part.
        #
        # On an assembly work order the operation builds a COMPONENT, not the work
        # order's produced part -- so ``part_number`` above is the ASSEMBLY's and is
        # not what the operator is holding. Until now the only place the component's
        # number reached the floor was the prefix baked into ``operation_name`` at
        # mint time ("ABC-1 - Deburr"), which is a snapshot: it keeps saying whatever
        # the number was on the day the work order was raised.
        #
        # That mattered the moment parts became renumberable. The renumber
        # deliberately does NOT rewrite operation names -- they are part of the
        # released quality plan -- so without this key the floor would keep building
        # to an identifier the system no longer recognizes. Deriving it live fixes
        # that for THIS rename and every future one, with nothing mutated.
        #
        # NULL on the ordinary case: most operations carry no component at all.
        # Costs no query -- ``component_part`` is eager-loaded by the callers' load
        # options (see ``queue_load_options``), and omitting that load is what would
        # turn this into an N+1 across every card on every 10-15s station poll.
        "component_part_number": (operation.component_part.part_number if operation.component_part else None),
        "component_part_name": (operation.component_part.name if operation.component_part else None),
        "work_center_id": operation.work_center_id,
        # Manager-dictated dispatch rank at THIS work center as the shop should
        # SEE it -- position within the ordered queue (1..N, no gaps), null when
        # unranked or held. Advisory: it drives the order and the kiosk's RUN
        # chip; it never gates a start.
        "run_order": run_order,
        "status": operation.status,
        # The work-order half of the start gate, as static server text (never free
        # text, so safe for a crew-STATION principal): DRAFT -> "release first",
        # ON_HOLD -> "Resume Work Order". The row stays LISTED -- membership is the
        # dispatch queue's business -- but the floor shows the chip and disables start
        # instead of discovering the 409. None is not a "startable" claim.
        "work_order_status": getattr(work_order.status, "value", work_order.status),
        "start_blocked_reason": work_order_start_blocker(work_order),
        "quantity_ordered": operation_target_quantity(operation, work_order),
        "work_order_quantity_ordered": work_order.quantity_ordered,
        "component_quantity": operation.component_quantity,
        "quantity_complete": operation.quantity_complete,
        # Crew tally: scrap surfaces next to quantity_complete so the kiosk tally
        # block ("37 of 50 · 2 scrap") is server-derived.
        "quantity_scrapped": operation.quantity_scrapped,
        # Owner ruling 1: what reached this operation and what a Complete must still
        # account for -- server-derived, so the kiosk never re-implements chain credit.
        **_short_count_fields(operation, work_order, acct),
        "priority": work_order.priority,
        "due_date": work_order.due_date,
        "setup_time_hours": operation.setup_time_hours,
        "run_time_hours": operation.run_time_hours,
        "laser_nest": _laser_nest_payload(operation, viewer),
        # Open, operation-scoped material ties. [] when untied -- render nothing
        # at all for those (see _material_ties_payload).
        "material_ties": _material_ties_payload(ties),
        # D19 "changed -- verify": unverified engineering changes on what this operation
        # builds. [] when none. Label + title only, never the description -- this row is
        # read by a crew-STATION principal (owner Q4; see part_change_floor_view).
        "engineering_changes": flags_payload(changes),
        "roster": roster,
        "steps_total": step_counts["steps_total"],
        "steps_recorded": step_counts["steps_recorded"],
        # Kiosk LAST REPORT tile: the op's most recent production report.
        "last_report": _last_report_payload(operation),
        # Written guidance for this job, each field labeled by the client and
        # hidden when empty. Sent to a STATION principal on purpose -- see
        # _job_guidance_fields for the disclosure decision and who made it.
        # Costs no query: work_order is eager-loaded by the caller's load
        # options and all five are plain, non-deferred columns.
        **_job_guidance_fields(work_order, operation),
        # Live sibling status from work_order_batch_members. Null when this job
        # is not in a batch group. Pure read; never a start gate.
        "batch": batch,
        # Existing start/complete gate texts, for inline "why can't I..." copy.
        # Display only: the write verbs still decide. Absent on a caller that
        # did not compute them, so an older row builder stays valid.
        **(refusal or {}),
    }


def _blocker_free_text_recorded(
    blocker: Union[HoldBlockerView, WorkOrderBlocker],
    operation: WorkOrderOperation,
) -> bool:
    """Did a HUMAN write free text about this hold? Backs every ``has_note`` flag here.

    Two fields can carry it and BOTH have to be consulted:

    * ``note`` -- always human-authored, ``NULL`` when nobody typed one.
    * ``title`` -- ``nullable=False``, so it is never empty, but it is only
      SOMETIMES human-authored. ``POST /work-order-blockers`` takes a
      caller-supplied ``title``; ``blocker_default_title`` composes one from the
      category and the operation name only when the caller supplied none.

    So a title that differs from the composed default is text somebody typed, and
    it is the field an office-created blocker most often carries -- "NCR-1042
    cracked welds, ACME rejected lot" in the title with an empty note is an
    ordinary shape. Keying the flag on ``note`` alone reported *False* for exactly
    that blocker, and a station then rendered a bare category with nothing under
    it: the "silence reads as no reason given" mis-read this flag exists to
    prevent, on the case that most needs preventing.

    Comparing against ``blocker_default_title`` -- imported rather than
    re-derived, so the two formats cannot drift -- is a HEURISTIC in one
    direction only: a caller who types the exact default string reads as
    server-composed and the flag says False. That is the safe way to be wrong
    (the withheld text is identical to what the category already tells the
    operator), and there is no column recording authorship to do better.
    """
    if (blocker.note or "").strip():
        return True
    title = (blocker.title or "").strip()
    if not title:
        return False
    work_order = operation.work_order
    if work_order is None:
        # No default to compare against -- treat the non-empty title as written.
        return True
    return title != blocker_default_title(str(blocker.category or ""), work_order, operation)


def _hold_blocker_payload(
    blocker: Optional[HoldBlockerView],
    *,
    include_free_text: bool,
    operation: WorkOrderOperation,
) -> Optional[dict]:
    """The still-open blocker on a ``held`` row -- with its FREE TEXT gated by audience.

    ``title`` and ``note`` are the only unconstrained, human-authored strings in
    this payload. ``note`` is whatever the operator typed; ``title`` is only
    server-composed when the blocker came from a kiosk hold -- ``POST
    /work-order-blockers`` takes a caller-supplied ``title`` and
    ``_blocker_default_title`` is just the fallback -- so the two are equally
    unconstrained and travel together.

    WHY THEY ARE WITHHELD FROM A STATION. A crew-station principal is an
    unattended tablet on the shop floor: it authenticates a 10-15s poll with a
    24-hour shared-PIN token, has no operator identity and no idle logout, so
    whatever the board renders is readable by anyone walking past. This system
    already has a rule for that audience, written for the wallboard
    (``wallboard_service``, module docstring): "no customer names, no ship-to
    addresses, no dollar figures, no NCR titles/descriptions" -- and its
    blocked-work rail has ``title`` and ``note`` in hand and deliberately emits
    only ``wo_number`` / ``category`` / ``age_hours``. Shipping a blocker note to
    the same class of screen would disclose exactly what the wallboard withholds,
    so it does not.

    WHAT THE STATION STILL GETS, and why that is enough: ``category``,
    ``severity`` and the attribution (``held_by_name``, "Jon W." -- the same
    public-screen-safe form the ``roster`` on this payload already carries).
    Those identify a deliberate, categorized hold well enough to tell it from a
    mis-tap, which is the whole job of the card. The motivating accident is a
    BARE hold that has no note at all, so the feature loses nothing.

    ``has_note`` is a BOOLEAN, never the text: it lets the station say "a written
    reason exists, ask a supervisor" instead of implying none was given, which is
    the one way withholding could actively mislead. ``free_text_withheld`` states
    the policy so the client does not have to infer it from a missing key.

    It covers BOTH withheld fields -- see :func:`_blocker_free_text_recorded`.
    It used to key on ``note`` alone, on the reasoning that
    ``work_order_blockers.title`` is ``nullable=False`` and always composed, so a
    title-inclusive flag would be constant-true. That reasoning was wrong in the
    one direction that matters: ``title`` is only composed when the CALLER
    supplied none, and an office-created blocker routinely puts its free text
    there with an empty note. Those reported ``has_note: false``, the station
    rendered a bare category, and the silence read as "no reason given" -- the
    exact mis-read the flag exists to prevent.

    NOT SENT, rather than sent-and-hidden: a render gate would still put the text
    on the device, where a devtools console or a proxy reads it. The keys are
    absent from the response entirely.

    A real user session (the single-operator kiosk, the desktop) is an identified
    caller and keeps the full block, unchanged.
    """
    if blocker is None:
        return None
    payload = {
        "id": blocker.id,
        "category": blocker.category,
        "severity": blocker.severity,
        "status": blocker.status,
        "reported_at": to_utc_iso(blocker.reported_at) if blocker.reported_at else None,
        "reported_by_user_id": blocker.reported_by_user_id,
        "reported_by_name": blocker.reported_by_name,
        "has_note": _blocker_free_text_recorded(blocker, operation),
        "free_text_withheld": not include_free_text,
    }
    if include_free_text:
        payload["title"] = blocker.title
        payload["note"] = blocker.note
    return payload


def _hold_context_payload(hold: HoldContext, *, include_free_text: bool, operation: WorkOrderOperation) -> dict:
    """Hold provenance and reason, with the same audience gate as blockers."""
    payload = {
        "held_at": to_utc_iso(hold.held_at) if hold.held_at else None,
        "held_by_user_id": hold.held_by_user_id,
        "held_by_name": hold.held_by_name,
        "blocker": _hold_blocker_payload(hold.blocker, include_free_text=include_free_text, operation=operation),
    }
    if hold.category or hold.severity or hold.note:
        payload.update(
            category=hold.category,
            severity=hold.severity,
            has_note=hold.has_note,
            free_text_withheld=not include_free_text,
        )
        if include_free_text:
            payload["note"] = hold.note
    return payload


def _resume_open_blocker_payload(
    blocker: WorkOrderBlocker,
    *,
    operation: WorkOrderOperation,
    include_free_text: bool,
) -> dict:
    """One still-open blocker on the RESUME response -- same disclosure gate as the read.

    ``PUT /shop-floor/operations/{id}/resume`` returns the blockers it did NOT
    resolve, and the kiosk renders them on a screen built to persist (an explicit
    tap to leave, bounded only by the 90s idle reset). That is the same audience
    problem the queue payload has, arriving through a different verb: a crew
    station's badge-minted token is a tap on a shared, unattended tablet, so
    ``title`` -- caller-supplied free text, see :func:`_blocker_free_text_recorded`
    -- must not ride the response to one.

    Withholding is done HERE, in the payload builder, rather than by blanking the
    field at the call site, so both directions of the gate live next to
    :func:`_hold_blocker_payload` and cannot drift apart. ``note`` never rides
    this shape at all (it never did) -- there is no audience that gets it here.

    ``has_note`` / ``free_text_withheld`` mirror the read's contract exactly, so
    the station can say a written reason exists instead of rendering a bare
    category that reads as "no reason given".
    """
    payload: dict = {
        "id": blocker.id,
        "category": blocker.category,
        "severity": blocker.severity,
        "status": blocker.status,
        "has_note": _blocker_free_text_recorded(blocker, operation),
        "free_text_withheld": not include_free_text,
    }
    if include_free_text:
        payload["title"] = blocker.title
    return payload


def _held_job_row(
    operation: WorkOrderOperation,
    *,
    viewer: Optional[User],
    roster: list[dict],
    step_counts: dict,
    ties: Optional[Sequence[MaterialTieView]],
    hold: HoldContext,
    include_hold_free_text: bool,
    acct: Optional[OperationAccounting] = None,
    changes: Optional[Sequence[FloorChangeFlag]] = None,
    batch: Optional[dict] = None,
    refusal: Optional[dict] = None,
) -> dict:
    """A held operation, for the kiosk's ``held`` list. Job card + why/who/when.

    ``startable: False`` is stated explicitly rather than left to be inferred
    from ``status``. It appears ONLY here and deliberately has no ``True`` twin
    on the queue rows: whether a queued operation may actually start is decided
    by the server gates at the moment of the action (predecessors, work center,
    open entries), so a poll asserting ``startable: True`` would be making a
    claim this read cannot honor. "Held work cannot be started" is a claim it
    can.

    ``hold`` carries the reason: the still-open blocker's category/severity/note
    when one exists, plus who placed the hold and when. All of it may be
    ``None`` -- see ``operation_hold_view`` for which hold paths record what.

    ``include_hold_free_text`` is the disclosure gate -- see
    :func:`_hold_blocker_payload`. It is a REQUIRED keyword on purpose: a new
    caller has to state which audience it is building for rather than inherit
    the permissive default.
    """
    row = _kiosk_job_row(
        operation,
        viewer=viewer,
        run_order=None,
        roster=roster,
        step_counts=step_counts,
        ties=ties,
        acct=acct,
        changes=changes,
        batch=batch,
        refusal=refusal,
    )
    row["startable"] = False
    row["hold"] = _hold_context_payload(hold, include_free_text=include_hold_free_text, operation=operation)
    return row


def _next_operation_payload(db: Session, operation: Optional[WorkOrderOperation], company_id: int) -> Optional[dict]:
    """Next routing step after ``operation`` in its work order ("ROUTES TO ...").

    Next by ``sequence`` (id as the duplicate-sequence tiebreak), regardless of
    status -- the kiosk shows where the job goes, not what is startable. None on
    the last operation. Tenant-scoped like every other read here.
    """
    if operation is None:
        return None
    next_op = (
        db.query(WorkOrderOperation)
        .options(joinedload(WorkOrderOperation.work_center))
        .filter(
            WorkOrderOperation.work_order_id == operation.work_order_id,
            WorkOrderOperation.company_id == company_id,
            or_(
                WorkOrderOperation.sequence > operation.sequence,
                and_(
                    WorkOrderOperation.sequence == operation.sequence,
                    WorkOrderOperation.id > operation.id,
                ),
            ),
        )
        .order_by(WorkOrderOperation.sequence, WorkOrderOperation.id)
        .first()
    )
    if next_op is None:
        return None
    wc = next_op.work_center
    return {
        "operation_number": next_op.operation_number,
        "name": next_op.name,
        "status": next_op.status.value if hasattr(next_op.status, "value") else next_op.status,
        "work_center": {"id": wc.id, "code": wc.code, "name": wc.name} if wc else None,
    }


def _as_utc_naive(value: datetime) -> datetime:
    """Normalize a possibly tz-aware DB timestamp to naive UTC for arithmetic.

    WorkOrderBlocker columns are ``DateTime(timezone=True)`` (aware on Postgres,
    naive on SQLite); mixing them with ``datetime.utcnow()`` would raise.
    """
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _operation_downtime_minutes(db: Session, operation_id: int, company_id: int) -> float:
    """Total blocker downtime for one operation, in minutes (float).

    Sum over the operation's WorkOrderBlockers of ``(resolved_at or now) -
    reported_at``: resolved/dismissed blockers contribute their closed span
    (the service always stamps resolved_at on both), open ones accrue to now.
    Simple and per-operation -- deliberately no shift math: blocker downtime is
    wall-clock elapsed time, not planned time, so the production calendar's
    shifts (``services/production_calendar``) do not apply here.
    """
    rows = (
        db.query(WorkOrderBlocker.reported_at, WorkOrderBlocker.resolved_at)
        .filter(
            WorkOrderBlocker.company_id == company_id,
            WorkOrderBlocker.operation_id == operation_id,
        )
        .all()
    )
    now = datetime.utcnow()
    total_seconds = 0.0
    for reported_at, resolved_at in rows:
        if reported_at is None:
            continue
        end = _as_utc_naive(resolved_at) if resolved_at is not None else now
        total_seconds += max(0.0, (end - _as_utc_naive(reported_at)).total_seconds())
    return round(total_seconds / 60.0, 2)


@router.get("/my-active-job")
def get_my_active_job(
    surface: Optional[Literal["desk", "kiosk", "crew"]] = Query(
        None,
        description=(
            "Which floor screen is polling (clock prompts only): desk, kiosk or crew. "
            "Omitted, it is derived from the credential."
        ),
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get the current user's active time entries (clocked in jobs).

    Each job carries ``material_ties`` (the open, operation-scoped material tied
    to it, with on-hand and shortage) so the single-operator kiosk can read the
    deduction straight off the running job, and ``operation_quantity_scrapped``
    (the OPERATION's scrap total) -- distinct from ``quantity_scrapped``, which
    is this time ENTRY's session scrap and would under-state a prediction that
    scales on ``complete + scrapped`` across sessions.

    WRITTEN JOB GUIDANCE (2026-08-14). Each job also carries the five
    ``_job_guidance_fields`` keys -- ``work_order_notes``,
    ``work_order_special_instructions``, ``operation_description``,
    ``operation_setup_instructions``, ``operation_run_instructions`` -- so the
    running-job screen keeps showing the job's written instructions AFTER clock-in.
    A note that vanished the moment an operator started work would be useless, and
    the running-job hero is the screen they actually read for the next two hours.
    Each is the stored text verbatim or ``None``; whitespace-only normalizes to
    ``None`` so the client never has to decide whether ``""`` is a note.

    Unlike the work-center queue, this endpoint is NOT reachable by a station
    principal: it depends on ``get_current_user``, so the caller is always
    identified -- a desk session, or the crew station's five-minute badge-minted
    ``scope="kiosk"`` operator token. Tenancy is the ``TimeEntry.company_id``
    filter below and there is no ``require_role``, so that filter is the only
    tenancy gate on this read; it is load-bearing now that work-order free text
    rides the payload.

    DISPATCH NOTICES (``dispatch_notices``, Dispatch v2). The newest dispatch notice
    (12-hour window) for each work center where the CALLER holds an open LABOR entry
    (setup / run / rework / inspection -- never break or downtime), newest first, in
    the ``schemas.dispatch.DispatchNotice`` shape. The work center is the operation's
    CURRENT one, so a job the planner moved follows the operator's open entry. This
    is the poll every operator screen already makes (the operator kiosk, the crew
    station's badge session, ShopFloor and ShopFloorSimple), which is what lets "the
    planner changed what runs next at your machine" reach the person clocked in
    there. ``[]`` when nothing changed or nobody is clocked in. One indexed query.

    CHANGED -- VERIFY (D19). Each job carries ``part_id`` (the work order's part; null on a
    part-less laser job) and ``engineering_changes``: the unverified engineering changes on
    what the operation builds, label + title only, from one batched read
    (``services/part_change_floor_view.py``). ``[]`` when none.

    SHORT COUNT (owner ruling 1). Each job carries ``upstream_quantity_short`` /
    ``quantity_good_ceiling`` / ``quantity_unaccounted`` for its operation (one batched read
    for all running jobs), so the kiosk's finish prefill is the server's figure.

    CLOCK PROMPTS (Labor AI spec 5.1). ``clock_prompts`` lists the reminders about the
    CALLER's own open labor clocks, most urgent first (``schemas.clock_prompt.ClockPrompt``:
    ``open_on_closed_work`` / ``superseded_same_machine`` / ``past_shift_end`` /
    ``longer_than_usual``), plus ``not_clocked_in`` on a desk screen (``surface``) for an
    operator with labor in the last 14 days, no open clock and a shift running now. ``[]``
    when there is nothing to say or the company turned operator prompts off. Each job also
    carries ``single_job_work_center`` (its work center runs one job at a time, so the floor
    can offer "clock out first"). Built by ``services/clock_prompt_service.py`` from the same
    assessment Labor Review uses, in prompt mode: three queries per poll with a warm
    60-second company cache (one more for ``not_clocked_in``). Pure read. Answering a prompt
    is ``POST /shop-floor/clock-prompts/{time_entry_id}/answer``.
    """
    # Eager-load operation, work_order, and work_order.part in a single
    # query so we don't issue 2*N extra SELECTs iterating active entries.
    active_entries = (
        db.query(TimeEntry)
        .options(
            joinedload(TimeEntry.operation),
            # The running job's nest parts lines (``_laser_nest_payload``), one batched read.
            joinedload(TimeEntry.operation)
            .selectinload(WorkOrderOperation.laser_nest)
            .selectinload(LaserNest.parts)
            .joinedload(LaserNestPart.part),
            joinedload(TimeEntry.work_center),
            joinedload(TimeEntry.work_order).joinedload(WorkOrder.part),
        )
        .filter(
            and_(
                TimeEntry.user_id == current_user.id,
                TimeEntry.clock_out.is_(None),
                # Invariant 1. This read now carries the work order's free text
                # (see _job_guidance_fields), so it is scoped to the ACTIVE company
                # rather than trusting that a user's own open entries can only ever
                # belong to one tenant -- the same scoping the material-tie read
                # below already applies, and the same company a platform admin's
                # context switch resolves to.
                TimeEntry.company_id == company_id,
            )
        )
        .all()
    )

    prompt_surface = clock_prompt_service.surface_for(current_user, surface)

    if not active_entries:
        # server_time rides the empty payload too -- the kiosk clock keeps its
        # skew correction between jobs (same pattern as work-center-queue).
        return {
            "active_jobs": [],
            "active_job": None,
            "server_time": to_utc_iso(datetime.utcnow()),
            # Not clocked in anywhere -> no machine of "yours" to notify about.
            "dispatch_notices": [],
            # Only ``not_clocked_in`` can apply here (desk screens; see the docstring).
            "clock_prompts": clock_prompt_service.prompts_for_user(
                db, company_id, current_user, [], surface=prompt_surface
            ),
        }

    # The company's single-job work centers, from the clock-prompt cache (no query while warm).
    single_job_wcs = clock_prompt_service.company_context(db, company_id).single_job

    # Material ties for the jobs this operator is clocked into, in ONE batched
    # read (an operator can hold several open entries). Company-scoped to the
    # ACTIVE company, so an entry on another tenant's operation simply yields no
    # ties rather than leaking one. Pure read -- nothing here consumes.
    material_ties = tie_views_for_operations(
        db,
        company_id=company_id,
        operation_ids=[entry.operation_id for entry in active_entries if entry.operation_id is not None],
    )
    # Short-count accounting (owner ruling 1) for every running job in ONE tenant-scoped
    # read; each operation's work order is already in the session (joinedload above).
    accounting = upstream_figures_by_operation(
        db, company_id, [entry.operation for entry in active_entries if entry.operation is not None]
    )
    # D19 "changed -- verify" for every running job in ONE tenant-scoped read. Pure read.
    change_flags = unverified_changes_for_operations(
        db, company_id=company_id, operations=[entry.operation for entry in active_entries]
    )
    batch_status = batch_status_for_work_orders(
        db,
        company_id,
        [entry.work_order_id for entry in active_entries if entry.work_order_id is not None],
    )
    attach_operation_nest_units(
        db, company_id, [entry.operation for entry in active_entries if entry.operation is not None]
    )

    jobs = []
    for entry in active_entries:
        operation = entry.operation
        work_order = entry.work_order

        jobs.append(
            {
                "time_entry_id": entry.id,
                "clock_in": to_utc_iso(entry.clock_in),
                "entry_type": entry.entry_type,
                "work_order_id": entry.work_order_id,
                "operation_id": entry.operation_id,
                "work_center_id": entry.work_center_id,
                "work_order_number": work_order.work_order_number if work_order else None,
                # 083. Twin of the key _kiosk_job_row sets -- the identity keys are
                # duplicated between these two payloads (only _job_guidance_fields is
                # shared), so this MUST be kept in step with it or the running-job hero
                # is the one screen that cannot name the unit on the bench.
                "unit_number": work_order.unit_number if work_order else None,
                # The work order's part id (null on a part-less laser job), so the running-job
                # screen can name the part a change belongs to without a second lookup.
                "part_id": work_order.part_id if work_order else None,
                "part_number": work_order.part.part_number if work_order and work_order.part else None,
                "part_name": work_order.part.name if work_order and work_order.part else None,
                # Kiosk viewer/running panel: the part's revision letter (REV chip).
                "part_revision": work_order.part.revision if work_order and work_order.part else None,
                "operation_name": operation.name if operation else None,
                "operation_number": operation.operation_number if operation else None,
                "work_center_name": entry.work_center.name if entry.work_center else None,
                "quantity_ordered": operation_target_quantity(operation, work_order),
                "work_order_quantity_ordered": (
                    float(work_order.quantity_ordered) if work_order and work_order.quantity_ordered else 0
                ),
                "component_quantity": (
                    float(operation.component_quantity) if operation and operation.component_quantity else None
                ),
                "quantity_complete": (
                    float(operation.quantity_complete) if operation and operation.quantity_complete else 0
                ),
                # OPERATION-level scrap total, alongside quantity_complete above.
                #
                # A DISTINCT key from "quantity_scrapped" below on purpose: that
                # one is THIS TIME ENTRY's session scrap, and the two are only
                # equal on a single-session operation. The material prediction
                # scales on (complete + scrapped) at the OPERATION level -- a
                # scrapped run still ate its sheet -- so reading the session
                # figure would under-state the deduction on any job worked
                # across two shifts. Additive: the existing key is untouched.
                "operation_quantity_scrapped": (float(operation.quantity_scrapped or 0) if operation else 0.0),
                # Owner ruling 1: received / ceiling / still-unaccounted for the RUNNING job
                # (see _short_count_fields), so the finish modal prefills honestly.
                **_short_count_fields(
                    operation, work_order, accounting.get(operation.id) if operation is not None else None
                ),
                # Kiosk session tiles (AVG PER PC): THIS entry's own session counts,
                # distinct from the operation totals above.
                "quantity_produced": float(entry.quantity_produced or 0),
                "quantity_scrapped": float(entry.quantity_scrapped or 0),
                # G5-A: surface approval state on the active-job list serializer (these
                # are open entries so typically null, but kept uniform with TimeEntryResponse).
                "approved": to_utc_iso(entry.approved) if entry.approved else None,
                "approved_by": entry.approved_by,
                "laser_nest": _laser_nest_payload(operation, current_user) if operation else None,
                # Open, operation-scoped material ties for THIS job. [] when
                # untied -- the running panel renders nothing for those.
                "material_ties": _material_ties_payload(material_ties.get(entry.operation_id)),
                # D19 "changed -- verify": the running job's unverified engineering changes,
                # label + title only (owner Q4). [] when none.
                "engineering_changes": flags_payload(change_flags.get(entry.operation_id)),
                # Kiosk telemetry tiles: most recent production report, next routing
                # step ("ROUTES TO"), and the blocker downtime clock for this op.
                "last_report": _last_report_payload(operation),
                "next_operation": _next_operation_payload(db, operation, company_id),
                "downtime_minutes": (_operation_downtime_minutes(db, operation.id, company_id) if operation else 0.0),
                # Written guidance for the RUNNING job -- the same five keys, from
                # the same builder, as the queue/held rows carry, so the kiosk
                # renders the job card and the running panel off one contract.
                # Costs no query: TimeEntry.operation and TimeEntry.work_order are
                # both joinedload-ed above and every field is a plain column.
                **_job_guidance_fields(work_order, operation),
                "batch": batch_status.get(entry.work_order_id) if entry.work_order_id is not None else None,
                # Labor AI 5.1: this job's work center runs one job at a time.
                "single_job_work_center": clock_prompt_service.is_single_job_entry(entry, single_job_wcs),
            }
        )

    # Dispatch notices for the machines this caller is clocked in at (LABOR entries
    # only; the machine is the operation's CURRENT work center). Costs no query to
    # resolve -- TimeEntry.operation is joinedload-ed above -- and one indexed probe
    # for the notices themselves.
    labor_work_center_ids = sorted(
        {
            entry.operation.work_center_id
            for entry in active_entries
            if entry.entry_type in LABOR_ENTRY_TYPES
            and entry.operation is not None
            and entry.operation.work_center_id is not None
        }
    )
    dispatch_notices = (
        dispatch_service.notices_newest_first(
            dispatch_service.latest_dispatch_notices(db, company_id, labor_work_center_ids)
        )
        if labor_work_center_ids
        else []
    )

    return {
        "active_jobs": jobs,
        "active_job": jobs[0] if jobs else None,
        # Timer skew correction: the kiosk cycle timer/clock run on corrected
        # server time, not the tablet's (same contract as work-center-queue).
        "server_time": to_utc_iso(datetime.utcnow()),
        # Newest dispatch notice per clocked-in machine (see the docstring).
        "dispatch_notices": dispatch_notices,
        # Labor AI 5.1: reminders about the caller's own open clocks (see the docstring).
        # Computed last, after every other read, so a reminder can never cost the job list.
        "clock_prompts": clock_prompt_service.prompts_for_user(
            db, company_id, current_user, active_entries, surface=prompt_surface
        ),
    }


@router.get("/operations/{operation_id}/documents")
def get_operation_documents(
    operation_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Kiosk doc-viewer discovery read: what is viewable for this operation.

    Pure read (no state change, no audit): the controlled part drawing (newest
    approved/released DRAWING Document for the WO's part that the caller may open),
    the operation's laser nest reference PDF (null ``document_id`` / ``file_name``
    when the caller may not open it), the nest material, and the part's critical
    SPC characteristics. A drawing above the caller's access level
    (``restricted`` / ``export_controlled``) is skipped, never named: the newest
    one the caller may open is shown instead, or none. Lives under /shop-floor so a badge-minted kiosk-scoped
    token passes the path fence; any authenticated user may call it (mirrors
    the laser-nest inline preview stance). Bytes are served separately by
    GET /shop-floor/documents/{document_id}/inline.

    ``changes`` is ``{"drawing": [...], "nest": [...]}``: the unverified engineering
    changes on what this operation builds (the "changed -- verify" chip, D19), each
    ``{entry_id, label, title, scope, target, version, find_number,
    component_part_number, recorded_on}`` -- never the
    description. Both lists are empty when nothing is unverified.
    """
    operation = (
        db.query(WorkOrderOperation)
        .options(
            joinedload(WorkOrderOperation.work_order).joinedload(WorkOrder.part),
            joinedload(WorkOrderOperation.laser_nest).joinedload(LaserNest.document),
            joinedload(WorkOrderOperation.laser_nest).selectinload(LaserNest.parts).joinedload(LaserNestPart.part),
        )
        .filter(
            WorkOrderOperation.id == operation_id,
            WorkOrderOperation.company_id == company_id,
        )
        .first()
    )
    if not operation:
        raise HTTPException(status_code=404, detail="Operation not found")

    work_order = operation.work_order
    part = work_order.part if work_order else None
    part_payload = (
        {
            "id": part.id,
            "part_number": part.part_number,
            "name": part.name,
            "revision": part.revision,
        }
        if part
        else None
    )

    # Controlled drawing: newest approved/released DRAWING for the part that the caller may
    # open. released_at DESC NULLS LAST, portably (is_(None).asc() = non-null first,
    # same trick as the dispatch run_order sort), then id DESC. A drawing that a later
    # revision supersedes is never picked: when the current revision is above the
    # caller's access level, the pick must not fall back to the revision it replaced.
    drawing_payload = None
    if part is not None:
        successor = aliased(Document)
        superseded = (
            db.query(successor.id)
            .filter(successor.company_id == company_id, successor.previous_revision_id == Document.id)
            .exists()
        )
        drawing = (
            tenant_query(db, Document, company_id)
            .filter(
                Document.part_id == part.id,
                Document.document_type == DocumentType.DRAWING,
                Document.status.in_(("approved", "released")),
                visible_documents_clause(current_user, company_id),
                ~superseded,
            )
            .order_by(Document.released_at.is_(None).asc(), Document.released_at.desc(), Document.id.desc())
            .first()
        )
        if drawing is not None:
            drawing_payload = {
                "document_id": drawing.id,
                "revision": drawing.revision,
                "title": drawing.title,
                "status": drawing.status,
                "released_at": to_utc_iso(drawing.released_at),
                "file_name": drawing.file_name,
            }

    # Nest tab: soft-delete-guarded, same helper _laser_nest_payload uses.
    nest = active_laser_nest(operation)
    nest_document_visible = bool(nest and nest.document_id) and can_view_document(current_user, nest.document)
    nest_payload = (
        {
            "laser_nest_id": nest.id,
            "nest_name": nest.nest_name,
            "cnc_number": nest.cnc_number,
            "revision": nest.revision or "A",
            "document_id": nest.document_id if nest_document_visible else None,
            "file_name": nest.document.file_name if nest_document_visible else None,
        }
        if nest
        else None
    )

    # CRITICAL DIMS rail: the part's critical SPC characteristics. Prefer rows
    # scoped to THIS routing operation or unscoped (operation_number NULL); when
    # none match, fall back to every critical row rather than hiding them.
    # SPCCharacteristic.operation_number is an Integer while the routing op
    # number is a string ("OP10"/"10") -- compare on the digits.
    critical_dims: list[dict] = []
    if part is not None:
        op_number_digits = "".join(ch for ch in str(operation.operation_number or "") if ch.isdigit())
        op_number_int = int(op_number_digits) if op_number_digits else None
        rows = (
            tenant_query(db, SPCCharacteristic, company_id)
            .filter(
                SPCCharacteristic.part_id == part.id,
                SPCCharacteristic.is_critical == True,  # noqa: E712
                SPCCharacteristic.is_active == True,  # noqa: E712
            )
            .order_by(SPCCharacteristic.id)
            .all()
        )
        preferred = [row for row in rows if row.operation_number is None or row.operation_number == op_number_int]
        critical_dims = [
            {
                "id": row.id,
                "name": row.name,
                "nominal": row.specification_nominal,
                "usl": row.specification_usl,
                "lsl": row.specification_lsl,
                "unit_of_measure": row.unit_of_measure,
            }
            for row in (preferred or rows)
        ]

    # D19 "changed -- verify", split per viewer tab (a nest change on the nest tab, every
    # other change on the drawing tab). One tenant-scoped read; label + title only.
    change_flags = unverified_changes_for_operations(db, company_id=company_id, operations=[operation])

    return {
        "part": part_payload,
        "drawing": drawing_payload,
        "nest": nest_payload,
        "material": nest.material if nest else None,
        "critical_dims": critical_dims,
        "changes": split_by_target(change_flags.get(operation.id)),
    }


@router.get("/documents/{document_id}/inline")
def get_shop_floor_document_inline(
    document_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Serve a kiosk-viewable document PDF INLINE -- the single shop-floor
    byte-serving route (the kiosk token path fence blocks /laser-nests and
    /documents, so the viewer fetches bytes here).

    Guard: the document must belong to the active company AND be either a
    controlled part drawing (DRAWING type, approved/released status, linked to
    a part) or the reference PDF of a live (non-deleted) laser nest in the
    same tenant. Nest reference PDFs are stored as released DRAWINGs with no
    part_id, so they are servable ONLY through the live-nest branch -- a
    soft-deleted nest's PDF stops serving, and a draft/obsolete part drawing
    never serves at the point of use. Any miss is a 404 -- never a 403 -- so
    the route leaks no existence information about other documents. Read-only,
    any authenticated user, no role gate: operators must preview the shop
    drawing (the documented laser-nest inline stance). Serving mirrors
    laser_nests.py: S3 stream or local FileResponse, forced inline
    application/pdf.

    Access level first: a document the caller may not open (``restricted`` needs Admin,
    Manager, Quality or Supervisor; ``export_controlled`` needs the caller's own export
    authorization) is the same 404, before the drawing / nest checks.
    """
    document = visible_document_or_404(db, company_id, current_user, document_id)

    is_controlled_part_drawing = (
        document.document_type == DocumentType.DRAWING
        and document.status in ("approved", "released")
        and document.part_id is not None
    )
    if not is_controlled_part_drawing:
        nest_reference = (
            tenant_query(db, LaserNest, company_id)
            .filter(
                LaserNest.document_id == document.id,
                LaserNest.is_deleted == False,  # noqa: E712
            )
            .first()
        )
        if nest_reference is None:
            # 404 (not 403): a non-kiosk-viewable document must be indistinguishable
            # from a nonexistent one.
            raise HTTPException(status_code=404, detail="Document not found")

    # Header-safe filename: drop quotes/control chars and anything outside
    # printable ASCII (a stored name must never be able to break or forge the
    # header). ASCII-only on purpose: latin-1 high bytes (e.g. 0xF8 "ø") are
    # encodable by starlette but arrive as invalid UTF-8 at any client that
    # decodes header bytes as UTF-8 -- RFC 9110 field values want ASCII.
    raw_filename = document.file_name or f"document-{document.id}.pdf"
    filename = "".join(c for c in raw_filename if c.isprintable() and c not in '"\\' and ord(c) < 127)
    inline_disposition = f'inline; filename="{filename or f"document-{document.id}.pdf"}"'

    if is_s3_ref(document.file_path):
        if not ref_exists(document.file_path):
            raise HTTPException(status_code=404, detail="File not found")
        return StreamingResponse(
            open_ref_stream(document.file_path),
            media_type="application/pdf",
            headers={"Content-Disposition": inline_disposition},
        )

    if not document.file_path or not os.path.exists(document.file_path):
        raise HTTPException(status_code=404, detail="File not found")

    return FileResponse(
        document.file_path,
        media_type="application/pdf",
        headers={"Content-Disposition": inline_disposition},
    )


@router.post("/clock-in", response_model=TimeEntryResponse)
def clock_in(
    clock_in_data: ClockIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Clock in to a work order operation (starts it when it is PENDING / READY).

    Refusal order, every one before any write (no TimeEntry, no status flip, no audit
    row): already clocked in to it (400), unknown operation (404), operation not on that
    work order (400), wrong work center (400), work order missing or soft-deleted (404),
    then the WORK-ORDER status gate -- **409** when the work order is a draft ("release
    first": release_work_order), on hold (lift it with work_orders_resume_work_order --
    resuming or clearing an OPERATION's hold does not), or complete / closed / cancelled --
    then operation not startable (400, including an operation-level hold) and earlier
    operations incomplete (400). A paper back-entry (``source='backfill'``) is refused
    exactly like a live clock-in: there is no exemption.
    """
    # Prevent duplicate clock-ins for the same operation (A0.4: shared gate helper --
    # the scanner resolve-action endpoint consults the same predicate).
    existing = get_open_time_entry(db, current_user.id, clock_in_data.operation_id)

    if existing:
        raise HTTPException(status_code=400, detail="You are already clocked in to this operation.")

    # Row-locked before the predecessor gate below is read, so a concurrent routing change
    # (skip / unskip / add / resequence) and this clock-in serialize (lock_operation_for_start).
    lock_operation_for_start(db, clock_in_data.operation_id, company_id)

    # Verify work order and operation (scoped to the active company so a guessed
    # foreign operation_id cannot drive another tenant's operation/WO IN_PROGRESS)
    operation = (
        db.query(WorkOrderOperation)
        .options(joinedload(WorkOrderOperation.work_order).joinedload(WorkOrder.part))
        .filter(
            WorkOrderOperation.id == clock_in_data.operation_id,
            WorkOrderOperation.company_id == company_id,
        )
        .first()
    )

    if not operation:
        raise HTTPException(status_code=404, detail="Operation not found")

    if operation.work_order_id != clock_in_data.work_order_id:
        raise HTTPException(status_code=400, detail="Operation does not belong to this work order")

    if operation.work_center_id != clock_in_data.work_center_id:
        # Shared constant so the scanner resolver's blocker text can never drift.
        raise HTTPException(status_code=400, detail=MSG_WRONG_WORK_CENTER)

    # Resolved BEFORE the operation-status rung so the work-order gate below can run
    # ahead of it. A soft-deleted work order is gone (invariant 3): its operations must
    # not take labor.
    work_order = operation.work_order
    if not work_order or work_order.is_deleted:
        raise HTTPException(status_code=404, detail="Work order not found")

    # Owner ruling 2026-11-05: no labor on a job that is not released, or that a
    # supervisor has put on hold -- and none on a finished job either (clock-in had no
    # terminal rung before). THE shared helper, so the scanner, the read payloads' chip
    # and both start verbs say exactly this. 409, never 400: the crew station reads a
    # clock-in 400 as "already clocked in". No back-entry exemption -- the server accepts
    # the backfill channel from any caller.
    start_blocked_reason = work_order_start_blocker(work_order)
    if start_blocked_reason:
        raise HTTPException(status_code=409, detail=start_blocked_reason)

    if operation.status not in CLOCK_IN_ALLOWED_STATUSES:
        raise HTTPException(status_code=400, detail="Operation is not ready to start")

    # Prevent out-of-sequence starts
    if operation_blocked_by_predecessors(db, operation):
        raise HTTPException(status_code=400, detail="Previous operations must be completed first")

    # A0.1 adoption-telemetry channel for this labor write, with the kiosk-token
    # forcing + import guard applied centrally. Resolved before any mutation so a
    # disallowed 'import' 422s without touching the operation/WO.
    recorded_source = _resolve_labor_source(current_user, clock_in_data.source)

    # Wave 2 #1: Optional hard qualification & calibration interlocks (default OFF).
    # Evaluated BEFORE mutating operation/WO/TimeEntry so blocked starts leave zero dirty rows.
    enforce_start_interlocks_if_enabled(
        db,
        company_id=company_id,
        user=current_user,
        operation=operation,
        work_center_id=operation.work_center_id,
        audit=audit,
        source="clock_in",
    )

    # Update operation status
    if operation.status in [OperationStatus.PENDING, OperationStatus.READY]:
        operation.status = OperationStatus.IN_PROGRESS
        if not operation.actual_start:
            operation.actual_start = datetime.utcnow()
        operation.started_by = current_user.id

    # Update work order status
    if work_order.status == WorkOrderStatus.RELEASED:
        work_order.status = WorkOrderStatus.IN_PROGRESS
        work_order.actual_start = datetime.utcnow()

    # Create time entry (stamp immutable raw_clock_in alongside effective clock_in)
    punch_now = datetime.utcnow()
    time_entry = TimeEntry(
        user_id=current_user.id,
        work_order_id=clock_in_data.work_order_id,
        operation_id=clock_in_data.operation_id,
        work_center_id=clock_in_data.work_center_id,
        entry_type=clock_in_data.entry_type,
        clock_in=punch_now,
        raw_clock_in=punch_now,
        notes=clock_in_data.notes,
        # A0.1 adoption telemetry: resolved channel (client value, kiosk-forced for a
        # kiosk token, or NULL -- never guessed).
        source=recorded_source,
        company_id=company_id,
    )

    db.add(time_entry)

    # G5-B: warn-and-record operator-qualification gate. The operation/WC/predecessor
    # validation passed and the TimeEntry is in this unit of work; evaluate the
    # (read-only, tenant-scoped) skill + certification gates and, for each unsatisfied
    # one, leave a tamper-evident audit row + a warning OperationalEvent that commit
    # ATOMICALLY with this clock-in below. NEVER blocks the clock-in.
    qualification_exceptions = evaluate_and_record_operator_qualification(
        db,
        company_id=company_id,
        user=current_user,
        operation=operation,
        work_center_id=operation.work_center_id,
        audit=audit,
        source="clock_in",
    )

    OperationalEventService(db).emit_best_effort(
        company_id=company_id,
        event_type="labor_clock_in",
        source_module="shop_floor",
        entity_type="time_entry",
        work_order_id=work_order.id,
        operation_id=operation.id,
        user_id=current_user.id,
        severity="info",
        event_payload={
            "work_order_number": work_order.work_order_number,
            "operation_name": operation.name,
            "work_center_id": operation.work_center_id,
            "entry_type": (
                clock_in_data.entry_type.value
                if hasattr(clock_in_data.entry_type, "value")
                else clock_in_data.entry_type
            ),
            # A0.1 adoption telemetry: resolved channel (None = not reported).
            "source": recorded_source,
        },
    )
    # AS9100D traceability: a paper back-entry (source=backfill) is a manual,
    # after-the-fact labor record, so put it on the tamper-evident audit chain like
    # any other state change (a live clock-in is self-evidenced by the labor_clock_in
    # OperationalEvent above; a back-fill needs an explicit who/when audit row). The
    # flush assigns time_entry.id for the audit row, and both commit ATOMICALLY with
    # the clock-in inside the existing try so a duplicate-open-entry IntegrityError is
    # still translated to the 400 below and the audit row rolls back with it.
    try:
        if recorded_source == TimeEntrySource.BACKFILL.value:
            db.flush()
            audit.log_create(
                resource_type="time_entry",
                resource_id=time_entry.id,
                resource_identifier=f"WO {work_order.work_order_number} / OP {operation.operation_number}",
                description=(
                    f"Back-filled labor clock-in on operation {operation.operation_number} "
                    f"of work order {work_order.work_order_number} (source=backfill)"
                ),
                extra_data={"source": TimeEntrySource.BACKFILL.value},
            )
        db.commit()
    except IntegrityError as exc:
        # The pre-check above handles the common case, but a concurrent clock-in
        # for the same (user, operation) can slip past it under READ COMMITTED.
        # The partial unique index uq_open_time_entry rejects the duplicate open
        # row at the DB; translate ONLY that violation to the same 400 the
        # pre-check returns. Any OTHER integrity failure is a genuinely different
        # bug and must not be masked -- roll back and re-raise it.
        db.rollback()
        if _is_open_time_entry_violation(exc):
            raise HTTPException(status_code=400, detail="You are already clocked in to this operation.") from exc
        raise
    except StaleDataError as exc:
        # A concurrent writer bumped the operation/WO version between read and
        # commit (version_id_col mismatch). Surface a clean 409, not a 500.
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="This operation was modified concurrently. Refresh and retry.",
        ) from exc
    db.refresh(time_entry)

    safe_broadcast(
        broadcast_shop_floor_update,
        clock_in_data.work_center_id,
        {
            "event": "clock_in",
            "work_order_id": clock_in_data.work_order_id,
            "operation_id": clock_in_data.operation_id,
            "user_id": current_user.id,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_work_order_update,
        work_order.id,
        {
            "event": "clock_in",
            "operation_id": clock_in_data.operation_id,
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "clock_in",
            "work_order_id": work_order.id,
            "operation_id": clock_in_data.operation_id,
        },
        company_id=company_id,
    )

    # G5-B: surface any unsatisfied qualification gate on the response (set AFTER the
    # refresh so it survives -- it is a transient, non-column attribute the
    # TimeEntryResponse schema reads; defaults to empty list otherwise). Warn-only.
    time_entry.qualification_exceptions = [exc.as_dict() for exc in qualification_exceptions]

    return time_entry


@router.post("/clock-out/{time_entry_id}", response_model=TimeEntryResponse)
def clock_out(
    time_entry_id: int,
    clock_out_data: ClockOut,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Clock out from a work order operation, adding the pieces made and any scrap (scrap needs
    scrap_reason or scrap_reason_code_id). A clock-out whose good count reaches every unit that
    can reach the operation (the order, less any short declared upstream) COMPLETES it: the
    result's operation_status is then 'complete'. Good above that is refused 400, and pieces on
    an operation already complete 409. A standing API token may not report scrap or write a
    scrap reason (403); its zero-scrap clock-out works as before.

    Refused before any lock, write or audit row, in order: not found **404**; already clocked
    out **400**; a quantity that is not a finite number **400** ``Quantity must be a valid
    number`` (for everyone -- NaN used to commit and then 500); a negative quantity **400**;
    then, for a standing API token only, scrap **403** (owner decision 2026-11-07: a scrap count
    is quality evidence someone has to have seen) and a ``scrap_reason`` /
    ``scrap_reason_code_id`` that would change the one on its time entry **403** (the same text;
    re-categorizing scrap is the same judgment -- this PR's extension of that decision). A
    crew-station badge is a person and passes both.
    """
    time_entry = (
        db.query(TimeEntry)
        .filter(
            and_(
                TimeEntry.id == time_entry_id,
                TimeEntry.user_id == current_user.id,
                TimeEntry.company_id == company_id,
            )
        )
        .first()
    )

    if not time_entry:
        raise HTTPException(status_code=404, detail="Time entry not found")

    if time_entry.clock_out:
        if time_entry.clock_out_source == "labor_ai":
            # Labor AI closed this forgotten clock: say so, and say what to do next.
            raise HTTPException(
                status_code=400, detail=labor_review_service.labor_ai_closed_detail(db, company_id, time_entry)
            )
        raise HTTPException(status_code=400, detail="Already clocked out")

    if not time_entry.clock_in:
        # Defensive: every row should have clock_in because the insert
        # happens at clock-in time, but don't 500 if a bad row slipped in.
        raise HTTPException(status_code=500, detail="Time entry is missing clock_in")

    # NaN / infinity pass every ``< 0`` / ``> 0`` comparison below unseen (and the schema's
    # scrap-reason rule with them), so a non-finite clock-out used to close the entry, commit
    # NaN into the labor record and then 500 serializing it. Refused for everyone, like
    # /production, the floor close and force-complete.
    if not (math.isfinite(clock_out_data.quantity_produced) and math.isfinite(clock_out_data.quantity_scrapped)):
        raise HTTPException(status_code=400, detail="Quantity must be a valid number")
    if clock_out_data.quantity_produced < 0 or clock_out_data.quantity_scrapped < 0:
        raise HTTPException(status_code=400, detail="Quantities cannot be negative")

    # Owner decision 2026-11-07: a standing API token may not declare scrap. A clock-out
    # carrying scrap raises the entry's (and the operation's) recorded scrap, so it is
    # refused here, before any lock, write or audit row. A zero-scrap clock-out by a token
    # is unchanged, and a crew-station badge token is a person (``api_token_declares_scrap``).
    if api_token_declares_scrap(current_user, clock_out_data.quantity_scrapped):
        raise HTTPException(status_code=403, detail=API_TOKEN_SCRAP)
    # Nor may it re-label the scrap on its time entry: the clock-out writes a sent reason or
    # code onto the entry even with zero scrap, and that entry can carry scrap the same user
    # reported earlier as a person. Judged on what the write below would store (a falsy
    # reason / omitted code keeps the stored one), before the code is resolved.
    if api_token_changes_scrap_reason(
        current_user,
        (clock_out_data.scrap_reason or time_entry.scrap_reason, time_entry.scrap_reason),
        (
            (
                clock_out_data.scrap_reason_code_id
                if clock_out_data.scrap_reason_code_id is not None
                else time_entry.scrap_reason_code_id
            ),
            time_entry.scrap_reason_code_id,
        ),
    ):
        raise HTTPException(status_code=403, detail=API_TOKEN_SCRAP)

    # A0.1 adoption-telemetry channel for this write (kiosk-token forcing + import
    # guard). Resolved before any mutation so a disallowed 'import' 422s untouched.
    recorded_source = _resolve_labor_source(current_user, clock_out_data.source)

    # Lean Phase 1: resolve the structured scrap reason code BEFORE any mutation so
    # an invalid id (404 unknown/cross-tenant, 422 inactive) leaves no half-updated
    # row. None passes through untouched.
    scrap_code = resolve_scrap_reason_code_or_http(db, company_id, clock_out_data.scrap_reason_code_id)

    # Look up related work order / operation BEFORE mutating the time entry
    # so we can return a clean 404 instead of leaving a half-updated row
    # in the session if the referenced work order was deleted.
    #
    # SFI-1: lock the operation row (and, when present, the parent work order)
    # with SELECT ... FOR UPDATE before the over-completion read-modify-write so
    # two concurrent completers serialize instead of losing updates / both
    # flipping the WO to COMPLETE. Consistent lock order across every completion
    # path: OPERATION first, then WORK ORDER. The lock re-fetch stays scoped to
    # the active company and re-reads the freshest committed row.
    operation = None
    if time_entry.operation_id is not None:
        operation = (
            db.query(WorkOrderOperation)
            .filter(
                WorkOrderOperation.id == time_entry.operation_id,
                WorkOrderOperation.company_id == company_id,
            )
            .with_for_update()
            .first()
        )
        if not operation:
            raise HTTPException(
                status_code=404,
                detail="Operation for this time entry no longer exists",
            )

    work_order = (
        db.query(WorkOrder)
        .options(selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.laser_nest))
        .filter(
            WorkOrder.id == time_entry.work_order_id,
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
        )
        .with_for_update()
        .first()
    )
    if not work_order:
        raise HTTPException(
            status_code=404,
            detail="Work order for this time entry no longer exists",
        )

    # G6-A: an operator can be clocked into a WO that gets CANCELLED/CLOSED/COMPLETE
    # mid-operation. We must NEVER trap their open TimeEntry, so clock_out ALWAYS
    # closes the entry (the durable, auditable labor record). But when the parent WO
    # is terminal we MUST NOT drive its operations toward completion or accrue cost
    # onto a finished/cancelled job, so every production-rollup + completion side
    # effect below is gated on `not wo_is_terminal`. A plain 409 here would be wrong:
    # it would strand the open time entry forever.
    wo_is_terminal = work_order.status in TERMINAL_WO_STATUSES

    # Owner ruling 1 / SF4: the operation is ALREADY COMPLETE (the office or a crew lead
    # closed it while this operator was still clocked in). A clock-out then is LABOR ONLY:
    # the entry closes and its hours roll up, but no quantity rolls up and nothing is
    # re-finalized -- no second COMPLETE row, no consumption, no completion effects. A
    # clock-out carrying pieces is refused BEFORE any mutation (the entry stays open, the
    # operator retries with 0): a completed operation's counts are its completion record,
    # and booking more onto it would change what the close declared after the fact.
    operation_already_complete = (
        operation is not None and not wo_is_terminal and operation.status == OperationStatus.COMPLETE
    )
    if operation_already_complete and (
        float(clock_out_data.quantity_produced or 0) > 0 or float(clock_out_data.quantity_scrapped or 0) > 0
    ):
        raise HTTPException(status_code=409, detail=completed_operation_clock_out_message(operation))

    if operation is not None and not wo_is_terminal and not operation_already_complete:
        # Re-evaluate the over-completion guard against the freshly locked row so
        # a concurrent producer's committed quantity is seen here. Skipped for a
        # terminal WO -- we don't roll the produced qty up onto it anyway, and the
        # operator must still be allowed to close out regardless of quantity.
        # Owner ruling 1: the cap is the operation's CEILING -- its target less units an
        # upstream close in its chain declared short (equal to the target otherwise).
        #
        # Only a clock-out that ADDS good is judged: a 0-piece clock-out always closes the
        # entry (G6-A -- an open TimeEntry is never trapped), even when the stored count is
        # already above the cap from some other write; that count is corrected at the desk.
        guard_acct = operation_accounting(work_order, operation)
        additional_good_qty = float(clock_out_data.quantity_produced or 0)
        proposed_good = float(operation.quantity_complete or 0) + additional_good_qty
        if additional_good_qty > 0 and proposed_good > guard_acct.ceiling + QTY_EPSILON:
            if guard_acct.ceiling < guard_acct.target - QTY_EPSILON:
                raise HTTPException(
                    status_code=400, detail=ceiling_exceeded_message(operation, proposed_good, guard_acct)
                )
            raise HTTPException(status_code=400, detail="Quantity produced exceeds quantity ordered")

    # Update time entry
    close_now = datetime.utcnow()
    time_entry.clock_out = close_now
    if time_entry.raw_clock_out is None:
        time_entry.raw_clock_out = close_now
    time_entry.clock_out_source = "operator"  # TimeEntryClockOutSource.OPERATOR (provenance)
    time_entry.duration_hours = (time_entry.clock_out - time_entry.clock_in).total_seconds() / 3600
    time_entry.quantity_produced = float(time_entry.quantity_produced or 0) + float(
        clock_out_data.quantity_produced or 0
    )
    time_entry.quantity_scrapped = float(time_entry.quantity_scrapped or 0) + float(
        clock_out_data.quantity_scrapped or 0
    )
    # A0.3: only overwrite when the clock-out actually carries a reason -- the kiosk
    # COMPLETE flow clocks out with zero scrap and no reason, which must not null a
    # reason recorded by an in-shift /production report.
    if clock_out_data.scrap_reason:
        time_entry.scrap_reason = clock_out_data.scrap_reason
    # Lean Phase 1: same never-clear semantics for the structured code -- persisted
    # whenever the clock-out carries one, never nulled by a code-less clock-out.
    if scrap_code is not None:
        time_entry.scrap_reason_code_id = scrap_code.id
    time_entry.notes = clock_out_data.notes or time_entry.notes
    # A0.1 adoption telemetry: record the clock-out channel when this write carries one
    # (a kiosk-scoped token always resolves to KIOSK); omitted on a normal session ->
    # keep whatever channel clock-in recorded (NULL stays NULL, never guessed).
    if recorded_source:
        time_entry.source = recorded_source

    # G6-A: terminal WO -> close the labor entry (above) but never roll its hours /
    # produced / scrapped quantities up onto the operation. The TimeEntry remains the
    # durable labor record; we simply don't drive a finished/cancelled job's op state.
    if operation and not wo_is_terminal:
        if time_entry.entry_type == TimeEntryType.SETUP:
            operation.actual_setup_hours += time_entry.duration_hours
        else:
            operation.actual_run_hours += time_entry.duration_hours

    # Quantities roll up only onto an operation that is still open (an already-COMPLETE
    # operation takes this clock-out's hours above and nothing else -- see the 409 above).
    if operation and not wo_is_terminal and not operation_already_complete:
        # clock_out is an ADDITIVE verb: the operation total grows by the produced
        # delta. The stored result is floored at durable TimeEntry evidence and
        # capped at the operation target so additive and absolute writes converge
        # on the same invariant (DUP-3 / SFI-5). The over-completion guard above
        # already rejected a delta that would exceed target.
        additive_complete = float(operation.quantity_complete or 0) + float(clock_out_data.quantity_produced or 0)
        operation.quantity_complete = floor_operation_quantity_at_evidence(
            db, operation, additive_complete, operation_target_quantity(operation, work_order)
        )
        operation.quantity_scrapped = float(operation.quantity_scrapped or 0) + float(
            clock_out_data.quantity_scrapped or 0
        )
        # Lean Phase 1: categorize the operation's scrap when THIS write carries both
        # scrap and a code (a code-less write never clears a recorded one).
        if scrap_code is not None and float(clock_out_data.quantity_scrapped or 0) > 0:
            operation.scrap_reason_code_id = scrap_code.id
        # Lean Phase 1 (FPY): a REWORK entry booking produced quantity is re-processed
        # work -- track it on the operation so FPY/RTY can subtract it from first-pass.
        if time_entry.entry_type == TimeEntryType.REWORK and float(clock_out_data.quantity_produced or 0) > 0:
            operation.quantity_reworked = float(operation.quantity_reworked or 0) + float(
                clock_out_data.quantity_produced or 0
            )
        # Kiosk telemetry (LAST REPORT tile): a quantity-carrying clock-out IS a
        # production report -- stamp it as the operation's most recent one so the
        # tile survives the session close. Deltas from THIS write, not totals.
        # Inside the non-terminal branch on purpose: a terminal WO's operations
        # are never mutated (G6-A above).
        closing_good = float(clock_out_data.quantity_produced or 0)
        closing_scrap = float(clock_out_data.quantity_scrapped or 0)
        if closing_good > 0 or closing_scrap > 0:
            operation.last_reported_at = datetime.utcnow()
            operation.last_reported_good = closing_good
            operation.last_reported_scrapped = closing_scrap
        sync_laser_nest_from_operation(operation)

    # G6-A: never accrue cost/hours onto a terminal WO.
    if not wo_is_terminal:
        work_order.actual_hours += time_entry.duration_hours
    else:
        logger.warning(
            "clock_out closed time entry %s against terminal WO %s (%s) without rollup: "
            "labor recorded on the TimeEntry only, no op/cost accrual",
            time_entry.id,
            work_order.work_order_number,
            work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
        )
    OperationalEventService(db).emit_best_effort(
        company_id=company_id,
        event_type="labor_clock_out",
        source_module="shop_floor",
        entity_type="time_entry",
        entity_id=time_entry.id,
        work_order_id=work_order.id,
        operation_id=operation.id if operation else None,
        user_id=current_user.id,
        severity="info",
        event_payload={
            "work_order_number": work_order.work_order_number,
            "duration_hours": round(time_entry.duration_hours or 0, 4),
            "quantity_produced": clock_out_data.quantity_produced,
            "quantity_scrapped": clock_out_data.quantity_scrapped,
            "scrap_reason": clock_out_data.scrap_reason,
            "scrap_reason_code_id": scrap_code.id if scrap_code else None,
            # G6-A: flag so AI/realtime consumers know this labor closed against a
            # terminal WO and was deliberately NOT rolled up into op/cost.
            "wo_terminal": wo_is_terminal,
            # A0.1 adoption telemetry: resolved channel (None = not reported).
            "source": recorded_source,
        },
    )

    # Capture pre-mutation statuses so completion transitions can be audited below.
    old_operation_status = operation.status.value if operation and operation.status else None
    old_work_order_status = work_order.status.value if work_order.status else None
    operation_completed = False
    work_order_completed = False
    # PERF-5: tracks whether the scheduling refresh ran (it runs with commit=False,
    # so the WC cache must be invalidated by us after the terminal commit succeeds).
    work_centers_refreshed = False
    # Process-sheet gate (PR 3): set when this clock-out reached the operation target
    # but required steps lack records — surfaced on the response so the kiosk can
    # tell the operator why the op did not complete.
    steps_incomplete: Optional[dict] = None

    # Update statuses if operation complete. The shared finalizer owns the rollup
    # (remaining-ops decision, COMPLETE-vs-release branch, actual_start/actual_end
    # stamping, qty sync, current_operation_id) so this path can never drift from
    # the office / scan twins (DUP-5). The caller still owns the row locks (held),
    # the audit rows below, and the scheduling refresh of the returned WCs.
    #
    # G6-A: SKIP the entire finalize/advance block for a terminal WO. We never drive a
    # finished/cancelled job's operation toward COMPLETE nor lift it to IN_PROGRESS.
    # operation_completed / work_order_completed therefore stay False, so no spurious
    # completion audit row, completion OperationalEvent, FG receipt/backflush/cost
    # rollup, or scheduling refresh fires below for a terminal WO.
    completion_acct = None
    if operation and not wo_is_terminal and not operation_already_complete:
        # Owner ruling 1: a clock-out auto-completes on a full GOOD count of the units that
        # REACHED the operation (``is_full_count``) -- the target, less any short an
        # upstream close declared. Scrap never counts here, so a clock-out never closes a
        # short: that is an explicit Complete by a named person.
        completion_acct = operation_accounting(work_order, operation)
        # Crew-station sign-out never completes the operation. Remaining quantity
        # stays on the job for the next operator to check into. A full good count
        # recorded through /production is what auto-finishes the step.
        crew_station_sign_out = getattr(current_user, "_token_scope", None) == KIOSK_TOKEN_SCOPE
        is_fully_complete = completion_acct.is_full_count and not crew_station_sign_out

        # Process-sheet completion gate (PR 3): reaching target via clock-out must not
        # auto-complete an operation whose required (non-INSTRUCTION) snapshot steps
        # lack live conforming records — the same predicate as the /complete twins.
        # Follows the G6-A never-trap-an-open-TimeEntry precedent: the entry above
        # ALWAYS closed normally with its full quantities (labor truth is separate
        # from completion); the operation simply stays IN_PROGRESS at/near target and
        # the response carries a ``steps_incomplete`` warning so the kiosk can tell
        # the operator. Completion then happens via /complete once records exist
        # (or supersede corrections land).
        if is_fully_complete:
            missing_steps = process_sheet_service.missing_required_steps(db, company_id, operation, work_order)
            if missing_steps:
                steps_incomplete = {"code": "STEPS_INCOMPLETE", "missing": missing_steps}
                is_fully_complete = False

        if is_fully_complete:
            operation.status = OperationStatus.COMPLETE
            operation.actual_end = datetime.utcnow()
            operation.completed_by = current_user.id
            # DUP-2: the clock_out path historically stamped only actual_end /
            # completed_by, leaving actual_start NULL on a one-shot completion. The
            # finalizer would then fall back to now() for the WO actual_start AFTER
            # actual_end was set, yielding a negative cycle time. Stamp the op's
            # actual_start from its earliest TimeEntry clock_in (the entry being
            # clocked out, or any earlier one), falling back to actual_end so the
            # op never carries actual_end without a sane (<=) actual_start.
            if not operation.actual_start:
                earliest_clock_in = (
                    db.query(func.min(TimeEntry.clock_in)).filter(TimeEntry.operation_id == operation.id).scalar()
                )
                operation.actual_start = earliest_clock_in or time_entry.clock_in or operation.actual_end
                if not operation.started_by:
                    operation.started_by = current_user.id
            operation_completed = True

            affected_work_centers = finalize_operation_completion(db, work_order, operation)
            work_order_completed = work_order.status == WorkOrderStatus.COMPLETE

            # Material consumption (incremental): deplete THIS operation's tied material
            # now that it is COMPLETE, rather than waiting for the whole work order --
            # a laser child carries one operation per nest, so nest 1 of 3 must move its
            # sheet when nest 1 closes. Reached only inside `not wo_is_terminal`, so a
            # finished/cancelled job never consumes. No-op (not one write) when the
            # operation carries no tie; the whole-WO reconcile below still self-heals.
            #
            # The flush is load-bearing: the consume engine issues SELECTs while the
            # version-mapped WorkOrder/WorkOrderOperation rows are dirty, and an
            # AUTOFLUSH StaleDataError raised inside its per-allocation savepoint would
            # be swallowed into an ALLOCATION_CONSUMPTION_FAILED row instead of
            # surfacing as this handler's documented 409.
            db.flush()
            apply_operation_completion_inventory_effects(
                db, work_order, operation, user_id=current_user.id, company_id=company_id, audit=audit
            )
            # PERF-5: commit=False joins this scheduling refresh into the handler's
            # single unit of work, so the WO/op state change is committed atomically
            # with the audit rows / cost rollup / quality exceptions written below
            # (the old default commit=True committed the state change mid-handler --
            # a crash before the terminal commit left a completed WO with no audit).
            # commit=False skips the in-service WC cache invalidation, so we do it
            # ourselves after the terminal commit succeeds.
            SchedulingService(db, company_id).update_availability_rates(
                work_center_ids=[wc_id for wc_id in affected_work_centers if wc_id],
                horizon_days=90,
                commit=False,
            )
            work_centers_refreshed = True
        else:
            # Partial production on an unfinished operation: still lift a RELEASED
            # WO to IN_PROGRESS / stamp actual_start and roll partial qty up (DUP-2,
            # RUP-6) without forcing a completion rollup.
            begin_operation_progress(work_order, operation)
            sync_work_order_quantity_complete(work_order, operation, all_operations_complete=False)
        work_order.updated_at = datetime.utcnow()

    # Audit completion transitions on the tamper-evident chain. clock_out is the
    # primary floor completion path; the OperationalEvent above is an AI/realtime
    # signal, not the audit_log hash chain. Logged BEFORE the terminal commit so
    # the audit rows commit atomically with the status change.
    quality_exceptions: list[QualityException] = []
    if operation_completed or work_order_completed:
        db.flush()
        # NOTE: this branch used to construct its own ``AuditService(db, current_user)``,
        # SHADOWING the request-scoped one this handler already injects. Two problems,
        # both fixed by simply using the injected instance: (a) the tied-material
        # consumption above runs BEFORE this point, so the consumption rows and the
        # completion status-change rows would have been written by two different
        # services; and (b) the back-fill audit row further down explicitly documents
        # itself as using "the request-scoped AuditService so the row captures
        # ip_address / user_agent" -- which the shadow silently made false whenever an
        # operation completed on the same call.
        if operation_completed and operation:
            audit.log_status_change(
                resource_type="work_order_operation",
                resource_id=operation.id,
                resource_identifier=operation.operation_number,
                old_status=old_operation_status,
                new_status=OperationStatus.COMPLETE.value,
                description=(
                    f"Completed operation {operation.operation_number} on WO "
                    f"{work_order.work_order_number} via clock-out"
                ),
                # INT3: the accounting the auto-complete was decided on.
                extra_data=accounting_extra_data(completion_acct) if completion_acct is not None else None,
            )
        if work_order_completed:
            audit.log_status_change(
                resource_type="work_order",
                resource_id=work_order.id,
                resource_identifier=work_order.work_order_number,
                old_status=old_work_order_status,
                new_status=WorkOrderStatus.COMPLETE.value,
                description=f"Completed work order {work_order.work_order_number} via clock-out",
            )
        # EVT-2: emit the uniform completion OperationalEvents in-process (before the
        # terminal commit so they land atomically with the status change). The
        # labor_clock_out event above is a labor signal, NOT a completion signal --
        # AI/realtime consumers need operation_completed/work_order_completed too.
        if operation_completed and operation:
            emit_operation_completed_event(
                db,
                company_id=company_id,
                work_order=work_order,
                operation=operation,
                user_id=current_user.id,
                source_module="shop_floor",
                source=recorded_source,
            )
        if work_order_completed:
            emit_work_order_completed_event(
                db,
                company_id=company_id,
                work_order=work_order,
                user_id=current_user.id,
                source_module="shop_floor",
                source=recorded_source,
            )
            # Batch 6 / rank 9 (INV-1/INV-2/INV-3/TRACE-2/TRACE-3): on WO COMPLETE,
            # receive the finished good into inventory (ALWAYS, lot-only, idempotent)
            # and backflush BOM components (ONLY if part.backflush_components). Routed
            # through the same locked unit of work so the inventory writes + their
            # tamper-evident audit rows commit ATOMICALLY with the completion. A
            # backflush shortage is recorded but never fails the completion.
            apply_completion_inventory_effects(
                db, work_order, user_id=current_user.id, company_id=company_id, audit=audit
            )
            # Batch 7 / rank 10 (COST-1/COST-2/COST-4/COST-5): OPT-IN labor hour +
            # actual-cost + JobCost rollup, atomic with this clock-out completion. No-op
            # + pre-Batch-7 behavior when the flag is OFF. (The single-entry hour rollup
            # for the entry being clocked out is applied above, flag-independent, as it
            # always was; this evidence-sourced rollup reconciles the full WO totals.)
            apply_completion_cost_rollup(db, work_order, company_id=company_id, user_id=current_user.id, audit=audit)
        # Batch 4 / rank 7 (QG-1/3, BLK-2): warn-and-record. Completion has already
        # mutated state and is about to commit -- evaluate the (read-only, locked-row)
        # quality gates and, for each unsatisfied one, leave a tamper-evident audit
        # row + a warning OperationalEvent that commit ATOMICALLY with this clock-out.
        # Never blocks the completion. Runs against the already-loaded/locked op + WO.
        if operation:
            quality_exceptions = evaluate_and_record_completion_quality_exceptions(
                db,
                company_id=company_id,
                work_order=work_order,
                operation=operation,
                audit=audit,
                user=current_user,
                source="clock_out",
            )
        # Batch 7 data-quality signal (no_labor_recorded): fires REGARDLESS of the
        # cost-rollup flag when the WO completes with any zero-labor operation. Same
        # quality_exceptions channel; warn-only.
        if work_order_completed:
            quality_exceptions = quality_exceptions + evaluate_and_record_labor_data_quality(
                db,
                company_id=company_id,
                work_order=work_order,
                audit=audit,
                user=current_user,
                source="clock_out",
            )
        # G1 ADVANCE: when THIS WO (a laser child) just completed, surface a signal on
        # its parent iff every laser child is now terminal. Signal-only -- we do NOT
        # auto-complete the parent (parent/child WOs are not operation-coupled). The
        # advance fires only when ALL children are terminal, which becomes true exactly
        # once (when the last child flips); completion handlers are idempotent and
        # reconcile won't re-flip a terminal child, so this records at most once.
        if work_order_completed:
            parent = find_parent_to_advance(db, work_order, company_id)
            if parent is not None:
                record_parent_children_complete(
                    db,
                    parent_work_order=parent,
                    child_work_order=work_order,
                    company_id=company_id,
                    user_id=current_user.id,
                    audit=audit,
                    source="completion",
                )

    # AS9100D traceability: a paper back-entry clock-out (source=backfill) is a manual,
    # after-the-fact labor record -- audit it on the tamper-evident chain, atomic with
    # this commit, via the request-scoped AuditService so the row captures ip_address /
    # user_agent (matching the clock-in backfill path). (The labor_clock_out
    # OperationalEvent above is an AI/realtime signal, not the audit hash chain; any
    # completion status change is audited separately.)
    if recorded_source == TimeEntrySource.BACKFILL.value:
        audit.log(
            action="UPDATE",
            resource_type="time_entry",
            resource_id=time_entry.id,
            resource_identifier=(
                f"WO {work_order.work_order_number} / OP {operation.operation_number if operation else '-'}"
            ),
            description=f"Back-filled labor clock-out on work order {work_order.work_order_number} (source=backfill)",
            extra_data={"source": TimeEntrySource.BACKFILL.value},
        )

    # Captured BEFORE the commit (which expires the row) so the response costs no reload.
    operation_status_after = (
        (operation.status.value if hasattr(operation.status, "value") else operation.status)
        if operation is not None and operation.status is not None
        else None
    )

    try:
        db.commit()
    except StaleDataError as exc:
        # A concurrent completer committed a newer version of the operation/WO
        # between our locked read and this commit (version_id_col mismatch).
        # Surface a clean 409 instead of a 500.
        db.rollback()
        # Labor AI may have closed this very clock in the meantime: tell the operator that.
        raced = (
            db.query(TimeEntry)
            .filter(TimeEntry.id == time_entry_id, TimeEntry.company_id == company_id)
            .populate_existing()
            .first()
        )
        if raced is not None and raced.clock_out_source == "labor_ai":
            raise HTTPException(
                status_code=409, detail=labor_review_service.labor_ai_closed_detail(db, company_id, raced)
            ) from exc
        raise HTTPException(
            status_code=409,
            detail="This operation was modified concurrently. Refresh and retry the clock-out.",
        ) from exc
    db.refresh(time_entry)

    # PERF-5: the scheduling refresh ran with commit=False (joined to this handler's
    # unit of work), so it skipped the in-service WC cache invalidation -- do it here,
    # after the terminal commit succeeded, so the cache reflects the freed capacity.
    if work_centers_refreshed:
        invalidate_work_centers_cache()

    if operation and operation.work_center_id:
        safe_broadcast(
            broadcast_shop_floor_update,
            operation.work_center_id,
            {
                "event": "clock_out",
                "work_order_id": time_entry.work_order_id,
                "operation_id": operation.id,
                "user_id": current_user.id,
            },
            company_id=company_id,
        )
    safe_broadcast(
        broadcast_work_order_update,
        work_order.id,
        {
            "event": "clock_out",
            "operation_id": operation.id if operation else None,
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "clock_out",
            "work_order_id": work_order.id,
            "operation_id": operation.id if operation else None,
        },
        company_id=company_id,
    )

    # EVT-3: on WO COMPLETE, enqueue the outbound notification + webhook dispatch
    # (tenant-scoped, in the ARQ worker). Enqueued AFTER the commit so we never fire
    # signals for a completion that rolled back, and best-effort so a Redis/enqueue
    # failure can't fail an already-committed completion.
    if work_order_completed:
        enqueue_work_order_completion_signals(work_order_id=work_order.id, company_id=company_id, status="COMPLETE")

    # Surface the warn-and-record quality exceptions on the response (QG-4 / schema).
    # Attached AFTER db.refresh(time_entry) so the ORM refresh can't clobber it; the
    # TimeEntryResponse schema reads this attribute (default empty list otherwise).
    time_entry.quality_exceptions = [exc.as_dict() for exc in quality_exceptions]
    # Process-sheet gate (PR 3): tell the kiosk WHY the op did not auto-complete
    # (same transient-attribute channel as quality_exceptions; null when N/A).
    time_entry.steps_incomplete = steps_incomplete
    # Owner ruling 1: the operation's status after this write ("complete" when this
    # clock-out completed it), so a client knows whether a separate close is needed.
    time_entry.operation_status = operation_status_after

    return time_entry


# Roles allowed to approve/unapprove shop-floor labor (G5-A). Admin + manager +
# supervisor + quality -- matches the documented approver set used elsewhere (the
# shop-floor inspection sign-off and the Quality/ECO approvals all grant MANAGER), so a
# Manager isn't anomalously locked out of labor sign-off. Reads stay broad; only the
# approve/unapprove writes gate. All four names verified in app/models/user.py UserRole.
_TIME_ENTRY_APPROVAL_ROLES = [UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR, UserRole.QUALITY]


def _set_time_entry_approval(
    time_entry_id: int,
    *,
    approve: bool,
    db: Session,
    current_user: User,
    company_id: int,
    audit: AuditService,
    expected_version: Optional[int] = None,
) -> TimeEntry:
    """Shared approve/unapprove body (G5-A): a person's door onto THE approval writer
    (``labor_review_service.apply_time_entry_approval``), which Labor AI shares."""
    return labor_review_service.apply_time_entry_approval(
        db,
        company_id,
        labor_review_service.LaborActor.person(current_user),
        audit,
        time_entry_id,
        approve=approve,
        expected_version=expected_version,
    )


def _refuse_labor_judgment_credential(current_user: User) -> None:
    """Approve, unapprove and set-clock-out are a person's judgment, made at the desk.

    A standing API token is refused 403 (any role, any scope), and so is a badge-minted
    kiosk token (the path fence in ``deps.get_current_user`` refuses it first; this is the
    second layer, so the rule does not rest on a path string alone).
    """
    if is_api_token_credential(current_user):
        raise HTTPException(status_code=403, detail=LABOR_JUDGMENT_API_TOKEN_DETAIL)
    _refuse_kiosk_badge(current_user)
    # Backstop: the shared "a person signed in as themselves" rule, so a credential scope
    # added there later is refused here too even if the two texts above do not name it.
    if not is_interactive_person(current_user):
        raise HTTPException(status_code=403, detail=LABOR_JUDGMENT_API_TOKEN_DETAIL)


def _refuse_kiosk_badge(current_user: User) -> None:
    if getattr(current_user, "_token_scope", None) == KIOSK_TOKEN_SCOPE:
        raise HTTPException(status_code=403, detail=LABOR_REVIEW_KIOSK_DETAIL)


@router.post("/clock-prompts/{time_entry_id}/answer", response_model=ClockPromptAnswerResponse)
def answer_clock_prompt(
    time_entry_id: int,
    body: ClockPromptAnswer,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Answer a clock prompt on your OWN open job clock: ``still_working`` or ``stopped``.

    The operator's own answer to the reminder on their screen (Labor AI spec 5.2). It records
    WHEN they answered and never sets a clock-out time, so nobody can backdate through it.
    ``still_working`` quiets the prompts for the company's still-working hold
    (``prompts_resume_at``) and keeps Labor AI from closing the clock meanwhile; ``stopped``
    tells Labor AI the operator already left, so a supervisor or Labor AI sets the time.

    Any role; a crew-station badge may answer (the path sits outside the kiosk-denied
    ``/shop-floor/time-entries`` subtree). Refused before any write: an API token **403**
    (only the operator can give the answer); not your entry in the active company **404**;
    a closed clock **409**; a break or downtime clock **409**. The same answer again within
    five minutes changes nothing. A concurrent change is retried once, then **409**. Writes
    a ``time_entry_clock_prompt_answer`` audit row and bumps the entry's version; for
    ``stopped`` that row is required evidence (**503**, nothing saved, when it cannot be
    written), for ``still_working`` it is best-effort.
    """
    with required_audit(db, clock_prompt_service.STOPPED_ANSWER_AUDIT_DETAIL):
        return clock_prompt_service.answer_clock_prompt(db, company_id, current_user, audit, time_entry_id, body.answer)


@router.get("/time-entries", response_model=LaborReviewListResponse)
def list_time_entries(
    start_date: Optional[date] = Query(None, description="First production day (inclusive)."),
    end_date: Optional[date] = Query(None, description="Last production day (inclusive)."),
    user_id: Optional[int] = Query(None, description="Only this employee's entries."),
    work_center_id: Optional[int] = Query(None),
    work_order_id: Optional[int] = Query(None),
    status: Optional[Literal["open", "closed"]] = Query(None, description="open = still clocked in."),
    approved: Optional[bool] = Query(None),
    flag: Optional[LaborReviewFlag] = Query(None, description="Only entries carrying this review flag."),
    flagged_only: bool = Query(
        False,
        description="Only entries carrying at least one review flag other than overlap (an overlap alone is routine).",
    ),
    view: Optional[LaborReviewView] = Query(
        None,
        description=(
            "all (default) / needs_you (Labor AI's effective verdict needs_review) / ready (effective"
            " auto_approvable). With no dates, needs_you reads the last 14 production days plus every"
            " open entry, and ready the last 14 production days."
        ),
    ),
    ai_verdict: Optional[LaborAiVerdictLiteral] = Query(None, description="Only this effective Labor AI verdict."),
    labor_ai: Optional[LaborAiActivityFilter] = Query(
        None, description="closed = Labor AI closed the clock; approved = Labor AI approved the entry."
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(LABOR_REVIEW_ROLES)),
    company_id: int = Depends(get_current_company_id),
):
    """List time entries for Labor Review, newest clock-in first, with review flags.

    Entries are attributed to PRODUCTION days by the company's production calendar (an entry
    belongs to the shift it overlaps most). No dates reads the last 7 production days, or,
    with ``status=open``, every entry still clocked in whenever it started; a range is at most
    62 production days (422 above it, or when reversed). Flags: ``open_past_shift_end`` (still
    clocked in after the shift it started in ended), ``long_entry`` (over 12 hours),
    ``overlap`` (the same person has another labor entry at the same time), ``open_on_closed_work``
    (still clocked in on a completed operation or a finished work order), ``long_zero_pieces``
    (a run or rework entry of 4 hours or more that booked no pieces and no scrap) and
    ``backfill`` (a paper back-entry or import). Each unapproved row also carries Labor AI's read
    (``labor_ai``: verdict, reasons, explanation, a suggested clock-out with its evidence), and
    the response counts the effective verdicts before any narrowing (``ai_counts``); both are
    null / empty when Labor AI is switched off. Admin, Manager, Supervisor and Quality.
    Read-only: writes nothing.
    """
    _refuse_kiosk_badge(current_user)
    return labor_review_service.list_time_entries(
        db,
        company_id,
        current_user,
        start_date=start_date,
        end_date=end_date,
        user_id=user_id,
        work_center_id=work_center_id,
        work_order_id=work_order_id,
        status=status,
        approved=approved,
        flag=flag,
        flagged_only=flagged_only,
        page=page,
        page_size=page_size,
        view=view,
        ai_verdict=ai_verdict,
        labor_ai=labor_ai,
    )


@router.post("/time-entries/{time_entry_id}/set-clock-out", response_model=SetClockOutResponse)
def set_time_entry_clock_out(
    time_entry_id: int,
    payload: SetClockOutRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(SET_CLOCK_OUT_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Set another person's clock-out on an unapproved time entry, with a reason (hours only).

    Closes an entry left clocked in, or corrects a closed one, at the time the person actually
    stopped. It never changes pieces, scrap or reasons. Admin, Manager and Supervisor, signed in
    to the app as themselves: an API token and a kiosk badge are refused 403. Refused, before
    anything is written: 404 not found; 403 the caller's own entry; 409 an approved entry
    (clear its approval first); 409 a stale ``version``; 422 a clock-out at or before the
    clock-in, or in the future. The operation's and work order's stored hours move by the
    change in this entry's hours when they came from time entries, and are left alone when
    they did not (``hours.applied`` / ``hours.skipped_reason`` say which); an existing job
    cost's labor lines are regenerated. The audit row (old and new clock-out, duration,
    hours, the reason) is required: 503 and nothing saved when it cannot be written. Not an
    MCP tool.
    """
    _refuse_labor_judgment_credential(current_user)
    return labor_review_service.set_clock_out(db, company_id, current_user, audit, time_entry_id, payload)


@router.post("/time-entries/{time_entry_id}/approve", response_model=TimeEntryResponse)
def approve_time_entry(
    time_entry_id: int,
    payload: Optional[TimeEntryApprovalRequest] = Body(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_TIME_ENTRY_APPROVAL_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Approve a shop-floor TimeEntry (G5-A).

    Sets ``approved`` (now) + ``approved_by`` (the approver). Role-gated to
    ADMIN / MANAGER / SUPERVISOR / QUALITY; forbids self-approval; tenant-scoped; respects the
    optimistic-lock ``version`` column; audited. Approval is what the opt-in
    ``REQUIRE_APPROVED_LABOR_FOR_COST`` flag keys on for the labor-cost legs. An entry still
    clocked in is refused 409 (close the clock first). An optional body ``{"version": n}``
    refuses 409 when the entry changed since the approver read it. A standing API token and a kiosk badge
    are refused 403: approval is a person's judgment. Not an MCP tool.
    """
    _refuse_labor_judgment_credential(current_user)
    return _set_time_entry_approval(
        time_entry_id,
        approve=True,
        db=db,
        current_user=current_user,
        company_id=company_id,
        audit=audit,
        expected_version=payload.version if payload is not None else None,
    )


@router.post("/time-entries/{time_entry_id}/unapprove", response_model=TimeEntryResponse)
def unapprove_time_entry(
    time_entry_id: int,
    payload: Optional[TimeEntryApprovalRequest] = Body(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_TIME_ENTRY_APPROVAL_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Clear approval on a shop-floor TimeEntry (G5-A).

    Clears ``approved`` + ``approved_by``. Same role gate / self-approval ban /
    tenant scope / optimistic-lock handling / audit and credential refusals as approve. An
    entry still clocked in may be unapproved (an approval made before that was refused).
    Unapproving records that a person revoked it, so Labor AI never approves that entry again.
    """
    _refuse_labor_judgment_credential(current_user)
    return _set_time_entry_approval(
        time_entry_id,
        approve=False,
        db=db,
        current_user=current_user,
        company_id=company_id,
        audit=audit,
        expected_version=payload.version if payload is not None else None,
    )


BULK_APPROVE_RETRY_DETAIL = "Another change to this entry was saved at the same moment; nothing was changed. Retry."
BULK_APPROVE_DB_ERROR_DETAIL = "This entry could not be approved; nothing was changed. Retry."


@router.post("/time-entries/bulk-approve", response_model=BulkApproveResponse)
def bulk_approve_time_entries(
    payload: BulkApproveRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_TIME_ENTRY_APPROVAL_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Approve up to 200 time entries at once, each at the version the approver saw.

    Each item is a separate approval in its own transaction, through the same writer and the
    same refusals as ``POST /time-entries/{id}/approve``: one refused item (403 the caller's own
    entry, 404 not found, 409 a stale ``version`` or an entry still clocked in) never stops the
    others, and neither does a database error on one item (refused **409** on a lost lock race,
    else **503**; that item changed nothing). Always 200: ``results`` says, per item,
    ``approved`` / ``already_approved`` / ``refused`` with the refusal's status code and text. 1 to 200 items with unique ids (422
    otherwise). Admin, Manager, Supervisor and Quality, signed in to the app as themselves: a
    standing API token and a kiosk badge are refused 403 (approval is a person's judgment). One
    audit row per approved item. Not an MCP tool.
    """
    _refuse_labor_judgment_credential(current_user)
    results: List[BulkApproveResult] = []
    approved_count = 0
    refused_count = 0
    for item in payload.items:
        try:
            already = (
                db.query(TimeEntry.approved)
                .filter(TimeEntry.id == item.id, TimeEntry.company_id == company_id)
                .scalar()
                is not None
            )
            entry = _set_time_entry_approval(
                item.id,
                approve=True,
                db=db,
                current_user=current_user,
                company_id=company_id,
                audit=audit,
                expected_version=item.version,
            )
            results.append(
                BulkApproveResult(
                    id=item.id,
                    outcome="already_approved" if already else "approved",
                    status_code=200,
                    entry=TimeEntryResponse.model_validate(entry).model_dump(mode="json"),
                )
            )
            if not already:
                approved_count += 1
        except HTTPException as exc:
            db.rollback()
            refused_count += 1
            results.append(
                BulkApproveResult(
                    id=item.id,
                    outcome="refused",
                    status_code=exc.status_code,
                    detail=exc.detail if isinstance(exc.detail, str) else str(exc.detail),
                )
            )
        except SQLAlchemyError as exc:
            # A database error on one item (a lost lock race, an aborted commit) must not lose the
            # per-item results of the ones already committed: that item is refused, the rest go on.
            reset_session_after_failure(db, f"bulk approve of time entry {item.id}")
            refused_count += 1
            lost_race = is_lost_lock_race(exc)
            results.append(
                BulkApproveResult(
                    id=item.id,
                    outcome="refused",
                    status_code=409 if lost_race else 503,
                    detail=BULK_APPROVE_RETRY_DETAIL if lost_race else BULK_APPROVE_DB_ERROR_DETAIL,
                )
            )
    return BulkApproveResponse(results=results, approved=approved_count, refused=refused_count)


@router.get("/work-center-queue/{work_center_id}")
def get_work_center_queue(
    work_center_id: int,
    db: Session = Depends(get_db),
    principal: KioskReadPrincipal = Depends(get_kiosk_or_user),
):
    """Get operations queued at a work center, with the live crew roster per item.

    Auth accepts EITHER a normal user access token OR a crew-station kiosk
    token (``get_kiosk_or_user``). A station principal may only read ITS OWN
    work center's queue (403 otherwise); users read any queue in their company,
    as before. Each queued item carries a ``roster`` of the open (labor)
    TimeEntries on that operation so the crew kiosk can render per-person
    timers; ``server_time`` lets the client correct clock skew.

    Each item also carries ``material_ties``: the open, operation-scoped material
    tied to that work, with on-hand and shortage, so the kiosk can state what
    leaves inventory when the WORK ORDER completes (never per run). It rides this
    payload rather than the tie API because the latter sits outside the kiosk path
    fence -- the same precedent as ``scrap_reason_codes`` below. ``[]`` on an
    untied operation.

    DISCLOSURE: a station principal is an unattended, PIN-unlocked terminal with
    no operator identity, and ``material_ties`` adds material part numbers and
    ON-HAND STOCK to what it can read. The read is scoped to the tied parts of
    THIS work center's queued operations -- it is not an inventory browser -- but
    it is a genuine (small) widening of the station's disclosure surface.

    The tie read itself writes nothing (unlike ``_laser_nest_payload``, which
    still syncs nest counters here): a poll is not an actor, has no intent and
    records no reason, so it must never move stock.

    CHANGED -- VERIFY (D19). Every job card -- ``queue`` and ``held`` -- carries
    ``engineering_changes``: the unverified engineering changes on what the
    operation builds, from ONE batched read (``services/part_change_floor_view.py``).
    Label + title only, never the description: owner Q4 lets that one short line
    reach a station principal. ``[]`` when nothing is unverified.

    WRITTEN JOB GUIDANCE (2026-08-14). Every job card -- ``queue`` and ``held``
    alike -- carries the five ``_job_guidance_fields`` keys:
    ``work_order_notes``, ``work_order_special_instructions``,
    ``operation_description``, ``operation_setup_instructions``,
    ``operation_run_instructions``. Each is the stored text VERBATIM or ``None``
    (whitespace-only normalizes to ``None``; the text is deliberately not
    stripped, because leading indentation is layout in a numbered work
    instruction). They cost no extra query -- the work order is already
    eager-loaded here, and ``tests/api/test_kiosk_operation_guidance.py`` holds
    mutation-verified per-row cost guards on both this list and ``held``.

    DISCLOSURE (guidance) -- A RECORDED OWNER EXCEPTION, NOT AN OVERSIGHT. This
    endpoint accepts a crew station's shared-PIN token, so these five fields
    render on an unattended, PIN-unlocked tablet with no operator identity. That
    is the POINT of the feature: the reported bug was a "Unit #" typed into a work
    order's Notes that the welder at the crew station could not see, and sending
    the guidance only to a badged session would have left it unfixed. It does NOT
    reopen the blocker rule below -- ``_hold_blocker_payload`` still withholds a
    hold blocker's ``note``/``title`` from a station, because operator-authored
    mid-incident text is a different category from office-authored planning text,
    and a test asserts both halves on the same response. The cost, plainly: these
    fields are unconstrained free text, so a note containing a customer name or a
    dollar figure reaches the station, and the mitigation today is convention
    about what goes in Notes rather than enforcement. A per-station display flag
    on the wallboard's ``show_customer_names`` pattern was considered and
    deliberately deferred -- gate the keys inside ``_job_guidance_fields`` if the
    shop ever needs a station that shows less. See docs/API.md and docs/KIOSK.md.

    HELD WORK (``held``, plus ``held_truncated``). ON_HOLD operations at this
    work center, on a SEPARATE list from ``queue``. An accidental hold used to
    make an operation vanish from every screen an operator can see -- the kiosk
    can place a hold but has no resume, so recovery needed a desk. This closes
    that one-way door WITHOUT making held work queued work:
    ``dispatch_service.QUEUE_OPERATION_STATUSES`` is untouched, so a hold still
    means stop for capacity, run-order ranking, ``display_positions`` and the
    wallboard. Each held row is a normal job card plus ``startable: false`` and a
    ``hold`` block (the still-open blocker's category/severity/note, and who
    placed the hold and when -- see ``services/operation_hold_view.py``).

    Resume stays ``PUT /shop-floor/operations/{id}/resume``; no new endpoint. A
    badge-minted ``scope="kiosk"`` operator token already reaches it -- that path
    is inside the ``/api/v1/shop-floor`` fence prefix and on none of the deny
    lists (``deps.KIOSK_TOKEN_DENIED_PREFIXES`` and the approval/run-order
    suffix rules) -- and the endpoint carries no ``require_role``, so an OPERATOR
    may resume. Resuming does NOT resolve the blocker; the response returns any
    still-open ones so the UI can warn (BLK-4).

    DISCLOSURE (``held``): a station principal is an unattended, PIN-unlocked
    terminal with no operator identity and no idle logout, so anything the board
    renders is readable by whoever walks past. The ``hold`` block therefore
    splits by audience:

    * A STATION gets ``category``, ``severity``, ``status``, the timestamps and
      the operator NAME (first name + last initial -- the same public-screen-safe
      form the ``roster`` on this payload already uses), plus the booleans
      ``has_note`` / ``free_text_withheld``. The blocker's free text
      (``note`` and ``title``) is NOT SENT -- the keys are absent, not blanked,
      because a render-side gate would still put the text on the device.
    * A USER session (the single-operator kiosk, the desktop) is an identified
      caller and gets the full block including ``note`` and ``title``.

    That split follows the rule this system already wrote for unattended shop
    screens in ``wallboard_service`` ("no customer names, no ship-to addresses,
    no dollar figures, no NCR titles/descriptions"), whose own blocked-work rail
    has ``title`` and ``note`` in hand and emits only ``wo_number`` /
    ``category`` / ``age_hours``. See :func:`_hold_blocker_payload`.

    The operator name and the material-tie fields above remain a genuine (small)
    widening of the station's disclosure surface, in the sense that note records.

    CLOCK PROMPTS (roster ``prompt_kind``, Labor AI spec 5.1). Each roster row carries
    ``prompt_kind``: ``past_shift_end``, ``longer_than_usual``, ``superseded_same_machine``
    or null -- a CLOSED vocabulary, never text, so the crew station can put a chip on the
    person's row. DISCLOSURE: a station reads it too. What it adds is that a named
    (First L.) operator's clock looks forgotten, overdue against the learned time, or
    superseded by a later clock-in at this machine -- derived from timestamps the roster
    already shows, with no explanation, expected time, part or operation text. It clears once
    the operator answers the prompt. Computed by ``clock_prompt_service.roster_prompt_kinds``
    (prompt-mode assessment, three queries per poll with open entries and a warm 60-second
    company cache; none without open entries); pure read.

    DISPATCH NOTICE (``dispatch_notice``, Dispatch v2). The newest
    ``dispatch_order_changed`` notice for THIS work center from the last 12 hours, or
    null: who changed the order (``actor_display``), what kind of change, the job that
    was next up before and is next up now, which of this machine's cards moved ahead
    (``moved_up``) and how many notices the window holds (``updates_in_window``) --
    so the kiosk can say "RUN NEXT: ... -- moved up by Jon W." on the poll it already
    makes. Shape: ``schemas.dispatch.DispatchNotice``, exactly those keys.

    DISCLOSURE (``dispatch_notice``): a station principal reads it too. What it adds is
    office-authored work-order / operation identity -- WO number, unit, operation
    number and name, part number -- that this same payload already renders on the
    queue cards, plus the PLANNER's name in the same public-screen-safe "First L."
    form the ``roster`` uses. ``moved_up`` lists operation ids at this work center
    only. No operator-typed free text, no customer name, no quantity or dollar figure.
    The notice is built from its frozen event payload THROUGH the schema, so a key
    added to the payload later cannot reach a station without changing the schema
    (and the test that pins the station's keys). One indexed query per poll
    (``dispatch_service.latest_dispatch_notices``); it writes nothing.

    SHORT COUNT (owner ruling 1). Every ``queue`` and ``held`` row carries
    ``upstream_quantity_short`` / ``quantity_good_ceiling`` / ``quantity_unaccounted`` (see
    ``_short_count_fields``), from ONE tenant-scoped ``upstream_figures_by_operation`` read
    per poll whatever the card count. Quantities only -- nothing a station may not already see.

    Both lists are read-only, and the ``held`` read is bounded
    (``dispatch_service.MAX_HELD_OPERATIONS``, most-recently-held first).
    """
    company_id = principal.company_id
    if principal.kind == "station" and principal.work_center_id != work_center_id:
        # The station is physically bound to one work center (from the DB row,
        # never the client) — it can never read another work center's queue.
        raise HTTPException(status_code=403, detail="Kiosk station may only read its own work center queue")

    # Kiosk top bar (machine identity): the work center itself, tenant-scoped.
    # None (not 404) when the id is unknown/cross-tenant — this read has always
    # answered an unknown work center with an empty queue, and a tenant-scoped
    # miss must not leak that the id exists elsewhere. Deliberately no is_active
    # filter: deactivated work centers keep serving their queued work (PR #143).
    work_center = (
        db.query(WorkCenter).filter(WorkCenter.id == work_center_id, WorkCenter.company_id == company_id).first()
    )

    # Shared with the manager dispatch board (dispatch_service.queued_operations_query)
    # so the operator's tablet and the manager's board can never disagree on WHAT is
    # queued or in WHAT order. The sort leads with run_order (NULLS LAST, portably),
    # then the canonical priority/due_date/sequence fallback, then id -- replacing a
    # bare ORDER BY scheduled_start that was nullable, tiebreak-less and therefore
    # dialect-dependent. run_order is ADVISORY: it sorts the queue, it never gates a
    # start (that stays with operation_action_gates / the predecessor rules).
    queue_load_options = (
        # work_order is load-bearing for MORE than part_number now: _kiosk_job_row
        # reads work_order.notes / .special_instructions for the guidance block.
        # Both shared queries (queued_operations / held_operations) populate it
        # from their own join (contains_eager), so this only reaches THROUGH it to
        # the part -- defaultload, because a second strategy on the work_order path
        # is an InvalidRequestError. Dropping the part leg would turn every row into
        # an extra SELECT.
        defaultload(WorkOrderOperation.work_order).joinedload(WorkOrder.part),
        # Eager-load the nest + its reference PDF so _laser_nest_payload below
        # doesn't issue per-row SELECTs (N+1) for each queued laser operation.
        joinedload(WorkOrderOperation.laser_nest).joinedload(LaserNest.document),
        joinedload(WorkOrderOperation.laser_nest).selectinload(LaserNest.parts).joinedload(LaserNestPart.part),
        # The component part, for the LIVE component_part_number on the job card.
        # Without this every card on every station poll issues its own SELECT.
        joinedload(WorkOrderOperation.component_part),
    )
    operations = dispatch_service.queued_operations(
        db,
        company_id,
        [work_center_id],
        load_options=queue_load_options,
    )

    # HELD work, on its own list. dispatch_service.QUEUE_OPERATION_STATUSES is
    # deliberately NOT widened to include ON_HOLD -- a hold means stop, so held
    # work stays out of capacity, run-order ranking, display_positions and the
    # wallboard's queued_count. This is a separate, bounded read whose only job
    # is that the operator can SEE the job (see held_operations' docstring for
    # the cancelled-nest carve-out).
    held_ops, held_truncated = dispatch_service.held_operations(
        db,
        company_id,
        [work_center_id],
        load_options=queue_load_options,
    )

    # Crew roster: open labor TimeEntries for the queued operations, one bucket
    # per operation (the wallboard open-entry query shape — company-scoped,
    # clock_out IS NULL, labor entry types only so an open BREAK/DOWNTIME row
    # never renders as a crew member). joinedload(User) avoids N+1 name lookups.
    roster_by_operation: dict[int, list[dict]] = defaultdict(list)
    queued_operation_ids = [op.id for op in operations]
    held_operation_ids = [op.id for op in held_ops]
    # One batch across BOTH lists for every per-operation enrichment below, so
    # adding the held list costs no extra round trip at the poll cadence.
    operation_ids = queued_operation_ids + held_operation_ids
    if operation_ids:
        open_entries = (
            db.query(TimeEntry)
            .options(joinedload(TimeEntry.user))
            .filter(
                TimeEntry.company_id == company_id,
                TimeEntry.operation_id.in_(operation_ids),
                TimeEntry.clock_out.is_(None),
                TimeEntry.entry_type.in_(LABOR_ENTRY_TYPES),
            )
            .order_by(TimeEntry.clock_in.asc())
            .all()
        )
        # Labor AI 5.1: each roster row's prompt_kind (closed vocabulary, no text), from the
        # prompt-mode assessment over these open entries. The queued operations, their work
        # orders and this work center are already in the session, so the entries' many-to-one
        # links resolve from the identity map; no open entry -> no query at all.
        roster_prompt_kinds = clock_prompt_service.roster_prompt_kinds(db, company_id, open_entries)
        for entry in open_entries:
            roster_by_operation[entry.operation_id].append(
                {
                    "time_entry_id": entry.id,
                    "user_id": entry.user_id,
                    "operator_name": (
                        operator_display_name(entry.user.first_name, entry.user.last_name) if entry.user else None
                    ),
                    "employee_id": entry.user.employee_id if entry.user else None,
                    "entry_type": entry.entry_type.value if hasattr(entry.entry_type, "value") else entry.entry_type,
                    "clock_in": to_utc_iso(entry.clock_in),
                    "prompt_kind": roster_prompt_kinds.get(entry.id),
                }
            )

    # Steps chip (PR 3): required-process-step counts per queued operation so the
    # kiosk job card can render "Steps 2/6" without an extra round-trip. A step only
    # counts as recorded when its live conforming records cover every WO serial.
    step_counts = process_sheet_service.step_counts_for_operations(db, company_id, list(operations) + list(held_ops))

    # Material ties (PR 2): the sheet/stock tied to each queued operation, so the
    # kiosk job card can state what leaves inventory when the WORK ORDER finishes.
    # ONE batched read for the whole queue -- this endpoint is polled every 10-15s
    # per station, shop-wide, so a per-card query would be that cadence times the
    # card count. Tenant scope is `company_id` above: the STATION'S OWN company
    # from its kiosk_stations row for a station principal, the active company for
    # a user -- never client input, never current_user.company_id. Pure read: it
    # writes nothing and reconciles nothing (consumption is a completion-path
    # verb and must never fire from a poll).
    material_ties = tie_views_for_operations(db, company_id=company_id, operation_ids=operation_ids)

    # Gap-free rank for the RUN chip: stored ranks go sparse as jobs complete or
    # move away, and "RUN 4" on a three-job queue reads as a missing job.
    # Computed over the QUEUED operations only -- a held operation never takes a
    # dispatch rank, so it can never shift the number an operator reads.
    run_positions = dispatch_service.display_positions(operations)

    # Why each held operation is held, batched (two queries for the whole list).
    hold_contexts = operation_hold_view.hold_contexts_for_operations(
        db, company_id=company_id, operation_ids=held_operation_ids
    )

    # Short-count accounting (owner ruling 1) for BOTH lists in ONE tenant-scoped read,
    # whatever the card count -- the work order rides each row already (contains_eager).
    accounting = upstream_figures_by_operation(db, company_id, list(operations) + list(held_ops))
    attach_operation_nest_units(db, company_id, list(operations) + list(held_ops))

    # D19 "changed -- verify" badge for BOTH lists in ONE tenant-scoped read. Pure read:
    # no audit, no reconcile (see part_change_floor_view). The work order, its part and
    # the nest are already eager-loaded by queue_load_options.
    change_flags = unverified_changes_for_operations(
        db, company_id=company_id, operations=list(operations) + list(held_ops)
    )
    batch_status = batch_status_for_work_orders(
        db,
        company_id,
        [op.work_order_id for op in list(operations) + list(held_ops) if op.work_order_id is not None],
    )

    def _step_counts_for(op: WorkOrderOperation) -> dict:
        return step_counts.get(op.id, {"steps_total": 0, "steps_recorded": 0})

    # The person reading, for the nest-PDF access rule; a station tablet has none (standard only).
    viewer = principal.user if principal.kind == "user" else None
    refusal_by_op = floor_refusal_fields_for_operations(
        db,
        list(operations) + list(held_ops),
        company_id=company_id,
        user=viewer,
        work_center_id=work_center_id,
        step_counts=step_counts,
    )
    queue = [
        _kiosk_job_row(
            op,
            viewer=viewer,
            run_order=run_positions.get(op.id),
            roster=roster_by_operation.get(op.id, []),
            step_counts=_step_counts_for(op),
            ties=material_ties.get(op.id),
            acct=accounting.get(op.id),
            changes=change_flags.get(op.id),
            batch=batch_status.get(op.work_order_id),
            refusal=refusal_by_op.get(op.id),
        )
        for op in operations
    ]

    # DISCLOSURE GATE: a station principal is an unattended, PIN-unlocked tablet
    # with no operator identity and no idle logout, so the blocker's free text
    # (note/title) is withheld from it -- see _hold_blocker_payload. An identified
    # user session (single-operator kiosk, desktop) gets the full block.
    include_hold_free_text = principal.kind != "station"
    held = [
        _held_job_row(
            op,
            viewer=viewer,
            roster=roster_by_operation.get(op.id, []),
            step_counts=_step_counts_for(op),
            ties=material_ties.get(op.id),
            hold=hold_contexts.get(op.id, HoldContext()),
            include_hold_free_text=include_hold_free_text,
            acct=accounting.get(op.id),
            changes=change_flags.get(op.id),
            batch=batch_status.get(op.work_order_id),
            refusal=refusal_by_op.get(op.id),
        )
        for op in held_ops
    ]

    # Lean Phase 1 (issue #88): active scrap reason codes ride the queue payload
    # so the crew station's scrap picker works WITHOUT widening any token scope —
    # the station token allows queue reads, workstation selection, and badge minting; the 5-min
    # badge tokens are path-fenced to /shop-floor, so the kiosk cannot call
    # GET /quality/scrap-reason-codes. This is tenant config data on an
    # already-authorized, already-tenant-scoped read (the station's company from
    # the DB row, never the client). One indexed query (company_id + code are
    # indexed; per-tenant code lists are tiny) — no caching needed at the poll
    # cadence. Optional field: old clients simply ignore the extra key.
    scrap_reason_codes = [
        {
            "id": code.id,
            "code": code.code,
            "name": code.name,
            "category": code.category,
            "display_order": code.display_order,
        }
        for code in tenant_query(db, ScrapReasonCode, company_id)
        .filter(ScrapReasonCode.is_active == True)  # noqa: E712
        .order_by(ScrapReasonCode.display_order, ScrapReasonCode.code)
        .all()
    ]

    # Dispatch v2 floor notice: one indexed probe, tenant-scoped to the same company
    # as everything above (the station's own company for a station principal). An
    # unknown / cross-tenant work center has no notice and costs no query.
    dispatch_notice = (
        dispatch_service.latest_dispatch_notices(db, company_id, [work_center_id]).get(work_center_id)
        if work_center is not None
        else None
    )

    return {
        "queue": queue,
        # ON_HOLD operations at this work center, on their OWN list. Additive:
        # `queue` is byte-identical to what it has always carried, so no existing
        # consumer changes behavior, and no client iterating `queue` can render a
        # held operation as a startable job card by accident -- the list boundary
        # is the safety property, not a flag inside the rows.
        "held": held,
        # True when the cap (dispatch_service.MAX_HELD_OPERATIONS) dropped older
        # holds, so the client can say so rather than silently showing a subset.
        "held_truncated": held_truncated,
        # Kiosk top bar: machine identity for the header (code, name, mute
        # description line, status tag). Null when unknown/cross-tenant.
        "work_center": (
            {
                "id": work_center.id,
                "code": work_center.code,
                "name": work_center.name,
                "description": work_center.description,
                "current_status": work_center.current_status,
            }
            if work_center
            else None
        ),
        # Timer skew correction: honest per-person timers are computed against
        # the server clock, not the tablet's.
        "server_time": to_utc_iso(datetime.utcnow()),
        # Station identity for the kiosk header; null for normal user callers.
        "station": (
            {"id": principal.station_id, "label": principal.station_label} if principal.kind == "station" else None
        ),
        # Active scrap reason codes for the crew-station scrap picker (see above).
        "scrap_reason_codes": scrap_reason_codes,
        # The newest dispatch notice for this machine (12 h window) or null -- see
        # the DISPATCH NOTICE / DISCLOSURE paragraphs in the docstring.
        "dispatch_notice": dispatch_notice,
        # Supervisor / manager / quality: unqualified clock-ins on this machine.
        # Operators and station principals get [] — they still see the job chip.
        "qualification_alerts": qualification_alerts_for_viewer(
            refusal_by_op,
            list(operations) + list(held_ops),
            include_details=viewer_sees_qualification_details(viewer),
        ),
    }


# Planner tier: the dispatch board and the run-order rewrite are manager tools,
# gated like the other scheduling/planning verbs (docs/RBAC_PERMISSIONS.md).
# Operators consume the resulting order through the kiosk queue read; they never
# set it.
_DISPATCH_PLANNER_ROLES = [UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR]


@router.get("/dispatch-board", response_model=DispatchBoardResponse)
def get_dispatch_board(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_DISPATCH_PLANNER_ROLES)),
    company_id: int = Depends(get_current_company_id),
):
    """Manager dispatch board: every active work center with its live queue, in one call.

    One column per ACTIVE work center in the company -- including work centers
    with an EMPTY queue, so a manager can drag work onto an idle machine. Each
    column's queue is built by the same shared helper the operator kiosk uses
    (``dispatch_service.queued_operations_query``), so the board and the tablet
    can never disagree on what is queued or in what order.

    The ``run_order`` on each row is the manager's dictated rank at that work
    center (dense 1..N, null = unranked and sorted last). It is ADVISORY: it
    orders and labels the queue and NEVER gates whether an operation can start.
    Do not confuse it with ``sequence``, which is routing precedence within one
    work order and does gate.

    Each row carries ``material_tie`` when the operation has an open,
    OPERATION-scoped material tie -- part, planned/consumed quantity, on-hand and
    shortage, batched once for the whole board. Null on every untied operation:
    the client draws nothing for those. Work-order-scoped ties are deliberately
    excluded (one tie would otherwise fan across every card of that job).

    Read-only: no reconcile, no writes, no audit rows.
    """
    columns, generated_at = dispatch_service.build_dispatch_board(db, company_id)
    return DispatchBoardResponse(work_centers=columns, generated_at=generated_at)


@router.get("/dispatch-board/work-orders", response_model=DispatchWorkOrderBoardResponse)
def get_dispatch_work_order_board(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_DISPATCH_PLANNER_ROLES)),
    company_id: int = Depends(get_current_company_id),
):
    """Work-order-first dispatch board: every live work order as a lane, the plan first.

    The PLAN is the shop-wide order of work orders a planner sets with
    ``PUT /shop-floor/dispatch-board/work-order-order``. Work-order order wins: every
    machine's queue (kiosk, crew station, this board, ``/shop-floor/operations``,
    the scheduling RUN chip) follows it, and inside a planned work order the planner
    orders its operations. ADVISORY: it orders and labels work, it never decides
    what may start.

    ``work_orders`` lists the planned lanes in plan order (``dispatch_position``
    1..N, gap-free) and then every other live work order -- DRAFT included -- by
    priority, promise date (``must_ship_by`` else ``due_date``) and number.
    ``ranked_count`` is where the unplanned section starts. Each lane carries ALL its
    operations (pending, ready, running, held, complete) with the machine, the
    ``RUN n`` position at that machine, whether a predecessor still blocks it (the
    same rule promotion and clock-in use), who is clocked in (``"First L."``), the
    nest and the material tie. ``mode`` is ``routing`` (sequenced: the routing is
    the order, read-only), ``pool`` or ``laser`` (operation order is a dispatch
    preference the planner may set). ``work_centers`` lists the machines for move
    and filter controls; an inactive one appears only while a lane operation still
    sits on it.

    Operations backing a cancelled (soft-deleted) laser nest are left off.

    Read-only: no reconcile, no promotion, no writes, no audit rows, no events. The
    query count is fixed -- it does not grow with work orders or operations.
    """
    return dispatch_plan_service.build_work_order_board(db, company_id)


@router.put("/dispatch-board/work-order-order", response_model=DispatchWorkOrderBoardResponse)
def set_dispatch_work_order_order(
    payload: WorkOrderOrderUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_DISPATCH_PLANNER_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Set the shop-wide work-order PLAN: the order every machine's queue follows.

    ``work_order_ids`` is the FULL desired plan, position 1 first; the listed live
    work orders get dense positions 1..N. Whole-list authority: every other work
    order that was in the plan leaves it (and its operations' within-plan order is
    cleared). An empty list clears the plan. DRAFT work orders may be planned --
    their operations stay pending until Release, which still authorizes production.

    ``expected_work_order_ids`` is the plan exactly as the client last rendered it.
    Work orders that completed, closed, were cancelled or deleted since then are
    ignored on both lists (that is not a conflict); any other difference from the
    live plan is refused **409** ("The dispatch board changed while you were
    editing..."), so two planners can never silently overwrite each other. An id
    that is not a work order of this company is **400**; duplicates are **400**.

    ADVISORY, NOT A GATE. The plan is written with Core UPDATEs, so it does NOT bump
    any work order's ``version`` (no open edit form 409s) and does not move
    ``updated_at``. Audited as ONE ``dispatch_board`` row (old plan -> new plan,
    with every position change listed); a save that changes nothing writes nothing.

    The response is the full work-order board (same shape as the GET), so the client
    can reconcile in one round trip.
    """
    result = dispatch_plan_service.set_work_order_order(
        db,
        company_id,
        current_user,
        audit,
        payload.work_order_ids,
        payload.expected_work_order_ids,
    )
    # Projected BEFORE the commit (commit expires every loaded row); a pure read.
    board = dispatch_plan_service.build_work_order_board(db, company_id)
    db.commit()
    dispatch_service.broadcast_dispatch_changes(company_id, result.changed_work_center_ids)
    return board


@router.put(
    "/dispatch-board/work-orders/{work_order_id}/operation-order",
    response_model=DispatchWorkOrderLane,
)
def set_dispatch_operation_order(
    work_order_id: int,
    payload: OperationOrderUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_DISPATCH_PLANNER_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Order ONE planned work order's ready/in-progress operations at each machine.

    ``operation_ids`` lists every READY / IN_PROGRESS operation of the work order
    exactly once, in the desired order; only the RELATIVE order of operations that
    share a machine matters -- at each machine they become this work order's block
    order. Nothing else moves: other work orders' rows, held operations and
    unplanned work keep their order.

    Refused before any write: **404** for a work order that is not this company's
    or is deleted; **409** when it is closed, when it is on hold ("This work order is
    on hold. Clear the hold before ordering its operations."), when it is a sequenced
    routing ("This work order runs in routing sequence." -- the routing is the order)
    or when it is not in the plan ("Add this work order to the plan first."); **400** for an id
    that is not one of its operations or a list that does not name every queued
    operation once; **409** when ``expected_operation_ids`` (the queued operations
    as the client last rendered the lane) no longer matches -- an operation that
    left the queue since then is ignored on both lists.

    ADVISORY: never gates a start. Core UPDATEs (no ``version`` bump, ``updated_at``
    preserved); one ``work_order`` audit row ("Set dispatch operation order"); a
    save that changes nothing writes nothing. The response is that work order's lane.
    """
    result = dispatch_plan_service.set_operation_order(
        db,
        company_id,
        current_user,
        audit,
        work_order_id,
        payload.operation_ids,
        payload.expected_operation_ids,
    )
    lane = dispatch_plan_service.build_work_order_lane(db, company_id, work_order_id)
    db.commit()
    dispatch_service.broadcast_dispatch_changes(company_id, result.changed_work_center_ids)
    return lane


@router.put("/work-centers/{work_center_id}/run-order", response_model=DispatchBoardColumn)
def set_work_center_run_order(
    work_center_id: int,
    payload: RunOrderUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_DISPATCH_PLANNER_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Rewrite the manual run order of ONE work center's dispatch column.

    The body carries the FULL desired order (``operation_ids``, rank 1 first).
    Every id must be a live queued operation at this work center or the whole
    request is refused with a 400 naming the offending id -- a stale board must
    not silently half-apply. Operations at the work center that are omitted are
    set back to unranked (NULL) so the column ends up exactly as submitted. An
    empty list clears the column. Omitted operations are unranked whatever their
    status -- a rewrite is authoritative for the WHOLE column, so an off-queue
    (e.g. ON_HOLD) row cannot come back later carrying a stale rank.

    WORK-ORDER ORDER WINS. The shop-wide work-order plan
    (``PUT /shop-floor/dispatch-board/work-order-order``) decides which work order's
    operations come first at every machine; this column order only orders
    operations WITHIN a planned work order's block and across the unplanned tail.
    A submitted order that puts an operation of a later-planned (or unplanned) work
    order ahead of an operation of an earlier-planned one is refused **409**, naming
    the first offending pair -- reorder the work orders instead.

    Optional ``expected_operation_ids``: the column's queued operation ids as the
    client last rendered them. When sent, a column that changed since then is
    refused **409** ("The dispatch board changed while you were editing...");
    operations that merely left the queue in between (completed, held, moved) are
    ignored. Omit it for the original last-writer-wins behavior.

    ADVISORY, NOT A GATE: the rank sorts and labels the queue; start eligibility
    is untouched (``operation_action_gates`` and the predecessor rules own that).
    ``run_order`` is per-work-center and cross-work-order; ``sequence`` is
    routing precedence inside one work order and is a different thing entirely.

    The ranks are written with Core UPDATEs, so a reorder does NOT bump the
    operations' optimistic-lock ``version``: a display-only change must never
    409 an operator's concurrent post on a running job.

    Audited as ONE ``log_update`` against the WORK CENTER (old order -> new
    order) rather than N per-operation rows: it is one manager action. The audit
    row is written before the terminal commit so it lands atomically with the
    rank rewrite (invariant 2).

    The response is a FULL board column and the client swaps it in wholesale, so
    it must carry everything the GET board carried -- ``material_tie`` included
    (see the tie map built below), or a reorder would look like it untied the
    shop's material.
    """
    # First: every writer of a machine's queue order serializes on this lock,
    # before any read it compares against.
    dispatch_service.acquire_dispatch_order_lock(db, company_id)
    work_center = dispatch_service.resolve_active_work_center_or_http(db, company_id, work_center_id)
    before = dispatch_service.snapshot_queue_orders(db, company_id, [work_center.id])

    # The StaleDataError handler encloses the SERVICE CALL as well as the commit:
    # the versioned UPDATEs of this transaction are emitted at the service's
    # flush, not at commit, so a handler around db.commit() alone would be dead
    # code and a real race would escape as a 500.
    try:
        old_order, new_order, refreshed = dispatch_service.apply_run_order_or_http(
            db, company_id, work_center, payload.operation_ids, payload.expected_operation_ids
        )

        audit.log_update(
            resource_type="work_center",
            resource_id=work_center.id,
            resource_identifier=work_center.code,
            old_values={"run_order": old_order},
            new_values={"run_order": new_order},
            description=f"Set dispatch run order for work center {work_center.code} ({len(new_order)} ranked)",
        )
        # Floor notice for this machine (best-effort; after the audit row, before
        # the commit, so it lands -- and notifies -- only if the reorder does).
        changed_work_center_ids = dispatch_service.record_dispatch_change(
            db, company_id, current_user, before, DispatchChangeKind.MACHINE_ORDER
        )
        # Project the response BEFORE the commit: commit expires every loaded row,
        # which would re-issue the whole queue read (and its part joins) lazily.
        #
        # The tie map is REQUIRED here, not decorative: this response REPLACES the
        # whole column on the manager's board, so building the column without it
        # would blank every material chip the GET had just drawn -- a drag-reorder
        # would look like it untied the shop's material. Built before the commit
        # for the same expiry reason, and it is a pure read (invariant: the board
        # projection stays write-free even though this handler commits). The plan
        # positions are required for the same reason (the work-order bands).
        tie_info = dispatch_service.material_tie_info(db, company_id, refreshed)
        plan_position_by_work_order = dispatch_service.plan_positions_for(db, company_id, refreshed)
        clocked_in_operation_ids = dispatch_service.operation_ids_with_open_time_entries(
            db, company_id, [op.id for op in refreshed]
        )
        column = dispatch_service.board_column(
            work_center,
            refreshed,
            tie_info=tie_info,
            plan_position_by_work_order=plan_position_by_work_order,
            clocked_in_operation_ids=clocked_in_operation_ids,
        )
        db.commit()
    except StaleDataError:
        db.rollback()
        raise HTTPException(status_code=409, detail=dispatch_service.RUN_ORDER_CONFLICT_DETAIL)

    dispatch_service.broadcast_dispatch_changes(company_id, changed_work_center_ids)
    return column


def _dashboard_state_fingerprint(
    db: Session,
    company_id: int,
    connected_user_ids: set[int],
    connected_since_by_id: dict[int, Optional[str]],
    production_calendar: Optional[ProductionCalendar] = None,
) -> str:
    """Cheap state fingerprint for the dashboard ETag (PERF-2).

    REPLACES the old ETag that md5-hashed the FULLY-BUILT payload, which forced
    every poll -- even an unchanged one that 304s -- to pay for the write-amplifying
    reconcile AND the whole payload build before it could short-circuit. This
    fingerprint is computed from a handful of cheap aggregate queries instead, so an
    unchanged dashboard can 304 having touched only these aggregates.

    For every source table the payload reads, we hash ``(count, max(updated_at))``.
    All source models carry ``updated_at`` (``onupdate=datetime.utcnow``), so an INSERT
    bumps ``count`` and any in-place UPDATE/soft-delete bumps ``max(updated_at)`` --
    together they faithfully DOMINATE every payload field derived from those rows
    (counts, statuses, quantities, timestamps). ``Part`` is included because
    ``active_assignments`` surfaces ``part_number``/``part_name`` (dereferenced via the
    WO), so a part rename MUST move the ETag -- a stale floor display of a part identity
    is an AS9100D traceability hazard. ``today`` (UTC) is folded in for the
    ``due_today``/``overdue`` rollups; ``central_today`` is folded in SEPARATELY for
    ``completed_today``, which is a Central-Time rolling window that ages a completion
    OUT at Central midnight with NO row change -- and Central midnight is hours after the
    UTC date already rolled over, so UTC ``today`` alone would miss that boundary and
    serve a stale 304. ``presence`` mirrors the (company-scoped) websocket presence the
    payload's ``signed_in_users`` depends on, so the fingerprint moves when presence does
    even though it is not a DB row. Tenant-scoped via ``company_id`` on every aggregate.

    ``production_day`` + ``production_calendar_version`` (P1.2): ``completed_today`` is
    a PRODUCTION-day window (the configured day start, e.g. 05:00, not Central midnight),
    so the fingerprint must move at the production-day rollover -- with no row change --
    and when an Admin edits the calendar; otherwise a cached 304 would serve yesterday's
    ``completed_today`` past 05:00.
    """
    from app.models.part import Part

    calendar = production_calendar or load_production_calendar(db, company_id)

    wo_count, wo_max = (
        db.query(func.count(WorkOrder.id), func.max(WorkOrder.updated_at))
        .filter(WorkOrder.company_id == company_id, WorkOrder.is_deleted == False)  # noqa: E712
        .one()
    )
    op_count, op_max = (
        db.query(func.count(WorkOrderOperation.id), func.max(WorkOrderOperation.updated_at))
        .filter(WorkOrderOperation.company_id == company_id)
        .one()
    )
    te_count, te_max = (
        db.query(func.count(TimeEntry.id), func.max(TimeEntry.updated_at))
        .filter(TimeEntry.company_id == company_id)
        .one()
    )
    wc_count, wc_max = (
        db.query(func.count(WorkCenter.id), func.max(WorkCenter.updated_at))
        .filter(WorkCenter.company_id == company_id)
        .one()
    )
    user_count, user_max = (
        db.query(func.count(User.id), func.max(User.updated_at)).filter(User.company_id == company_id).one()
    )
    part_count, part_max = (
        db.query(func.count(Part.id), func.max(Part.updated_at))
        .filter(Part.company_id == company_id, Part.is_deleted == False)  # noqa: E712
        .one()
    )
    nest_count, nest_max = (
        db.query(func.count(LaserNest.id), func.max(LaserNest.updated_at))
        .filter(LaserNest.company_id == company_id)
        .one()
    )
    fingerprint = {
        "today": date.today().isoformat(),
        "central_today": datetime.now(CENTRAL_TIME_ZONE).date().isoformat(),
        "production_day": current_production_day(calendar).isoformat(),
        "production_calendar_version": calendar.version,
        "work_orders": (int(wo_count or 0), wo_max.isoformat() if wo_max else None),
        "operations": (int(op_count or 0), op_max.isoformat() if op_max else None),
        "time_entries": (int(te_count or 0), te_max.isoformat() if te_max else None),
        "work_centers": (int(wc_count or 0), wc_max.isoformat() if wc_max else None),
        "users": (int(user_count or 0), user_max.isoformat() if user_max else None),
        "parts": (int(part_count or 0), part_max.isoformat() if part_max else None),
        "laser_nests": (int(nest_count or 0), nest_max.isoformat() if nest_max else None),
        "presence": sorted([user_id, connected_since_by_id.get(user_id)] for user_id in connected_user_ids),
    }
    return hashlib.md5(json.dumps(fingerprint, sort_keys=True, default=str).encode(), usedforsecurity=False).hexdigest()


@router.get("/dashboard")
def shop_floor_dashboard(
    response: Response,
    if_none_match: Optional[str] = Header(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """
    Get shop floor dashboard data with ETag support for conditional requests.

    Supports If-None-Match header for cache validation.
    Returns 304 Not Modified if data hasn't changed, saving bandwidth.

    PERF-2: the ETag is a CHEAP state fingerprint computed BEFORE the reconcile (see
    ``_dashboard_state_fingerprint``), so an unchanged dashboard returns 304 having
    paid only for the fingerprint aggregates -- it skips both the write-amplifying
    reconcile and the entire payload build. On a changed dashboard we run the reconcile
    + build the payload, then RECOMPUTE the fingerprint (the reconcile may have mutated
    rows / bumped ``updated_at``) so the next poll over the now-stable state 304s with
    no extra round-trip.

    PERF-3: the reconcile scan is bounded to the most-recently-touched
    ``SHOP_FLOOR_DASHBOARD_RECONCILE_LIMIT`` open WOs; anything beyond the cap is still
    reconciled when opened in its detail/operations-list views (the durable fix is the
    deferred ARQ reconcile job).

    OPTIMIZATION: Uses aggregation queries to avoid N+1 query problem.
    Before: 1 query for work centers + 2 queries per work center (N+1 pattern)
            For 25 work centers = 51 queries
    After:  3 queries total (work centers + aggregated operation counts + summary stats)
    """
    # PERF-2 + tenant isolation (invariant #1): capture websocket presence ONCE up front
    # and reuse it for BOTH the fingerprint and the served ``signed_in_users`` payload
    # below, so the returned ETag is always consistent with the body it describes. The
    # websocket manager's presence set is GLOBAL across tenants, so SCOPE it to this
    # company first -- otherwise (a) another tenant's connect/disconnect would churn this
    # dashboard's ETag (spurious 200s, defeating the 304), and (b) ``signed_in_users``
    # could surface another tenant's connected users (a pre-existing cross-tenant leak,
    # closed here).
    global_connected_ids = {int(uid) for uid in manager.get_connected_user_ids() if str(uid).isdigit()}
    connected_user_ids: set[int] = set()
    if global_connected_ids:
        connected_user_ids = {
            row[0]
            for row in db.query(User.id).filter(User.id.in_(global_connected_ids), User.company_id == company_id).all()
        }
    connected_since_by_id = {uid: manager.get_connected_since(str(uid)) for uid in connected_user_ids}

    # PERF-2: cheap pre-reconcile fingerprint -> fast 304 short-circuit. An unchanged
    # dashboard returns here WITHOUT running the reconcile or building the payload.
    production_calendar = load_production_calendar(db, company_id)
    etag = _dashboard_state_fingerprint(db, company_id, connected_user_ids, connected_since_by_id, production_calendar)
    if if_none_match and if_none_match.strip('"') == etag:
        return Response(status_code=304)

    # PERF-3: ONLY the dashboard reconcile is unbounded (the list reconcile is
    # page-bounded, detail is a single WO). Bound it to the most-recently-touched open
    # WOs -- those are the most likely to carry new completion evidence. Reconcile is
    # best-effort and idempotent, so any WO beyond the cap is still reconciled when
    # viewed in its detail/operations-list (both reconcile); nothing is permanently
    # stranded. The full fix is the deferred ARQ reconcile job.
    work_orders_to_reconcile = (
        db.query(WorkOrder)
        .options(selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.laser_nest))
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
            WorkOrder.status.in_([WorkOrderStatus.RELEASED, WorkOrderStatus.IN_PROGRESS, WorkOrderStatus.ON_HOLD]),
        )
        # PERF-3: id.desc() is a stable secondary tiebreak so two WOs with equal
        # updated_at don't swap across the cap boundary between polls.
        .order_by(WorkOrder.updated_at.desc(), WorkOrder.id.desc())
        .limit(settings.SHOP_FLOOR_DASHBOARD_RECONCILE_LIMIT)
        .all()
    )
    # PERF-3: no silent cap. When the scan fills the cap exactly, the open-WO set has
    # outgrown read-path reconcile -- warn so we know to switch to the deferred ARQ
    # reconcile job (rank 12 / PERF-3).
    if len(work_orders_to_reconcile) == settings.SHOP_FLOOR_DASHBOARD_RECONCILE_LIMIT:
        logger.warning(
            "Shop-floor dashboard reconcile truncated to the cap of %d open work orders for company %d; "
            "the shop has outgrown read-path reconcile -- switch to the deferred ARQ reconcile job "
            "(rank 12 / PERF-3).",
            settings.SHOP_FLOOR_DASHBOARD_RECONCILE_LIMIT,
            company_id,
        )
    # Reconcile-on-read: a concurrent-write conflict here is benign (idempotent),
    # so it must NOT 500 the dashboard -- _reconcile_and_commit swallows StaleDataError.
    # AUD-3: terminal reconcile-driven transitions are audited, attributed to the
    # requesting user, without failing the read if the audit write fails.
    _reconcile_and_commit(db, work_orders_to_reconcile, current_user, company_id)

    # PERF-2: compute the served ETag from the post-reconcile committed state HERE --
    # BEFORE building the payload -- so it describes the same snapshot the body is built
    # from. Computing it AFTER the build would open a TOCTOU window: a concurrent
    # same-tenant commit during the build would land in the ETag but not in the body, so
    # the client would store a newer ETag than its body and 304 (stale) on the next poll.
    # Pre-build is the SAFE direction -- a concurrent write merely makes the next poll's
    # fingerprint differ -> a 200 that re-serves the fresh body. The reconcile (the only
    # in-request mutator) has already committed, so this fingerprint is stable for the
    # next poll's fast-304 match.
    etag = _dashboard_state_fingerprint(db, company_id, connected_user_ids, connected_since_by_id, production_calendar)

    # Match the list's nondeleted, nonterminal population on the shop's Central day.
    # UTC date.today() and omitted soft-delete predicates made overview clicks disagree.
    central_today = datetime.now(CENTRAL_TIME_ZONE).date()
    live_orders = db.query(WorkOrder).filter(
        WorkOrder.company_id == company_id,
        WorkOrder.is_deleted == False,  # noqa: E712
    )
    active_wos = live_orders.filter(WorkOrder.status == WorkOrderStatus.IN_PROGRESS).count()
    outstanding_orders = live_orders.filter(
        WorkOrder.status.not_in(
            [
                WorkOrderStatus.COMPLETE,
                WorkOrderStatus.CLOSED,
                WorkOrderStatus.CANCELLED,
            ]
        )
    )
    due_today = outstanding_orders.filter(WorkOrder.due_date == central_today).count()
    overdue = outstanding_orders.filter(WorkOrder.due_date < central_today).count()

    # OPTIMIZATION: Single aggregation query for operation counts by work center
    # (conditional SUM/CASE, not N COUNT queries). Shared with the wallboard so
    # the two surfaces can't drift on what "active/queued" means (A0.5).
    op_counts_by_wc = operation_counts_by_work_center(db, company_id)

    # Get work centers (single query)
    work_centers = db.query(WorkCenter).filter(WorkCenter.company_id == company_id, WorkCenter.is_active == True).all()

    active_entries = (
        db.query(TimeEntry)
        .options(
            joinedload(TimeEntry.user),
            joinedload(TimeEntry.work_order).joinedload(WorkOrder.part),
            joinedload(TimeEntry.operation).joinedload(WorkOrderOperation.laser_nest),
            joinedload(TimeEntry.work_center),
        )
        .filter(TimeEntry.company_id == company_id, TimeEntry.clock_out.is_(None))
        .all()
    )

    assignments_by_user: dict[int, list[dict]] = defaultdict(list)
    assignments_by_work_center: dict[int, list[dict]] = defaultdict(list)
    active_assignments: list[dict] = []

    for entry in active_entries:
        nest = active_laser_nest(entry.operation) if entry.operation else None
        assignment = {
            "time_entry_id": entry.id,
            # Labor Review: the entry's optimistic-lock version, so the Live Shop Activity
            # "Close clock" link can send POST /time-entries/{id}/set-clock-out without a re-read.
            "time_entry_version": int(entry.version or 1),
            "clock_in": to_utc_iso(entry.clock_in),
            "entry_type": entry.entry_type.value if hasattr(entry.entry_type, "value") else entry.entry_type,
            "user": {
                "id": entry.user.id if entry.user else None,
                "employee_id": entry.user.employee_id if entry.user else None,
                "name": entry.user.full_name if entry.user else None,
                # Public-screen-safe short name ("Jon W.") for dashboard display.
                "display_name": (
                    operator_display_name(entry.user.first_name, entry.user.last_name) if entry.user else None
                ),
                "role": (
                    entry.user.role.value
                    if entry.user and hasattr(entry.user.role, "value")
                    else (entry.user.role if entry.user else None)
                ),
                "department": entry.user.department if entry.user else None,
            },
            "work_order": {
                "id": entry.work_order.id if entry.work_order else None,
                "work_order_number": entry.work_order.work_order_number if entry.work_order else None,
                "status": (
                    entry.work_order.status.value
                    if entry.work_order and hasattr(entry.work_order.status, "value")
                    else (entry.work_order.status if entry.work_order else None)
                ),
                "part_number": (
                    entry.work_order.part.part_number if entry.work_order and entry.work_order.part else None
                ),
                "part_name": entry.work_order.part.name if entry.work_order and entry.work_order.part else None,
                "customer_name": entry.work_order.customer_name if entry.work_order else None,
                "priority": entry.work_order.priority if entry.work_order else None,
                "due_date": (
                    entry.work_order.due_date.isoformat() if entry.work_order and entry.work_order.due_date else None
                ),
                "quantity_ordered": entry.work_order.quantity_ordered if entry.work_order else None,
                "quantity_complete": entry.work_order.quantity_complete if entry.work_order else None,
            },
            "operation": {
                "id": entry.operation.id if entry.operation else None,
                "operation_number": entry.operation.operation_number if entry.operation else None,
                "name": entry.operation.name if entry.operation else None,
                "status": (
                    entry.operation.status.value
                    if entry.operation and hasattr(entry.operation.status, "value")
                    else (entry.operation.status if entry.operation else None)
                ),
                "sequence": entry.operation.sequence if entry.operation else None,
                # Read-only identity for the live row; details/PDF load on demand.
                "laser_nest": (
                    {
                        "id": nest.id,
                        "nest_name": nest.nest_name,
                        "cnc_number": nest.cnc_number,
                        "cnc_file_name": nest.cnc_file_name,
                        "revision": nest.revision or "A",
                    }
                    if nest
                    else None
                ),
                # THIS operation's target, resolved by the ONE server rule
                # (``operation_target_quantity``): a laser nest is targeted at its own
                # planned_runs, a batch/pool line at its own piece count, and only an
                # ordinary routing operation inherits the work order's quantity_ordered.
                # The same three-key group the kiosk row, my-active-job, /operations and
                # the operation-detail payloads already emit -- minus a redundant
                # ``work_order_quantity_ordered``, because an assignment already nests the
                # whole ``work_order`` dict beside this one and that dict carries it.
                #
                # It exists because Live Shop Activity divides ``quantity_complete`` by a
                # denominator, and until this field there was no operation-scoped one to
                # divide by: the panel reached for the sibling work order's figure and read
                # a running nest as "0/102" while Dispatch, the WO routing table and Shop
                # Floor Operations all said "0/2".
                #
                # NULL (not 0.0) when the entry carries no operation -- indirect/setup
                # labor -- so the client can tell "no operation" apart from "target zero"
                # and keep BOTH halves of its fraction on the same scope.
                #
                # Costs no query on every entry a clock-in verb produced: ``ClockIn``
                # requires both ids, and ``entry.operation`` / ``entry.work_order`` are
                # both eager-loaded above, so the rule's lazy ``operation.work_order``
                # tier is never reached for them. It is NOT unreachable in general --
                # ``TimeEntry.work_order_id`` is nullable, so a legacy or import-drifted
                # row carrying an operation but no work order resolves through that third
                # tier and costs one lazy SELECT. Left as-is rather than widened into the
                # joinedload chain: no such row is creatable through the API today, and
                # the rule still returns the right number for one.
                "quantity_ordered": (
                    operation_target_quantity(entry.operation, entry.work_order) if entry.operation else None
                ),
                "component_quantity": entry.operation.component_quantity if entry.operation else None,
                "quantity_complete": entry.operation.quantity_complete if entry.operation else None,
                "quantity_scrapped": entry.operation.quantity_scrapped if entry.operation else None,
            },
            "work_center": {
                "id": entry.work_center.id if entry.work_center else None,
                "code": entry.work_center.code if entry.work_center else None,
                "name": entry.work_center.name if entry.work_center else None,
                "status": entry.work_center.current_status if entry.work_center else None,
                "type": (
                    entry.work_center.work_center_type.value
                    if entry.work_center and hasattr(entry.work_center.work_center_type, "value")
                    else (entry.work_center.work_center_type if entry.work_center else None)
                ),
            },
        }
        active_assignments.append(assignment)
        if entry.user_id:
            assignments_by_user[entry.user_id].append(assignment)
        if entry.work_center_id:
            assignments_by_work_center[entry.work_center_id].append(assignment)

    # Build response using pre-computed counts
    wc_status = []
    for wc in work_centers:
        counts = op_counts_by_wc.get(wc.id, {'active': 0, 'queued': 0})
        active_people = assignments_by_work_center.get(wc.id, [])
        wc_status.append(
            {
                "id": wc.id,
                "code": wc.code,
                "name": wc.name,
                "type": wc.work_center_type.value if hasattr(wc.work_center_type, 'value') else wc.work_center_type,
                "status": wc.current_status,
                "active_operations": counts['active'],
                "queued_operations": counts['queued'],
                "active_people_count": len(active_people),
                "active_people": [
                    {
                        "user_id": assignment["user"]["id"],
                        "name": assignment["user"]["name"],
                        "employee_id": assignment["user"]["employee_id"],
                        "work_order_number": assignment["work_order"]["work_order_number"],
                        "operation_name": assignment["operation"]["name"],
                        "clock_in": assignment["clock_in"],
                    }
                    for assignment in active_people
                ],
            }
        )

    # PERF-2: reuse the presence captured at the top of the handler (NOT a fresh
    # manager.get_* call) so the served payload matches the fingerprint/ETag exactly.
    # connected_user_ids is already company-scoped above; the company_id filter here is
    # belt-and-suspenders tenant isolation (invariant #1).
    signed_in_users: list[dict] = []
    if connected_user_ids:
        connected_users = db.query(User).filter(User.id.in_(connected_user_ids), User.company_id == company_id).all()
        signed_in_users = [
            {
                "id": user.id,
                "employee_id": user.employee_id,
                "name": user.full_name,
                "role": user.role.value if hasattr(user.role, "value") else user.role,
                "department": user.department,
                "connected_since": connected_since_by_id.get(user.id),
                "has_active_job": bool(assignments_by_user.get(user.id)),
                "active_job_count": len(assignments_by_user.get(user.id, [])),
                "active_work_centers": sorted(
                    {
                        assignment["work_center"]["name"]
                        for assignment in assignments_by_user.get(user.id, [])
                        if assignment["work_center"]["name"]
                    }
                ),
                "active_work_orders": sorted(
                    {
                        assignment["work_order"]["work_order_number"]
                        for assignment in assignments_by_user.get(user.id, [])
                        if assignment["work_order"]["work_order_number"]
                    }
                ),
            }
            for user in connected_users
        ]
        signed_in_users.sort(key=lambda user: (not user["has_active_job"], user["name"] or ""))

    # Recent operation completions. Work orders can remain open while operators
    # finish individual ops, so use operation completions for the live feed.
    recent_operations = (
        db.query(WorkOrderOperation)
        .options(
            joinedload(WorkOrderOperation.work_order),
            joinedload(WorkOrderOperation.work_center),
        )
        .filter(
            WorkOrderOperation.company_id == company_id,
            WorkOrderOperation.status == OperationStatus.COMPLETE,
            WorkOrderOperation.actual_end.isnot(None),
        )
        .order_by(WorkOrderOperation.actual_end.desc())
        .limit(10)
        .all()
    )
    completed_user_ids = {op.completed_by for op in recent_operations if op.completed_by}
    completed_users_by_id = {}
    if completed_user_ids:
        completed_users_by_id = {
            user.id: user
            for user in db.query(User)
            .filter(
                User.company_id == company_id,
                User.id.in_(completed_user_ids),
            )
            .all()
        }

    checked_in_user_ids = {entry.user_id for entry in active_entries if entry.user_id}
    # The current PRODUCTION day -> now (the configured day start, local midnight when no
    # production calendar is configured); due_today / overdue above stay on the calendar date.
    completed_today_now = datetime.utcnow()
    completed_today_start, _ = production_day_window_utc(
        current_production_day(production_calendar, completed_today_now), production_calendar
    )
    completed_today_end = completed_today_now
    completed_today = (
        db.query(WorkOrderOperation)
        .filter(
            WorkOrderOperation.company_id == company_id,
            WorkOrderOperation.status == OperationStatus.COMPLETE,
            WorkOrderOperation.actual_end >= completed_today_start,
            WorkOrderOperation.actual_end <= completed_today_end,
        )
        .count()
    )

    data = {
        "summary": {
            "active_work_orders": active_wos,
            "due_today": due_today,
            "overdue": overdue,
            "signed_in_users": len(signed_in_users),
            "checked_in_users": len(checked_in_user_ids),
            "idle_signed_in_users": max(len(signed_in_users) - len(checked_in_user_ids), 0),
            "completed_today": completed_today,
        },
        "work_centers": wc_status,
        "signed_in_users": signed_in_users,
        "active_assignments": active_assignments,
        "recent_completions": [
            {
                "work_order_number": op.work_order.work_order_number if op.work_order else None,
                "operation_name": op.name,
                "work_center_name": op.work_center.name if op.work_center else None,
                "operator_name": (
                    completed_users_by_id[op.completed_by].full_name
                    if op.completed_by in completed_users_by_id
                    else None
                ),
                "completed_at": to_utc_iso(op.actual_end),
                "quantity_complete": op.quantity_complete,
            }
            for op in recent_operations
        ],
    }

    # PERF-2: serve the ETag computed from the post-reconcile snapshot above (the same
    # snapshot the body was built from). The fast-304 short-circuit already happened
    # before the reconcile/payload build.
    response.headers["ETag"] = f'"{etag}"'
    response.headers["Cache-Control"] = "private, max-age=10"

    return data


@router.get("/wallboard", response_model=WallboardResponse)
def shop_floor_wallboard(
    dept: Optional[str] = Query(
        None,
        max_length=50,
        description=(
            "Scope to one work-center type (case-insensitive): filters the work centers, "
            "the job wall (by each WO's CURRENT operation's work center), and the "
            "late/blocked lists + totals; ship/today/quality stay plant-wide"
        ),
    ),
    db: Session = Depends(get_db),
    principal: WallboardPrincipal = Depends(get_display_or_user),
):
    """Read-only TV wallboard snapshot (A0.5).

    AUTH: accepts a normal user token OR a scoped display token — this is the
    ONLY endpoint display tokens can authenticate (``get_display_or_user``);
    everywhere else they 401 via ``verify_token``'s type check.

    Tenant-scoped to the principal's company (user's active company, or the
    display token's ``display_tokens.company_id`` — never client input).

    DELIBERATELY side-effect free: no reconcile-on-read, no audit rows, no
    events — an unattended TV polling every 30s must never mutate state, and
    a display token has no user identity to attribute writes to.

    Customer names are redacted UNLESS the principal is authorized to see them
    (``principal.show_customer`` — a display token opted in via
    ``show_customer_names``, or a signed-in privileged office role); the default
    keeps public shop-floor TVs customer-free.
    """
    return build_wallboard_payload(db, principal.company_id, dept=dept, include_customer=principal.show_customer)


@router.get("/active-users")
def get_active_shop_users(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get list of users currently clocked in"""
    active_entries = (
        db.query(TimeEntry)
        .options(
            joinedload(TimeEntry.user),
            joinedload(TimeEntry.work_order),
            joinedload(TimeEntry.operation),
            joinedload(TimeEntry.work_center),
        )
        .filter(TimeEntry.company_id == company_id, TimeEntry.clock_out.is_(None))
        .all()
    )

    users = []
    for entry in active_entries:
        users.append(
            {
                "user_id": entry.user_id,
                "user_name": entry.user.full_name if entry.user else None,
                "work_order_number": entry.work_order.work_order_number if entry.work_order else None,
                "operation": entry.operation.name if entry.operation else None,
                "work_center": entry.work_center.name if entry.work_center else None,
                "clock_in": to_utc_iso(entry.clock_in),
                "entry_type": entry.entry_type,
            }
        )

    return {"active_users": users}


# ============ SIMPLIFIED OPERATION WORKFLOW ============


@router.get("/operations")
def get_all_operations(
    work_center_id: Optional[int] = Query(None, description="Filter by work center"),
    status: Optional[str] = Query(None, description="Filter by status: pending, ready, in_progress, complete, on_hold"),
    search: Optional[str] = Query(None, description="Search by WO number or part number"),
    due_today: bool = Query(False, description="Filter operations due today"),
    page: int = Query(1, ge=1, description="Page number (1-indexed)"),
    page_size: int = Query(50, ge=1, le=200, description="Items per page (max 200)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """
    Get operations with filters and pagination for the shop floor view.

    Returns paginated operations that are not complete or cancelled.
    Default: 50 items per page, max 200.

    Operations backing a CANCELLED (soft-deleted) laser nest are excluded: they
    sit in ON_HOLD as a tombstone, and this is the page that offers Resume --
    see ``dispatch_service.cancelled_nest_exists``.

    Rows come back in the canonical dispatch order: work centers in code order
    (the Dispatch Board's column order; operations without a work center last),
    and within each work center the dispatch-queue sort (manager-dictated
    ``run_order`` first with NULLs last, then priority / due date / sequence /
    id). A single-work-center filter therefore lists the queue rows exactly as
    the work-center-queue endpoint and the kiosk do. Each row carries
    ``run_order``: the gap-free display position (1..N) of the operation within
    its work center's live dispatch queue — identical to the kiosk RUN chip —
    or null when the operation is unranked or not currently queued
    (e.g. pending or on hold). Advisory only: it never gates a start.

    An ON_HOLD row additionally carries ``hold`` -- WHY it is held, WHO placed it
    and WHEN -- from the same batched, pure-read ``operation_hold_view`` the
    kiosk's held list uses, so the desk screen and the floor cannot tell two
    different stories about one hold. The key is ABSENT on every other row, and
    every field inside it is nullable (``blocker`` is None for a BARE hold, which
    is exactly the accidental fat-finger case). Free text rides this response:
    every caller here is an identified user session, never a crew-station
    principal -- see the inline note at the build site.

    DISPATCH NOTICES (Dispatch v2). Only when the list is filtered to ONE work center
    (``work_center_id``), the response also carries ``dispatch_notices`` -- the newest
    dispatch notice for that machine (12-hour window) as a 0- or 1-item list in the
    ``schemas.dispatch.DispatchNotice`` shape -- and ``server_time`` (UTC ``Z``) so the
    client can age it. This is the poll the operator landing page (ShopFloorSimple)
    makes. An unfiltered list carries neither key and is unchanged.

    Each row also carries ``upstream_quantity_short`` / ``quantity_good_ceiling`` /
    ``quantity_unaccounted`` (owner ruling 1), from ONE batched read per page.

    Response includes pagination metadata for building UI controls.
    """
    from app.core.pagination import paginate_query

    query = (
        db.query(WorkOrderOperation).options(
            joinedload(WorkOrderOperation.work_order).joinedload(WorkOrder.part),
            joinedload(WorkOrderOperation.work_order)
            .selectinload(WorkOrder.operations)
            .selectinload(WorkOrderOperation.laser_nest),
            joinedload(WorkOrderOperation.work_center),
            selectinload(WorkOrderOperation.laser_nest).selectinload(LaserNest.document),
            selectinload(WorkOrderOperation.laser_nest).selectinload(LaserNest.parts).joinedload(LaserNestPart.part),
        )
        # Onclause pinned -- two FK paths to work_orders since migration 080.
        .join(WorkOrder, WorkOrderOperation.work_order_id == WorkOrder.id)
        # Outer join (ORDER BY only): operations with no work center must still
        # appear -- they sort last via the IS NULL key below, not drop out.
        .outerjoin(WorkCenter, WorkOrderOperation.work_center_id == WorkCenter.id)
    )

    # Scope to company and exclude completed/cancelled and soft-deleted work orders
    query = query.filter(
        WorkOrder.company_id == company_id,
        WorkOrder.is_deleted == False,  # noqa: E712
        WorkOrder.status.not_in([WorkOrderStatus.COMPLETE, WorkOrderStatus.CLOSED, WorkOrderStatus.CANCELLED]),
        # A CANCELLED nest's operation is parked in ON_HOLD as a tombstone, not
        # held work. It was listed here as an ordinary on-hold row, and this page
        # (ShopFloorSimple) is where Resume is offered -- one tap resurrected a
        # soft-deleted nest to READY. Same predicate the kiosk's held list and the
        # resume write use, so the three can no longer disagree.
        ~dispatch_service.cancelled_nest_exists(company_id),
    )

    # Filter by work center
    if work_center_id:
        query = query.filter(WorkOrderOperation.work_center_id == work_center_id)

    # Filter by operation status
    if status:
        try:
            op_status = OperationStatus(status)
            query = query.filter(WorkOrderOperation.status == op_status)
        except ValueError:
            pass  # Invalid status, ignore filter
    else:
        # Default: exclude finished operations (COMPLETE, and SKIPPED steps taken off the route)
        query = query.filter(WorkOrderOperation.status.notin_(FINISHED_OPERATION_STATUSES))

    # Search by WO number or part number
    if search:
        search_term = f"%{search}%"
        from app.models.part import Part

        # Outer join: standalone laser-cutting WOs have part_id NULL, and their
        # operations must still match a work-order-number search.
        query = query.outerjoin(Part, WorkOrder.part_id == Part.id).filter(
            or_(
                WorkOrder.work_order_number.ilike(search_term),
                WorkOrder.unit_number.ilike(search_term),
                Part.part_number.ilike(search_term),
            )
        )

    if due_today:
        # Due today on the company's calendar date, not the server's (a UTC container's
        # date.today() turns over at 6 PM CST / 7 PM CDT).
        query = query.filter(WorkOrder.due_date == company_today(db, company_id))

    # Canonical dispatch order (owner decision: the manager-dictated run order is
    # the order operators see EVERYWHERE work is listed). Across work centers:
    # WorkCenter.code -- the Dispatch Board's column order -- with no-work-center
    # rows last (explicit IS NULL key: SQLite sorts NULLs first, Postgres last).
    # Within a work center: dispatch_service.queue_order_by(), the same sort the
    # kiosk queue and the board use, so a single-work-center filter yields the
    # work-center-queue order exactly. Must be applied in SQL -- pagination
    # (LIMIT/OFFSET) happens in SQL below.
    query = query.order_by(
        WorkCenter.code.is_(None).asc(),
        WorkCenter.code.asc(),
        *dispatch_service.queue_order_by(),
    )

    # Apply pagination
    paginated_query, pagination_meta = paginate_query(query, page, page_size)
    operations = paginated_query.all()
    work_orders_by_id = {op.work_order.id: op.work_order for op in operations if op.work_order}
    work_orders = list(work_orders_by_id.values())
    # Reconcile-on-read: a concurrent-write conflict here is benign (idempotent),
    # so it must NOT 500 the list -- _reconcile_and_commit swallows StaleDataError.
    # AUD-3: terminal reconcile-driven transitions are audited to the requesting user.
    _reconcile_and_commit(db, work_orders, current_user, company_id)
    if not status:
        operations = [op for op in operations if not is_operation_finished(op.status)]

    # Gap-free RUN rank, same contract as the kiosk queue payload: position of the
    # operation within its work center's LIVE dispatch queue (queued_operations --
    # READY/IN_PROGRESS, non-terminal WO), None when unranked or not queued. The
    # positions are computed over each work center's FULL queue, never this page
    # or this endpoint's filtered subset, so the number always matches the kiosk
    # RUN chip and survives pagination/filtering. Computed AFTER the reconcile
    # commit so a WO that just went terminal drops its ranks here too. One extra
    # query, no load options (only run_order/work_center_id/id are read).
    run_positions: dict[int, Optional[int]] = {}
    queue_work_center_ids = {op.work_center_id for op in operations if op.work_center_id is not None}
    if queue_work_center_ids:
        queue_rows_by_wc: dict[int, list[WorkOrderOperation]] = defaultdict(list)
        for queue_row in dispatch_service.queued_operations(db, company_id, sorted(queue_work_center_ids)):
            # Stable regroup: the global sort keys don't involve the work center,
            # so each bucket keeps its per-work-center canonical queue order.
            queue_rows_by_wc[queue_row.work_center_id].append(queue_row)
        for wc_queue_rows in queue_rows_by_wc.values():
            run_positions.update(dispatch_service.display_positions(wc_queue_rows))

    # Build response data
    # WHY each ON_HOLD row is held, batched -- the SAME pure-read view the kiosk's
    # held list uses (``operation_hold_view``), so the desk screen and the floor
    # cannot tell two different stories about one hold. ShopFloorSimple offers the
    # only Clear Hold control on this page, and until now it offered it with no
    # reason on screen: an operator lifted somebody else's quality stop without
    # ever being shown that there was one.
    #
    # Scoped to the ON_HOLD rows of THIS page: no held rows, no queries at all, so
    # the ordinary poll is unchanged. Two batched queries otherwise, regardless of
    # how many are held.
    held_ids_on_page = [op.id for op in operations if op.status == OperationStatus.ON_HOLD]
    hold_contexts = (
        operation_hold_view.hold_contexts_for_operations(db, company_id=company_id, operation_ids=held_ids_on_page)
        if held_ids_on_page
        else {}
    )
    # Short-count accounting (owner ruling 1) for the page in ONE tenant-scoped read.
    accounting = upstream_figures_by_operation(db, company_id, operations)
    # Same required-step chip the kiosk queue already carries, so the operator
    # landing page can open process-step capture without a per-row round trip.
    step_counts = process_sheet_service.step_counts_for_operations(db, company_id, operations)
    refusal_by_op = floor_refusal_fields_for_operations(
        db,
        operations,
        company_id=company_id,
        user=current_user,
        work_center_id=work_center_id,
        step_counts=step_counts,
    )
    attach_operation_nest_units(db, company_id, operations)

    result = []
    for op in operations:
        wo = op.work_order
        wc = op.work_center
        target_qty = operation_target_quantity(op, wo)
        check_in_state = _operation_check_in_state(db, op)
        # ON_HOLD rows only: every other row's payload stays byte-identical to
        # what it has always been, so no existing consumer changes behavior.
        #
        # FREE TEXT RIDES THIS RESPONSE. ``_hold_blocker_payload`` withholds
        # title/note from a crew-STATION principal (an unattended, PIN-unlocked
        # tablet), and this endpoint has none: it depends on ``get_current_user``,
        # which a station token cannot satisfy -- ``verify_token`` rejects any
        # ``type != "access"``. Withholding the reason on a screen built to act on
        # the hold would leave the reported defect unfixed.
        #
        # BUT "no station principal" is NOT "no crew-station tablet". This path IS
        # inside ``KIOSK_TOKEN_PATH_PREFIXES`` and is not denied (api/deps.py), so a
        # badge-minted ``scope="kiosk"`` OPERATOR token -- a 5-minute credential
        # scanned on that same shared tablet -- reaches it and gets the free text.
        # Deliberate, and not a new exposure: the identical principal already
        # receives the identical text from the work-center queue read, whose gate is
        # ``principal.kind != "station"`` and a badge token is ``kind="user"``.
        # Stated explicitly so nobody reads the paragraph above as "unreachable from
        # a crew station" and builds a weaker gate on that belief. If the shop ever
        # decides a badge tap must not surface free text, this and the queue read
        # have to change together.
        hold_payload = None
        if op.status == OperationStatus.ON_HOLD:
            hold = hold_contexts.get(op.id, HoldContext())
            hold_payload = _hold_context_payload(hold, include_free_text=True, operation=op)
        result.append(
            {
                "id": op.id,
                "work_order_id": wo.id,
                "work_order_number": wo.work_order_number,
                # 083. Same identity key the kiosk rows carry -- the desktop
                # shop-floor screens are a floor surface too, and an operator who
                # reads UNIT on the kiosk must not lose it by using the desk.
                "unit_number": wo.unit_number,
                "part_number": wo.part.part_number if wo.part else None,
                "part_name": wo.part.name if wo.part else None,
                "operation_number": op.operation_number,
                "operation_name": op.name,
                "description": op.description,
                "work_center_id": wc.id if wc else None,
                "work_center_name": wc.name if wc else None,
                # Manager-dictated dispatch rank at this work center as the shop
                # should SEE it -- gap-free position (1..N) in the live queue,
                # identical to the kiosk RUN chip; null when unranked/not queued.
                # Advisory: it drives the row order, it never gates a start.
                "run_order": run_positions.get(op.id),
                "status": op.status.value,
                "quantity_ordered": target_qty,
                "work_order_quantity_ordered": wo.quantity_ordered,
                "component_quantity": op.component_quantity,
                "quantity_complete": op.quantity_complete,
                "quantity_scrapped": op.quantity_scrapped,
                # Owner ruling 1 -- see _short_count_fields.
                **_short_count_fields(op, wo, accounting.get(op.id)),
                "laser_nest": _laser_nest_payload(op, current_user),
                "priority": wo.priority,
                "due_date": wo.due_date.isoformat() if wo.due_date else None,
                "customer_name": wo.customer_name,
                "customer_po": wo.customer_po,
                "actual_start": to_utc_iso(op.actual_start),
                "setup_instructions": op.setup_instructions,
                "run_instructions": op.run_instructions,
                "requires_inspection": op.requires_inspection,
                # Whether the in-process inspection has been signed off (the audited
                # POST /shop-floor/operations/{id}/inspection is its only writer), so the
                # desk row can show "Inspection required" vs "Inspected" without a
                # per-row detail read.
                "inspection_complete": bool(op.inspection_complete),
                # The planned inspection kind (a routing inspection point stamps "final"), so
                # the sign-off dialog can keep it rather than relabel it.
                "inspection_type": op.inspection_type,
                "steps_total": step_counts.get(op.id, {}).get("steps_total", 0),
                "steps_recorded": step_counts.get(op.id, {}).get("steps_recorded", 0),
                # Present on ON_HOLD rows only (see above); the key is absent
                # everywhere else rather than sent as null.
                **({"hold": hold_payload} if hold_payload is not None else {}),
                **check_in_state,
                **(refusal_by_op.get(op.id) or {}),
            }
        )

    response = {
        "operations": result,
        "qualification_alerts": qualification_alerts_for_viewer(
            refusal_by_op,
            operations,
            include_details=viewer_sees_qualification_details(current_user),
        ),
        "total": pagination_meta.total_count,  # Backward compatibility
        "pagination": {
            "page": pagination_meta.page,
            "page_size": pagination_meta.page_size,
            "total_count": pagination_meta.total_count,
            "total_pages": pagination_meta.total_pages,
            "has_next": pagination_meta.has_next,
            "has_previous": pagination_meta.has_previous,
        },
    }
    if work_center_id:
        # Filtered to one machine: that machine's newest dispatch notice rides along
        # (one indexed, tenant-scoped probe), with the server clock to age it by.
        response["dispatch_notices"] = dispatch_service.notices_newest_first(
            dispatch_service.latest_dispatch_notices(db, company_id, [work_center_id])
        )
        response["server_time"] = to_utc_iso(datetime.utcnow())
    return response


# The floor's PERFORMING roles for the two operation verbs below (owner decision P0.4,
# 2026-11-13): Viewer and Shipping are 403 before anything is read. Matches the
# ``work_orders:complete`` permission set and Hank's report_production roles; ``require_role``
# still admits superusers and PLATFORM_ADMIN. The kiosk keeps working: both of its
# credentials -- the single-operator employee-login token and the crew station's
# badge-minted ``scope="kiosk"`` token -- are the operator's OWN access JWT, resolved to
# the live user and role. NOT applied to clock-in / clock-out / production / hold / resume
# (a documented residual: a Viewer can still start through clock-in and complete through a
# full-count clock-out -- see docs/RBAC_PERMISSIONS.md).
_FLOOR_OPERATION_ROLES = [
    UserRole.ADMIN,
    UserRole.MANAGER,
    UserRole.SUPERVISOR,
    UserRole.OPERATOR,
    UserRole.QUALITY,
]


@router.put("/operations/{operation_id}/start")
def start_operation(
    operation_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_FLOOR_OPERATION_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """
    Mark operation as in progress and create a time entry (Admin / Manager / Supervisor /
    Operator / Quality; Viewer and Shipping are 403).
    - Sets status to IN_PROGRESS
    - Records actual_start_time
    - Creates a TimeEntry so the dashboard shows the operator on this job
    - Lifts a RELEASED work order to IN_PROGRESS (never a draft one)

    Admin / Manager / Supervisor / Operator / Quality (the operator's verb); Viewer and
    Shipping are 403 before anything is read. Refused before any write:
    unknown operation (404); already complete / already in progress (400); work order
    missing or soft-deleted (404); **409** when the work order is a draft ("release
    first": release_work_order), on hold (work_orders_resume_work_order lifts it), or
    complete / closed / cancelled; **409** when the OPERATION is on hold -- starting does
    not lift a hold, Resume / Clear Hold does; earlier operations incomplete (400).
    """
    # Row-locked before the predecessor gate is read (lock_operation_for_start): a concurrent
    # routing change cannot put an unfinished step in front of the start it judged.
    lock_operation_for_start(db, operation_id, company_id)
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

    # Validate operation can be started
    if operation.status == OperationStatus.COMPLETE:
        raise HTTPException(status_code=400, detail="Operation is already complete")
    if operation.status == OperationStatus.SKIPPED:
        raise HTTPException(status_code=409, detail=MSG_OPERATION_SKIPPED)

    if operation.status == OperationStatus.IN_PROGRESS:
        raise HTTPException(status_code=400, detail=MSG_ALREADY_IN_PROGRESS)

    work_order = operation.work_order
    if not work_order or work_order.is_deleted:
        raise HTTPException(status_code=404, detail="Work order not found")

    # The work-order half of the start gate, before any mutation: terminal (G6-A -- you
    # can never legitimately begin a new operation on a finished/cancelled job; the text
    # is byte-identical to the inline f-string this replaced), DRAFT ("release first" --
    # this verb used to lift a DRAFT straight to IN_PROGRESS, a live Release bypass) and
    # ON_HOLD (owner ruling 2026-11-05). THE shared helper -- see its docstring.
    start_blocked_reason = work_order_start_blocker(work_order)
    if start_blocked_reason:
        raise HTTPException(status_code=409, detail=start_blocked_reason)

    # Starting is not how an operation's hold is lifted: this verb used to flip an
    # ON_HOLD operation straight to IN_PROGRESS, silently clearing the hold and leaving
    # its blocker OPEN. Resume (kiosk) / Clear Hold (desk) is the door.
    if operation.status == OperationStatus.ON_HOLD:
        raise HTTPException(status_code=409, detail=MSG_OPERATION_ON_HOLD_NO_START)

    # THE shared predecessor gate -- the same one clock-in, the office verbs and the
    # scanner resolver call. This used to be an INLINE copy hard-coding
    # a same-work-center waiver (pre-081), which would have left pooling on the operator's
    # primary start/complete verbs while the board gated them: an operation refused on
    # the dispatch board but startable by badge scan. It keeps the laser dispatch-pool
    # exemption (is_laser_dispatch_work_order short-circuits inside it) and now also
    # reads WorkOrder.sequential_operations, so there is one rule, in one place.
    if operation_blocked_by_predecessors(db, operation):
        raise HTTPException(status_code=400, detail=MSG_PREDECESSORS_INCOMPLETE)

    # Wave 2 #1: Optional hard qualification & calibration interlocks (default OFF).
    # Evaluated BEFORE mutating operation/WO/TimeEntry so blocked starts leave zero dirty rows.
    enforce_start_interlocks_if_enabled(
        db,
        company_id=company_id,
        user=current_user,
        operation=operation,
        work_center_id=operation.work_center_id,
        audit=audit,
        source="start_operation",
    )

    # Update operation
    operation.status = OperationStatus.IN_PROGRESS
    operation.actual_start = datetime.utcnow()
    operation.started_by = current_user.id
    operation.updated_at = datetime.utcnow()

    # Update work order status if needed. RELEASED only: a DRAFT work order is refused
    # above, and this branch used to lift one straight to IN_PROGRESS -- a release with
    # no Release verb and no record of who authorized it.
    if work_order.status == WorkOrderStatus.RELEASED:
        work_order.status = WorkOrderStatus.IN_PROGRESS
        if not work_order.actual_start:
            work_order.actual_start = datetime.utcnow()

    # Create a time entry so the dashboard shows this operator on this job
    existing_entry = (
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

    time_entry = None
    if not existing_entry:
        start_punch_now = datetime.utcnow()
        time_entry = TimeEntry(
            user_id=current_user.id,
            work_order_id=work_order.id,
            operation_id=operation_id,
            work_center_id=operation.work_center_id,
            entry_type=TimeEntryType.RUN,
            clock_in=start_punch_now,
            raw_clock_in=start_punch_now,
            company_id=company_id,
        )
        db.add(time_entry)

    # Create audit log
    audit.log(
        action="START_OPERATION",
        resource_type="work_order_operation",
        resource_id=operation_id,
        description=f"Started operation {operation.operation_number} on WO {work_order.work_order_number}",
    )

    # G5-B: warn-and-record operator-qualification gate. Validation passed and the
    # TimeEntry (if any) is in this unit of work; evaluate the (read-only,
    # tenant-scoped) skill + certification gates and, for each unsatisfied one, leave a
    # tamper-evident audit row + a warning OperationalEvent that commit ATOMICALLY with
    # this start below. NEVER blocks the start.
    qualification_exceptions = evaluate_and_record_operator_qualification(
        db,
        company_id=company_id,
        user=current_user,
        operation=operation,
        work_center_id=operation.work_center_id,
        audit=audit,
        source="start_operation",
    )

    try:
        db.commit()
    except IntegrityError as exc:
        # The existing_entry pre-check handles the common case, but a concurrent
        # start/clock-in for the same (user, operation) can race past it. The
        # partial unique index uq_open_time_entry rejects the duplicate open row
        # at the DB; surface a clean 400 for ONLY that violation. Any OTHER
        # integrity failure must not be mislabeled -- roll back and re-raise it.
        db.rollback()
        if _is_open_time_entry_violation(exc):
            raise HTTPException(
                status_code=400,
                detail="This operation has already been started by you.",
            ) from exc
        raise
    except StaleDataError as exc:
        # A concurrent writer bumped the operation/WO version between read and
        # commit (version_id_col mismatch). Surface a clean 409, not a 500.
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="This operation was modified concurrently. Refresh and retry.",
        ) from exc
    db.refresh(operation)

    if operation.work_center_id:
        safe_broadcast(
            broadcast_shop_floor_update,
            operation.work_center_id,
            {
                "event": "operation_started",
                "work_order_id": work_order.id,
                "operation_id": operation.id,
            },
            company_id=company_id,
        )
    safe_broadcast(
        broadcast_work_order_update,
        work_order.id,
        {
            "event": "operation_started",
            "operation_id": operation.id,
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "operation_started",
            "work_order_id": work_order.id,
            "operation_id": operation.id,
        },
        company_id=company_id,
    )

    return {
        "message": "Operation started successfully",
        "operation": {
            "id": operation.id,
            "status": operation.status.value,
            "actual_start": to_utc_iso(operation.actual_start),
        },
        # G5-B: surface any unsatisfied qualification gate (warn-only; defaults to []).
        "qualification_exceptions": [exc.as_dict() for exc in qualification_exceptions],
    }


@router.post("/operations/{operation_id}/production")
def report_operation_production(
    operation_id: int,
    production_data: ProductionReportRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    # Request-scoped (like clock_out): a locally constructed AuditService carries no
    # request, so its chain rows land with NULL ip/user_agent (finding B8). ONE audit
    # identity per handler -- the clock_out shadow lesson.
    audit_service: AuditService = Depends(get_audit_service),
):
    """
    Add produced/scrapped quantity while keeping the operator clocked in. A standing API token
    may report good pieces only: any scrap (quantity_scrapped_delta > 0, with or without
    open_ncr) is refused 403 -- a person reports scrap.

    The scrap refusal (owner decision 2026-11-07) runs after the operation / clock-in / quantity
    checks and before the scrap code is resolved or anything is written. A crew-station badge
    token is a person and may report scrap. A full GOOD count of the units that can
    reach the operation auto-completes it in the same transaction (scrap never does).
    Replay of the original request_id returns the saved receipt and does not complete
    or add quantities a second time.
    """
    replay = find_production_replay(db, company_id, current_user.id, operation_id, production_data)
    if replay is not None:
        return replay
    try:
        response = report_production_command(db, current_user, company_id, operation_id, production_data, audit_service)
        operation = db.get(WorkOrderOperation, response['operation']['id'])
        active_entry = db.get(TimeEntry, response['active_time_entry']['id'])
        work_order = operation.work_order
        if response.get("operation_completed"):
            apply_production_completion_side_effects(
                db,
                work_order,
                operation,
                user_id=current_user.id,
                company_id=company_id,
                audit=audit_service,
                affected_work_centers=response.get("affected_work_centers") or [],
            )
        db.commit()
        if response.get("operation_completed"):
            invalidate_work_centers_cache()
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="This operation was modified concurrently. Refresh and retry.",
        ) from exc
    db.refresh(operation)
    db.refresh(active_entry)

    if operation.work_center_id:
        safe_broadcast(
            broadcast_shop_floor_update,
            operation.work_center_id,
            {
                "event": "operation_production_reported",
                "work_order_id": work_order.id,
                "operation_id": operation.id,
                "quantity_complete": operation.quantity_complete,
                "quantity_scrapped": operation.quantity_scrapped,
            },
            company_id=company_id,
        )
    safe_broadcast(
        broadcast_work_order_update,
        work_order.id,
        {
            "event": "operation_production_reported",
            "operation_id": operation.id,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "operation_production_reported",
            "work_order_id": work_order.id,
            "operation_id": operation.id,
        },
        company_id=company_id,
    )

    return response


@router.post("/operations/{operation_id}/reduce-production")
def reduce_operation_production(
    operation_id: int,
    reduction_data: ProductionReductionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """
    Correct (walk back) good-count quantity an operator OVER-reported on an
    operation, BEFORE it is complete. This is the inverse of
    ``report_operation_production`` -- a miscount correction, not a scrap move and
    not a completion. A standing API token may not correct counts (403); a crew-station
    badge is a person and may.

    Scope (operator self-service): the walk-back is bounded to the CALLER'S OWN
    UNAPPROVED evidence on this operation -- their open clock-in first, then their
    own closed unapproved sessions newest-first (the real-world "noticed after
    check-out" case). APPROVAL is the immutability boundary (G5-A), not clock-out:
    approved entries are excluded from the allowance and need a supervisor (the
    office twin at ``POST /work-orders/operations/{id}/reduce-production``).

    Reconcile-safety is the crux: produced quantity is monotonic-up and re-derived
    from durable ``TimeEntry.quantity_produced`` evidence on every WO read, so the
    reduction walks the delta down the backing evidence, lowers the operation total
    by the same delta, and RECOMPUTES the WO rollup from the sibling operations (see
    ``reduce_operation_produced_quantity``) -- otherwise the next read would re-raise
    the count. Scrap fields and status are left untouched; the op / WO stay in
    progress.

    Preconditions (each a clear 4xx; the UI reflects only what we return):

    * Operation missing / cross-tenant -> 404.
    * Terminal work order (COMPLETE/CLOSED/CANCELLED) or a COMPLETE operation -> 409
      (finished work is corrected by the office verb or not at all). Re-checked
      under the row lock so a concurrent WO-cancel can't slip a reduction through.
    * No open clock-in of the caller on this operation -> 400 ("actively working"
      is the product framing; the correction UI is only reachable clocked-in).
    * ``quantity_delta`` greater than the caller's own UNAPPROVED evidence -> 400
      (crew-safe: an operator can never walk back another operator's evidence, and
      no entry ever goes below zero). When the shortfall is because some of their
      evidence is already APPROVED, the message says so.
    * ``reopen_operation: true`` -> 422: re-opening a completed operation is the office
      verb's supervised correction, never operator self-service.
    * A standing API token -> 403 (this PR's extension of the 2026-11-07 decision, not part
      of it: a count correction is a person's judgment), right after the 404 / 409 above and
      before the clock-in check, any lock or any write.
    """
    if reduction_data.reopen_operation:
        raise HTTPException(status_code=422, detail=MSG_REOPEN_IS_OFFICE_ONLY)
    scoped_operation, scoped_work_order = load_operation_for_reduction_or_http(db, operation_id, company_id)
    assert_reduction_credential_or_http(
        current_user, scoped_work_order, scoped_operation, reduction_data.quantity_delta
    )

    # "Actively working" gate: the caller must hold an open clock-in on this operation.
    open_entry = (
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
    if not open_entry:
        raise HTTPException(
            status_code=400,
            detail="You must be clocked in to this operation to correct its count",
        )

    # quantity_delta is already > 0 and finite (schema field validators).
    delta = reduction_data.quantity_delta

    # Eligible evidence: the CALLER'S OWN unapproved entries on this operation --
    # open clock-in first, then their closed unapproved sessions newest-first.
    # Approval is the immutability boundary (G5-A): approved rows are excluded, so a
    # signed-off count can never be walked back here (an approved OPEN entry is
    # excluded the same way -- unapprove is the front door).
    entries = eligible_reduction_entries(db, operation_id=operation_id, company_id=company_id, user_id=current_user.id)
    allowance = sum(float(e.quantity_produced or 0) for e in entries)

    # Crew-safety bound: an operator may only walk back what THEY recorded (across
    # their own sessions) -- never another operator's evidence.
    if delta > allowance:
        approved_qty = approved_produced_total(
            db, operation_id=operation_id, company_id=company_id, user_id=current_user.id
        )
        if approved_qty > 0:
            detail = (
                f"You can only remove up to the {allowance:g} piece(s) you recorded on this operation "
                "that are not yet approved; approved labor needs a supervisor."
            )
        else:
            detail = (
                f"You can only remove up to the {allowance:g} piece(s) you recorded on this operation; "
                "ask a supervisor to correct more."
            )
        raise HTTPException(status_code=400, detail=detail)

    # A0.1 adoption-telemetry channel (kiosk-token forcing + import guard) resolved
    # before any mutation so a disallowed 'import' 422s without touching the entry.
    recorded_source = _resolve_labor_source(current_user, reduction_data.source)

    # G5-A: an APPROVED open entry is a signed-off labor record -- it is already
    # excluded from the walk (eligibility filters approved), and it must not receive
    # notes/source/updated_at side-writes either (that would mutate an approved row
    # outside the audited diff and bump its version). When approved, notes go to the
    # audit row only, exactly like the office path.
    notes_entry = open_entry if open_entry.approved is None else None

    # Locks, TOCTOU re-check, walk, recomputed WO rollup, audit, event, commit/409 --
    # shared with the office twin (see production_reduction_service).
    outcome = perform_production_reduction(
        db,
        operation_id=operation_id,
        company_id=company_id,
        actor=current_user,
        audit=audit,
        entries=entries,
        delta=delta,
        reason=reduction_data.reason,
        notes=reduction_data.notes,
        recorded_source=recorded_source,
        notes_entry=notes_entry,
        event_source_module="shop_floor",
        path="shop_floor",
    )
    operation = outcome.operation
    work_order = outcome.work_order
    db.refresh(open_entry)

    if operation.work_center_id:
        safe_broadcast(
            broadcast_shop_floor_update,
            operation.work_center_id,
            {
                "event": "operation_production_reduced",
                "work_order_id": work_order.id,
                "operation_id": operation.id,
                "quantity_complete": operation.quantity_complete,
                "quantity_scrapped": operation.quantity_scrapped,
            },
            company_id=company_id,
        )
    safe_broadcast(
        broadcast_work_order_update,
        work_order.id,
        {
            "event": "operation_production_reduced",
            "operation_id": operation.id,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "operation_production_reduced",
            "work_order_id": work_order.id,
            "operation_id": operation.id,
        },
        company_id=company_id,
    )

    return {
        "message": "Production quantity corrected",
        "operation": {
            "id": operation.id,
            "status": operation.status.value,
            "quantity_complete": operation.quantity_complete,
            "quantity_scrapped": operation.quantity_scrapped,
            "quantity_ordered": outcome.target_qty,
        },
        "active_time_entry": {
            "id": open_entry.id,
            "quantity_produced": open_entry.quantity_produced,
            "quantity_scrapped": open_entry.quantity_scrapped,
            "clock_out": to_utc_iso(open_entry.clock_out),
        },
        # Per-entry paper trail of the walk (open + own closed unapproved sessions).
        "reduced_time_entries": [s.as_dict() for s in outcome.reduction.time_entry_reductions],
    }


@router.post("/operations/{operation_id}/complete")
def complete_operation(
    operation_id: int,
    completion_data: OperationCompleteRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_FLOOR_OPERATION_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """
    Close an operation at the good count already recorded on the floor (clock-outs and
    production reports) and clock out everyone still clocked in. Records no good pieces
    itself and never closes short on its own: if recorded good does not cover every unit
    that reached the operation, it is refused 409 and nothing is written -- record the
    pieces first, or leave it open. An API token may not report scrap or close short (403).
    Admin / Manager / Supervisor / Operator / Quality; Viewer and Shipping are 403.

    A CLOSE verb (owner ruling 1, 2026-11-05) -- there is no partial branch. On 200 the
    operation is COMPLETE, ``is_fully_complete`` is always true, and every open TimeEntry
    on it is closed with its quantities untouched (nothing is credited to anyone). The
    response names who was clocked out in ``closed_time_entries``.

    Body: ``quantity_complete`` is DEPRECATED and optional -- an expectation check only,
    refused **409** when it exceeds the good recorded. ``quantity_scrapped`` (an additive
    delta, with ``scrap_reason`` or ``scrap_reason_code_id``, else **422**) declares pieces
    lost at this operation that were never reported; it is refused **409** above what is
    still unaccounted. ``acknowledge_open_entries`` is required for a SHORT close (good +
    scrap covering what was received, good below it) while anyone else is clocked in --
    **409** names them otherwise, because their unreported pieces will not be counted.
    Unknown keys are **422**.

    Refused before any write, in order: role not Admin / Manager / Supervisor / Operator /
    Quality **403** (before the operation is read; a malformed JSON body is still **422**
    first, and nothing is written either way); terminal work order **409**; already complete **400**; operation ON_HOLD **409** (other non-startable status **400**); a READY
    operation under a DRAFT / ON_HOLD work order **409** (completing it starts it); bad
    ``quantity_complete`` / missing target **400**; predecessors incomplete **400**; no
    labor ever recorded **400** (floor only -- the office twin deliberately has no such
    gate); ``source`` 'import' **422**; bad scrap number **400**; scrap declared by an API
    token **403** (owner decision 2026-11-07; a token's zero-scrap close is unaffected); scrap
    without a reason **422**; unknown / inactive scrap code **404** / **422**; ``quantity_complete`` above
    recorded good **409**; recorded good above what can reach the operation after an upstream
    short close **409**; scrap above unaccounted **409**; units still unaccounted **409**;
    then, on a short close only: an API token **403** (the short's scrap already on record), others clocked in without
    acknowledgement **409**, an APPROVED open time entry **409**, a serialized work order with
    missing per-serial step records **409**, a later stage already holding more good than the
    declaration lets through **409**; finally required process-sheet steps missing **409**
    ``STEPS_INCOMPLETE``. A short close or a scrap declaration is
    written with REQUIRED audit evidence: when that row cannot be saved, nothing is and the
    answer is **503**.

    Predecessor gate: on a work order with sequential operations OFF (fully parallel) no
    earlier operation ever blocks it, on any work center, a held one included; on a sequenced
    routing every earlier operation must be finished. Laser dispatch-pool WOs are exempt
    entirely.
    """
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

    # SFI-1: serialize concurrent completers. Re-fetch the operation and its
    # parent work order under SELECT ... FOR UPDATE (consistent lock order:
    # OPERATION first, then WORK ORDER) so every accounting check AND the
    # "remaining ops == 0 -> WO COMPLETE" decision below are evaluated against
    # the freshest committed rows, not a stale in-session snapshot. Both
    # re-fetches stay scoped to the active company.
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
    work_order = (
        db.query(WorkOrder)
        .options(selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.laser_nest))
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

    # G6-A: refuse to complete an operation against a TERMINAL parent WO
    # (CANCELLED/CLOSED/COMPLETE) before any mutation -- mirrors the ON_HOLD 409 this
    # handler already enforces. Without this, finalizing the last op of a CANCELLED WO
    # would resurrect it to COMPLETE via the shared finalizer and re-fire FG
    # receipt/backflush/cost rollup plus a COMPLETE audit row.
    if work_order.status in TERMINAL_WO_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=f"cannot complete operation: work order is {work_order.status.value}",
        )

    # Validate operation state (re-checked under the lock so a concurrent
    # completer that already flipped this op to COMPLETE is rejected here).
    if operation.status == OperationStatus.COMPLETE:
        raise HTTPException(status_code=400, detail="Operation is already complete")

    # QG-5 / BLK-1: refuse to complete an ON_HOLD (or otherwise non-startable)
    # operation -- identical to the office twin. An ON_HOLD op is a STATE conflict
    # (409), not bad input (400): completing it would silently lift a quality /
    # material hold. Any other non-startable status stays a 400.
    if operation.status not in [OperationStatus.IN_PROGRESS, OperationStatus.READY]:
        if operation.status == OperationStatus.ON_HOLD:
            raise HTTPException(status_code=409, detail="Operation is on hold and cannot be completed")
        raise HTTPException(status_code=400, detail=f"Cannot complete operation with status: {operation.status.value}")

    # Completing a READY operation STARTS it (the auto-start below), so it passes the
    # start gate first: a READY operation under a DRAFT or ON_HOLD work order is refused
    # 409 with the start verbs' exact text, before any quantity or accounting check and
    # before any write or inventory effect. An IN_PROGRESS operation is NOT gated -- work
    # already running when a job is held stays completable (the kiosk finishes it after
    # clock-out), under the same short-count rules as any other close.
    # Terminal work orders were refused above with the completion text.
    if operation.status != OperationStatus.IN_PROGRESS:
        start_blocked_reason = work_order_start_blocker(work_order)
        if start_blocked_reason:
            raise HTTPException(status_code=409, detail=start_blocked_reason)

    # ``quantity_complete`` is a deprecated expectation check: validated when sent (NaN,
    # negative, above target), never stored. An operation with no usable target is
    # refused either way, exactly as it always was.
    target_qty = operation_target_quantity(operation, work_order)
    try:
        validate_operation_quantity(
            completion_data.quantity_complete if completion_data.quantity_complete is not None else 0.0,
            target_qty,
        )
    except WorkOrderStateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # THE shared predecessor gate -- the same one clock-in, the office verbs and the
    # scanner resolver call. This used to be an INLINE copy hard-coding
    # a same-work-center waiver (pre-081), which would have left pooling on the operator's
    # primary start/complete verbs while the board gated them: an operation refused on
    # the dispatch board but startable by badge scan. It keeps the laser dispatch-pool
    # exemption (is_laser_dispatch_work_order short-circuits inside it) and now also
    # reads WorkOrder.sequential_operations, so there is one rule, in one place.
    if operation_blocked_by_predecessors(db, operation):
        raise HTTPException(status_code=400, detail=MSG_PREDECESSORS_INCOMPLETE)

    # An operation nobody ever worked cannot be booked COMPLETE from the floor. ANY
    # TimeEntry satisfies it, open or closed, which is what keeps the real floor flows
    # working: the kiosk clocks out before completing (closed entry), and the crew station
    # completes with a badge that may hold no entry while its crew's entries are still
    # open. See ``operation_has_labor_evidence``. Same decision the scanner's
    # ``complete_blockers`` reports, so the resolver and this handler agree.
    #
    # FLOOR ONLY -- the office twin has no such gate on purpose (desk cleanup).
    if operation.id is not None and not operation_has_labor_evidence(db, operation.id, company_id):
        raise HTTPException(status_code=400, detail=MSG_NO_LABOR_RECORDED)

    # A0.1 adoption-telemetry channel of THIS completing write (kiosk-token forcing +
    # import guard). Resolved before any mutation so a disallowed 'import' 422s without
    # advancing the operation or auto-closing any open entry.
    recorded_source = _resolve_labor_source(current_user, completion_data.source)

    # Scrap declared at close: an additive delta, validated before anything else reads it.
    scrap_delta = float(completion_data.quantity_scrapped or 0)
    if math.isnan(scrap_delta) or math.isinf(scrap_delta):
        raise HTTPException(status_code=400, detail="Quantity must be a valid number")
    if scrap_delta < 0:
        raise HTTPException(status_code=400, detail="quantity_scrapped cannot be negative")
    # Owner decision 2026-11-07: a standing API token may not declare scrap -- refused
    # before the reason is even asked for, and before every quantity / accounting refusal
    # below (the gates' work-order start rung above still answers first). A token's
    # zero-scrap close goes on to the short-close rule further down unchanged.
    if api_token_declares_scrap(current_user, scrap_delta):
        raise HTTPException(status_code=403, detail=API_TOKEN_SCRAP)
    # AS9100D defect traceability: scrap declared at close carries a reason -- a code or
    # non-blank text. Here, after the work-order start rung, rather than as a schema
    # validator, so a held / draft job answers with the gates' 409 first.
    if scrap_delta > 0 and not (
        (completion_data.scrap_reason and completion_data.scrap_reason.strip())
        or completion_data.scrap_reason_code_id is not None
    ):
        raise HTTPException(status_code=422, detail=MSG_SCRAP_REASON_OR_CODE_REQUIRED)
    # Lean Phase 1: resolve the structured scrap code BEFORE any mutation (404 unknown /
    # cross-tenant, 422 inactive). None passes through untouched.
    scrap_code = resolve_scrap_reason_code_or_http(db, company_id, completion_data.scrap_reason_code_id)

    # THE GOOD COUNT IS WHAT THE FLOOR RECORDED (owner ruling 1). Evidence-floored and
    # target-capped by the shared resolver with NO requested quantity: this verb asserts
    # nothing. A client that still sends a larger quantity_complete is told so, rather
    # than having pieces nobody reported booked under its name.
    recorded_good = resolve_absolute_operation_quantity(db, operation, 0.0, target_qty)
    if (
        completion_data.quantity_complete is not None
        and completion_data.quantity_complete > recorded_good + QTY_EPSILON
    ):
        raise HTTPException(
            status_code=409,
            detail=exceeds_recorded_message(operation, completion_data.quantity_complete, recorded_good),
        )

    # The accounting, under the op -> WO locks, against the locked work order's operations
    # (upstream declarations along the operation's chain). INT5: a scrap delta larger than
    # what is still unaccounted means the caller's screen is stale (a crew member reported
    # pieces since it loaded) -- refused rather than over-stating scrap.
    stored_scrap = float(operation.quantity_scrapped or 0)
    before = operation_accounting(work_order, operation, good=recorded_good, scrapped=stored_scrap)
    # More good on record than can have reached the operation once an upstream close
    # declared a short (a desk edit or a reopen-and-re-close upstream put it there). Closing
    # would book units that never existed into the header and the FG receipt; the count is
    # corrected first, at the desk.
    if before.exceeds_ceiling:
        raise HTTPException(status_code=409, detail=good_above_ceiling_message(operation, before))
    if scrap_delta > before.unaccounted + QTY_EPSILON:
        raise HTTPException(
            status_code=409,
            detail=scrap_overdeclare_message(operation, before.unaccounted, scrap_delta),
        )
    acct = operation_accounting(work_order, operation, good=recorded_good, scrapped=stored_scrap + scrap_delta)
    if not acct.is_accounted:
        # Ruling 1: "or the operation stays open". NOTHING has been written. On a PARALLEL work
        # order an earlier whole-order stage's declared short is not credited here, so the
        # message also says not to scrap units this stage never received.
        uncredited = uncredited_upstream_by_operation(work_order, active_work_order_operations(work_order)).get(
            operation.id, 0.0
        )
        raise HTTPException(
            status_code=409,
            detail=short_count_message(operation, replace(acct, uncredited_upstream=uncredited)),
        )
    closing_short = acct.closing_short > QTY_EPSILON

    # Every open entry on the operation -- the caller's own first. Read once: it feeds the
    # acknowledgement check below and the auto-close after the mutation.
    open_entries = (
        db.query(TimeEntry)
        .options(joinedload(TimeEntry.user))
        .filter(
            and_(
                TimeEntry.operation_id == operation_id,
                TimeEntry.company_id == company_id,
                TimeEntry.clock_out.is_(None),
            )
        )
        .order_by((TimeEntry.user_id == current_user.id).desc(), TimeEntry.clock_in.asc())
        .all()
    )
    other_open_entries = [entry for entry in open_entries if entry.user_id != current_user.id]

    missing_steps: Optional[list] = None
    if closing_short:
        # Owner decision 2026-11-07 (its close half): a standing API token may close a full
        # count, never short. Reached only when the short's scrap is already on record -- a
        # token declaring scrap was refused API_TOKEN_SCRAP above. A crew-station badge
        # token is a person and passes.
        if is_api_token_credential(current_user):
            raise HTTPException(status_code=403, detail=API_TOKEN_SHORT_CLOSE)
        # SF1: the auto-close below clocks everyone out WITHOUT counting what they have not
        # reported. On a full count that loses nothing; on a short close it would turn
        # their unreported pieces into the shortfall, so it needs an explicit yes.
        if other_open_entries and not completion_data.acknowledge_open_entries:
            names = [
                operator_display_name(entry.user.first_name, entry.user.last_name) if entry.user else None
                for entry in other_open_entries
            ]
            raise HTTPException(
                status_code=409,
                detail=others_clocked_in_message(operation, [name or "Another operator" for name in names]),
            )
        # Approval is the immutability boundary: a short close clocks out every open entry,
        # and an APPROVED one (approval has no clock-out check) must not get a new clock_out
        # and duration written under it. Refused before any write.
        approved_open = [entry for entry in open_entries if entry.approved is not None]
        if approved_open:
            raise HTTPException(status_code=409, detail=approved_open_entry_message(operation, approved_open))
        # INT6: scrapped serials can never satisfy the per-serial step gate, and there is no
        # serial-level scrap record yet -- refuse with an anti-fabrication message rather
        # than the generic STEPS_INCOMPLETE. Force-complete stays the supervisor path.
        if process_sheet_service.parse_work_order_serials(work_order):
            missing_steps = process_sheet_service.missing_required_steps(db, company_id, operation, work_order)
            if missing_steps:
                missing_serials: list[str] = []
                for step in missing_steps:
                    for serial in step.get("serials") or []:
                        if serial not in missing_serials:
                            missing_serials.append(serial)
                raise HTTPException(
                    status_code=409,
                    detail=serialized_short_message(operation, acct.closing_short, missing_serials),
                )
        # Declaring this short lowers what can reach the later stages of its chain (and, for a
        # component chain, the assembly it feeds): refused when one of them already records
        # more good than that would let through -- correct it first.
        strand = accounting_change_strands(
            work_order,
            active_work_order_operations(work_order),
            changed=operation,
            status=OperationStatus.COMPLETE,
            quantity_short_declared=acct.closing_short,
            quantity_complete=recorded_good,
            quantity_scrapped=stored_scrap + scrap_delta,
        )
        if strand is not None:
            raise HTTPException(status_code=409, detail=accounting_strand_message(strand))

    # Process-sheet completion gate (PR 3): every required (non-INSTRUCTION) snapshot step
    # must carry a live conforming record -- per serial on a serialized WO -- before the
    # close. Evaluated under the row lock, so a concurrent completer re-runs it on the
    # freshest rows. Operations with no snapshot steps are unaffected. Non-optimistic.
    if missing_steps is None:
        missing_steps = process_sheet_service.missing_required_steps(db, company_id, operation, work_order)
    if missing_steps:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "STEPS_INCOMPLETE",
                "detail": "Required process-sheet steps are missing conforming records for this operation",
                "missing": missing_steps,
            },
        )

    # ---- Every refusal is above this line; the mutation starts here. ----
    # The work order's status BEFORE the finalizer may complete it -- the old side of the
    # work-order STATUS_CHANGE row written below when this close finishes the job.
    old_work_order_status = work_order.status.value if work_order.status else None
    old_values = {
        "status": operation.status.value if operation.status else None,
        "quantity_complete": float(operation.quantity_complete or 0),
        "quantity_scrapped": stored_scrap,
        "scrap_reason": operation.scrap_reason,
        "scrap_reason_code_id": operation.scrap_reason_code_id,
        "quantity_short_declared": operation.quantity_short_declared,
    }

    # Auto-start if not already in progress. This IS a start -- which is why the
    # work-order start gate runs above for a READY operation.
    if operation.status != OperationStatus.IN_PROGRESS:
        operation.status = OperationStatus.IN_PROGRESS
        if not operation.actual_start:
            operation.actual_start = datetime.utcnow()
            operation.started_by = current_user.id

    # The recorded good, evidence-floored (SFI-5) -- the same value every check above saw.
    operation.quantity_complete = recorded_good
    scrap_attributed_entry_id: Optional[int] = None
    if scrap_delta > 0:
        operation.quantity_scrapped = stored_scrap + scrap_delta
        # Never-clear semantics, like every other scrap writer: a reason or code is set
        # when this close carries one and is never nulled by one that does not.
        if completion_data.scrap_reason and completion_data.scrap_reason.strip():
            operation.scrap_reason = completion_data.scrap_reason
        if scrap_code is not None:
            operation.scrap_reason_code_id = scrap_code.id
        # INT10: the scrap lands on the CALLER's own open entry -- never on another
        # operator's, and never on an APPROVED one (approval is the immutability boundary).
        # Otherwise it is operation-only and the audit row says so.
        own_entry = next(
            (entry for entry in open_entries if entry.user_id == current_user.id and entry.approved is None),
            None,
        )
        if own_entry is not None:
            own_entry.quantity_scrapped = float(own_entry.quantity_scrapped or 0) + scrap_delta
            if completion_data.scrap_reason and completion_data.scrap_reason.strip():
                own_entry.scrap_reason = completion_data.scrap_reason
            if scrap_code is not None:
                own_entry.scrap_reason_code_id = scrap_code.id
            scrap_attributed_entry_id = own_entry.id
    record_short_declaration(operation, acct)
    operation.updated_at = datetime.utcnow()
    sync_laser_nest_from_operation(operation)

    operation.status = OperationStatus.COMPLETE
    operation.actual_end = datetime.utcnow()
    operation.completed_by = current_user.id

    # Shared finalizer owns the rollup (DUP-5): remaining-ops decision,
    # COMPLETE-vs-release, actual_start/actual_end stamping, qty sync,
    # current_operation_id. Returns the WCs whose capacity to refresh.
    affected_work_centers = finalize_operation_completion(db, work_order, operation)
    work_order_completed = work_order.status == WorkOrderStatus.COMPLETE
    # PERF-5: commit=False joins this scheduling refresh into the handler's single unit of
    # work, so the WO/op state change commits atomically with the audit rows / cost rollup
    # / quality exceptions written below. commit=False skips the in-service WC cache
    # invalidation, so we do it after the terminal commit.
    SchedulingService(db, company_id).update_availability_rates(
        work_center_ids=[wc_id for wc_id in affected_work_centers if wc_id],
        horizon_days=90,
        commit=False,
    )
    work_order.updated_at = datetime.utcnow()

    # Close every open time entry on the operation with its quantities UNTOUCHED. The
    # completion used to credit its own quantity delta to the first open entry, which
    # manufactured labor evidence attributed to an operator who never reported it; the
    # verb records no good pieces now, so there is nothing to credit.
    now = datetime.utcnow()
    for entry in open_entries:
        entry.clock_out = now
        if entry.raw_clock_out is None:
            entry.raw_clock_out = now
        entry.clock_out_source = "operation_complete"  # TimeEntryClockOutSource (provenance)
        if entry.clock_in:
            entry.duration_hours = (now - entry.clock_in).total_seconds() / 3600.0
        # A0.1 adoption telemetry: this completion auto-closes OTHER operators' open
        # entries too, so only FILL a missing channel -- never overwrite an entry's own
        # recorded clock-in channel with the completer's channel.
        if recorded_source and entry.source is None:
            entry.source = recorded_source
    # Crew-station kiosk: surface WHO this completion auto-clocked-out so the client can
    # toast it ("also clocked out: Bob T, Charlie M"). Captured BEFORE the terminal commit
    # while the rows are loaded.
    closed_time_entries = [
        {
            "time_entry_id": entry.id,
            "user_id": entry.user_id,
            "operator_name": (
                operator_display_name(entry.user.first_name, entry.user.last_name) if entry.user else None
            ),
        }
        for entry in open_entries
    ]
    # COST-3 (Batch 7, OPT-IN): accumulate each just-closed entry's duration into
    # operation setup/run hours and work_order.actual_hours -- summed across ALL operators.
    # A flag-read failure must not fail the completion; the savepoint keeps the session usable.
    # Flush first so begin_nested()'s pre-savepoint flush cannot swallow a StaleDataError.
    db.flush()
    rollup_hours = False
    try:
        with db.begin_nested():
            rollup_hours = is_labor_cost_rollup_enabled(company_id, db=db)
    except StaleDataError:
        raise
    except Exception:
        logger.exception(
            "labor-cost flag read failed on shop-floor complete of WO %s; completion is unaffected",
            work_order.id,
        )
        rollup_hours = False
    if rollup_hours:
        rollup_labor_hours_for_closed_entries(work_order, operation, open_entries)

    # The flush mirrors the clock-out twin: the tied-material consumption below issues
    # SELECTs while the version-mapped WorkOrder / WorkOrderOperation rows are dirty, and
    # an AUTOFLUSH StaleDataError raised inside its per-allocation savepoint (or inside the
    # audit row's) would be swallowed instead of surfacing as this handler's 409.
    db.flush()

    # ONE completion row with the before/after counts and the accounting it was decided
    # on. REQUIRED evidence (invariant 2, fail-closed) whenever the close declared a short
    # or scrap: a short close that landed without its audit row is the outcome ruling 1
    # exists to prevent, so the whole unit rolls back and the caller gets a 503. A
    # full-count close keeps the best-effort row it always had. The request-scoped
    # AuditService is INJECTED so every row carries ip_address / user_agent.
    good_text = f"{round(recorded_good, 6):g}"
    audit_kwargs = {
        "action": "COMPLETE_OPERATION",
        "resource_type": "work_order_operation",
        "resource_id": operation_id,
        "description": (
            f"Completed operation {operation.operation_number} on WO {work_order.work_order_number}. "
            f"Qty: {good_text}/{round(target_qty, 6):g}, scrapped {round(float(operation.quantity_scrapped or 0), 6):g}"
            + (f". Notes: {completion_data.notes}" if completion_data.notes else "")
        ),
        "old_values": old_values,
        "new_values": {
            "status": OperationStatus.COMPLETE.value,
            "quantity_complete": float(operation.quantity_complete or 0),
            "quantity_scrapped": float(operation.quantity_scrapped or 0),
            "scrap_reason": operation.scrap_reason,
            "scrap_reason_code_id": operation.scrap_reason_code_id,
            "quantity_short_declared": operation.quantity_short_declared,
        },
        "extra_data": {
            **accounting_extra_data(acct),
            "scrap_declared_at_close": scrap_delta,
            "closed_short": closing_short,
            "scrap_attributed_to_time_entry_id": scrap_attributed_entry_id,
            "acknowledged_open_entries": (
                [entry.id for entry in other_open_entries]
                if closing_short and completion_data.acknowledge_open_entries
                else []
            ),
        },
    }
    if closing_short or scrap_delta > 0:
        with required_audit(db, COMPLETION_AUDIT_UNAVAILABLE):
            audit.log_required(**audit_kwargs)
    else:
        audit.log(**audit_kwargs)
    # When this close finished the work order's last open operation the finalizer flipped
    # the WORK ORDER to COMPLETE too, and its twins (clock-out, the office close) each record
    # that transition. This verb used to write only the operation row, so a job closed from
    # the floor -- including one on hold or in draft, whose running work stays closable --
    # reached COMPLETE (FG receipt included) with nothing on the work order's own chain.
    # Same tier as the twins: best-effort.
    if work_order_completed:
        audit.log_status_change(
            resource_type="work_order",
            resource_id=work_order.id,
            resource_identifier=work_order.work_order_number,
            old_status=old_work_order_status,
            new_status=WorkOrderStatus.COMPLETE.value,
            description=f"Completed work order {work_order.work_order_number} via shop-floor completion",
        )

    # Material consumption (incremental): deplete THIS operation's tied material as soon
    # as the operation is COMPLETE -- one laser operation is one nest, and its sheet leaves
    # stock when the nest closes. Its input is now the real accounted count (good + the
    # scrap declared), never an asserted target. A terminal parent WO was refused above.
    # Writes NOTHING when the operation is untied; the whole-WO reconcile in
    # apply_completion_inventory_effects below remains the self-heal. Placed BEFORE the
    # work-order-completion block so apply_completion_cost_rollup sees these ledger rows.
    apply_operation_completion_inventory_effects(
        db, work_order, operation, user_id=current_user.id, company_id=company_id, audit=audit
    )

    # EVT-2: emit the uniform completion OperationalEvents in-process (before the
    # terminal commit so they land atomically with the status change).
    emit_operation_completed_event(
        db,
        company_id=company_id,
        work_order=work_order,
        operation=operation,
        user_id=current_user.id,
        source_module="shop_floor",
        source=recorded_source,
    )
    if work_order_completed:
        emit_work_order_completed_event(
            db,
            company_id=company_id,
            work_order=work_order,
            user_id=current_user.id,
            source_module="shop_floor",
            source=recorded_source,
        )
        # Batch 6 / rank 9 (INV-1/INV-2/INV-3/TRACE-2/TRACE-3): FG receipt (always,
        # lot-only, idempotent) + gated backflush, atomic with this completion. The FG
        # quantity is the header the finalizer just set -- after a declared short, what
        # actually left the last stage.
        apply_completion_inventory_effects(db, work_order, user_id=current_user.id, company_id=company_id, audit=audit)
        # Batch 7 / rank 10 (COST-1/COST-2/COST-4/COST-5): OPT-IN (default OFF) labor
        # hour + actual-cost + JobCost rollup, atomic with completion.
        apply_completion_cost_rollup(db, work_order, company_id=company_id, user_id=current_user.id, audit=audit)

    # Batch 4 / rank 7 (QG-1/3, BLK-2): warn-and-record on a completion. Read-only
    # evaluation against the locked op + WO; each unsatisfied gate gets a tamper-evident
    # audit row + warning event committed atomically below. Never blocks.
    quality_exceptions: list[QualityException] = evaluate_and_record_completion_quality_exceptions(
        db,
        company_id=company_id,
        work_order=work_order,
        operation=operation,
        audit=audit,
        user=current_user,
        source="complete_operation",
    )
    # Batch 7 data-quality signal (no_labor_recorded): when the WO completes with one or
    # more operations that recorded ZERO labor, surface it on the SAME quality_exceptions
    # channel (audit + warning event). Warn-only, never blocks.
    if work_order_completed:
        quality_exceptions = quality_exceptions + evaluate_and_record_labor_data_quality(
            db,
            company_id=company_id,
            work_order=work_order,
            audit=audit,
            user=current_user,
            source="complete_operation",
        )
    # G1 ADVANCE: when THIS WO (a laser child) just completed, surface a signal on its
    # parent iff every laser child is now terminal. Signal-only.
    if work_order_completed:
        parent = find_parent_to_advance(db, work_order, company_id)
        if parent is not None:
            record_parent_children_complete(
                db,
                parent_work_order=parent,
                child_work_order=work_order,
                company_id=company_id,
                user_id=current_user.id,
                audit=audit,
                source="completion",
            )

    try:
        db.commit()
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="This operation was modified concurrently. Refresh and retry the completion.",
        ) from exc
    db.refresh(operation)

    # PERF-5: the scheduling refresh ran with commit=False (joined to this handler's
    # unit of work), so it skipped the in-service WC cache invalidation -- do it here,
    # after the terminal commit succeeded, so the cache reflects the freed capacity.
    invalidate_work_centers_cache()

    # EVT-3: on WO COMPLETE, enqueue the tenant-scoped notification + webhook
    # dispatch in the ARQ worker. After commit + best-effort so it can never fail
    # the already-committed completion.
    if work_order_completed:
        enqueue_work_order_completion_signals(work_order_id=work_order.id, company_id=company_id, status="COMPLETE")

    if operation.work_center_id:
        safe_broadcast(
            broadcast_shop_floor_update,
            operation.work_center_id,
            {
                "event": "operation_completed",
                "work_order_id": work_order.id,
                "operation_id": operation.id,
                "is_fully_complete": True,
            },
            company_id=company_id,
        )
    safe_broadcast(
        broadcast_work_order_update,
        work_order.id,
        {
            "event": "operation_completed",
            "operation_id": operation.id,
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
            "is_fully_complete": True,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "operation_completed",
            "work_order_id": work_order.id,
            "operation_id": operation.id,
            "is_fully_complete": True,
        },
        company_id=company_id,
    )

    return {
        "message": "Operation completed",
        "operation": {
            "id": operation.id,
            "status": operation.status.value,
            "quantity_complete": operation.quantity_complete,
            "quantity_scrapped": operation.quantity_scrapped,
            # Owner ruling 1: units of the target that never reached this operation, and
            # the short this close declared (null on a full count).
            "upstream_quantity_short": acct.upstream_short,
            "quantity_short_declared": operation.quantity_short_declared,
            "actual_start": to_utc_iso(operation.actual_start),
            "actual_end": to_utc_iso(operation.actual_end),
        },
        "work_order": {
            "id": work_order.id,
            "status": work_order.status.value,
            "quantity_complete": work_order.quantity_complete,
        },
        # Always true on a 200: this verb closes or refuses, it never records progress.
        "is_fully_complete": True,
        # Warn-and-record (Batch 4 / rank 7): unsatisfied quality gates at completion.
        "quality_exceptions": [exc.as_dict() for exc in quality_exceptions],
        # Crew-station kiosk: the open entries this completion auto-closed.
        "closed_time_entries": closed_time_entries,
        # Kiosk complete modal ("ROUTES TO"): the next routing step, null on the
        # last operation.
        "next_operation": _next_operation_payload(db, operation, company_id),
    }


@router.get("/operations/{operation_id}")
def get_operation_details(
    operation_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get detailed information about a specific operation"""
    operation = (
        db.query(WorkOrderOperation)
        .options(
            joinedload(WorkOrderOperation.work_order).joinedload(WorkOrder.part),
            joinedload(WorkOrderOperation.work_center),
            selectinload(WorkOrderOperation.laser_nest).selectinload(LaserNest.document),
            selectinload(WorkOrderOperation.laser_nest).selectinload(LaserNest.parts).joinedload(LaserNestPart.part),
        )
        .filter(
            WorkOrderOperation.id == operation_id,
            WorkOrderOperation.company_id == company_id,
        )
        .first()
    )

    if not operation:
        raise HTTPException(status_code=404, detail="Operation not found")

    wo = operation.work_order
    wc = operation.work_center

    # Get all operations for this work order
    all_ops = (
        db.query(WorkOrderOperation)
        .options(
            joinedload(WorkOrderOperation.work_order),
            selectinload(WorkOrderOperation.laser_nest).selectinload(LaserNest.document),
            selectinload(WorkOrderOperation.laser_nest).selectinload(LaserNest.parts).joinedload(LaserNestPart.part),
        )
        .filter(
            WorkOrderOperation.work_order_id == wo.id,
            WorkOrderOperation.company_id == company_id,
        )
        .order_by(WorkOrderOperation.sequence)
        .all()
    )
    wo.operations = all_ops
    # Reconcile-on-read: a concurrent-write conflict here is benign (idempotent),
    # so it must NOT 500 the details read -- _reconcile_and_commit swallows StaleDataError.
    # AUD-3: terminal reconcile-driven transitions are audited to the requesting user.
    _reconcile_and_commit(db, [wo], current_user, company_id)

    # Get recent history (audit logs). The operation is already tenant-validated
    # above; the company_id filter is defense-in-depth now that audit rows are
    # tenant-tagged.
    history = (
        db.query(AuditLog)
        .filter(
            and_(
                AuditLog.resource_type == "work_order_operation",
                AuditLog.resource_id == operation_id,
                AuditLog.company_id == company_id,
            )
        )
        .order_by(AuditLog.timestamp.desc())
        .limit(10)
        .all()
    )

    # Each sibling is judged against its own station. Passing the focused
    # operation's work_center_id would stamp "does not belong to this work
    # center" onto every sibling that lives on another machine.
    attach_operation_nest_units(db, company_id, all_ops)

    refusal_by_op = floor_refusal_fields_for_operations(
        db,
        all_ops,
        company_id=company_id,
        user=current_user,
    )

    return {
        "operation": {
            "id": operation.id,
            "operation_number": operation.operation_number,
            "name": operation.name,
            "description": operation.description,
            "status": operation.status.value,
            "quantity_ordered": operation_target_quantity(operation, wo),
            "work_order_quantity_ordered": wo.quantity_ordered,
            "component_quantity": operation.component_quantity,
            "quantity_complete": operation.quantity_complete,
            "quantity_scrapped": operation.quantity_scrapped,
            "laser_nest": _laser_nest_payload(operation, current_user),
            "setup_instructions": operation.setup_instructions,
            "run_instructions": operation.run_instructions,
            "setup_time_hours": operation.setup_time_hours,
            "run_time_hours": operation.run_time_hours,
            "actual_setup_hours": operation.actual_setup_hours,
            "actual_run_hours": operation.actual_run_hours,
            "actual_start": to_utc_iso(operation.actual_start),
            "actual_end": to_utc_iso(operation.actual_end),
            "requires_inspection": operation.requires_inspection,
            "inspection_type": operation.inspection_type,
            "inspection_complete": operation.inspection_complete,
            **_operation_check_in_state(db, operation),
            **(refusal_by_op.get(operation.id) or {}),
        },
        "work_order": {
            "id": wo.id,
            "work_order_number": wo.work_order_number,
            "status": wo.status.value,
            "quantity_ordered": wo.quantity_ordered,
            "quantity_complete": wo.quantity_complete,
            "due_date": wo.due_date.isoformat() if wo.due_date else None,
            "customer_name": wo.customer_name,
            "customer_po": wo.customer_po,
            "unit_number": wo.unit_number,
            "batch": batch_status_for_work_order(db, company_id, wo.id),
            "notes": wo.notes,
            "special_instructions": wo.special_instructions,
            "part": {
                "part_number": wo.part.part_number if wo.part else None,
                "name": wo.part.name if wo.part else None,
                "description": wo.part.description if wo.part else None,
            },
        },
        "work_center": {
            "id": wc.id if wc else None,
            "name": wc.name if wc else None,
            "code": wc.code if wc else None,
        },
        "all_operations": [
            {
                "id": op.id,
                "sequence": op.sequence,
                "operation_number": op.operation_number,
                "name": op.name,
                "status": op.status.value,
                "quantity_ordered": operation_target_quantity(op, wo),
                "work_order_quantity_ordered": wo.quantity_ordered,
                "component_quantity": op.component_quantity,
                "quantity_complete": op.quantity_complete,
                "quantity_scrapped": op.quantity_scrapped,
                "laser_nest": _laser_nest_payload(op, current_user),
                "actual_setup_hours": op.actual_setup_hours,
                "actual_run_hours": op.actual_run_hours,
                "actual_start": to_utc_iso(op.actual_start),
                "actual_end": to_utc_iso(op.actual_end),
                "started_by": op.started_by,
                "completed_by": op.completed_by,
                "is_current": op.id == operation_id,
                **_operation_check_in_state(db, op),
                **(refusal_by_op.get(op.id) or {}),
            }
            for op in all_ops
        ],
        "history": [
            {
                "action": h.action,
                "details": h.description,
                "created_at": to_utc_iso(h.timestamp),
            }
            for h in history
        ],
    }


@router.put("/operations/{operation_id}/hold")
def put_operation_on_hold(
    operation_id: int,
    hold_data: Optional[OperationHoldRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    # Request-scoped (B8): the chain row must carry the caller's ip/user_agent.
    audit: AuditService = Depends(get_audit_service),
):
    """Put an operation on hold.

    The body is optional and backward-compatible. When present it carries the
    structured hold details -- ``category`` / ``severity`` / ``note``. Nest holds
    retain that reason without creating a blocker; other operations still file
    a WorkOrderBlocker for a note or non-OTHER category. It also accepts the optional
    ``source`` adoption-telemetry channel (kiosk | desktop | scanner | backfill;
    ``import`` is rejected with 422 -- reserved for the bulk-migration loaders -- and a
    kiosk-scoped operator token forces ``kiosk``) that tags the emitted event and fills
    the channel on any open time entries the hold auto-closes (never overwriting a
    recorded one).
    """
    operation = hold_operation_command(db, current_user, company_id, operation_id, hold_data, audit)
    db.commit()

    work_order = operation.work_order
    if operation.work_center_id:
        safe_broadcast(
            broadcast_shop_floor_update,
            operation.work_center_id,
            {
                "event": "operation_hold",
                "work_order_id": work_order.id if work_order else None,
                "operation_id": operation.id,
            },
            company_id=company_id,
        )
    if work_order:
        safe_broadcast(
            broadcast_work_order_update,
            work_order.id,
            {
                "event": "operation_hold",
                "operation_id": operation.id,
                "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
            },
            company_id=company_id,
        )
        safe_broadcast(
            broadcast_dashboard_update,
            {
                "event": "operation_hold",
                "work_order_id": work_order.id,
                "operation_id": operation.id,
            },
            company_id=company_id,
        )

    return {"message": "Operation placed on hold", "status": operation.status.value}


@router.put("/operations/{operation_id}/resume")
def resume_operation(
    operation_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    # Request-scoped (B8): the chain row must carry the caller's ip/user_agent.
    audit: AuditService = Depends(get_audit_service),
):
    """Resume an operation that was on hold.

    TWO REFUSALS, then a restore that cannot promote.

    1. ``ON_HOLD`` is overloaded: a CANCELLED (soft-deleted) laser nest parks its
       operation there as a tombstone. Resuming one would undo a soft delete from
       the front end -- see ``dispatch_service.cancelled_nest_exists``. 409.
    2. The op has to actually be on hold. 400, as before.

    RESTORE, NOT PROMOTE. This used to set ``IN_PROGRESS if actual_start else
    READY``, but the hold path refuses only COMPLETE -- a PENDING operation can
    be held -- so that derivation turned Resume into a release: one tap moved an
    unstarted, unreleased operation to READY and onto the dispatch board and the
    kiosk queue. Release is the authorization step and the record of WHO
    authorized production (the standing owner decision written into
    ``_promote_stranded_ready_operations``), so a resume must not perform one.
    The floor is now PENDING, and the lift back to READY is delegated to
    ``promote_ready_operations`` -- THE promotion rule, the same one WO release,
    operation completion and the read-path heal all run -- which grants READY
    only where a board read would have granted it anyway. So:

    * started before the hold (``actual_start``) -> IN_PROGRESS, as before;
    * READY before the hold on a live, released WO -> PENDING then straight back
      to READY, net zero;
    * PENDING before the hold, or a DRAFT/terminal parent, or a predecessor that
      is still incomplete -> PENDING. It stays off the board, which is where an
      unreleased or blocked operation belongs.

    An exact pre-hold status is NOT recoverable today: no ``held_from_status``
    column exists, and the two records the hold paths write (the ``operation_hold``
    event, the blocker) are both best-effort emits, so neither is a state source a
    transition may depend on. Recomputing from the promotion authority needs no
    schema change and cannot reach a state a subsequent board poll would not.

    RESPONSE DISCLOSURE. ``open_blockers`` carries the blockers this resume did
    NOT resolve, and their ``title`` is caller-supplied free text. It is WITHHELD
    from a crew-station caller (a badge-minted ``scope="kiosk"`` token, i.e. a tap
    on the shared unattended tablet) exactly as the queue read withholds it, with
    ``has_note`` / ``free_text_withheld`` in its place -- see
    :func:`_resume_open_blocker_payload`. The single-operator kiosk and the
    desktop are identified sessions and keep it.
    """
    operation = (
        db.query(WorkOrderOperation)
        .options(joinedload(WorkOrderOperation.work_order))
        .filter(WorkOrderOperation.id == operation_id, WorkOrderOperation.company_id == company_id)
        .first()
    )

    if not operation:
        raise HTTPException(status_code=404, detail="Operation not found")

    # Refusal 1: a cancelled-nest tombstone is deleted work, not held work. Checked
    # BEFORE the status check so the caller gets the accurate reason (both look
    # like ON_HOLD from outside) and before any mutation.
    if dispatch_service.operation_has_cancelled_nest(db, company_id, operation.id):
        raise HTTPException(
            status_code=409,
            detail="This nest was cancelled; its operation cannot be resumed.",
        )

    if operation.status != OperationStatus.ON_HOLD:
        raise HTTPException(status_code=400, detail="Operation is not on hold")

    # BLK-4 (warn-and-record): resuming an op does NOT resolve the blocker(s) that
    # put it on hold (resolution stays owned by the blocker resolve/dismiss flow), so
    # surface any still-open blocker on the response so the operator/dashboard is
    # warned that operation status and blocker status are about to diverge. Read-only.
    open_blockers = (
        db.query(WorkOrderBlocker)
        .filter(
            WorkOrderBlocker.company_id == company_id,
            WorkOrderBlocker.operation_id == operation.id,
            WorkOrderBlocker.status.in_([WorkOrderBlockerStatus.OPEN.value, WorkOrderBlockerStatus.ACKNOWLEDGED.value]),
        )
        .all()
    )

    # Restore, never promote (see the docstring). Labor evidence wins outright:
    # an operation that was already running goes back to running.
    previous_status = operation.status.value
    if operation.actual_start:
        operation.status = OperationStatus.IN_PROGRESS
        operation.updated_at = datetime.utcnow()
    else:
        # A DRAFT parent is never promoted from here, for the same reason the
        # read-path heal refuses it: Release is the authorization step, so neither
        # a poll nor a resume may put unreleased work on the board. A terminal
        # parent likewise stays off it.
        parent = operation.work_order
        promotable = (
            parent is not None and parent.status not in TERMINAL_WO_STATUSES and parent.status != WorkOrderStatus.DRAFT
        )
        # promote_ready_operations needs EVERY operation of the work order -- it is
        # both the write set and the predecessor snapshot. Loaded before the write
        # below so autoflush cannot bump this row's optimistic-lock version twice
        # for one resume.
        siblings: list[WorkOrderOperation] = []
        if promotable:
            siblings = (
                db.query(WorkOrderOperation)
                .filter(
                    WorkOrderOperation.work_order_id == operation.work_order_id,
                    WorkOrderOperation.company_id == company_id,
                )
                .all()
            )
        operation.status = OperationStatus.PENDING
        # Stamped BEFORE the promotion below, not after it: the promotion's event
        # emit flushes, and a row that is already fully written flushes as ONE
        # UPDATE -- which is what keeps a single resume worth a single
        # optimistic-lock version bump, the same property the sibling load above
        # is ordered to preserve.
        operation.updated_at = datetime.utcnow()
        if promotable and parent is not None:
            # `db` is passed so each PENDING -> READY flip emits its
            # `operation_ready` event, exactly as the other three promotion seams
            # (WO release, operation completion, the read-path heal) do.
            #
            # This used to pass db=None to "avoid restarting the Lean queue-time
            # clock". That reason was false: `flow_metrics_service` reads
            # `func.min(occurred_at)` per operation, so a later event on an op that
            # already has one is ignored and the original ready time still anchors
            # queue time. Suppressing the emit was therefore not protective -- it
            # was the opposite. It promotes every startable PENDING SIBLING too
            # (the rule's contract), and for those the suppressed event was their
            # FIRST: the read-path heal only emits when it flips a PENDING row, and
            # these are already READY, so nothing would ever emit it. Their queue
            # time became permanently unmeasurable and `op.ready` never fired for
            # them. The cost of emitting is one duplicate `operation_ready` on the
            # resumed op per hold/resume cycle -- metrically inert (min), and
            # `op.ready` ships with no default channels, so it notifies only a user
            # who opted in, for whom "ready again" is true.
            #
            # user_id=None deliberately, matching the completion and reconcile
            # seams: the operator tapped RESUME, they did not authorize production.
            # Release is the authorization step, and attributing a READY flip
            # (least of all a sibling's) to the resuming operator would record an
            # act they did not perform. Only `release_first_ready_operation` has a
            # human behind its promotion.
            #
            # The promotion reaches no new state either way: the read-path heal
            # runs the identical rule on every dispatch-board and kiosk load, so a
            # sibling this flips was already one poll away.
            promote_ready_operations(parent, siblings, db=db, user_id=None)

    # Audit as a STATUS CHANGE, not a prose row: resume went from one desktop call
    # site to a shop-wide floor verb on both kiosks, so the row has to carry the
    # before -> after states in old_values/new_values rather than a description
    # that omits them -- which also makes the "restore, never promote" rule above
    # auditable after the fact.
    #
    # ``transition`` replaces the discriminating power the old bespoke
    # "RESUME_OPERATION" action carried: the action is now the generic
    # STATUS_CHANGE, so the verb has to live somewhere queryable.
    # BLK-4: any still-open blocker rides alongside it, recording that the op was
    # resumed while its blocker(s) remained open.
    resume_extra: dict = {"transition": "resume_operation"}
    if open_blockers:
        resume_extra["open_blocker_ids"] = [b.id for b in open_blockers]
    audit.log_status_change(
        resource_type="work_order_operation",
        resource_id=operation_id,
        resource_identifier=str(operation.operation_number or operation_id),
        old_status=previous_status,
        new_status=operation.status.value,
        description=f"Resumed operation {operation.operation_number}",
        extra_data=resume_extra,
    )
    if operation.work_order:
        OperationalEventService(db).emit_best_effort(
            company_id=company_id,
            event_type="operation_resumed",
            source_module="shop_floor",
            entity_type="work_order_operation",
            entity_id=operation.id,
            work_order_id=operation.work_order.id,
            operation_id=operation.id,
            user_id=current_user.id,
            severity="info",
            event_payload={
                "work_order_number": operation.work_order.work_order_number,
                "operation_name": operation.name,
            },
        )

    db.commit()

    work_order = operation.work_order
    if operation.work_center_id:
        safe_broadcast(
            broadcast_shop_floor_update,
            operation.work_center_id,
            {
                "event": "operation_resumed",
                "work_order_id": work_order.id if work_order else None,
                "operation_id": operation.id,
            },
            company_id=company_id,
        )
    if work_order:
        safe_broadcast(
            broadcast_work_order_update,
            work_order.id,
            {
                "event": "operation_resumed",
                "operation_id": operation.id,
                "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
            },
            company_id=company_id,
        )
        safe_broadcast(
            broadcast_dashboard_update,
            {
                "event": "operation_resumed",
                "work_order_id": work_order.id,
                "operation_id": operation.id,
            },
            company_id=company_id,
        )

    # DISCLOSURE GATE, the write-path twin of the one on the queue read. A
    # badge-minted crew-station operator token (scope == "kiosk") is a tap on the
    # SHARED, unattended tablet, and the screen this response drives
    # (KioskBlockerStillOpenScreen) is built to persist -- it takes an explicit tap
    # to leave, bounded only by the 90s idle reset. `title` is caller-supplied free
    # text (`WorkOrderBlockerCreate.title`; the server composes one only when the
    # caller supplies none), so an office-created blocker reading "NCR-1042 cracked
    # welds -- ACME rejected lot" would sit on a public screen. Withheld here for
    # exactly the reason it is withheld from the queue payload.
    #
    # `_token_scope` identifies the crew station EXACTLY: the single-operator kiosk
    # runs on the operator's own session (scope unset) and legitimately keeps the
    # text, as does the desktop.
    resume_free_text = getattr(current_user, "_token_scope", None) != "kiosk"
    return {
        "message": "Operation resumed",
        "status": operation.status.value,
        # BLK-4: warn that these blockers are still open even though the op resumed.
        "open_blockers": [
            _resume_open_blocker_payload(b, operation=operation, include_free_text=resume_free_text)
            for b in open_blockers
        ],
    }


INSPECTION_AUDIT_UNAVAILABLE = (
    "The audit record for this inspection sign-off could not be saved; nothing was signed off. Retry."
)


@router.post("/operations/{operation_id}/inspection", response_model=OperationInspectionResponse)
def mark_operation_inspected(
    operation_id: int,
    inspection_data: OperationInspectionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR, UserRole.QUALITY])
    ),
    company_id: int = Depends(get_current_company_id),
    # Request-scoped (B8): the chain row must carry the caller's ip/user_agent.
    audit: AuditService = Depends(get_audit_service),
):
    """Sign off an operation's in-process inspection (QG-2 writer).

    The ONLY writer of ``WorkOrderOperation.inspection_complete`` (the generic operation
    ``PUT`` refuses the field). Flips it true and writes a REQUIRED ``MARK_OPERATION_INSPECTED``
    audit row in the same transaction -- the audit row is the record of who signed and when,
    since the operation carries no inspected-by / inspected-at column -- so a later completion
    stops raising the ``inspection_incomplete`` exception. If the audit row cannot be written
    nothing is saved (503).

    Tenant-scoped (the operation must belong to the active company, on a work order that is not
    deleted -- 404 otherwise) and RBAC-gated to ADMIN / MANAGER / SUPERVISOR / QUALITY, the roles
    that perform or sign off inspection (there is no separate INSPECTOR role). A standing API
    token is refused 403 before anything is read: signing an inspection is a person's judgment,
    as an FAI final disposition is. Signing an operation that is already signed is allowed and
    records a further audit row; nothing ever clears the flag.

    FAI-pass auto-wire is DEFERRED: the FAI/NCR tables carry no ``operation_id`` FK,
    so an FAI passing cannot be linked back to a specific operation without a schema
    change. In warn-and-record mode the manual writer is sufficient (nothing is blocked).
    """
    if is_api_token_credential(current_user):
        raise HTTPException(status_code=403, detail=API_TOKEN_INSPECTION_SIGN_OFF)

    operation = (
        db.query(WorkOrderOperation)
        .options(joinedload(WorkOrderOperation.work_order))
        .filter(WorkOrderOperation.id == operation_id, WorkOrderOperation.company_id == company_id)
        .first()
    )
    work_order = operation.work_order if operation else None
    # A deleted work order's operations are not signable: the tombstone hides the job everywhere
    # else, and a sign-off on it would be evidence for work nobody can see.
    if not operation or not work_order or work_order.is_deleted:
        raise HTTPException(status_code=404, detail="Operation not found")
    # A skipped step never ran, so there is nothing to have inspected: a sign-off on it would be
    # quality evidence for work that did not happen. Restoring the step reopens it to sign-off.
    if operation.status == OperationStatus.SKIPPED:
        raise HTTPException(status_code=409, detail=MSG_OPERATION_SKIPPED)

    was_complete = bool(operation.inspection_complete)
    old_type = operation.inspection_type
    operation.inspection_complete = True
    if inspection_data.inspection_type:
        operation.inspection_type = inspection_data.inspection_type
    operation.updated_at = datetime.utcnow()

    # Tamper-evident audit row for the inspection sign-off (who/when/what). REQUIRED: flushed
    # (not committed) so it commits atomically with the flag, and a failure rolls both back.
    note_suffix = f". Notes: {inspection_data.notes}" if inspection_data.notes else ""
    type_suffix = f" ({inspection_data.inspection_type})" if inspection_data.inspection_type else ""
    with required_audit(db, INSPECTION_AUDIT_UNAVAILABLE):
        entry = audit.log_required(
            action="MARK_OPERATION_INSPECTED",
            resource_type="work_order_operation",
            resource_id=operation.id,
            resource_identifier=operation.operation_number,
            description=(
                f"Recorded inspection complete{type_suffix} for operation {operation.operation_number}"
                f" on WO {work_order.work_order_number}" + note_suffix
            ),
            new_values={"inspection_complete": True, "inspection_type": operation.inspection_type},
            old_values={"inspection_complete": was_complete, "inspection_type": old_type},
            extra_data={
                "work_order_id": work_order.id,
                "work_order_number": work_order.work_order_number,
                "notes": inspection_data.notes,
            },
        )
    signed_off_at = entry.timestamp or datetime.utcnow()

    # Read before the emit, so reporting a failed emit never touches the session again.
    signal_context = {
        "company_id": company_id,
        "user_id": current_user.id,
        "work_order_id": work_order.id,
        "operation_id": operation.id,
    }
    try:
        OperationalEventService(db).emit(
            company_id=company_id,
            event_type="operation_inspected",
            source_module="shop_floor",
            entity_type="work_order_operation",
            entity_id=operation.id,
            work_order_id=work_order.id,
            operation_id=operation.id,
            user_id=current_user.id,
            severity="info",
            event_payload={
                "work_order_number": work_order.work_order_number,
                "operation_name": operation.name,
                "inspection_type": inspection_data.inspection_type,
            },
        )
    except Exception as exc:  # signal emission must not break the write -- but it must be seen
        report_absorbed_exception(
            logger,
            "operation_inspected signal emit failed; the inspection sign-off continues",
            exc,
            context=signal_context,
        )

    db.commit()
    db.refresh(operation)

    if operation.work_center_id:
        safe_broadcast(
            broadcast_shop_floor_update,
            operation.work_center_id,
            {
                "event": "operation_inspected",
                "work_order_id": work_order.id,
                "operation_id": operation.id,
            },
            company_id=company_id,
        )

    return OperationInspectionResponse(
        message="Operation inspection recorded",
        operation_id=operation.id,
        work_order_id=work_order.id,
        requires_inspection=bool(operation.requires_inspection),
        inspection_complete=bool(operation.inspection_complete),
        inspection_type=operation.inspection_type,
        signed_off_by_id=current_user.id,
        signed_off_by_name=current_user.full_name,
        signed_off_at=signed_off_at,
    )


# ============================================================================
# Process-sheet step execution (PR 3 of docs/PROCESS_SHEETS_SCOPE.md).
#
# Snapshot steps live on wo_operation_steps (copied at WO creation); captured
# evidence is APPEND-ONLY operation_step_records (corrections supersede, never
# mutate). These paths sit under /shop-floor on purpose: badge-minted
# kiosk-scoped operator tokens are path-fenced to this prefix (deps.py), so
# crew-station operators can read steps, record values and upload PHOTO/FILE
# evidence with ZERO fence changes — including the attachment endpoint below,
# which exists precisely because the fence blocks /documents/upload.
# ============================================================================


def _get_operation_and_work_order(
    db: Session, operation_id: int, company_id: int
) -> tuple[WorkOrderOperation, WorkOrder]:
    """Tenant-scoped operation + parent WO fetch shared by the step endpoints."""
    operation = (
        db.query(WorkOrderOperation)
        .options(joinedload(WorkOrderOperation.work_order))
        .filter(
            WorkOrderOperation.id == operation_id,
            WorkOrderOperation.company_id == company_id,
        )
        .first()
    )
    if not operation:
        raise HTTPException(status_code=404, detail="Operation not found")
    work_order = operation.work_order
    if not work_order or work_order.is_deleted:
        raise HTTPException(status_code=404, detail="Work order not found for this operation")
    return operation, work_order


def _require_step_recordable(operation: WorkOrderOperation, work_order: WorkOrder) -> None:
    """Rung 1 of the capture ladder, mirroring the sibling predicates exactly:
    a TERMINAL parent WO is a state conflict (409, same shape as complete_operation's
    G6-A guard); a non-IN_PROGRESS operation is bad input (400, same rule as
    report_operation_production — step data is captured while running the op)."""
    if work_order.status in TERMINAL_WO_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=f"cannot record step data: work order is {work_order.status.value}",
        )
    if operation.status != OperationStatus.IN_PROGRESS:
        raise HTTPException(status_code=400, detail="Operation must be in progress to record step data")


def _record_source(current_user: User, client_source: Optional[TimeEntrySource]) -> Optional[str]:
    """Adoption-telemetry channel for step records — TimeEntry's exact trust model (PR 4).

    Mirrors clock-in: the client-reported channel is stored verbatim, or NULL when
    omitted (the server never GUESSES a channel), EXCEPT where the credential is
    authoritative — a badge-minted crew-station operator token (scope == "kiosk")
    ALWAYS records KIOSK regardless of any hint. Values are fenced to the
    TimeEntrySource vocabulary by the request schema (422 on anything else)."""
    if getattr(current_user, "_token_scope", None) == "kiosk":
        return TimeEntrySource.KIOSK.value
    return client_source.value if client_source else None


@router.get("/operations/{operation_id}/steps", response_model=OperationStepsViewResponse)
def get_operation_steps(
    operation_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Snapshot steps (ordered by sequence) + live records + per-serial completeness.

    Read-only; available in any operation/WO state so the kiosk can show the trail
    on held or completed jobs too. ``completeness`` maps step_id -> serial -> satisfied
    for serialized WOs; ``steps_total``/``steps_recorded`` are the required-step chip
    numbers (the work-center queue carries the same pair per item). A record's
    ``attachment_document_id`` is null when the caller may not open that document
    (its access level).
    """
    operation, work_order = _get_operation_and_work_order(db, operation_id, company_id)
    view = process_sheet_service.build_steps_view(db, company_id, operation, work_order)
    # A record's photo / file the caller may not open (its access level) is reported as no
    # attachment id: serialized here, so the ORM row itself is never touched.
    attached = [
        record.attachment_document_id
        for step in view["steps"]
        for record in step["records"]
        if record.attachment_document_id is not None
    ]
    if attached:
        visible = visible_document_ids(db, company_id, current_user, attached)
        for step in view["steps"]:
            serialized = []
            for record in step["records"]:
                row = OperationStepRecordResponse.model_validate(record)
                if row.attachment_document_id is not None and row.attachment_document_id not in visible:
                    row.attachment_document_id = None
                serialized.append(row)
            step["records"] = serialized
    return view


@router.post(
    "/operations/{operation_id}/steps/{step_id}/records",
    response_model=OperationStepRecordResponse,
    status_code=201,
)
def record_operation_step(
    operation_id: int,
    step_id: int,
    data: OperationStepRecordCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Capture one step record (AS9100D objective evidence; append-only).

    Validation ladder (service): WO not terminal (409) -> operation IN_PROGRESS (400)
    -> step belongs to operation (404) / INSTRUCTION takes no records (400) -> serial
    required+valid on serialized WOs (400) -> gauge (PR 4: the reference resolves from
    ``equipment_id`` OR ``equipment_code`` — the gauge's MARKED identifier, the kiosk
    scan/type path since operator tokens can't list /equipment; both -> 400, unknown
    code -> 404. ``requires_gauge`` measurement steps demand a MANDATORY
    calibration-current gauge — 400 missing / 409 ``GAUGE_OUT_OF_CAL``; other steps
    keep the optional tenant-valid passthrough) -> type-shaped value (400) ->
    MEASUREMENT out-of-tolerance REFUSED (409 ``OUT_OF_TOLERANCE``, no row). PR 4 also
    freezes the warn-and-record operator-qualification snapshot onto the record, feeds
    the SPC point for conforming measurements wired to a characteristic, and echoes
    the resolved gauge as ``gauge: {equipment_id, equipment_code, name}``. Audited
    before commit.
    """
    operation, work_order = _get_operation_and_work_order(db, operation_id, company_id)
    _require_step_recordable(operation, work_order)
    step = process_sheet_service.get_wo_step_or_404(db, company_id, operation.id, step_id)
    return process_sheet_service.create_step_record(
        db,
        company_id,
        work_order=work_order,
        operation=operation,
        step=step,
        data=data,
        user=current_user,
        audit=audit,
        source=_record_source(current_user, data.source),
    )


@router.post(
    "/operations/{operation_id}/steps/{step_id}/records/{record_id}/supersede",
    response_model=OperationStepRecordResponse,
    status_code=201,
)
def supersede_operation_step_record(
    operation_id: int,
    step_id: int,
    record_id: int,
    data: OperationStepRecordSupersede,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Correction path: a NEW record replaces ``record_id`` (append-only chain).

    Requires ``reason`` + the replacement value fields; the replacement runs the FULL
    capture ladder (including the out-of-tolerance refusal) and inherits the superseded
    record's serial. The old row is stamped ``superseded_by_id``/``supersede_reason``
    exactly once — an already-superseded record 409s. Audited before commit.
    """
    operation, work_order = _get_operation_and_work_order(db, operation_id, company_id)
    _require_step_recordable(operation, work_order)
    step = process_sheet_service.get_wo_step_or_404(db, company_id, operation.id, step_id)
    return process_sheet_service.supersede_step_record(
        db,
        company_id,
        work_order=work_order,
        operation=operation,
        step=step,
        record_id=record_id,
        data=data,
        user=current_user,
        audit=audit,
        source=_record_source(current_user, data.source),
    )


@router.post(
    "/operations/{operation_id}/steps/{step_id}/attachment",
    response_model=StepAttachmentResponse,
    status_code=201,
)
async def upload_operation_step_attachment(
    operation_id: int,
    step_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Upload PHOTO/FILE step evidence as a QUALITY_RECORD Document.

    Kiosk-scoped operator tokens CANNOT reach ``/documents/upload`` (the deps.py path
    fence stops at /shop-floor), so this in-fence endpoint wraps the same
    StorageBackend/Document persistence (receiving-label precedent) with image/PDF MIME
    and size validation. Returns the document id to pass as ``attachment_document_id``
    on the subsequent record create.
    """
    operation, work_order = _get_operation_and_work_order(db, operation_id, company_id)
    _require_step_recordable(operation, work_order)
    step = process_sheet_service.get_wo_step_or_404(db, company_id, operation.id, step_id)
    content = await file.read()
    document = process_sheet_service.store_step_attachment(
        db,
        company_id,
        work_order=work_order,
        operation=operation,
        step=step,
        content=content,
        filename=file.filename,
        content_type=file.content_type,
        user=current_user,
        audit=audit,
    )
    return {
        "document_id": document.id,
        "document_number": document.document_number,
        "file_name": document.file_name,
        "file_size": document.file_size,
        "mime_type": document.mime_type,
    }


@router.post(
    "/operations/{operation_id}/steps/{step_id}/quality-hold",
    response_model=QualityHoldResponse,
    status_code=201,
)
def raise_step_quality_hold(
    operation_id: int,
    step_id: int,
    data: QualityHoldRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """One-tap NCR + quality hold for a REFUSED out-of-tolerance measurement (PR 4).

    An OOT value is never stored as a record (409 ``OUT_OF_TOLERANCE``); this is the
    sanctioned path forward. Atomically: creates an ``IN_PROCESS`` NCR pre-filled from
    the snapshot step config (specification/required from lsl/nominal/usl, actual =
    the refused measurement), files a QUALITY_HOLD ``WorkOrderBlocker`` carrying the
    ``ncr_id``, flips the operation ON_HOLD through the existing blocker hold pathway,
    and closes open time entries (same as ``PUT .../hold``). All audited.

    Same all-authenticated posture as the other shop-floor writes, and in-fence for
    badge-minted kiosk operator tokens (this lives under ``/shop-floor``): kiosk
    operators file these.
    """
    operation, work_order = _get_operation_and_work_order(db, operation_id, company_id)
    _require_step_recordable(operation, work_order)
    step = process_sheet_service.get_wo_step_or_404(db, company_id, operation.id, step_id)
    result = process_sheet_service.create_quality_hold(
        db,
        company_id,
        work_order=work_order,
        operation=operation,
        step=step,
        data=data,
        user=current_user,
        audit=audit,
        source=_record_source(current_user, data.source),
    )

    # Same post-commit broadcasts as PUT .../hold so queues/dashboards refresh.
    if operation.work_center_id:
        safe_broadcast(
            broadcast_shop_floor_update,
            operation.work_center_id,
            {"event": "operation_hold", "work_order_id": work_order.id, "operation_id": operation.id},
            company_id=company_id,
        )
    safe_broadcast(
        broadcast_work_order_update,
        work_order.id,
        {
            "event": "operation_hold",
            "operation_id": operation.id,
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {"event": "operation_hold", "work_order_id": work_order.id, "operation_id": operation.id},
        company_id=company_id,
    )
    return result


# ============================================================================
# Crew-station kiosk stations (A0 crew kiosk).
#
# A KioskStation is the PIN-unlocked, work-center-bound, revocable auth anchor
# for the shared crew tablet (twin of the visitor SigninStation). Admin
# lifecycle is ADMIN/MANAGER-gated and mirrors visitor_logs.py; station-login
# is PUBLIC + rate-limited (see /api/v1/shop-floor/kiosk-stations/station-login
# in main.py AUTH_RATE_LIMITS) and mints the scoped type="kiosk" JWT honored
# by the queue read, station-only workstation selection, and badge-token mint.
# ============================================================================

# Staff roles allowed to manage kiosk stations (same set as visitor stations).
_KIOSK_STATION_MANAGE_ROLES = [UserRole.ADMIN, UserRole.MANAGER]


def _kiosk_station_info(station: KioskStation) -> KioskStationInfo:
    return KioskStationInfo(
        id=station.id,
        label=station.label,
        work_center_id=station.work_center_id,
        work_center_code=station.work_center.code if station.work_center else None,
        work_center_name=station.work_center.name if station.work_center else None,
    )


def _kiosk_station_response(station) -> KioskStationResponse:
    """Serialize a KioskStation row + its bound work center identity (no PIN/hash)."""
    return KioskStationResponse(
        id=station.id,
        label=station.label,
        work_center_id=station.work_center_id,
        work_center_code=station.work_center.code if station.work_center else None,
        work_center_name=station.work_center.name if station.work_center else None,
        revoked=station.revoked,
        revoked_at=station.revoked_at,
        revoked_by=station.revoked_by,
        last_used_at=station.last_used_at,
        created_by=station.created_by,
        created_at=station.created_at,
    )


@router.post("/kiosk-stations/station-login", response_model=KioskStationLoginResponse)
def kiosk_station_login(
    payload: KioskStationLoginRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """Unlock a crew tablet with the shared station PIN → scoped type='kiosk' JWT.

    PUBLIC + rate-limited (5/minute per IP). The DB row is the company-binding
    authority; the minted token's ``cid`` comes from it, never from the client.
    The response carries the station identity (label + bound work center) the
    tablet needs to render its header and scope its queue polling. Failed PIN
    attempts are recorded as an operational audit event.
    """
    try:
        station, token, expires_in = kiosk_station_service.authenticate_station(
            db, station_id=payload.station_id, pin=payload.pin
        )
    except Exception:
        # Audit the failed attempt against the station's company when the station
        # exists (so the trail stays tenant-attributed); swallow lookup issues so
        # we never leak whether the station id or the PIN was wrong.
        try:
            existing = db.query(KioskStation).filter(KioskStation.id == payload.station_id).first()
            if existing is not None:
                audit = AuditService(db, user=None, request=request, company_id=existing.company_id)
                audit.log(
                    action="LOGIN_FAILED",
                    resource_type="kiosk_station",
                    resource_id=existing.id,
                    resource_identifier=existing.label,
                    description=f"Failed PIN attempt for crew-station kiosk '{existing.label}'",
                    success=False,
                )
                db.commit()
        except Exception:  # pragma: no cover - defensive
            logger.exception("Failed to audit kiosk station-login failure")
        raise

    return KioskStationLoginResponse(
        access_token=token,
        token_type="bearer",
        expires_in=expires_in,
        station=_kiosk_station_info(station),
    )


@router.get("/kiosk-stations/work-centers", response_model=KioskWorkCenterListResponse)
def list_kiosk_work_centers(
    db: Session = Depends(get_db),
    station: KioskStation = Depends(get_kiosk_station),
):
    """List active workstation choices for this PIN-unlocked kiosk's company."""
    return KioskWorkCenterListResponse(
        work_centers=kiosk_station_service.list_work_centers(db, company_id=station.company_id),
        station=_kiosk_station_info(station),
    )


@router.put("/kiosk-stations/work-center", response_model=KioskStationInfo)
def select_kiosk_work_center(
    payload: KioskWorkCenterSelection,
    request: Request,
    db: Session = Depends(get_db),
    station: KioskStation = Depends(get_kiosk_station),
):
    """Change this authenticated kiosk's own workstation without an admin login.

    Only active work centers in the station's company are selectable. Existing
    station tokens immediately follow the saved selection for queue reads.
    """
    audit = AuditService(db, user=None, request=request, company_id=station.company_id)
    station = kiosk_station_service.select_work_center(
        db, station=station, work_center_id=payload.work_center_id, audit=audit
    )
    return _kiosk_station_info(station)


@router.post("/kiosk-stations", response_model=KioskStationResponse, status_code=201)
def create_kiosk_station(
    payload: KioskStationCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_KIOSK_STATION_MANAGE_ROLES)),
    company_id: int = Depends(get_current_company_id),
):
    """Create a PIN-protected crew-station kiosk bound to a work center.

    ADMIN/MANAGER. The PIN is bcrypt-hashed and never echoed; the work center
    must belong to the active company (404 otherwise).
    """
    audit = AuditService(db, user=current_user, request=request, company_id=company_id)
    station = kiosk_station_service.create_station(
        db,
        company_id=company_id,
        label=payload.label,
        work_center_id=payload.work_center_id,
        pin=payload.pin,
        created_by=current_user.id,
        audit=audit,
    )
    return _kiosk_station_response(station)


@router.get("/kiosk-stations", response_model=KioskStationListResponse)
def list_kiosk_stations(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_KIOSK_STATION_MANAGE_ROLES)),
    company_id: int = Depends(get_current_company_id),
):
    """List this company's crew-station kiosks (no PIN/pin_hash exposed)."""
    stations = kiosk_station_service.list_stations(db, company_id=company_id)
    return KioskStationListResponse(stations=[_kiosk_station_response(s) for s in stations])


@router.post("/kiosk-stations/{station_id}/revoke", response_model=KioskStationResponse)
def revoke_kiosk_station(
    station_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_KIOSK_STATION_MANAGE_ROLES)),
    company_id: int = Depends(get_current_company_id),
):
    """Revoke a kiosk station (idempotent, audited). The tablet loses access next request."""
    audit = AuditService(db, user=current_user, request=request, company_id=company_id)
    station = kiosk_station_service.revoke_station(
        db,
        company_id=company_id,
        station_id=station_id,
        revoked_by=current_user.id,
        audit=audit,
    )
    return _kiosk_station_response(station)


@router.post("/kiosk-stations/{station_id}/reset-pin", response_model=KioskStationResponse)
def reset_kiosk_station_pin(
    station_id: int,
    payload: KioskStationResetPinRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_KIOSK_STATION_MANAGE_ROLES)),
    company_id: int = Depends(get_current_company_id),
):
    """Reset a kiosk station's shared PIN (re-hashed, audited; PIN never logged)."""
    audit = AuditService(db, user=current_user, request=request, company_id=company_id)
    station = kiosk_station_service.reset_pin(
        db,
        company_id=company_id,
        station_id=station_id,
        pin=payload.pin,
        audit=audit,
    )
    return _kiosk_station_response(station)
