import asyncio
import functools
import hashlib
import json
import logging
import math
import os
import shutil
import tempfile
import uuid
from dataclasses import asdict as dataclass_asdict
from dataclasses import replace as dataclass_replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict, Iterable, List, Literal, Optional, Set

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from sqlalchemy import func, or_
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, joinedload, selectinload
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.orm.exc import StaleDataError

from app.api.audit_guard import REQUIRED_AUDIT_UNAVAILABLE_STATUS, required_audit
from app.api.deps import get_audit_service, get_current_company_id, get_current_user, require_role

# THE tenant-scoped ``{part_id: Part}`` resolver for BOM-line components. Imported rather
# than re-implemented: this module and ``bom.py`` render the same rows, and a third private
# copy is a third place for the ``company_id`` predicate to go missing. ``bom.py`` imports
# no endpoint module, so there is no cycle.
from app.api.endpoints.bom import tenant_parts_by_id
from app.api.endpoints.user_workspaces import require_workspace_access
from app.core.cache import invalidate_work_centers_cache
from app.core.credentials import (
    API_TOKEN_NEST_PARENT_LINK,
    API_TOKEN_ROUTING_CHANGE,
    is_ai_external_credential,
    is_api_token_credential,
    is_interactive_person,
    is_narrowed_api_token,
)
from app.core.observability import report_absorbed_exception
from app.core.realtime import safe_broadcast
from app.core.time_utils import to_utc_iso
from app.core.upload_limits import ensure_upload_within_limit, format_byte_limit
from app.core.websocket import (
    broadcast_dashboard_update,
    broadcast_shop_floor_update,
    broadcast_work_order_update,
)
from app.db.database import atomic_transaction, get_db
from app.db.locks import acquire_generator_lock, is_lost_lock_race
from app.db.mixins import STALE_WRITE_CONFLICT_DETAIL
from app.db.tenant_filter import tenant_filter, tenant_query
from app.models.bom import BOM, BOMItem
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import NestPartRecordEvent
from app.models.part import Part, PartType, UnitOfMeasure, uom_label
from app.models.routing import Routing, RoutingOperation
from app.models.time_entry import TimeEntry, TimeEntrySource
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus, WorkOrderType
from app.models.work_order_batch import WorkOrderBatchMember
from app.models.work_order_template import WorkOrderTemplate
from app.schemas.batch_release import (
    BatchReleaseCreateRequest,
    BatchReleaseCreateResponse,
    BatchReleaseEligibleUnitsResponse,
    BatchReleasePreviewRequest,
    BatchReleasePreviewResponse,
)
from app.schemas.dispatch import DispatchChangeKind
from app.schemas.import_kit import WorkOrderImportResponse
from app.schemas.time_entry import ProductionReductionRequest
from app.schemas.work_order import (
    LaserNestImportRow,
    LaserNestManualCreate,
    LaserNestManualResponse,
    LaserNestPreviewRow,
    WorkOrderBrowseResponse,
    WorkOrderBulkReleaseRequest,
    WorkOrderBulkReleaseResponse,
    WorkOrderBulkReleaseResult,
    WorkOrderCreate,
    WorkOrderDuplicateRequest,
    WorkOrderDuplicateResponse,
    WorkOrderLinkParentRequest,
    WorkOrderOperationAddRequest,
    WorkOrderOperationResponse,
    WorkOrderOperationSkipRequest,
    WorkOrderOperationsMoveWorkCenterRequest,
    WorkOrderOperationsMoveWorkCenterResponse,
    WorkOrderOperationsResequenceRequest,
    WorkOrderOperationUnskipRequest,
    WorkOrderOperationUpdate,
    WorkOrderProcessSheetGapResponse,
    WorkOrderResequenceResponse,
    WorkOrderResponse,
    WorkOrderRestoreResponse,
    WorkOrderResumeResponse,
    WorkOrderRoutingChangeResponse,
    WorkOrderSummary,
    WorkOrderUpdate,
)
from app.schemas.work_order_due_date import WorkOrderDueDatesResponse
from app.schemas.work_order_part_change import (
    PartChangeWarning,
    WorkOrderBulkChangePartRequest,
    WorkOrderBulkChangePartResponse,
    WorkOrderBulkChangePartResult,
    WorkOrderChangePartRequest,
    WorkOrderChangePartResponse,
)
from app.schemas.work_order_timeline import TimelineCategory, WorkOrderTimelineResponse
from app.services import (
    dispatch_service,
    operation_work_center_move,
    process_sheet_service,
    routing_change_service,
    work_order_part_change_service,
    work_order_process_sheet_service,
    work_order_release_service,
)
from app.services.audit_service import AuditService, AuditWriteError
from app.services.batch_release_attach import list_eligible_unit_work_orders
from app.services.batch_release_create import create_batch_release
from app.services.batch_release_preview import preview_batch_release
from app.services.comment_service import comment_counts_for_record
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
    emit_work_order_lifecycle_event,
    enqueue_work_order_completion_signals,
    record_parent_children_complete,
)
from app.services.document_access import can_view_document
from app.services.import_service import ImportFileError, parse_import_file
from app.services.labor_cost_service import is_labor_cost_rollup_enabled
from app.services.labor_estimate_fill_service import fill_after_route_write
from app.services.laser_nest_extraction_service import extract_nest_fields_from_pdf, segment_nest_pdf
from app.services.laser_nest_parts_ai_service import AI_ROWS_PROPOSED_ONLY_DETAIL
from app.services.laser_nest_parts_ai_service import AI_SOURCE as AI_NEST_PARTS_SOURCE
from app.services.laser_nest_parts_ai_service import assert_no_text_table
from app.services.laser_nest_parts_ai_service import import_binding as ai_import_binding
from app.services.laser_nest_parts_ai_service import mark_ai_rows, verify_ai_read
from app.services.laser_nest_parts_service import (
    annotate_preview_parts,
    assert_confirmed_parts_still_live,
    audit_nest_parts,
    clear_nest_parts,
    parts_table_preview_dict,
    plan_nest_parts,
    record_import_superseded_links,
    record_new_confirmations,
    write_nest_parts,
)
from app.services.laser_nest_parts_table import read_nest_report_file
from app.services.laser_nest_pdf_split_service import (
    get_pdf_page_count,
    is_bare_pdf_upload,
    segment_file_name,
    split_pdf_segments,
)
from app.services.laser_nest_service import (
    LASER_PDF_PACKAGE_MAX,
    LaserZipLimitError,
    ParsedLaserNest,
    active_laser_nest,
    build_laser_nest_child_work_order,
    build_parsed_nest_from_extraction,
    copy_laser_nest_folder,
    create_manual_laser_nest,
    create_nest_material_allocation,
    extract_laser_nest_zip,
    extract_laser_nest_zip_within_limits,
    import_would_wipe_confirmed_part_links,
    import_would_wipe_recorded_work,
    laser_import_wipe_operation_ids,
    manual_nest_response_dict,
    package_has_pdfs,
    parse_laser_nest_folder,
    sync_laser_nest_from_operation,
)
from app.services.laser_nest_units_service import attach_work_order_nest_units, nest_units_for_work_orders
from app.services.material_consumption_service import (
    MaterialAllocationConsumedError,
    allocations_on_work_order,
    cancel_open_allocations_for_work_order,
    ledger_backed_allocation_ids,
    reopen_allocations_cancelled_by_delete,
)
from app.services.material_tie_part_gate import assert_part_is_tieable_material
from app.services.migration_import_service import import_open_work_orders
from app.services.operation_action_gates import (
    API_TOKEN_COUNT_JUDGMENT,
    API_TOKEN_NEST_PART_AI_READ,
    API_TOKEN_NEST_PART_CONFIRM,
    API_TOKEN_NEST_PART_REIMPORT,
    API_TOKEN_NEST_REIMPORT,
    API_TOKEN_SCRAP,
    API_TOKEN_SHORT_CLOSE,
    COMPLETION_AUDIT_UNAVAILABLE,
    MSG_ALREADY_COMPLETE,
    MSG_ALREADY_IN_PROGRESS,
    MSG_DRAFT_CANNOT_BE_HELD,
    MSG_OPERATION_ON_HOLD_NO_START,
    MSG_OPERATION_SKIPPED,
    MSG_PREDECESSORS_INCOMPLETE,
    MSG_RETURN_TO_DRAFT_AUDIT_UNAVAILABLE,
    MSG_RETURN_TO_DRAFT_WORK_STARTED,
    MSG_SCRAP_REASON_OR_CODE_REQUIRED,
    MSG_WORK_ORDER_NOT_RELEASED,
    MSG_WORK_ORDER_ON_HOLD,
    accounting_strand_message,
    api_token_changes_scrap_reason,
    api_token_declares_scrap,
    approved_open_entry_message,
    ceiling_exceeded_message,
    completed_counts_locked_message,
    completed_scrap_over_received_message,
    force_complete_exceeds_physical_message,
    force_complete_exceeds_recorded_message,
    force_complete_unaccounted_message,
    lock_operation_for_start,
    no_labor_reduction_exceeds_message,
    office_no_change_message,
    open_count_above_ceiling_message,
    open_count_above_recorded_message,
    operation_blocked_by_predecessors,
    operation_has_labor_evidence,
    operation_has_recorded_work,
    operation_ids_with_recorded_work,
    others_clocked_in_message,
    override_reason_required_message,
    quantity_ordered_floor_message,
    quantity_ordered_raise_message,
    sequencing_flip_blocked_message,
    serialized_short_message,
    stale_scrap_message,
    work_order_has_recorded_work,
    work_order_start_blocker,
)

# WHY an operation is held, WHO held it and WHEN -- the SAME batched, pure-read view the
# kiosk queue renders (shop_floor.py), so the office page and the floor cannot tell two
# different stories about one hold. Two queries for the whole held set, tenant-scoped.
from app.services.operation_hold_view import HoldContext, hold_contexts_for_operations
from app.services.operational_event_service import OperationalEventService
from app.services.part_change_floor_view import work_order_change_flags
from app.services.part_change_service import work_order_reference_refusal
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
    evaluate_completion_quality_exceptions,
    evaluate_inspection_exception,
    record_completion_quality_exceptions,
    record_reconcile_inspection_exception,
)
from app.services.scheduling_service import SchedulingService
from app.services.scrap_reason_service import resolve_scrap_reason_code_or_http

# The sheet-stock suggestion pair. Both are PURE READS that write nothing -- no
# ledger row, no audit row, no event -- and neither creates a tie: the preview
# proposes, the planner confirms on Import. ``resolve_ambiguous_sheet_matches``
# may only re-rank and annotate an AMBIGUOUS shortlist; ``auto_fill_part_id`` is
# assigned by the deterministic gate alone and is unreachable from the resolver.
from app.services.sheet_stock_ai_resolver import resolve_ambiguous_sheet_matches
from app.services.sheet_stock_matcher import STATUS_AMBIGUOUS, match_sheet_parts
from app.services.storage_service import delete_ref
from app.services.wallboard_service import operator_display_name
from app.services.work_center_type_service import get_work_center_group
from app.services.work_order_batch_status import batch_status_for_work_order
from app.services.work_order_browse_service import browse_work_orders
from app.services.work_order_cost_view import inject_cost_figures
from app.services.work_order_due_date import assert_due_date_change_allowed
from app.services.work_order_due_date_service import MAX_DUE_DATE_SPAN_DAYS
from app.services.work_order_due_date_service import get_work_order_due_dates as load_work_order_due_dates
from app.services.work_order_due_date_service import validate_due_date_window
from app.services.work_order_duplicate_service import duplicate_work_order
from app.services.work_order_state_service import (
    QTY_EPSILON,
    TERMINAL_WO_STATUSES,
    OperationAccounting,
    StageFigures,
    StatusTransition,
    WorkOrderStateError,
    accounting_change_strands,
    accounting_extra_data,
    active_work_order_operations,
    apply_work_order_resume,
    begin_operation_progress,
    completed_chain_operation,
    demote_operations_for_sequencing,
    demote_ready_operations,
    finalize_operation_completion,
    find_parent_to_advance,
    is_batch_pool_work_order,
    is_laser_dispatch_work_order,
    is_operation_finished,
    log_demotions_required,
    operation_accounting,
    operation_hours_source,
    operation_labor_evidence,
    operation_target_quantity,
    operations_worked_out_of_sequence,
    promote_ready_operations,
    quantity_ordered_floor,
    reconcile_work_orders_from_completion_evidence,
    record_short_declaration,
    recorded_good_from_evidence,
    report_reconcile_leg_failure,
    rescale_restated_operation_targets,
    resolve_absolute_operation_quantity,
    sequencing_flip_conflict,
    stage_accounting,
    sync_work_order_quantity_complete,
    uncredited_upstream_by_operation,
    validate_operation_quantity,
    work_order_completion_bounds_from_evidence,
    work_order_operation_progress,
)
from app.services.work_order_template_service import templates_pointing_at_work_order
from app.services.work_order_timeline_service import list_work_order_timeline

logger = logging.getLogger(__name__)

router = APIRouter()


def _audit_reconcile_transitions(
    db: Session,
    current_user: User,
    transitions: list[StatusTransition],
    company_id: Optional[int] = None,
) -> None:
    """Emit a tamper-evident status-change audit row per reconcile-driven transition.

    AUD-3: reconcile-on-read drives operations/WOs to COMPLETE from durable
    TimeEntry evidence; those transitions were previously unaudited and could not
    be attributed (the reconcile has no actor). We thread the requesting user in
    and write one ``log_status_change`` per transition with the contributing
    TimeEntry ids in ``extra_data``. ``AuditService.log`` swallows most of its own
    failures and only flushes (never commits), and this block is additionally
    wrapped so the read stays resilient even on an unexpected error.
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
            # QG-4 (partial): a completion can happen on a GET via reconcile. Record
            # at minimum the inspection_incomplete exception (cheapest gate, no extra
            # query). NCR/FAI/blocker gates are evaluated on the live completion path,
            # not the read path -- documented partial coverage.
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
    enqueued from a GET/reconcile path (rank 12 will move reconcile to a debounced ARQ
    job, at which point it can move with it). NOTIFICATIONS are not suppressed, though:
    ``OperationalEventService.emit`` tees every notification-catalog source event into the
    transactional outbox, and both of these are sources (``wo.completed`` is in-app + email
    by default), so they are delivered when the read commits, attributed to the reader --
    an API token's user included (docs/EXPORT_CONTROL_AI_EGRESS.md, section 9).
    Best-effort and tenant-scoped (``emit`` validates the WO/op belong to
    ``company_id``); wrapped so a signal failure never 500s a read.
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
        # FULLY best-effort: a parent-advance failure must never 500 a GET.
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

    Mirror of the shop_floor helper. For each ``work_order`` -> COMPLETE transition,
    load the WO (company-scoped, not soft-deleted, has a parent) and, if its last laser
    child just completed, leave the tamper-evident audit row + ``child_work_orders_complete``
    event. Best-effort: wrapped so it can never 500 a GET; joined to this read's unit of
    work (the caller commits); tenant-scoped via ``company_id``. Same no-double-fire
    reasoning as the live paths (all-children-terminal becomes true exactly once).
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
    the caller. Best-effort: a scheduling-refresh failure must never 500 a GET.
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

    Mirror of the shop_floor helper: a WO that completes implicitly on a list/detail
    GET via reconcile must move inventory the SAME way the live paths do (INV-1/INV-2).
    READ-SAFE / best-effort (wrapped so it can never 500 a GET) and IDEMPOTENT (a prior
    WO RECEIVE / component ISSUE short-circuits it). Joined to THIS read's unit of work
    (the caller commits) and tenant-scoped via ``company_id``.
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

    Mirror of the shop_floor helper (COST-4): a WO that completes implicitly on a
    list/detail GET must roll labor hours/cost the SAME way the live paths do. ALL of the
    Batch-7 rollup -- the evidence-sourced HOUR rollup AND the cost/JobCost rollup -- is
    gated behind ``LABOR_COST_ROLLUP_ENABLED`` so the OPT-IN flag governs cost surfacing
    consistently: flag-OFF, a reconcile completion surfaces NO computed Batch-7
    hours/cost (matching the live paths, which also gate the hour rollup); flag-ON, both
    paths roll up identically. (The pre-existing clock_out hour accumulation is a separate
    mechanism and is unaffected.) READ-SAFE (wrapped) + idempotent; joined to this read's
    unit of work; tenant-scoped.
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
                # Batch-7 hour rollup is now flag-gated on the reconcile path too (it was
                # previously unconditional). apply_completion_cost_rollup is itself a
                # no-op when the flag is OFF, but we hoist the same guard so the NEW hour
                # rollup never runs flag-OFF either -- keeping cost/hours surfacing
                # consistent across the live and reconcile paths.
                if rollup_enabled:
                    rollup_labor_hours_from_evidence(db, work_order)
                    apply_completion_cost_rollup(
                        db, work_order, company_id=company_id, user_id=current_user.id, audit=audit
                    )
                record_reconcile_labor_data_quality(
                    db, work_order=work_order, company_id=company_id, audit=audit, user=current_user
                )
    except Exception as exc:  # reads must never 500 on a cost-rollup failure -- but it must be seen
        report_reconcile_leg_failure(
            logger, "cost_rollup", exc, company_id=company_id, user=current_user, transitions=transitions
        )


def _reconcile_and_commit(db: Session, work_orders: list[WorkOrder], current_user: User, company_id: int) -> None:
    """Reconcile operation rows from completion evidence and commit, tolerating
    ANY failure of that best-effort write on a READ/list path.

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
            # EVT-4: in-process completion events for the materialized transitions
            # (no completion-signal job on a read; notifications DO go out through the
            # outbox -- see helper).
            _emit_reconcile_events(db, company_id, current_user, transitions)
            # MS-2: refresh cached work-center availability for reconcile-driven WO
            # completions, joined to this read's unit of work (commit=False).
            _refresh_reconcile_scheduling(db, company_id, transitions)
            # Batch 6 / rank 9 (INV-1/INV-2): FG receipt + gated backflush for any WO
            # this reconcile drove to COMPLETE. Read-safe (best-effort) + idempotent.
            _apply_reconcile_inventory_effects(db, company_id, current_user, work_orders, transitions)
            # Batch 7 / rank 10 (COST-4): labor hour rollup (monotonic-up) + OPT-IN
            # cost/JobCost rollup + no_labor_recorded signal. Read-safe + idempotent.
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


class WorkOrderPriorityUpdate(BaseModel):
    priority: int = Field(..., ge=1, le=10, description="Priority (1=highest, 10=lowest)")
    reason: Optional[str] = Field(None, max_length=500, description="Optional reason for priority change")


class LaserNestPreviewResponse(BaseModel):
    package_name: str
    nest_count: int
    total_planned_runs: int
    # Typed rows so the PDF extras (cnc_number / confidence / source_file) are
    # part of the contract while staying backward-compatible with CNC-file rows
    # (every extra field defaults). Rows arrive as dicts from ParsedLaserNest
    # .as_dict(); Pydantic validates/coerces them on construction.
    nests: list[LaserNestPreviewRow]
    # Bare-multi-page-PDF preview extras; all default None so ZIP/CNC/folder
    # previews validate unchanged. source_page_count is the uploaded PDF's page
    # count; skipped_pages lists pages the segmentation pass classified as
    # non-nest (cover/summary) pages; segmentation_warning surfaces a degraded
    # segmentation (one-nest-per-page fallback).
    source_page_count: Optional[int] = None
    segmentation_warning: Optional[str] = None
    skipped_pages: Optional[List[int]] = None
    # Sheet-stock suggestion roll-ups for the review grid's header banner. All
    # three default to 0, so every construction that passes no ``sheet_matches``
    # (notably the IMPORT response echo) reports zeros and its rows carry a null
    # ``sheet_suggestion`` -- the import contract is unchanged in substance.
    # These count ROWS, not parts: two nests proposing the same sheet are two.
    suggested_row_count: int = Field(
        0, description="Rows the deterministic gate pre-filled (``auto_fill_part_id`` set)."
    )
    shortlist_row_count: int = Field(
        0, description="Rows offering a shortlist but pre-filling nothing (``ambiguous`` with candidates)."
    )
    short_stock_row_count: int = Field(
        0,
        description=(
            "Rows whose claimed candidate ends ``short`` or ``none`` on stock, counting this package's "
            "cumulative demand. Advisory: short stock never blocks an import and never re-ranks a match."
        ),
    )
    parts_quantity_warnings: List[str] = Field(
        default_factory=list,
        description=(
            "Job-level parts-table quantity cross-checks (PR 6). Advisory: amber in the review, never a block. "
            "Re-run with the unit count through POST /laser-nests/parts/match."
        ),
    )


# The WO-lifecycle event emitter (released/started/completed/...) lives in the side-effects
# module so the release service can call it without importing this router; kept under its
# historical name here so the call sites below are unchanged.
_emit_work_order_event = emit_work_order_lifecycle_event


def _assert_work_center_in_company(db: Session, work_center_id: int, company_id: int) -> None:
    """Refuse an operation pointed at another tenant's work center.

    ``update_operation`` has always validated its work-center reassignment
    target against ``company_id``, but the two operation-CREATE paths
    (``create_work_order``'s inline operations list and ``add_operation``) built
    the row straight from ``**model_dump()`` and never checked. That let a
    caller in company B create an operation on their own work order pointed at
    company A's work center -- a cross-tenant WRITE whose downstream effect is a
    ``TimeEntry`` carrying company B's company_id and company A's
    work_center_id, which then corrupted company A's work-center utilization
    report. Flat 404 (not 403): a foreign work center must be indistinguishable
    from a nonexistent one.

    Deliberately does NOT require ``is_active``. ``update_operation`` does,
    because re-dispatching onto a retired machine is a planner error; creation
    legitimately happens against work centers that are momentarily inactive
    (routing-generated ops, imports), so requiring it here would be a behavior
    change beyond the security fix.
    """
    exists = (
        db.query(WorkCenter.id).filter(WorkCenter.id == work_center_id, WorkCenter.company_id == company_id).first()
    )
    if not exists:
        raise HTTPException(status_code=404, detail="Work center not found")


def _get_active_bom(db: Session, part_id: int, company_id: int, *, include_deleted: bool = False) -> Optional[BOM]:
    """THE "which BOM does this part build from" lookup — ten-odd call sites across work
    orders, job costing and the backflush engine.

    ``BOM.is_deleted`` is now part of the predicate by DEFAULT (invariant 3). ``BOM``
    carries ``SoftDeleteMixin`` and ``DELETE /bom/{bom_id}`` is now a SOFT delete, so
    without it a deleted BOM keeps resolving here and the structure the shop believes it
    deleted drives work-order release readiness, material requirements, job costing and the
    sub-assembly descent inside the backflush explosion. ``is_active`` alone is not a
    substitute: it is an independent flag a user can set either way, not a tombstone.

    ``include_deleted=True`` is a NARROW opt-in with exactly two callers, both of them the
    TOP-LEVEL entry points of the backflush resolver
    (``completion_inventory_service._resolve_backflush_demand`` and
    ``backflush_readiness_for_part``). They resolve the deleted row **only in order to
    refuse it out loud**: each one calls ``_record_bom_header_diagnostics`` immediately
    afterwards, which raises the BLOCKING ``deleted_active_bom`` diagnostic, so the
    structure is named and condemned rather than silently absent. Nothing issues stock down
    that path. Do NOT pass this anywhere else, and in particular not on the child-BOM
    descent, where no header diagnostic runs and a deleted sub-assembly would be exploded
    for real.

    What the opt-in does NOT do is change the outcome for a BOM deleted through the
    product's own verb. ``is_active == True`` stays in the predicate unconditionally and
    ``DELETE /bom/{bom_id}`` clears ``is_active`` alongside the tombstone, so such a row
    misses here either way and the backflush refuses with the generic — but equally
    BLOCKING — ``no_demand_source``. The opt-in covers the ``is_deleted=True,
    is_active=True`` shape a script or a fixture can leave behind. Both paths refuse; only
    the wording differs.
    """
    query = db.query(BOM).filter(
        BOM.part_id == part_id,
        BOM.company_id == company_id,
        BOM.is_active == True,  # noqa: E712
    )
    if not include_deleted:
        query = query.filter(BOM.is_deleted == False)  # noqa: E712
    return query.first()


def bom_for_work_order(
    db: Session, work_order: Any, company_id: int, *, include_deleted: bool = False
) -> Optional[BOM]:
    """THE "which BOM does this work order build from" lookup (migration 144, D18).

    The BOM the job was BUILT from -- ``work_order.bom_id``, stamped at every create door by
    ``pin_work_order_bom`` -- so activating a newer revision's BOM never re-derives an
    in-flight job's component quantities (the GET reconcile), its material requirements, its
    job cost, its backflush demand or its MRP demand underneath it. Every reader that holds a
    work order goes through here; part-scoped readers (preview, readiness, planning a NEW job)
    keep ``_get_active_bom``.

    * ``bom_id`` NULL (every pre-144 row, a job whose part had no active BOM at creation, a
      part-less laser job) -> ``_get_active_bom`` with the same arguments: the pre-144
      behavior byte-for-byte.
    * A pin that does not resolve to a BOM of THIS company and THIS work order's part -> fail
      toward the pre-144 behavior, the active BOM, rather than trust it. No verb leaves one:
      the only writer of an existing work order's ``part_id`` is the change-part verb
      (``work_order_part_change_service``), which re-pins ``bom_id`` through
      ``pin_work_order_bom`` in the same flush.
    * The pinned BOM is returned whether or not it is still the ACTIVE one -- that is the
      point. ``include_deleted`` keeps ``_get_active_bom``'s exact semantics for a tombstoned
      pin: a soft-deleted pinned BOM resolves only for an ``include_deleted`` caller and only
      while its ``is_active`` is still set (the script/fixture shape the backflush header
      diagnostic names); ``DELETE /bom/{id}`` clears ``is_active``, so a BOM deleted through
      the product resolves to None here exactly as it does there.

    Known limit: only the TOP-level BOM is pinned. A sub-assembly's child BOM is still the
    child part's active BOM on every descent (``_collect_bom_components``, the backflush
    explosion, MRP).

    ``work_order`` may be a ``SimpleNamespace`` replica (``material_readiness``), so the pin
    is read with ``getattr``.
    """
    part_id = getattr(work_order, "part_id", None)
    if part_id is None:
        return None
    pinned_id = getattr(work_order, "bom_id", None)
    if pinned_id is not None:
        pinned = db.query(BOM).filter(BOM.id == pinned_id, BOM.company_id == company_id, BOM.part_id == part_id).first()
        if pinned is not None:
            if not pinned.is_deleted:
                return pinned
            return pinned if include_deleted and pinned.is_active else None
    return _get_active_bom(db, part_id, company_id, include_deleted=include_deleted)


def pin_work_order_bom(db: Session, work_order: WorkOrder, company_id: int) -> Optional[int]:
    """Stamp ``work_order.bom_id`` with the part's ACTIVE BOM (or NULL when there is none).

    Called by every door that creates a work order for a part, before its first flush so the
    INSERT carries the pin (no extra UPDATE, no ``version`` bump). Duplicates and template uses
    carry their source's pin instead (``work_order_duplicate_service``). The change-part verb
    (``work_order_part_change_service.apply_part_change``) calls it again after rewriting
    ``part_id``, so the pin always names a BOM of the part the job now builds. Returns the pin.
    """
    if work_order.part_id is None:
        work_order.bom_id = None
        return None
    bom = _get_active_bom(db, work_order.part_id, company_id)
    work_order.bom_id = bom.id if bom is not None else None
    return work_order.bom_id


def _collect_bom_components(
    db: Session,
    bom: BOM,
    company_id: int,
    parent_qty: float = 1.0,
    visited_part_ids: Optional[set[int]] = None,
) -> List[tuple[BOMItem, Part, float]]:
    """Return BOM components in multi-level order with quantity per parent assembly.

    Components are resolved through ``tenant_parts_by_id`` (invariant #1), never off
    the ``BOMItem.component_part`` relationship this used to ``joinedload``: that
    relationship joins on ``component_part_id`` alone and applies no ``company_id``
    predicate, so on a mis-parented line it materialises ANOTHER COMPANY's ``Part`` -- and
    everything downstream of this helper renders it, ``GET /work-orders/preview-operations``
    printing the foreign part number and name straight back to the caller. Scoping the
    LOOKUP means the foreign object is never materialised, rather than materialised and
    then carefully not printed. A component that does not resolve is skipped, which is what
    the ``if not component`` branch already did for a hard-deleted part row.
    """
    if visited_part_ids is None:
        visited_part_ids = {bom.part_id}

    items = (
        db.query(BOMItem)
        .filter(
            BOMItem.bom_id == bom.id,
            BOMItem.company_id == company_id,
        )
        .order_by(
            BOMItem.item_number.asc(),
            BOMItem.id.asc(),
        )
        .all()
    )
    # One scoped read per BOM level, not one per line -- the walk is recursive and hot.
    components_by_id = tenant_parts_by_id(db, [item.component_part_id for item in items], company_id)

    components: List[tuple[BOMItem, Part, float]] = []
    for item in items:
        component = components_by_id.get(item.component_part_id)
        if not component or component.id in visited_part_ids:
            continue

        qty = float(item.quantity or 1)
        scrap = float(item.scrap_factor or 0)
        extended_qty = qty * parent_qty * (1 + scrap)
        components.append((item, component, extended_qty))

        item_type = (item.item_type or "").lower()
        if item_type == "buy":
            continue

        child_bom = _get_active_bom(db, component.id, company_id)
        if child_bom:
            next_visited = set(visited_part_ids)
            next_visited.add(component.id)
            components.extend(
                _collect_bom_components(
                    db,
                    child_bom,
                    company_id,
                    parent_qty=extended_qty,
                    visited_part_ids=next_visited,
                )
            )

    return components


# A BOM already walked by ``_collect_bom_components`` in this request: ``(bom_id, components)``.
# Only the bulk change-part verb passes one (``work_order_part_change_service.TargetBom``) -- it
# moves up to 500 jobs onto the SAME part, and walking a large multi-level BOM once per job took
# minutes. It is used only when the BOM the callee resolves for itself has that id, so which BOM
# a job builds from is still decided by the callee's own lookup, never by the caller.
PrecomputedBomComponents = tuple[int, List[tuple[BOMItem, Part, float]]]


def _bom_components_for(
    db: Session, bom: BOM, company_id: int, precomputed: Optional[PrecomputedBomComponents] = None
) -> List[tuple[BOMItem, Part, float]]:
    if precomputed is not None and precomputed[0] == bom.id:
        return precomputed[1]
    return _collect_bom_components(db, bom, company_id)


def _bom_required_quantities_by_component(
    db: Session,
    work_order: WorkOrder,
    company_id: int,
    *,
    bom_components: Optional[PrecomputedBomComponents] = None,
) -> tuple[dict[int, float], dict[str, int], dict[int, Part]]:
    # The BOM the job was BUILT from (migration 144) -- this is the GET reconcile's input, so an
    # activated newer revision must never re-derive an in-flight job's component quantities.
    return _bom_required_quantities_for_bom(
        db, bom_for_work_order(db, work_order, company_id), work_order, company_id, bom_components=bom_components
    )


def _bom_required_quantities_for_bom(
    db: Session,
    bom: Optional[BOM],
    work_order: WorkOrder,
    company_id: int,
    *,
    bom_components: Optional[PrecomputedBomComponents] = None,
) -> tuple[dict[int, float], dict[str, int], dict[int, Part]]:
    """What ``bom`` derives for ``work_order``: required quantity, number -> id and part, per component.

    The reconcile's input for the pinned BOM; the change-part record correction also asks it about
    the BOM a job WOULD be pinned to, before anything changes. ``bom_components``: a walk the caller
    already holds, used only when it is of ``bom`` (:func:`_bom_components_for`).
    """
    if not bom:
        return {}, {}, {}

    component_items = _bom_components_for(db, bom, company_id, bom_components)
    quantity_by_part_id: dict[int, float] = {}
    part_by_id: dict[int, Part] = {}
    part_id_by_number: dict[str, int] = {}
    work_order_qty = float(work_order.quantity_ordered or 0)

    for _, component, qty_per_assembly in component_items:
        required_qty = float(qty_per_assembly or 0) * work_order_qty
        quantity_by_part_id[component.id] = quantity_by_part_id.get(component.id, 0.0) + required_qty
        part_by_id[component.id] = component
        part_id_by_number[component.part_number.upper()] = component.id

    return quantity_by_part_id, part_id_by_number, part_by_id


def _reconcile_operation_component_quantities(
    db: Session,
    work_order: WorkOrder,
    company_id: int,
    *,
    bom_components: Optional[PrecomputedBomComponents] = None,
) -> bool:
    """Re-link each step to its BOM component and re-derive its stored component quantity.

    Runs on create, on every reconciling ``GET /work-orders/{id}``, in the part renumber's drain and
    in the change-part verb. Per step that is not SKIPPED: a missing ``component_part_id`` is linked
    from the ``"<component number> - ..."`` name prefix, ``component_part_number`` / ``_name`` are
    refreshed from the component, and ``component_quantity`` is re-derived from the pinned BOM.

    A SKIPPED step is left whole: it produced nothing and states no demand
    (completion_inventory_service, material_tie_demand); its figures record what it was planned
    for. Unskipping it puts it back under this pass on the next reconciling read.

    ``component_quantity`` -- and ONLY that -- is never rewritten on a COMPLETE step or a step with
    recorded work (``operation_ids_with_recorded_work``: good, scrap, a start or any labor). It can be
    the step's target, so re-deriving it after the fact (a re-pinned BOM after a part-change record
    correction, a changed BOM line) could turn a closed operation short or move the target under
    counts already booked against it. The link and the display fields still follow, so the renumber
    drain still links such a step while its old number matches (the part id never changes there).

    The protected set is computed here, once per call: the in-memory checks plus ONE tenant-scoped
    labor query for the route's open steps (no N+1).

    A ``batch_pool`` child is left whole. Its piece counts were planned as quantity-per-unit
    times the batch size, which is not the set part's BOM times ``quantity_ordered``.
    """
    if is_batch_pool_work_order(work_order):
        return False

    quantity_by_part_id, part_id_by_number, part_by_id = _bom_required_quantities_by_component(
        db,
        work_order,
        company_id,
        bom_components=bom_components,
    )
    if not quantity_by_part_id:
        return False

    operations = [op for op in work_order.operations if op.status != OperationStatus.SKIPPED]
    open_operations = [op for op in operations if op.status != OperationStatus.COMPLETE]
    quantity_kept = operation_ids_with_recorded_work(db, open_operations, company_id) | {
        op.id for op in operations if op.status == OperationStatus.COMPLETE and op.id is not None
    }

    changed = False
    for op in operations:
        component_part_id = op.component_part_id
        if not component_part_id and op.name and " - " in op.name:
            part_number_prefix = op.name.split(" - ", 1)[0].strip().upper()
            component_part_id = part_id_by_number.get(part_number_prefix)
            if component_part_id:
                op.component_part_id = component_part_id
                changed = True

        if not component_part_id or component_part_id not in quantity_by_part_id:
            continue

        required_qty = quantity_by_part_id[component_part_id]
        # A finished or worked step's quantity is record (see the docstring); everything else follows.
        if op.id not in quantity_kept and float(op.component_quantity or 0) != required_qty:
            op.component_quantity = required_qty
            changed = True

        component = part_by_id.get(component_part_id)
        if component:
            op.component_part_number = component.part_number
            op.component_part_name = component.name

    return changed


def _scope_nest_document(nest: LaserNest, viewer: Any) -> None:
    """Scope a nest's PDF fields to ``viewer`` for a response, writing nothing.

    has_document / document_file_name are injected as in-memory attrs (not ORM columns), like
    work_center_name. A PDF the viewer may not open (app.services.document_access) reads as none,
    as on the shop-floor and laser-nest payloads: has_document false, no file name and a null
    ``document_id``. ``document_id`` IS a mapped column, so it is hidden with
    ``set_committed_value``: it marks nothing dirty, so no later flush can write the null back.
    """
    document_visible = bool(nest.document_id) and can_view_document(viewer, nest.document)
    nest.has_document = document_visible
    nest.document_file_name = nest.document.file_name if document_visible else None
    if nest.document_id is not None and not document_visible:
        set_committed_value(nest, "document_id", None)


def _scope_operation_nests(operations: Iterable[WorkOrderOperation], viewer: Any) -> None:
    """The viewer-scoped nest PDF fields for a response that embeds operations without the full
    enrichment (the work-order PUT and release, the operation POST / PUT). Every response that
    serializes a nest goes through ``_scope_nest_document``. Writes nothing."""
    for op in operations:
        nest = op.laser_nest
        if nest is not None:
            _scope_nest_document(nest, viewer)


def _enrich_work_order_operations(work_order: WorkOrder, *, db: Session, company_id: int, viewer: Any) -> None:
    """Inject the computed, non-column attributes every work-order response renders.

    ``db``/``company_id`` are KEYWORD-ONLY and required: they exist for the hold-provenance
    read below, and a new call site has to state which tenant it is reading as rather than
    inherit one. ``company_id`` must be the ACTIVE company already resolved at the call site
    (``get_current_company_id``) -- never client input, never ``current_user.company_id``.
    """
    # HOLD PROVENANCE (why an operation is held, who held it, when). Read FIRST, and under
    # ``no_autoflush``, for two reasons that are correctness rather than style:
    #
    # 1. This function normalizes MAPPED columns below (quantity_complete, actual hours, ...).
    #    A query issued after that loop would autoflush those in-memory normalizations into
    #    the open transaction -- turning a render step into a write. This addition must stay a
    #    PURE READ: no writes, no audit rows, no events. ``get_work_order`` already runs (and
    #    commits) a reconcile of its own before calling us; nothing here may add to it.
    # 2. The lookup is skipped ENTIRELY when nothing is held, so the common path costs zero
    #    extra queries. A held set costs two, batched, regardless of how many rows are held.
    #
    # ``OperationStatus`` is a ``str`` enum, so this comparison is correct whether the loaded
    # value is the enum member or the raw column string.
    held_operation_ids = [
        op.id for op in work_order.operations if op.id is not None and op.status == OperationStatus.ON_HOLD
    ]
    hold_contexts: Dict[int, HoldContext] = {}
    # Query the cancellation marker independently of the relationship: rendering
    # hides that relationship with set_committed_value, including on repeated reads.
    cancelled_nests: Dict[int, int] = {}
    if held_operation_ids:
        with db.no_autoflush:
            cancelled_nests = dict(
                db.query(LaserNest.work_order_operation_id, LaserNest.id)
                .join(WorkOrderOperation, LaserNest.work_order_operation_id == WorkOrderOperation.id)
                .filter(
                    LaserNest.company_id == company_id,
                    LaserNest.is_deleted.is_(True),
                    WorkOrderOperation.company_id == company_id,
                    WorkOrderOperation.id.in_(held_operation_ids),
                )
                .all()
            )
            hold_contexts = hold_contexts_for_operations(db, company_id=company_id, operation_ids=held_operation_ids)

    # SHORT-COUNT EVIDENCE (owner ruling 1): one grouped, tenant-scoped TimeEntry read --
    # SUM(produced) and COUNT per operation -- for the work-order completion bounds below.
    # Under ``no_autoflush`` for the reason the hold read is: a render must never flush.
    with db.no_autoflush:
        labor_evidence = operation_labor_evidence(db, company_id, [op.id for op in work_order.operations])

    # WHO SKIPPED a step (routing change on a released job, migration 135): ``skipped_by`` is an
    # id; the display name comes from ONE batched, tenant-scoped User read, skipped entirely when
    # nothing is skipped (the common path costs zero queries). Same display form as
    # ``held_by_name`` ("Dana R."). Under ``no_autoflush``: a render must never flush.
    skipper_ids = {op.skipped_by for op in work_order.operations if op.skipped_by is not None}
    skipper_names: Dict[int, Optional[str]] = {}
    if skipper_ids:
        with db.no_autoflush:
            skipper_names = {
                user_id: operator_display_name(first_name, last_name)
                for user_id, first_name, last_name in tenant_query(db, User, company_id)
                .filter(User.id.in_(skipper_ids))
                .with_entities(User.id, User.first_name, User.last_name)
                .all()
            }

    for op in work_order.operations:
        op.cancelled_nest_id = cancelled_nests.get(op.id)
        op.skipped_by_name = skipper_names.get(op.skipped_by) if op.skipped_by is not None else None
        # Only an ON_HOLD row carries provenance; every other row is explicitly None rather
        # than left unset, so the response shape does not depend on attribute presence.
        #
        # The blocker's free text (title/note) rides this response. That is deliberate and it
        # is NOT the crew-station rule: ``shop_floor._hold_blocker_payload`` withholds those
        # two keys from a station principal -- an unattended, PIN-unlocked tablet with no
        # operator identity and no idle logout -- and this is the office page, reached only
        # through ``get_current_user``, which is the identified audience that gate already
        # exempts. Withholding the reason on the one screen built to act on it is the bug.
        op.hold_context = hold_contexts.get(op.id) if op.status == OperationStatus.ON_HOLD else None
        op.setup_time_hours = op.setup_time_hours or 0
        op.run_time_hours = op.run_time_hours or 0
        op.run_time_per_piece = op.run_time_per_piece or 0
        op.actual_setup_hours = op.actual_setup_hours or 0
        op.actual_run_hours = op.actual_run_hours or 0
        op.quantity_complete = op.quantity_complete or 0
        op.quantity_scrapped = op.quantity_scrapped or 0
        op.estimated_hours = float(op.setup_time_hours) + float(op.run_time_hours)
        op.actual_hours = float(op.actual_setup_hours) + float(op.actual_run_hours)
        # P1.4: where the actual hours come from, from the same batched evidence read --
        # measured closed-entry sums beside the stored actuals they may exceed.
        evidence = labor_evidence.get(op.id)
        op.hours_source = operation_hours_source(op, evidence)
        op.recorded_setup_hours = evidence.closed_setup_hours if evidence else 0.0
        op.recorded_run_hours = evidence.closed_run_hours if evidence else 0.0
        op.hours_include_backfill = bool(evidence and evidence.closed_backfill_entries)
        op.work_center_name = op.work_center.name if op.work_center else None
        sync_laser_nest_from_operation(op)

        # Soft-delete guard + computed-field injection for the laser nest. A
        # soft-deleted nest must NEVER surface on a WorkOrderResponse, so hide
        # the relationship-backed attribute the schema validates off. We use
        # ``set_committed_value`` (NOT ``op.laser_nest = None``) on purpose: a
        # plain assignment dirties the ``uselist=False`` relationship and
        # back-populates ``nest.operation = None``, so any flush/commit that ran
        # after enrich in the same request would NULL the soft-deleted nest's
        # ``work_order_operation_id`` FK and corrupt traceability.
        # ``set_committed_value`` overrides the loaded value as if it came from
        # the DB -- it marks nothing dirty -- so the guard is safe regardless of
        # call order. For a live nest, the PDF fields are scoped to the viewer
        # (``_scope_nest_document``).
        nest = active_laser_nest(op)
        if nest is None:
            set_committed_value(op, "laser_nest", None)
        else:
            _scope_nest_document(nest, viewer)

        if op.component_part_id:
            component = op.component_part
            if component:
                op.component_part_number = component.part_number
                op.component_part_name = component.name

    metrics = work_order_operation_progress(work_order)
    work_order.operation_count = metrics["operation_count"]
    work_order.operations_complete = metrics["operations_complete"]
    work_order.operation_progress_percent = metrics["operation_progress_percent"]

    _inject_short_count_figures(work_order, labor_evidence)
    attach_work_order_nest_units(db, company_id, work_order)


def _inject_short_count_figures(work_order: WorkOrder, labor_evidence: dict) -> None:
    """Owner ruling 1 read-model figures, in memory (no query; the evidence is batched).

    Per operation: ``upstream_quantity_short`` (target units that never reached it -- an
    upstream close in its chain declared them short), ``quantity_good_ceiling`` (the most good
    the server accepts) and ``quantity_unaccounted`` (received units neither good nor
    scrapped), from ``stage_accounting`` over the ACTIVE operations -- the one implementation.
    ``quantity_short_declared`` is the column itself. ``upstream_short_uncredited`` (a POOLED
    work order's earlier declared short, not credited), ``has_labor_evidence`` and
    ``quantity_recorded_good`` (the floor's evidence-floored good) let the office modal ask
    for exactly what the server will.

    Per work order: ``quantity_deliverable`` (the most the floor's recorded good supports) and
    ``quantity_accounted_loss`` (units the floor already accounted as lost), from the SAME
    bounds the force-complete enforces, so the office modal's SHORT readout is the server's.
    """
    active_operations = active_work_order_operations(work_order)
    figures = stage_accounting(work_order, active_operations)
    uncredited = uncredited_upstream_by_operation(work_order, active_operations)
    for op in work_order.operations:
        figure = figures.get(op.id, StageFigures()) if op.id is not None else StageFigures()
        acct = OperationAccounting(
            target=operation_target_quantity(op, work_order),
            good=float(op.quantity_complete or 0),
            scrapped=float(op.quantity_scrapped or 0),
            chain_upstream=figure.chain_upstream,
            feed_short=figure.feed_short,
        )
        op.upstream_quantity_short = acct.upstream_short
        op.quantity_good_ceiling = acct.ceiling
        op.quantity_unaccounted = acct.unaccounted
        op.upstream_short_uncredited = uncredited.get(op.id, 0.0) if op.id is not None else 0.0
        # The floor's own labor record, from the batched evidence read: the office modal asks
        # for quantity_override_reason exactly when the server would (good above
        # ``quantity_recorded_good`` on an operation with ``has_labor_evidence``) -- no guess.
        evidence = labor_evidence.get(op.id) if op.id is not None else None
        op.has_labor_evidence = bool(evidence is not None and evidence.entries > 0)
        op.quantity_recorded_good = recorded_good_from_evidence(work_order, op, evidence)
    bounds = work_order_completion_bounds_from_evidence(work_order, active_operations, labor_evidence)
    work_order.quantity_deliverable = bounds.deliverable
    work_order.quantity_accounted_loss = bounds.floor_loss


def generate_work_order_number(db: Session, company_id: int = None) -> str:
    """Generate next work order number (WO-YYYYMMDD-XXX)

    Holds a Postgres advisory lock for the duration of the transaction so
    two concurrent creates can't read the same "last number" and produce
    duplicate work order numbers. No-op on non-Postgres (tests).
    """
    acquire_generator_lock(db, "work_order_number", company_id)

    today = datetime.now().strftime("%Y%m%d")
    prefix = f"WO-{today}-"

    query = db.query(WorkOrder).filter(WorkOrder.work_order_number.like(f"{prefix}%"))
    if company_id is not None:
        query = query.filter(WorkOrder.company_id == company_id)
    last_wo = query.order_by(WorkOrder.work_order_number.desc()).first()

    if last_wo:
        last_num = int(last_wo.work_order_number.split("-")[-1])
        new_num = last_num + 1
    else:
        new_num = 1

    return f"{prefix}{new_num:03d}"


def _resolve_laser_upload_root() -> str:
    preferred_dir = os.getenv("UPLOAD_DIR", "/app/uploads")
    try:
        root = os.path.join(preferred_dir, "laser_nest_packages")
        os.makedirs(root, exist_ok=True)
        return root
    except OSError:
        root = os.path.abspath(os.path.join(os.getenv("UPLOAD_DIR_FALLBACK", "./uploads"), "laser_nest_packages"))
        os.makedirs(root, exist_ok=True)
        return root


def _laser_work_center_preference(work_center: WorkCenter) -> int:
    """Rank a %laser% auto-detect candidate: lower is preferred.

    The DEFAULT laser for nest dispatch is the Ermaksan fiber laser, never the
    HSG tube laser (owner decision): (0) name/code/type mentions "ermaksan" or
    "fiber", (1) any other laser match, (2) anything mentioning "tube" last.
    """
    haystack = " ".join(
        value.lower() for value in (work_center.name, work_center.code, work_center.work_center_type) if value
    )
    # "tube" is checked FIRST so it wins even when the same name also says
    # "fiber" (tube lasers ARE fiber machines — 'HSG Fiber Tube Laser' must
    # never rank top tier). Mirrors laserDispatchTier in the frontend.
    if "tube" in haystack:
        return 2
    if "ermaksan" in haystack or "fiber" in haystack:
        return 0
    return 1


def _find_laser_work_center(
    db: Session,
    company_id: int,
    work_center_id: Optional[int] = None,
    thickness: Optional[str] = None,
) -> WorkCenter:
    query = db.query(WorkCenter).filter(WorkCenter.company_id == company_id, WorkCenter.is_active == True)
    if work_center_id:
        work_center = query.filter(WorkCenter.id == work_center_id).first()
        if not work_center:
            raise HTTPException(status_code=404, detail="Laser work center not found")
        return work_center

    if thickness:
        from app.services.laser_thickness_routing import work_center_for_thickness

        routed = work_center_for_thickness(db, company_id, thickness)
        if routed is not None:
            return routed

    # Auto-detect: prefer the Ermaksan fiber laser over other lasers, and any
    # tube laser last (see _laser_work_center_preference); id is the
    # deterministic tiebreak within a preference tier.
    #
    # The candidate set must be keyed on the SAME tokens the tiering is, or the
    # preference is decided before it runs: tier 0 is "ermaksan"/"fiber", so a
    # prefilter demanding the literal "laser" drops an Ermaksan row spelled
    # "Ermaksan 6KW Bay 2" / "ERM-6K" with a non-laser work_center_type -- while
    # a tube laser typed `laser_cutting` sails through -- and min() then returns
    # the one machine this rule exists to avoid. That is the exact inversion the
    # frontend does not have: `laserDispatchTier` in
    # frontend/src/utils/laserWorkCenters.ts accepts "ermaksan"/"fiber" with no
    # "laser" token anywhere. These two sets must stay in step; edit them together.
    candidates = query.filter(
        or_(
            WorkCenter.name.ilike("%laser%"),
            WorkCenter.work_center_type.ilike("%laser%"),
            WorkCenter.code.ilike("%laser%"),
            WorkCenter.name.ilike("%ermaksan%"),
            WorkCenter.code.ilike("%ermaksan%"),
            WorkCenter.name.ilike("%fiber%"),
            WorkCenter.code.ilike("%fiber%"),
        )
    ).all()
    if not candidates:
        raise HTTPException(status_code=400, detail="No active laser work center found")
    return min(candidates, key=lambda wc: (_laser_work_center_preference(wc), wc.id))


def _laser_work_center_for_added_nest(
    db: Session,
    *,
    laser_work_order: WorkOrder,
    company_id: int,
    work_center_id: Optional[int] = None,
) -> WorkCenter:
    """Which laser a nest ADDED to an existing package runs on.

    Precedence: the caller's explicit choice, then **the machine this work order's
    own nests already run on**, then the shop-wide auto-detect.

    The middle step is the point. ``_find_laser_work_center`` answers "which laser
    does this SHOP prefer?", which is the right question when a package is first
    imported and the wrong one when a nest is appended to a job already running
    somewhere: the manual add shipped in #55 a month before #136 taught the import
    path about work-center assignment, so it kept asking the shop-wide question and
    silently dispatched the new nest to whatever machine auto-detect happened to
    return -- a different machine from the rest of the package, splitting one job
    across two lasers with nothing on screen saying so.

    The inherited machine is the package's MODAL work center, not its last one: a
    nest package is a dispatch pool and may legitimately span two lasers (see
    ``is_laser_dispatch_work_order``), so one nest deliberately moved to the tube
    laser must not drag every later addition after it. Ties break on the earliest
    sequence, so the answer is deterministic. ``is_active`` is deliberately NOT
    filtered here: this is "the same machine as the rest of the job", and a work
    center holding live work cannot be deactivated in the first place.

    The incumbent is read off the nests themselves -- ``LaserNest`` joined to its
    operation -- and deliberately NOT off ``operation_group == "LASER"``. A nest
    operation derives its group from ITS work center via ``get_work_center_group``,
    which keys on the literal token "LASER" in the machine's type or name, so a
    nest running on an Ermaksan row spelled "Ermaksan 6KW Bay 2" / type
    ``fabrication`` carries group "OTHER". Keying on the group would therefore
    find no incumbent and fall through to auto-detect under **exactly** the data
    shape that makes auto-detect wrong -- the fix would miss the case it exists
    for. ``import_nest_package``'s wipe filter already had to be widened for this
    same reason; it is the precedent, not a new concern. Soft-deleted nests are
    excluded so a legacy ON_HOLD tombstone cannot out-vote the live nests.
    """
    if work_center_id:
        return _find_laser_work_center(db, company_id, work_center_id)

    incumbent = (
        db.query(WorkOrderOperation.work_center_id)
        .join(LaserNest, LaserNest.work_order_operation_id == WorkOrderOperation.id)
        .filter(
            WorkOrderOperation.company_id == company_id,
            WorkOrderOperation.work_order_id == laser_work_order.id,
            WorkOrderOperation.work_center_id.isnot(None),
            LaserNest.company_id == company_id,
            LaserNest.is_deleted == False,  # noqa: E712
        )
        .group_by(WorkOrderOperation.work_center_id)
        .order_by(func.count(WorkOrderOperation.id).desc(), func.min(WorkOrderOperation.sequence).asc())
        .first()
    )
    if incumbent is not None:
        work_center = (
            db.query(WorkCenter).filter(WorkCenter.id == incumbent[0], WorkCenter.company_id == company_id).first()
        )
        if work_center is not None:
            return work_center

    # No nests yet (the first one on a fresh laser WO): fall back to the shop-wide
    # preference, which is what the import path uses for the same "no incumbent" case.
    return _find_laser_work_center(db, company_id)


def _find_nest_material_part(db: Session, company_id: int, part_id: int) -> Part:
    """Resolve a nest row's ``material_part_id`` to a live, company-scoped part.

    Tenant isolation is the whole point (invariant #1): an unscoped
    ``db.query(Part).get()`` would let a planner tie -- and then deplete -- another
    company's material. A miss is a **404, never a 403**, so a part id cannot be
    probed for existence across tenants. Soft-deleted parts are excluded: a tie to a
    deleted part would advertise demand nothing can satisfy.

    Since it also resolves the part that a nest's tie will DEPLETE at completion
    (invariant 6), it carries the third predicate too: the part may not be one the shop
    PRODUCES. ``assert_part_is_tieable_material`` refuses a manufactured part or an
    assembly with **422** -- the part exists and the caller may see it, so what is refused
    is its ROLE, not its existence. The check lives here rather than at the call sites
    because this is the ONE resolver behind both nest-tie doors (the laser-package import
    and the manual nest create), and a gate on one of two doors is not a gate. It runs
    before the resolver returns, so no caller can mutate anything with a rejected part.
    """
    part = tenant_query(db, Part, company_id).filter(Part.id == part_id, Part.is_deleted == False).first()  # noqa: E712
    if part is None:
        raise HTTPException(status_code=404, detail="Material part not found")
    assert_part_is_tieable_material(part)
    return part


# Byte cap on laser-package uploads (ZIP or bare PDF), enforced while the body
# streams to the temp file -- BEFORE any pypdf or AI work touches it. Matches
# the nginx client_max_body_size posture (50M) so the app-layer guard holds on
# deployments (Railway) that have no fronting proxy limit.
LASER_UPLOAD_MAX_BYTES = 50 * 1024 * 1024


AI_READ_NEEDS_UPLOAD_DETAIL = (
    "A nest row read by AI can only be imported from an uploaded package (the AI read is bound to the uploaded "
    "file). Upload the package instead of naming a server folder."
)
AI_READ_NO_PDF_DETAIL = (
    "Nest {label} was read by AI, but no nest PDF was stored for it in this package, so its AI rows cannot be "
    "checked against the PDF. Re-run the import preview, or enter its parts by hand."
)


def _file_sha256(path: str) -> str:
    """SHA-256 of a file on disk, streamed (the package an AI read was bound to)."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _laser_upload_too_large_detail(limit: int) -> str:
    return f"Upload exceeds the {format_byte_limit(limit)} limit. Split the package into smaller batches."


def _write_upload_to_temp(file: UploadFile, limit: int) -> str:
    """Stream ``file`` into a fresh temp file, 413 once more than ``limit`` bytes arrive.

    Synchronous: blocking reads of Starlette's spool plus disk writes. The temp file is removed
    on any failure, so a refused upload leaves nothing behind.
    """
    suffix = os.path.splitext(file.filename or "")[1] or ".zip"
    fd, temp_path = tempfile.mkstemp(suffix=suffix)
    written = 0
    try:
        with os.fdopen(fd, "wb") as handle:
            while chunk := file.file.read(1024 * 1024):
                written += len(chunk)
                if written > limit:
                    raise HTTPException(status_code=413, detail=_laser_upload_too_large_detail(limit))
                handle.write(chunk)
    except Exception:
        if os.path.exists(temp_path):
            os.remove(temp_path)
        raise
    return temp_path


async def _save_upload_to_temp(file: UploadFile, max_bytes: Optional[int] = None, *, offload: bool = False) -> str:
    """Save a laser-package upload to a temp file under the byte cap, then close the upload.

    ``offload=True`` runs the copy on the default threadpool (the PREVIEW). The package IMPORT
    still copies on the event loop: #9-6 offloads its whole body, after it fixes the import's
    lock order, because offloading first would let two imports on one process run concurrently.
    """
    # Resolved at call time (not def time) so the module-level cap stays the
    # single tunable source of truth.
    limit = max_bytes if max_bytes is not None else LASER_UPLOAD_MAX_BYTES
    try:
        if offload:
            return await run_in_threadpool(_write_upload_to_temp, file, limit)
        return _write_upload_to_temp(file, limit)
    finally:
        await file.close()


def _laser_package_name(file: Optional[UploadFile], source_path: Optional[str]) -> str:
    if file and file.filename:
        return file.filename
    if source_path:
        return os.path.basename(os.path.normpath(source_path)) or "Laser nest package"
    return "Laser nest package"


def _live_laser_child_work_order(db: Session, *, parent_work_order: WorkOrder, company_id: int) -> Optional[WorkOrder]:
    """The parent's LIVE (not soft-deleted) LASER_CUTTING child, or ``None``. A pure, tenant-scoped read.

    ``is_deleted == False`` is load-bearing -- see ``_ensure_laser_child_work_order``.
    """
    return (
        db.query(WorkOrder)
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.parent_work_order_id == parent_work_order.id,
            WorkOrder.work_order_type == WorkOrderType.LASER_CUTTING.value,
            WorkOrder.is_deleted == False,  # noqa: E712
        )
        .first()
    )


def _refuse_api_token_reimport_over_recorded_work(
    db: Session, *, current_user: User, laser_work_order: Optional[WorkOrder], company_id: int
) -> None:
    """403 API_TOKEN_NEST_REIMPORT when a standing API token's package import would wipe recorded work.

    This PR's extension of the 2026-11-07 decision (NOT part of it -- the owner was asked about
    scrap and short closes): IMPORT REPLACES EVERYTHING deletes every nest operation on the laser
    work order and zeroes its header counts, so a re-import over a nest someone worked erases a
    person's good count, scrap and any declared short -- strictly more than the ``planned_runs``
    lowering ``PATCH /laser-nests/{id}`` already refuses a token. Judged on exactly what the
    import erases (``laser_nest_service.import_would_wipe_recorded_work``): the operations the
    wipe deletes, and the header counts it zeroes. A person's re-import, a crew-station badge
    (which cannot reach this route anyway), and a token's import onto a job with no worked nest
    operation and a zero header are untouched. ``None`` -- a standalone import, or a parent with
    no live laser child yet -- wipes nothing. Pure: writes nothing, so a refusal leaves every row
    and the audit chain as they were.
    """
    if not is_api_token_credential(current_user):
        return
    if import_would_wipe_recorded_work(db, laser_work_order=laser_work_order, company_id=company_id):
        raise HTTPException(status_code=403, detail=API_TOKEN_NEST_REIMPORT)
    # Owner decision Q4 (PR 6): nor over a nest whose parts a person confirmed. Same wipe, same
    # two call sites (before the upload is unpacked and again under the import lock).
    if import_would_wipe_confirmed_part_links(db, laser_work_order=laser_work_order, company_id=company_id):
        raise HTTPException(status_code=403, detail=API_TOKEN_NEST_PART_REIMPORT)


def _ensure_laser_child_work_order(
    db: Session,
    *,
    parent_work_order: WorkOrder,
    company_id: int,
) -> WorkOrder:
    # Serialize child-laser-WO creation per parent. Without this, two simultaneous
    # laser-nest imports -- or a manual-add racing an import -- could both miss the
    # SELECT below and each create a duplicate LASER_CUTTING child under one
    # assembly. A transaction-scoped Postgres advisory lock keyed on the (globally
    # unique) parent WO id forces the race-loser to block until the winner's
    # surrounding atomic_transaction commits; the loser's SELECT then finds the
    # committed child and returns it, so the INSERT never double-fires. Released
    # automatically on commit/rollback; no-op on SQLite (tests). This is the sole
    # creation point for laser child WOs, so locking here covers both the import
    # and manual-entry paths. (A partial unique index on
    # (company_id, parent_work_order_id) WHERE work_order_type='laser_cutting' would
    # be a DB-level backstop, but is deferred -- it needs a pre-flight de-dup audit
    # before it can be safely added to live multi-tenant data.)
    acquire_generator_lock(db, f"laser_child_work_order:{parent_work_order.id}", company_id)

    # is_deleted == False is load-bearing, not hygiene. Without it a parent-addressed
    # import or manual add resolved a SOFT-DELETED laser child and rebuilt it -- the
    # caller's very next act force-sets RELEASED and re-derives the quantities, so a
    # deleted work order silently came back to life on the shop floor with none of the
    # restore path's controls (no audited `restore` action, and the tie re-open in
    # `reopen_allocations_cancelled_by_delete` never ran, so its material demand stayed
    # cancelled while the work order ran). The direct-address route already refuses
    # this -- `_load_parent_work_order` filters soft-deleted rows and 404s -- so this
    # was the one door left open. (The filter lives in `_live_laser_child_work_order`.)
    child = _live_laser_child_work_order(db, parent_work_order=parent_work_order, company_id=company_id)
    if child:
        return child

    # A soft-deleted child exists but no live one: REFUSE rather than silently create a
    # second laser child alongside the deleted one. Creating one would fork the parent's
    # nest history in two and leave the deleted work order's operations, nests and
    # material ties stranded; 409 (the state conflicts with the request) names the work
    # order and the one remedy that keeps that history in one place.
    deleted_child = (
        db.query(WorkOrder)
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.parent_work_order_id == parent_work_order.id,
            WorkOrder.work_order_type == WorkOrderType.LASER_CUTTING.value,
            WorkOrder.is_deleted == True,  # noqa: E712
        )
        .order_by(WorkOrder.id.desc())
        .first()
    )
    if deleted_child is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"The laser work order for {parent_work_order.work_order_number} "
                f"({deleted_child.work_order_number}) was deleted. It must be restored before "
                "importing or adding nests, so its nests and material ties stay on one work order. "
                "Restoring requires an admin or manager (POST /work-orders/{id}/restore)."
            ),
        )

    child = WorkOrder(
        company_id=company_id,
        work_order_number=generate_work_order_number(db, company_id),
        part_id=parent_work_order.part_id,
        parent_work_order_id=parent_work_order.id,
        work_order_type=WorkOrderType.LASER_CUTTING.value,
        # A nest package is a DISPATCH POOL by construction, so pin the flag to the
        # pooled value rather than inherit the sequenced create-default. It is inert
        # either way (is_laser_dispatch_work_order short-circuits above it at every
        # seam), but a laser WO serializing sequential_operations=true would put a
        # claim on the screen that its own behavior contradicts.
        sequential_operations=False,
        quantity_ordered=1,
        status=WorkOrderStatus.DRAFT,
        priority=parent_work_order.priority,
        due_date=parent_work_order.due_date,
        customer_name=parent_work_order.customer_name,
        customer_po=parent_work_order.customer_po,
        notes=f"Laser cutting child work order for {parent_work_order.work_order_number}",
        # Same part as the parent, so the same BOM pin (migration 144): a NULL parent pin stays
        # NULL and both follow the active BOM together.
        bom_id=parent_work_order.bom_id,
    )
    db.add(child)
    db.flush()
    return child


def _resolve_laser_target(
    db: Session,
    *,
    work_order: WorkOrder,
    company_id: int,
) -> tuple[Optional[WorkOrder], WorkOrder]:
    """Resolve the (parent, laser) WO pair for the ``{work_order_id}`` nest endpoints.

    Classic flow: the addressed WO is an assembly parent -> find-or-create its
    LASER_CUTTING child via ``_ensure_laser_child_work_order`` (which takes the
    per-parent advisory lock).

    Generalized flow: the addressed WO is ITSELF ``work_order_type='laser_cutting'``
    (a standalone nest WO, or a laser child addressed directly) -> operate on it
    directly instead of nesting another child under it. The same advisory-lock
    discipline applies: lock the laser WO's own key so a concurrent import /
    manual add targeting it serializes, and ALSO its parent's key (when it has
    one) so a parent-addressed import racing a child-addressed import serializes
    too. Lock order (parent key first, then own key) matches the classic flow's
    single parent-key acquisition, so the two flows cannot deadlock.

    Returns ``(parent_work_order_or_None, laser_work_order)`` -- parent is None
    for standalone nest WOs.
    """
    if work_order.work_order_type == WorkOrderType.LASER_CUTTING.value:
        if work_order.parent_work_order_id:
            acquire_generator_lock(db, f"laser_child_work_order:{work_order.parent_work_order_id}", company_id)
        acquire_generator_lock(db, f"laser_child_work_order:{work_order.id}", company_id)
        return work_order.parent_work_order, work_order
    return work_order, _ensure_laser_child_work_order(db, parent_work_order=work_order, company_id=company_id)


def _existing_laser_target(db: Session, *, work_order: WorkOrder, company_id: int) -> Optional[WorkOrder]:
    """The laser work order ``_resolve_laser_target`` would operate on, if it exists -- read-only.

    The same branch as ``_resolve_laser_target`` (a ``laser_cutting`` WO is its own target; an
    assembly parent's target is its live laser child) with no advisory lock and no creation, so
    a refusal judged against it can run before the import does any work. ``None`` when a parent
    has no live laser child yet (the import would create a fresh, empty one).
    """
    if work_order.work_order_type == WorkOrderType.LASER_CUTTING.value:
        return work_order
    return _live_laser_child_work_order(db, parent_work_order=work_order, company_id=company_id)


def _load_parent_work_order(db: Session, work_order_id: int, company_id: int) -> WorkOrder:
    """Load the WO addressed by a ``{work_order_id}`` laser-nest endpoint.

    In the classic flow this is the parent assembly WO; since the standalone-nest
    generalization it may also be a laser-cutting WO itself (see
    ``_resolve_laser_target``).
    """
    work_order = (
        db.query(WorkOrder)
        .options(joinedload(WorkOrder.part))
        .filter(
            WorkOrder.id == work_order_id,
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712 - never rebuild/RELEASE a soft-deleted WO
        )
        .first()
    )
    if not work_order:
        raise HTTPException(status_code=404, detail="Work order not found")
    return work_order


def _laser_wo_audit_values(work_order: WorkOrder) -> dict:
    """WO-level audit snapshot for the laser-nest write paths.

    The import/manual endpoints force-set ``status`` (keeping an on-hold job on hold),
    stamp the release they perform and rewrite the quantity fields on the target laser
    WO; these are the fields whose old->new change the WO-level ``log_update`` records
    (invariant 2).
    """
    status_value = work_order.status.value if hasattr(work_order.status, "value") else work_order.status
    return {
        "status": status_value,
        "released_at": to_utc_iso(work_order.released_at),
        "released_by": work_order.released_by,
        "quantity_ordered": float(work_order.quantity_ordered or 0),
        "quantity_complete": float(work_order.quantity_complete or 0),
        "quantity_scrapped": float(work_order.quantity_scrapped or 0),
    }


def _release_laser_work_order_for_nests(work_order: WorkOrder, *, released_by: int) -> None:
    """The nest routes' force-RELEASE of their laser work order, recorded as a release.

    Used only when the caller explicitly asked for immediate Release (``release=true``).
    Two rules on top of the plain status write:

    * an **ON_HOLD** job stays ON_HOLD. The usual reason to hold a package is bad nests,
      and the fix is a re-import; silently lifting the hold here put the corrected (or
      still-bad) nests straight back on the floor. The rebuilt nest operations are then
      refused by every start verb until someone runs ``POST /work-orders/{id}/resume``.
      ON_HOLD is non-terminal, so new material ties stay consumable.
    * moving the job INTO RELEASED stamps ``released_by`` / ``released_at`` when it was
      DRAFT or carries no stamp yet (a freshly created child or standalone job included):
      the importer IS who authorized it, and the resume verb reads the stamp as the
      release record. An existing stamp on a RELEASED / IN_PROGRESS job is preserved, so
      a corrective re-import never rewrites who first released the job.

    Callers snapshot ``_laser_wo_audit_values`` BEFORE calling this so the WO-level
    ``log_update`` records the status and the stamp.
    """
    if work_order.status == WorkOrderStatus.ON_HOLD:
        return
    if work_order.status == WorkOrderStatus.DRAFT or work_order.released_at is None:
        work_order.released_by = released_by
        work_order.released_at = datetime.utcnow()
    work_order.status = WorkOrderStatus.RELEASED


def _refuse_terminal_laser_nest_write(work_order: WorkOrder) -> None:
    """A complete, closed, or cancelled laser job cannot take a nest write.

    ``PUT /work-orders/{id}`` refuses to leave a terminal status. A default nest
    import or manual add must not reopen that job as DRAFT, and ``release=true``
    must not reopen it as RELEASED.
    """
    if work_order.status not in TERMINAL_WO_STATUSES:
        return
    current = work_order.status.value if hasattr(work_order.status, "value") else work_order.status
    raise HTTPException(
        status_code=409,
        detail=f"cannot add or replace nests on a work order in terminal status '{current}'",
    )


def _apply_laser_nest_write_status(work_order: WorkOrder, *, released_by: int, release: bool) -> None:
    """Default nest writes land DRAFT; ``release=true`` keeps the born-RELEASED path.

    A job already on the floor (RELEASED / IN_PROGRESS) stays there on a re-import or
    nest add: taking it off the floor is Return to Draft, not a side effect of writing
    nests. ON_HOLD stays ON_HOLD either way. A new or previously DRAFT job stays DRAFT
    unless the caller asked to release it now -- Release remains the authorization step.
    Terminal jobs are refused before this helper runs.
    """
    if work_order.status in TERMINAL_WO_STATUSES:
        _refuse_terminal_laser_nest_write(work_order)
    if work_order.status == WorkOrderStatus.ON_HOLD:
        return
    if release:
        _release_laser_work_order_for_nests(work_order, released_by=released_by)
        return
    if work_order.status in (WorkOrderStatus.RELEASED, WorkOrderStatus.IN_PROGRESS):
        # A pre-deploy package can be on the floor with no stamp. Record the
        # missing release without changing status; this is not a new release.
        if work_order.released_at is None:
            work_order.released_by = released_by
            work_order.released_at = datetime.utcnow()
        return
    if work_order.status == WorkOrderStatus.DRAFT:
        return
    # Every WorkOrderStatus is handled above. A new status must not silently
    # land DRAFT the way the original fallthrough reopened terminal jobs.


def _park_draft_laser_nest_operations(db: Session, work_order: WorkOrder) -> None:
    """A DRAFT laser job must not leave READY nests on the dispatch board.

    Nest operations are born READY because a released laser WO is a dispatch pool.
    The dispatch query does not exclude DRAFT work orders, so a draft import parks
    those un-worked READY rows at PENDING. Release is what promotes them.
    """
    if work_order.status != WorkOrderStatus.DRAFT:
        return
    operations = (
        db.query(WorkOrderOperation)
        .filter(
            WorkOrderOperation.work_order_id == work_order.id,
            WorkOrderOperation.company_id == work_order.company_id,
        )
        .all()
    )
    for operation in operations:
        if operation.status == OperationStatus.READY:
            operation.status = OperationStatus.PENDING


def _lock_laser_import_wipe_operations(
    db: Session, *, laser_work_order: WorkOrder, company_id: int
) -> list[WorkOrderOperation]:
    """Row-lock every operation the package import will DELETE, before the work order and the audit chain.

    SFI-1 is the lock order every floor and office completion, production report and clock-out
    takes: the OPERATION row (``SELECT ... FOR UPDATE``) first, then the WORK ORDER row, then --
    for its audit row -- the global audit-chain lock. The import used to take the work order's row
    lock (``_check_laser_header_before_audit``) and the chain lock (the superseded-nest
    ``log_delete`` rows) first and only reach the operations when the rebuild DELETEd them, so a
    nest completion landing mid-import closed a lock cycle Postgres breaks by rolling one side
    back (40P01). Locking the wipe set first -- right after the target is resolved, before any other
    row lock and any write to an existing job -- puts the import on the floor's order: operations
    -> work order -> audit chain (invariant 4: row locks before the global chain lock). The caller
    is ``_lock_laser_import_rows``, which then takes the work order without waiting while it holds
    these.

    The set is ``laser_nest_service.laser_import_wipe_operation_ids`` -- the one definition the
    rebuild deletes and the API-token refusal judges -- locked in ascending id order, tenant-scoped.
    ``populate_existing()`` refreshes the session's copies from the locked rows, so the token
    re-check that follows and the rebuild's version-checked DELETEs judge exactly what is locked.
    That discards nothing: called first in the import's transaction, no write to these rows is
    pending yet. Writes nothing. Returns the locked operations. A standalone job or a classic
    parent's freshly created child has no operations, so there is nothing to lock.
    """
    operation_ids = laser_import_wipe_operation_ids(db, child_work_order=laser_work_order, company_id=company_id)
    if not operation_ids:
        return []
    return (
        tenant_query(db, WorkOrderOperation, company_id)
        .filter(WorkOrderOperation.id.in_(operation_ids))
        .order_by(WorkOrderOperation.id.asc())
        .with_for_update()
        .populate_existing()
        .all()
    )


# How many times the package import takes its operation locks and then tries the work order
# before it gives up with the 409 (``_lock_laser_import_rows``). Each failed try lets go of the
# operations and waits for the work order's holder to finish first, so a retry is only spent when
# yet another writer took the work order in between.
_LASER_IMPORT_LOCK_ATTEMPTS = 3


class _LaserWorkOrderBusy(Exception):
    """Internal to ``_lock_laser_import_rows``: another writer holds the laser work order's row lock."""


def _try_lock_laser_work_order(db: Session, *, work_order: WorkOrder, company_id: int) -> bool:
    """Take the import's ``work_orders`` row lock only if nobody holds a conflicting one -- never wait.

    ``FOR NO KEY UPDATE SKIP LOCKED``: a row another writer holds comes back as no row, at once,
    where a plain ``FOR UPDATE`` would queue. ``NO KEY UPDATE`` is the strength the import needs and
    no more: it never changes the work order's key, it still blocks every other header ``UPDATE`` and
    row lock (so ``_check_laser_header_before_audit``'s version check stays sound until commit), and
    it does not conflict with the ``KEY SHARE`` a foreign-key check takes -- a time entry, event or
    blocker inserted against this work order is not a reason to back off. Column-only, so the loaded
    work order is never refreshed (the header check compares against it). SQLite renders no lock
    clause, so there the row always comes back. True when the lock is held.
    """
    locked_version = (
        tenant_filter(db.query(WorkOrder.version), WorkOrder, company_id)
        .filter(WorkOrder.id == work_order.id)
        .with_for_update(key_share=True, skip_locked=True)
        .scalar()
    )
    return locked_version is not None


def _wait_for_laser_work_order(db: Session, *, work_order: WorkOrder, company_id: int) -> None:
    """Wait for the writer holding the laser work order to finish, holding no row lock while waiting.

    Takes the same ``FOR NO KEY UPDATE`` the import needs inside its own savepoint and rolls the
    savepoint straight back, which releases it: the call returns once the holder has committed or
    rolled back. The import holds no row lock here (its operation locks went with the try's
    savepoint; only its ``laser_child_work_order:*`` advisory locks remain, which no writer takes
    while holding this row), so this wait cannot close a cycle.
    """
    waiter = db.begin_nested()
    try:
        (
            tenant_filter(db.query(WorkOrder.id), WorkOrder, company_id)
            .filter(WorkOrder.id == work_order.id)
            .with_for_update(key_share=True)
            .scalar()
        )
    finally:
        waiter.rollback()


def _lock_laser_import_rows(db: Session, *, laser_work_order: WorkOrder, company_id: int) -> bool:
    """Lock what the package import rewrites on an existing laser job: its operations, then the work order.

    Two lock orders exist on a work order and its operations, and the import must never wait for
    one half while it holds the other. The floor's SFI-1 verbs (completion, production report,
    clock-out, reduce-production, material return) lock the OPERATION, then the WORK ORDER. Every
    writer that dirties both through the unit of work without locking first flushes the WORK
    ORDER's ``UPDATE`` before the operation's (a first clock-in or office start on a released job,
    ``PUT /work-orders/{id}`` returning to draft, release, a reconcile heal), a time-entry or event
    insert checks its work-order foreign key before its operation one, and force-complete, the
    scheduling routes and nest restore lock the work order first outright. So:

    1. the operations the wipe deletes, ascending id, blocking (``_lock_laser_import_wipe_operations``):
       an SFI-1 verb already holding one finishes first, and cannot then queue on the work order,
       which the import does not hold yet;
    2. the work order, only if it is free (``_try_lock_laser_work_order``, ``SKIP LOCKED``). If a
       work-order-first writer holds it, that writer may be about to queue on an operation the
       import holds -- the cycle Postgres settles by rolling one side back. Instead the import rolls
       its savepoint back, releasing the operation locks, waits for that writer to finish while
       holding no row lock (``_wait_for_laser_work_order``), and starts again from step 1.

    The import therefore never waits for the work order while it holds an operation, and never for
    an operation while it holds the work order. After ``_LASER_IMPORT_LOCK_ATTEMPTS`` busy tries it
    raises ``StaleDataError`` -- the route's 409 "refresh and try again" -- having written nothing.
    Whatever a writer it waited for changed is judged as usual: the operations are re-read under
    their lock, and a work order saved in the meantime fails the header check's version comparison
    (409). Called first in the import's transaction on an existing laser job, before any write and
    any audit row; a job with no operation to replace locks nothing here (the header check then
    takes the work order, holding no operation lock).

    Returns True when it locked at least one operation (and then the work order), False when the
    job has none to replace. The caller takes the global audit-chain lock early -- as its own
    statement, before its first audit row (``AuditService.acquire_chain_lock``) -- only on True:
    that lock is there for the race in which the import holds these operations while a writer
    holding the chain waits for one of them. On False the chain lock is left to the first audit row,
    so the import does not hold that all-tenant lock across the rebuild's operation inserts and
    nest-PDF blob writes before it needs to. One shape stays exposed, deliberately: an EXISTING
    laser job with nothing to replace still holds its work order's row lock from the header check,
    so a writer that takes the chain first and then waits on that work order (a shop-floor start
    on a non-nest operation of the job, say) can meet the import at the import's first audit row.
    The import's loss there happens inside ``AuditService.log``, which re-raises it, so it answers
    the same lost-race 409 as a loss anywhere else; nothing of it commits. That needs a laser job
    with no nest operation that the floor is writing at the same moment.
    """
    for attempt in range(1, _LASER_IMPORT_LOCK_ATTEMPTS + 1):
        try:
            with db.begin_nested():
                operations = _lock_laser_import_wipe_operations(
                    db, laser_work_order=laser_work_order, company_id=company_id
                )
                if not operations:
                    return False
                if not _try_lock_laser_work_order(db, work_order=laser_work_order, company_id=company_id):
                    # Leaving the block this way rolls the savepoint back: the operation locks go too.
                    raise _LaserWorkOrderBusy()
            return True
        except _LaserWorkOrderBusy:
            logger.info(
                "Laser-nest import found work order %s held by another writer (try %s of %s); "
                "released its operation locks to wait",
                laser_work_order.id,
                attempt,
                _LASER_IMPORT_LOCK_ATTEMPTS,
            )
        if attempt < _LASER_IMPORT_LOCK_ATTEMPTS:
            _wait_for_laser_work_order(db, work_order=laser_work_order, company_id=company_id)
    raise StaleDataError(
        f"work_orders row {laser_work_order.id} stayed locked by other writers through "
        f"{_LASER_IMPORT_LOCK_ATTEMPTS} tries to lock it after its operations"
    )


def _check_laser_header_before_audit(db: Session, *, work_order: WorkOrder, company_id: int) -> None:
    """Version-check and row-lock the import's laser work order BEFORE its first audit row.

    The package import writes this header twice: the release and the zeroed counts just before
    this runs (a draft, an unstamped or a hand-counted job), and ``quantity_ordered`` re-derived
    after the rebuild. ``AuditService.log`` flushes the whole session as it opens its
    ``begin_nested()`` savepoint and swallows every error there that is not a database
    (``DBAPIError``) error, so when an audit call is what flushes a header someone else saved
    mid-import, the ``StaleDataError`` is eaten there and the next statement fails as a
    ``PendingRollbackError`` -- answered as the 400 for a conflicting nest row, the wrong cause.
    So, before any audit row:

    * ``db.flush()`` sends what the header has pending (the session is ``autoflush=False``), so
      its version-checked ``UPDATE`` raises ``StaleDataError`` here, outside the audit service;
    * a ``FOR NO KEY UPDATE`` read of the stored ``version`` covers a header with nothing pending yet.
      Its first ``UPDATE`` may come only after the rebuild (a re-derived ``quantity_ordered``),
      or never: a re-import with the same total planned runs onto a released, stamped job with
      zero counts writes nothing to the header at all. Without the read, a count someone saved
      mid-import would then survive the IMPORT-REPLACES-EVERYTHING zeroing with a 200, and the
      work-order audit row would skip itself as unchanged. A mismatch is the same concurrent
      edit, raised as the same error -- so that shape now answers 409, deliberately, where it
      used to answer 200.

    On a job with operations to replace, ``_lock_laser_import_rows`` already holds this row lock
    (taken after the operation locks, SFI-1, and only when free), so neither step waits here; on any
    other job this is where the import takes it, holding no operation lock. Either way it comes
    before the global audit-chain lock (invariant 4), and once it is held nobody else can save the
    header before commit. ``NO KEY UPDATE`` matches that lock and is all the import needs (see
    ``_try_lock_laser_work_order``): a stronger ``FOR UPDATE`` here would queue on a concurrent
    insert's foreign-key ``KEY SHARE`` while the import holds the operations that insert waits for.
    The post-rebuild ``UPDATE`` is still flushed by the caller before the work-order audit row, so a
    failure there is never swallowed inside the audit service either. The read is column-only, so it
    never refreshes the loaded row -- which would hide the very mismatch it checks. It writes nothing
    the import would not have.
    """
    db.flush()
    stored_version = (
        tenant_filter(db.query(WorkOrder.version), WorkOrder, company_id)
        .filter(WorkOrder.id == work_order.id)
        .with_for_update(key_share=True)
        .scalar()
    )
    if stored_version != work_order.version:
        raise StaleDataError(
            f"work_orders row {work_order.id} is at version {stored_version}; "
            f"this request loaded version {work_order.version}"
        )


# The closed vocabulary for how each imported row's sheet part came to be chosen:
#
#   ``auto``    -- the server suggested it and the planner CONFIRMED it in the
#                  review grid's accept dialog.
#   ``planner`` -- the planner chose it themselves (per row or package-wide),
#                  whether or not a suggestion was on offer.
#   ``prefill`` -- carried forward from the tie the nest already had, on re-import.
#
# Only COMMITTED ties are described. A row the planner left untied, and a
# suggestion they never confirmed, both import without a tie -- so there is no
# decision to record and the client omits them rather than inventing a value.
# Anything else is dropped (see ``_parse_sheet_match_provenance``).
#
# Keep in lock-step with ``PROVENANCE_BY_TIE_SOURCE`` in
# ``frontend/src/components/laser/LaserNestImportWizard.tsx`` -- the client maps
# its richer internal ``TieSource`` (which also models the uncommitted states)
# down to exactly these three on the way out.
_SHEET_MATCH_PROVENANCE_VALUES = frozenset({"auto", "planner", "prefill"})

# A source_file is a relative path inside the uploaded package; LaserNestImportRow
# already caps it at 1000, but the audit log is append-only and hash-chained, so
# what lands THERE gets the tighter, realistic filename bound.
_MAX_PROVENANCE_KEY_CHARS = 255


def _parse_sheet_match_provenance(raw: Optional[str], known_source_files: Optional[Set[str]] = None) -> Dict[str, str]:
    """Decode the import's optional ``sheet_match_provenance`` form field.

    OBSERVATIONAL ONLY. This is a client-reported breadcrumb -- how the planner
    says each row's sheet was chosen -- recorded on the WO-level audit row so the
    "did the suggestions actually get used" question is answerable later. It MUST
    NEVER participate in resolution and MUST NEVER create a tie: ties come from
    the validated ``rows`` (``material_part_id``) and nothing else. Because it is
    untrusted client input that only ever lands in ``extra_data``, a malformed or
    hostile value is DISCARDED rather than 400'd -- refusing an import over a
    telemetry field would punish the planner for a wizard bug.

    THE AUDIT LOG IS APPEND-ONLY AND HASH-CHAINED, so everything that reaches it
    from here is bounded on BOTH axes, not just one:

    * VALUES are filtered to the closed vocabulary above, so no free text lands.
    * KEYS are capped in count (``LASER_PDF_PACKAGE_MAX``) *and* in length
      (``_MAX_PROVENANCE_KEY_CHARS``) *and* intersected with the ``source_file``
      values of the rows actually being imported. Count alone was not enough: 50
      keys at the old 1000-char truncation is ~50 KB of caller-chosen text
      permanently appended to the tenant's immutable quality record, per call,
      with nothing able to redact it.

    The intersection also makes the breadcrumb HONEST rather than merely bounded.
    Without it a client could assert ``{"nest_07.pdf": "auto"}`` for a row it
    imported untied, or for a file not in the package at all, and the audit row
    would record the claim as fact -- in the row someone reads when asking why
    the wrong lot was depleted.
    """
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        logger.warning("Discarding malformed sheet_match_provenance on laser-nest import")
        return {}
    if not isinstance(parsed, dict):
        logger.warning("Discarding non-object sheet_match_provenance on laser-nest import")
        return {}
    provenance: Dict[str, str] = {}
    dropped = 0
    for source_file, value in parsed.items():
        if len(provenance) >= LASER_PDF_PACKAGE_MAX:
            break
        if (
            isinstance(source_file, str)
            and len(source_file) <= _MAX_PROVENANCE_KEY_CHARS
            and (known_source_files is None or source_file in known_source_files)
            and isinstance(value, str)
            and value in _SHEET_MATCH_PROVENANCE_VALUES
        ):
            provenance[source_file] = value
        else:
            dropped += 1
    if dropped:
        # Logged, not silent: a client sending a value outside the vocabulary is
        # far more likely to be a wizard/server vocabulary DRIFT than an attack,
        # and a drift that produces an empty audit field is otherwise invisible
        # until someone asks the question this breadcrumb exists to answer.
        logger.warning(
            "Dropped %s sheet_match_provenance entr%s outside the accepted vocabulary %s",
            dropped,
            "y" if dropped == 1 else "ies",
            sorted(_SHEET_MATCH_PROVENANCE_VALUES),
        )
    return provenance


def _suggestion_to_row_value(suggestion: Any) -> dict:
    """Serialize one ``SheetSuggestion`` dataclass for the wire.

    ``dataclass_asdict`` walks the nested ``CandidatePart`` / ``MatchDiagnostic``
    dataclasses too, so the only hand-work is DROPPING ``alloy_score``: it is the
    matcher's internal alloy-agreement weight behind ``score``, not part of the
    contract, and nothing downstream may start reading it. Dropping it here (not
    in the schema) means it can never reach the wire even if a caller dumps the
    dict directly.
    """
    payload = dataclass_asdict(suggestion)
    for candidate in payload.get("candidates") or []:
        candidate.pop("alloy_score", None)
    return payload


def _claimed_candidate(suggestion: Any) -> Optional[Any]:
    """The candidate a row's stock annotation was computed against.

    Mirrors ``_annotate_stock``: the pre-filled part when the deterministic gate
    named one, otherwise the top of the shortlist. Exactly one candidate per row
    is ever stock-annotated, and this is it.
    """
    candidates = suggestion.candidates or []
    if not candidates:
        return None
    if suggestion.auto_fill_part_id is not None:
        return next((c for c in candidates if c.part_id == suggestion.auto_fill_part_id), None)
    return candidates[0]


def _build_laser_preview_response(
    package_name: str,
    nests: list[dict],
    *,
    source_page_count: Optional[int] = None,
    segmentation_warning: Optional[str] = None,
    skipped_pages: Optional[List[int]] = None,
    sheet_matches: Optional[dict] = None,
    parts_quantity_warnings: Optional[List[str]] = None,
) -> LaserNestPreviewResponse:
    """Assemble a preview response, optionally carrying sheet-stock suggestions.

    ``sheet_matches`` is ``{source_file: SheetSuggestion}`` from the matcher, or
    None. When it is None NOTHING changes: the row dicts are passed through by
    reference and the three roll-ups stay 0 -- which is what the IMPORT response
    echo relies on. When it is present the rows are SHALLOW-COPIED before the
    ``sheet_suggestion`` key is set, so the caller's dicts (and the
    ``ParsedLaserNest`` values behind them) are never mutated.
    """
    rows = nests
    suggested = shortlist = short_stock = 0
    if sheet_matches:
        enriched: list[dict] = []
        for nest in nests:
            row = dict(nest)
            suggestion = sheet_matches.get(row.get("source_file"))
            if suggestion is not None:
                row["sheet_suggestion"] = _suggestion_to_row_value(suggestion)
                if suggestion.auto_fill_part_id is not None:
                    suggested += 1
                elif suggestion.status == STATUS_AMBIGUOUS and suggestion.candidates:
                    shortlist += 1
                claimed = _claimed_candidate(suggestion)
                if claimed is not None and claimed.stock_state in ("short", "none"):
                    short_stock += 1
            enriched.append(row)
        rows = enriched

    return LaserNestPreviewResponse(
        package_name=package_name,
        nest_count=len(nests),
        total_planned_runs=sum(int(nest.get("planned_runs") or 0) for nest in nests),
        nests=rows,
        source_page_count=source_page_count,
        segmentation_warning=segmentation_warning,
        skipped_pages=skipped_pages,
        suggested_row_count=suggested,
        shortlist_row_count=shortlist,
        short_stock_row_count=short_stock,
        parts_quantity_warnings=list(parts_quantity_warnings or []),
    )


# Bounded fan-out for the per-PDF AI extraction. extract_nest_fields_from_pdf is
# sync/blocking (now up to TWO sequential LLM calls per file), so each call is
# dispatched to the threadpool; the semaphore caps concurrent in-flight
# extractions. Module-level -- i.e. PROCESS-GLOBAL, shared across requests --
# so concurrent previews can't multiply up to the shared anyio threadpool's
# ~40 tokens and starve every other sync endpoint for the LLM-call duration.
# (asyncio.Semaphore binds its loop lazily on 3.10+, so creating it at import
# time is safe; the app runs a single event loop.)
_LASER_PDF_EXTRACT_CONCURRENCY = 5
_laser_pdf_extract_semaphore = asyncio.Semaphore(_LASER_PDF_EXTRACT_CONCURRENCY)


async def _parse_laser_nest_pdf_package_async(
    folder: str,
    company_id: int,
    *,
    cnc_hints: Optional[dict[str, str]] = None,
    filename_is_cnc_hint: bool = True,
) -> list[ParsedLaserNest]:
    """Parallelized counterpart to ``parse_laser_nest_pdf_package``.

    Globs the PDFs here (enforcing the same cap), then runs the per-file AI
    extraction concurrently via ``run_in_threadpool`` under the process-global
    semaphore. Returns rows in stable (sorted-path) order. The sync helper is
    kept for the offline path and tests; this one is what the async endpoint
    uses for latency.

    The bare-PDF path passes ``filename_is_cnc_hint=False`` (its files carry
    synthetic ``nest-pNNN`` split names, which must not be offered to the model
    as CNC numbers) plus optional per-file ``cnc_hints`` keyed by rel path,
    sourced from the segmentation pass.
    """
    root = Path(folder).expanduser().resolve()
    pdf_paths = sorted(p for p in root.rglob("*.pdf") if p.is_file())
    if not pdf_paths:
        raise ValueError("No PDF files found in package")
    if len(pdf_paths) > LASER_PDF_PACKAGE_MAX:
        raise ValueError(
            f"Package has {len(pdf_paths)} PDFs; the limit is {LASER_PDF_PACKAGE_MAX}. "
            "Split the package into smaller batches."
        )

    async def _extract(path: Path) -> ParsedLaserNest:
        rel_path = str(path.relative_to(root))
        async with _laser_pdf_extract_semaphore:
            result = await run_in_threadpool(
                functools.partial(
                    extract_nest_fields_from_pdf,
                    str(path),
                    path.name,
                    company_id,
                    cnc_hint=(cnc_hints or {}).get(rel_path),
                    filename_is_cnc_hint=filename_is_cnc_hint,
                )
            )
        parsed = build_parsed_nest_from_extraction(result, abs_path=str(path), rel_path=rel_path)
        # PR 6: the parts table, read deterministically from the text layer in a bounded child
        # process. ``read_nest_report_file`` never raises (a failure is a warning on the result),
        # and the guard below keeps an unexpected one from costing the row its AI fields.
        try:
            report = await run_in_threadpool(read_nest_report_file, str(path))
            parsed = dataclass_replace(parsed, parts_table=parts_table_preview_dict(report, parsed.cnc_number))
        except Exception:  # noqa: BLE001 - the parts table is advisory; the nest row is not
            logger.warning("Laser-nest parts-table read failed for %s", path.name, exc_info=True)
        return parsed

    # return_exceptions=True so one bad PDF can't sink the whole preview batch
    # (the documented anti-goal). extract_nest_fields_from_pdf is itself
    # never-raise, so this is belt-and-suspenders for an unexpected raise in the
    # threadpool dispatch / row assembly: a failed task degrades to a
    # filename-only ParsedLaserNest with a low confidence, in stable path order.
    results = await asyncio.gather(*(_extract(path) for path in pdf_paths), return_exceptions=True)
    nests: list[ParsedLaserNest] = []
    for path, result in zip(pdf_paths, results):
        if isinstance(result, Exception):
            logger.warning("Laser-nest preview extraction failed for %s: %s", path.name, result)
            rel_path = str(path.relative_to(root))
            nests.append(
                build_parsed_nest_from_extraction(
                    {"cnc_number": None, "extraction_confidence": "low"},
                    abs_path=str(path),
                    rel_path=rel_path,
                )
            )
        else:
            nests.append(result)
    return nests


async def _preview_nests_from_folder(folder: str, company_id: int) -> list[dict]:
    """Detect package shape and return preview rows as dicts.

    PDF package -> parallel AI extraction; otherwise the legacy CNC-file parser
    (sync; run off the event loop). Raises ``ValueError`` (empty/over-cap) for
    the caller to translate into a 400.
    """
    if package_has_pdfs(folder):
        nests = await _parse_laser_nest_pdf_package_async(folder, company_id)
    else:
        nests = await run_in_threadpool(parse_laser_nest_folder, folder)
    return [nest.as_dict() for nest in nests]


async def _read_bare_pdf_page_count_or_400(temp_path: str) -> int:
    """Page count of an uploaded bare PDF, with the shared 400 translations.

    Unreadable bytes are a client problem (not a 500); the page cap reuses the
    package cap -- one segmented multi-page PDF costs the same per-nest AI
    fan-out as a ZIP of that many PDFs, so it gets the same ceiling.
    """
    try:
        page_count = await run_in_threadpool(get_pdf_page_count, temp_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Could not read the PDF") from exc
    if page_count > LASER_PDF_PACKAGE_MAX:
        raise HTTPException(
            status_code=400,
            detail=f"PDF has {page_count} pages; the limit is {LASER_PDF_PACKAGE_MAX}. "
            "Split the PDF into smaller batches.",
        )
    return page_count


def _confirmed_pdf_segments(rows: list[LaserNestImportRow]) -> list[list[int]]:
    """Derive the deterministic split plan for a bare-PDF import from its rows.

    The commit path re-splits the re-sent PDF by the rows' CONFIRMED page lists
    -- no AI, no re-segmentation -- so every row must carry ``source_pages``,
    and its ``source_file`` must equal the name the split will deterministically
    derive for those pages. A mismatch means the rows came from a different
    preview (or were hand-mangled): reject as a stale preview rather than
    attaching the wrong pages to a nest. Out-of-range and duplicate segments
    are rejected downstream by ``split_pdf_segments`` (ValueError -> 400).

    Rows must also be page-DISJOINT: segmentation guarantees every page lands in
    at most one nest, so overlapping-but-distinct ranges (e.g. [1,2] and [2,3])
    can only come from a hand-crafted payload -- without this check one source
    page would silently land in two nests' Documents.
    """
    segments: list[list[int]] = []
    claimed_pages: set[int] = set()
    for row in rows:
        if not row.source_pages:
            raise HTTPException(
                status_code=400,
                detail="Each nest row must include source_pages for a bare-PDF import. "
                "Preview the PDF first, then confirm the rows.",
            )
        expected_name = segment_file_name(list(row.source_pages))
        if row.source_file.strip() != expected_name:
            raise HTTPException(
                status_code=400,
                detail=f"Nest row source_file '{row.source_file}' does not match its source_pages "
                f"(expected '{expected_name}'). The preview is stale; re-run it and confirm again.",
            )
        overlap = claimed_pages.intersection(row.source_pages)
        if overlap:
            raise HTTPException(
                status_code=400,
                detail=f"Nest rows overlap on page(s) {sorted(overlap)}; each PDF page may belong to "
                "at most one nest. The preview is stale; re-run it and confirm again.",
            )
        claimed_pages.update(row.source_pages)
        segments.append(list(row.source_pages))
    return segments


def _resolve_package_pdf(package_dir: str, source_file: str) -> str:
    """Resolve a confirmed row's ``source_file`` to an absolute PDF path inside
    ``package_dir``, rejecting path traversal (mirrors ``_safe_extract_zip``).

    Raises ``ValueError`` if the path escapes the package or the file is missing.
    """
    root = Path(package_dir).resolve()
    target = (root / source_file).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"Invalid nest source path: {source_file}") from exc
    if not target.is_file():
        raise ValueError(f"Nest source file not found in package: {source_file}")
    return str(target)


def _build_confirmed_pdf_nests(package_dir: str, rows: list[LaserNestImportRow]) -> list[ParsedLaserNest]:
    """Build ParsedLaserNest objects from confirmed wizard rows (no AI re-call).

    Rows are already-validated ``LaserNestImportRow`` models (the raw JSON was
    parsed through Pydantic at the endpoint, so ``planned_runs`` is a positive
    int and all strings are length-bounded). The re-sent ZIP only supplies the
    PDF bytes; the persisted field values are the planner-confirmed ones.

    Duplicate ``source_file`` values are rejected: two rows pointing at the same
    PDF would double-create nests/Documents and trip ``uq_laser_nests_package_file``
    as an uncaught 500. Raises ``ValueError`` (-> 400) on a repeat.
    """
    if not rows:
        raise ValueError("No nest rows were provided for import")

    nests: list[ParsedLaserNest] = []
    seen_source_files: set[str] = set()
    for row in rows:
        source_file = row.source_file.strip()
        if not source_file:
            raise ValueError("Each nest row must include a source_file")
        if source_file in seen_source_files:
            raise ValueError(f"Duplicate nest source file in import rows: {source_file}")
        seen_source_files.add(source_file)
        abs_path = _resolve_package_pdf(package_dir, source_file)
        cnc_number = (row.cnc_number or "").strip() or None
        nest_name = (row.nest_name or "").strip() or cnc_number or Path(source_file).stem
        nests.append(
            ParsedLaserNest(
                nest_name=nest_name,
                cnc_file_name=Path(source_file).name,
                cnc_file_path=source_file,
                planned_runs=row.planned_runs,
                material=row.material,
                thickness=row.thickness,
                sheet_size=row.sheet_size,
                cnc_number=cnc_number,
                pdf_source_path=abs_path,
                confidence=row.confidence,
                # Per-row work-center override (import-side instruction; resolved
                # and validated in _run_laser_nest_import before the atomic build).
                work_center_id=row.work_center_id,
                # Per-row material tie (import-side instruction; the part is resolved
                # and tenant-validated in _run_laser_nest_import before the atomic
                # build). No fuzzy match off row.material -- an explicit pick only.
                material_part_id=row.material_part_id,
                qty_per_run=row.qty_per_run,
            )
        )
    return nests


@router.get("/browse", response_model=WorkOrderBrowseResponse)
def browse_orders(
    response: Response,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    status: Optional[WorkOrderStatus] = None,
    search: Optional[str] = Query(None, max_length=200),
    customer: Optional[str] = Query(None, max_length=255),
    hide_cots: bool = True,
    scope: Optional[Literal["overdue", "due_today", "late", "held_or_blocked"]] = None,
    work_order_type: Optional[WorkOrderType] = Query(
        None,
        description="Only this work-order type: 'laser_cutting' = nest packages, 'production' = everything else.",
    ),
    sort: Literal["work_order_number", "part", "customer", "due_date", "priority", "status"] = "priority",
    direction: Literal["asc", "desc"] = "asc",
    group: Literal["none", "customer", "customer_po", "part", "status", "assembly"] = "none",
    assembly_part_id: Optional[int] = Query(
        None, ge=1, description="Only jobs whose part or nest assembly is this part."
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Server-filtered page plus exact persisted-record counts; never reconciles on read.

    ``work_order_type=laser_cutting`` narrows the list to nest packages (standalone laser
    work orders and the laser children of production jobs). ``type_counts`` reports how
    many rows each type would show under the other filters, so a client can label the
    choice without a second request.

    ``scope=held_or_blocked`` narrows to unfinished work orders that are on hold or carry at
    least one open or acknowledged blocker, each work order listed once however many blockers
    it has; ``stats.on_hold`` then says how many of ``total`` are on hold.

    ``group=customer_po`` orders rows by customer, then PO number, with blank customer /
    PO values last, so a client that loads every matching window can render complete
    Customer → PO groups. ``group_totals`` still counts by customer.
    """
    require_workspace_access(db, current_user, company_id, "work-orders")
    response.headers["Cache-Control"] = "no-store"
    return browse_work_orders(
        db,
        company_id,
        skip=skip,
        limit=limit,
        status=status,
        search=search,
        customer=customer,
        hide_cots=hide_cots,
        scope=scope,
        work_order_type=work_order_type,
        assembly_part_id=assembly_part_id,
        sort=sort,
        direction=direction,
        group=group,
    )


@router.get("/due-dates", response_model=WorkOrderDueDatesResponse)
def get_work_order_due_dates(
    response: Response,
    start: date = Query(..., description="Inclusive first calendar date of the window (company time zone)."),
    end: date = Query(
        ...,
        description=(
            "Inclusive last calendar date of the window (company time zone); on or after `start`, "
            f"at most {MAX_DUE_DATE_SPAN_DAYS} days after it."
        ),
    ),
    basis: Literal["promise", "due", "ship"] = Query(
        "promise",
        description=(
            "Which date places a row in the window: 'promise' = must-ship-by when set, else due date; "
            "'due' = due date; 'ship' = must-ship-by. Rows with no such date are left out."
        ),
    ),
    include_overdue: bool = Query(
        True,
        description=(
            "Also return carryover rows (is_overdue_carryover): every LATE work order dated outside the "
            "window on either side, and every open, not-complete work order (draft, released, in progress, "
            "on hold) dated before `start`."
        ),
    ),
    include_complete: bool = Query(True, description="Include COMPLETE and CLOSED work orders."),
    customer: Optional[str] = Query(
        None,
        max_length=255,
        description="Only this customer: exact customer name, case-insensitive, surrounding spaces ignored.",
    ),
    hide_cots: bool = Query(
        True, description="Hide work orders for purchased, hardware and raw-material parts (as the list does)."
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Work orders placed on a calendar by due date, with a schedule-risk class per row. Read-only.

    Returns every non-cancelled, non-deleted work order whose `basis` date falls between `start`
    and `end` inclusive (at most 2000 rows, ordered by that date, then priority, then number;
    `truncated` is true when more matched). With `include_overdue` (default), carryover rows are
    added too, flagged `is_overdue_carryover` (basis date outside the window): every LATE work order
    dated before `start` or after `end`, and every open, not-complete work order (draft, released,
    in progress, on hold) dated before `start`.

    `risk` is judged on the PROMISE date (must-ship-by when set, else due date) whatever `basis`
    is: `complete` (COMPLETE/CLOSED), `not_released` (DRAFT), `late` (released, in progress or on
    hold and the promise date is before today; `days_late` says by how many days), `at_risk`
    (open and either on hold or planned to finish after the promise date), else `on_track`.
    `counts` tallies every returned row by risk. `today` is the company's current calendar date.

    Never changes anything: this read does not reconcile operation status from labor evidence,
    so it shows the stored state exactly as saved.
    """
    require_workspace_access(db, current_user, company_id, "work-orders")
    response.headers["Cache-Control"] = "no-store"
    try:
        validate_due_date_window(start, end)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    return load_work_order_due_dates(
        db,
        company_id,
        start=start,
        end=end,
        basis=basis,
        include_overdue=include_overdue,
        include_complete=include_complete,
        customer=customer,
        hide_cots=hide_cots,
    )


@router.get("/", response_model=List[WorkOrderSummary])
def list_work_orders(
    response: Response,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=5000),
    status: Optional[WorkOrderStatus] = None,
    search: Optional[str] = None,
    include_deleted: bool = Query(False, description="Include soft-deleted work orders (admin only)"),
    deleted_only: bool = Query(
        False,
        description="Return ONLY soft-deleted work orders (the restore view). Default false = live WOs only.",
    ),
    part_id: Optional[int] = Query(
        None, description="Only work orders for this part (a part in the active company, else 404)"
    ),
    all_statuses: bool = Query(
        False,
        description="With no ``status``, include complete, closed and cancelled work orders too "
        "(by default they are hidden)",
    ),
    eligible_laser_parent_for: Optional[int] = Query(
        None,
        ge=1,
        description=(
            "Only work orders that POST /work-orders/{id}/link-parent would accept as the parent "
            "of this standalone laser job: live, not laser-cutting, with a part, not terminal, "
            "and with no other live laser child. 404 when the linking work order is not in the "
            "active company."
        ),
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """List work orders with summary info.

    ``part_id`` narrows the list to one part's work orders (the Part workspace's Work Orders
    section); a part that is not in the active company is 404. A deleted part is accepted, so
    its job history stays readable. ``all_statuses=true`` keeps complete, closed and cancelled
    work orders in the default (no ``status``) view, for history; an explicit ``status`` still
    wins.

    ``eligible_laser_parent_for`` narrows the list to parents that
    ``POST /work-orders/{id}/link-parent`` would accept for that standalone laser job.

    ``deleted_only=true`` inverts the soft-delete filter and returns ONLY the
    company's soft-deleted work orders, each carrying ``is_deleted`` / ``deleted_at`` /
    ``deleted_by_name`` so the caller can decide whether to restore it (via
    ``POST /work-orders/{id}/restore``, ADMIN/MANAGER). Without this a deleted work order
    is invisible to every API caller and nothing can be restored.

    UNLIKE the PO and vendor restore views, this one DOES carry its own role gate:
    ADMIN/MANAGER, mirroring exactly the population ``require_role`` admits on
    ``DELETE /work-orders/{id}`` and ``POST /work-orders/{id}/restore`` (superusers and
    platform admins included). A work-order archive is not a view of rows the same
    reader could already see -- the *live* list is role-open to every authenticated
    user, including operators, so leaving the archive ungated would put every deleted
    job in front of a population that can neither delete nor restore one. The gate is an
    explicit in-handler check rather than a router dependency because it applies to this
    ONE parameter; the endpoint dependency stays ``get_current_user``.

    ``deleted_only`` WINS over ``include_deleted`` if both are passed -- it is the
    narrower, explicit view, and the union is not a thing anybody asked for. Note that
    ``include_deleted`` itself is unchanged: an ADMIN passing it still gets live AND
    deleted rows mixed together, and those rows still report ``is_deleted: null``, i.e.
    they stay indistinguishable from live ones in the payload exactly as they are today.
    Non-null provenance means "came from the restore view", nothing else.
    """
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["Pragma"] = "no-cache"

    # The archive gate. Mirrors ``deps.require_role([UserRole.ADMIN, UserRole.MANAGER])``
    # clause for clause (deps.py) rather than hard-coding the two roles: it admits
    # ``is_superuser`` whatever the role column says, and PLATFORM_ADMIN, BOTH before the
    # role test. Miss either and the same person who can DELETE a work order gets 403'd
    # from the only view that would let them undo it. Detail string kept byte-identical to
    # require_role's so an archive refusal is indistinguishable from a delete/restore one.
    #
    # NOT ``status.HTTP_403_FORBIDDEN``: this handler declares a query param named
    # ``status``, which shadows the fastapi ``status`` module for the whole function body
    # -- that expression raises AttributeError and serves 500 instead of 403, and only
    # when the gate actually fires.
    if deleted_only and not (
        current_user.is_superuser
        or current_user.role == UserRole.PLATFORM_ADMIN
        or current_user.role in (UserRole.ADMIN, UserRole.MANAGER)
    ):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    # Tenancy is unconditional and unchanged -- company_id from get_current_company_id
    # scopes BOTH views. ``deleted_only`` only ever flips the is_deleted predicate; it can
    # never widen the tenant scope.
    #
    # The joined part deliberately carries NO ``is_deleted`` predicate (it never did): a
    # deleted work order can legitimately point at a soft-deleted part, and blanking
    # part_number/part_name on the archive would erase exactly the identifying information
    # a reader uses to decide whether to restore the job.
    query = (
        db.query(WorkOrder)
        .filter(WorkOrder.company_id == company_id)
        .options(
            joinedload(WorkOrder.part),
            selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.laser_nest),
        )
    )

    if deleted_only:
        # The restore view. Tested FIRST so it wins over ``include_deleted``: folding it
        # into the branch below would hand an ADMIN who passed both the UNION (live +
        # deleted) instead of the archive. The one-line
        # ``is_deleted == (True if deleted_only else False)`` form the PO/vendor twins use
        # does not transplant here, because this endpoint's false branch carries the extra
        # include_deleted/ADMIN condition.
        query = query.filter(WorkOrder.is_deleted == True)  # noqa: E712
    # Filter out soft-deleted unless explicitly requested by admin
    elif not include_deleted or current_user.role != UserRole.ADMIN:
        query = query.filter(WorkOrder.is_deleted == False)

    if part_id is not None:
        # Applied AFTER the tenant filter above, and resolved tenant-scoped first so a foreign
        # part id is a flat 404 rather than an empty list that confirms nothing either way.
        # Deliberately no ``is_deleted`` predicate: a deleted part's work orders are history.
        if not tenant_query(db, Part, company_id).filter(Part.id == part_id).first():
            # Literal 404, not ``status.HTTP_404_NOT_FOUND``: the ``status`` query param
            # shadows the fastapi module in this function (see the archive gate above).
            raise HTTPException(status_code=404, detail="Part not found")
        query = query.filter(WorkOrder.part_id == part_id)

    if eligible_laser_parent_for is not None:
        from app.services.laser_nest_unit_service import apply_eligible_laser_parent_filter

        query = apply_eligible_laser_parent_filter(
            query,
            db,
            company_id=company_id,
            linking_work_order_id=eligible_laser_parent_for,
        )

    if status:
        query = query.filter(WorkOrder.status == status)
    elif not deleted_only and not all_statuses:
        # Default: exclude complete/closed/cancelled (only show active work orders)
        #
        # DELIBERATELY SKIPPED on the deleted view -- do not "tidy" this back into a plain
        # ``else``. A soft-deleted work order can sit in ANY status (WorkOrder.soft_delete
        # leaves ``status`` untouched), and a COMPLETE- or CANCELLED-then-deleted job is
        # among the likeliest things somebody wants back. Applying this exclusion here
        # would hide those rows from the ONLY list that can see them, so the restore
        # control could never be offered for them and nothing else in the API would reach
        # them either: an archive that hides finished jobs is empty exactly when someone
        # needs it. An explicit ``?status=`` still narrows the deleted view -- that is the
        # branch above, which both views share, as ``search`` below likewise does.
        query = query.filter(
            WorkOrder.status.not_in([WorkOrderStatus.COMPLETE, WorkOrderStatus.CLOSED, WorkOrderStatus.CANCELLED])
        )

    if search:
        search_filter = f"%{search}%"
        query = query.outerjoin(Part, WorkOrder.part_id == Part.id)
        query = query.filter(
            or_(
                WorkOrder.work_order_number.ilike(search_filter),
                WorkOrder.customer_name.ilike(search_filter),
                WorkOrder.customer_po.ilike(search_filter),
                WorkOrder.lot_number.ilike(search_filter),
                WorkOrder.unit_number.ilike(search_filter),
                Part.part_number.ilike(search_filter),
                Part.name.ilike(search_filter),
            )
        )

    # ``WorkOrder.id`` is a TIEBREAKER, not decoration -- do not tidy it away. priority and
    # due_date tie constantly in a real shop (a whole day's jobs share both), and this
    # endpoint is paged with OFFSET/LIMIT by every caller -- the frontend walks it in
    # 500-row windows, on BOTH views. Postgres guarantees no row order at all among tied
    # sort keys, so two OFFSET windows over one tied block can repeat a work order and
    # drop another silently. Pre-existing exposure on the live list, hardened here rather
    # than a bug the deleted view introduced; the archive only made it reachable from a
    # second screen.
    work_orders = query.order_by(WorkOrder.priority, WorkOrder.due_date, WorkOrder.id).offset(skip).limit(limit).all()
    # Reconcile-on-read: a concurrent-write conflict here is benign (idempotent),
    # so it must NOT 500 the list -- _reconcile_and_commit swallows StaleDataError.
    # AUD-3: terminal reconcile-driven transitions are audited to the requesting user.
    #
    # NOT RUN on the deleted view, and that carve-out is load-bearing. The reconcile
    # filters only TERMINAL_WO_STATUSES (work_order_state_service) and carries NO
    # is_deleted predicate anywhere -- it has never been handed a deleted row because this
    # list never returned one. Run it over the archive and merely OPENING the restore
    # screen would drive a soft-deleted RELEASED/IN_PROGRESS job to COMPLETE from stale
    # labor evidence, write audit rows, refresh scheduling, and fire the FG receipt +
    # gated backflush -- inventory movements against a job somebody deleted, caused by a
    # GET, with no actor intent and no reason recorded. The archive is a read of the
    # tombstones, not a resumption of the work; the reconcile resumes when the row is
    # restored and shows up on the live list again.
    if not deleted_only:
        _reconcile_and_commit(db, work_orders, current_user, company_id)

    # Resolve deleted_by -> display name in ONE batched query, and ONLY for the deleted
    # view. SoftDeleteMixin.deleted_by is a bare Integer column with no FK/relationship,
    # so there is nothing to joinedload and the alternative is a lookup per row. On the
    # default path this dict stays empty, NO query is emitted at all, and the loop below
    # reads None out of it -- that is what keeps the unset parameter inert.
    #
    # Not company-scoped, on purpose: deleted_by is whoever's session performed the
    # delete, and a platform admin acting inside this company is not a user row of it, so
    # scoping would blank exactly the name a reader most needs. The id is read off our own
    # already-tenant-scoped row and never comes from the caller, so this cannot be steered
    # into enumerating another tenant's users. It discloses nothing new either:
    # AuditService already snapshots the same actor's full_name onto this tenant's
    # audit_log row for the very same delete.
    #
    # It also deliberately applies NO ``is_active`` / ``is_deleted`` filter to User:
    # provenance must survive the deleter's own departure. Adding one would silently
    # regress the name to "Unknown" for exactly the deletes people ask about most -- the
    # ones done by someone who has since left.
    #
    # User.full_name is a plain Python property, not a mapped column, so it cannot be
    # SELECTed -- pull first_name/last_name and join them here.
    deleted_by_names: dict[int, str] = {}
    if deleted_only:
        deleter_ids = {wo.deleted_by for wo in work_orders if wo.deleted_by is not None}
        if deleter_ids:
            for user_id, first_name, last_name in db.query(User.id, User.first_name, User.last_name).filter(
                User.id.in_(deleter_ids)
            ):
                name = f"{first_name or ''} {last_name or ''}".strip()
                if name:
                    deleted_by_names[user_id] = name

    units_by_wo = nest_units_for_work_orders(db, company_id, work_orders)
    result = []
    for wo in work_orders:
        metrics = work_order_operation_progress(wo)
        # Hand-built kwarg by kwarg, and it MUST stay that way. WorkOrderSummary sets
        # from_attributes, and is_deleted/deleted_at are real SoftDeleteMixin columns on
        # WorkOrder -- so "simplifying" this into WorkOrderSummary.model_validate(wo)
        # would make every LIVE row answer ``is_deleted: false``, killing the tri-state
        # silently and putting a Restore control on jobs nobody deleted.
        summary = WorkOrderSummary(
            id=wo.id,
            # Carried so the list's inline due-date edit can PUT with the lock held.
            # Same kwarg-by-kwarg hazard as sequential_operations below: omitted, every
            # row would ship the schema default (0) and every inline edit would 409.
            version=wo.version,
            work_order_number=wo.work_order_number,
            part_id=wo.part_id,
            parent_work_order_id=wo.parent_work_order_id,
            work_order_type=wo.work_order_type,
            # Explicit: this summary is built kwarg-by-kwarg, so an omitted field silently
            # ships the schema default (False = pooled) for every sequenced work order.
            sequential_operations=wo.sequential_operations,
            unit_number=wo.unit_number,
            part_number=wo.part.part_number if wo.part else None,
            part_name=wo.part.name if wo.part else None,
            part_type=wo.part.part_type.value if wo.part and wo.part.part_type else None,
            nest_units=units_by_wo.get(wo.id, []),
            status=wo.status,
            priority=wo.priority,
            quantity_ordered=wo.quantity_ordered,
            quantity_complete=wo.quantity_complete,
            operation_count=metrics["operation_count"],
            operations_complete=metrics["operations_complete"],
            operation_progress_percent=metrics["operation_progress_percent"],
            due_date=wo.due_date,
            customer_name=wo.customer_name,
            customer_po=wo.customer_po,
            po_line_item=wo.po_line_item,
            # Left at their None defaults on every other path -- see WorkOrderSummary.
            # Off the deleted view the ternary short-circuits on ``deleted_only``, so
            # ``.get()`` never runs and no lookup dict was ever built; that is what keeps
            # the unset parameter inert, not the emptiness of the dict. ON the archive a
            # dict MISS -- a row whose deleted_by is NULL (pre-mixin rows), or a deleter
            # whose name came back blank and was skipped when the dict was built -- yields
            # None, i.e. "somebody deleted this, we cannot say who", not an error.
            is_deleted=wo.is_deleted if deleted_only else None,
            deleted_at=wo.deleted_at if deleted_only else None,
            deleted_by_name=(deleted_by_names.get(wo.deleted_by) if deleted_only else None),
        )
        result.append(summary)

    return result


@router.get("/preview-operations/{part_id}")
def preview_work_order_operations(
    part_id: int,
    quantity: float = 1,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Preview the operations ``POST /work-orders`` would copy from the part's released routing.

    Each ``operations_preview`` row carries ``routing_operation_id`` (send it back on the
    matching supplied operation so the step keeps its process sheet), the ``sequence`` and
    ``operation_number`` the routed create would assign, and the attached
    ``process_sheet_id`` / ``process_sheet_number`` with ``process_sheet_released`` (false =
    creating from this routing would be refused 409 PROCESS_SHEET_UNAVAILABLE). Rows with no
    sheet carry nulls. Pure read.
    """
    part = db.query(Part).filter(Part.id == part_id, Part.company_id == company_id).first()
    if not part:
        raise HTTPException(status_code=404, detail="Part not found")
    bom = _get_active_bom(db, part_id, company_id)
    has_bom = bom is not None

    result = {
        "part_id": part_id,
        "part_number": part.part_number,
        "part_type": part.part_type.value,
        "is_assembly": part.part_type == PartType.ASSEMBLY or has_bom,
        "quantity": quantity,
        "bom_found": False,
        "bom_status": None,
        "bom_items_count": 0,
        "component_routings": [],
        "operations_preview": [],
    }

    if has_bom:
        # Check for BOM
        if bom:
            result["bom_found"] = True
            result["bom_status"] = bom.status

            component_items = _collect_bom_components(db, bom, company_id)
            result["bom_items_count"] = len(component_items)

            component_ids = [component.id for _, component, _ in component_items]
            routings_by_part_id = {}
            if component_ids:
                routings = (
                    db.query(Routing)
                    .options(selectinload(Routing.operations).selectinload(RoutingOperation.work_center))
                    .filter(
                        Routing.company_id == company_id,
                        Routing.part_id.in_(set(component_ids)),
                        Routing.is_active == True,
                        Routing.status == "released",
                    )
                    .all()
                )
                routings_by_part_id = {r.part_id: r for r in routings}

            quantity_by_component_id: dict[int, float] = {}
            for _, component, component_qty_per_assembly in component_items:
                quantity_by_component_id[component.id] = quantity_by_component_id.get(component.id, 0.0) + (
                    float(component_qty_per_assembly or 0) * float(quantity or 0)
                )

            previewed_component_part_ids = set()
            for item, component, component_qty_per_assembly in component_items:
                # Check for routing
                routing = routings_by_part_id.get(component.id)
                total_component_qty = quantity_by_component_id.get(
                    component.id,
                    float(component_qty_per_assembly or 0) * float(quantity or 0),
                )

                comp_info = {
                    "part_id": component.id,
                    "part_number": component.part_number,
                    "quantity_per": float(item.quantity),
                    "total_qty": total_component_qty,
                    "has_routing": routing is not None,
                    "routing_status": routing.status if routing else None,
                    "routing_operations": [],
                }

                if routing and component.id not in previewed_component_part_ids:
                    previewed_component_part_ids.add(component.id)
                    for op in sorted(routing.operations, key=lambda operation: operation.sequence):
                        if op.is_active:
                            comp_info["routing_operations"].append(
                                {"sequence": op.sequence, "name": op.name, "work_center_id": op.work_center_id}
                            )

                result["component_routings"].append(comp_info)

    # wo_change/2: the rows come from the SAME reader the create path validates a supplied
    # ``routing_operation_id`` against, so every row the planner is shown carries the id the
    # form sends back and the sheet it keeps. A part with no BOM now previews too (its own
    # released routing, at the routing's own sequence and operation number).
    for step in work_order_process_sheet_service.released_routing_steps(db, part, company_id, float(quantity or 0)):
        rop = step.routing_operation
        work_center = step.work_center
        component = step.component_part
        result["operations_preview"].append(
            {
                "name": step.name,
                "work_center_id": rop.work_center_id,
                "work_center_name": work_center.name if work_center else "Unknown",
                "setup_hours": rop.setup_hours,
                "run_hours_per_unit": rop.run_hours_per_unit,
                "setup_instructions": rop.setup_instructions,
                "run_instructions": rop.work_instructions,
                "requires_inspection": rop.is_inspection_point,
                "component_part_id": component.id if component is not None else None,
                "component_part_number": component.part_number if component is not None else part.part_number,
                "component_quantity": step.component_quantity,
                "operation_group": get_work_center_group(work_center) if work_center else None,
                "routing_operation_id": step.routing_operation_id,
                "sequence": step.sequence,
                "operation_number": step.operation_number,
                "process_sheet_id": step.process_sheet_id,
                "process_sheet_number": step.process_sheet_number,
                "process_sheet_released": step.process_sheet_released,
            }
        )

    return result


def _batch_member_unique_conflict(exc: IntegrityError) -> bool:
    """True only for the unique member-row conflict that means a unit is already batched."""
    text = " ".join(
        str(part) for part in (exc, getattr(exc, "orig", None), getattr(exc, "statement", None)) if part is not None
    ).lower()
    if "uq_work_order_batch_members_work_order" in text:
        return True
    return "work_order_batch_members" in text and "work_order_id" in text and "unique" in text


@router.get("/batch-release/eligible-units", response_model=BatchReleaseEligibleUnitsResponse)
def list_batch_release_eligible_units(
    part_id: int = Query(..., gt=0),
    search: Optional[str] = Query(None, max_length=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Draft production unit work orders a batch release can attach.

    Lists this company's live DRAFT production jobs for ``part_id`` with quantity 1
    that are not already in a batch. ``batch_pool`` children, released jobs, and
    jobs of another part are omitted. Optional ``search`` matches work order
    number, unit number, customer, or PO. Pure read: writes nothing and does not
    reconcile.
    """
    del current_user
    return list_eligible_unit_work_orders(db, company_id, part_id, search)


@router.post("/batch-release/preview", response_model=BatchReleasePreviewResponse)
def preview_batch_release_route(
    body: BatchReleasePreviewRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Preview the work orders a batch release would plan. Writes nothing.

    Grouped children come from BOM lines marked ``batch``. One unit job is listed
    for each supplied unit label, or for each existing draft unit work order in
    ``unit_work_order_ids``. ``batch_quantity`` is the request's own count, from 1
    through 20, and in attach mode it is the number of selected unit jobs.
    Optional ``group_work_centers`` supplies a default machine per release group
    when a child part has no released routing. No work order, batch row, or audit
    row is inserted.
    """
    del current_user
    return preview_batch_release(db, company_id, body)


@router.post("/batch-release", response_model=BatchReleaseCreateResponse, status_code=status.HTTP_201_CREATED)
def create_batch_release_route(
    body: BatchReleaseCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Create the draft work orders a batch release plans.

    One transaction writes the batch group and the grouped ``batch_pool`` children.
    Create-new mode also writes one sequenced unit job per supplied label. Attach
    mode locks the selected draft unit work orders and links them as members
    without minting duplicate unit jobs. Unworked component steps that duplicate
    a grouped child's work are removed from each attached unit. A unique conflict
    on ``work_order_batch_members.work_order_id`` is **409**. Any other
    ``IntegrityError`` is left to surface. ``parent_work_order_id`` stays null.
    Release stays the existing per-job release. ``batch_quantity`` is the request's
    own count. Optional ``group_work_centers`` is the same default the preview used.
    """
    audit = AuditService(db, current_user, request)
    with atomic_transaction(db):
        try:
            return create_batch_release(db, company_id, body, user_id=current_user.id, audit=audit)
        except IntegrityError as exc:
            if _batch_member_unique_conflict(exc):
                raise HTTPException(
                    status_code=409,
                    detail="A selected unit work order is already in a batch.",
                )
            raise


@router.get(
    "/process-sheet-gaps",
    response_model=WorkOrderProcessSheetGapResponse,
    summary="Live work orders created without their process sheets",
)
def list_process_sheet_gaps(
    limit: int = Query(200, ge=1, le=500, description="Most rows returned; ``total`` counts them all."),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.QUALITY])),
    company_id: int = Depends(get_current_company_id),
):
    """Quality's job-by-job worklist: live work orders whose part's released routing carries
    process sheets but whose operations hold no snapshotted process-sheet step, so the
    kiosk shows none of the required checks and the completion gate does not apply.

    "Live" = not deleted and not complete, closed or cancelled; laser-cutting work orders
    are left out (their operations are nests). The routing is read as it is TODAY, so a job
    created before a sheet was attached is listed too. Each row names the sheet-bearing
    steps the job would carry if created from its routing now. Ordered by due date (none
    last). Pure read: writes nothing, no audit row.
    """
    items = work_order_process_sheet_service.process_sheet_gaps(db, company_id)
    return WorkOrderProcessSheetGapResponse(total=len(items), items=items[:limit])


def _is_inspection_operation(operation: RoutingOperation) -> bool:
    if operation.is_inspection_point:
        return True

    inspection_tokens = ("INSPECT", "INSPECTION", "QUALITY", "QC")
    text_fields = (
        (operation.name or "").upper(),
        (operation.description or "").upper(),
    )
    if any(token in field for field in text_fields for token in inspection_tokens):
        return True

    work_center = operation.work_center
    if not work_center:
        return False

    wc_fields = (
        (work_center.name or "").upper(),
        (work_center.work_center_type or "").upper(),
    )
    return any(token in field for field in wc_fields for token in inspection_tokens)


MSG_REMOVED_SHEET_STEPS_AUDIT_UNAVAILABLE = (
    "The audit record of the process-sheet steps left off this work order could not be saved; "
    "the work order was not created. Retry."
)
MSG_DROPPED_INSPECTION_AUDIT_UNAVAILABLE = (
    "The audit record of the inspection points left off this work order could not be saved; "
    "the work order was not created. Retry."
)


@router.post("/", response_model=WorkOrderResponse, status_code=status.HTTP_201_CREATED)
def create_work_order(
    work_order_in: WorkOrderCreate,
    request: Request,
    auto_routing: bool = True,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Create a new work order. If auto_routing=True, operations are auto-generated from released routing."""

    # Initialize audit service
    audit = AuditService(db, current_user, request)

    # Verify part exists
    part = db.query(Part).filter(Part.id == work_order_in.part_id, Part.company_id == company_id).first()
    if not part:
        raise HTTPException(status_code=404, detail="Part not found")

    # Generate work order number
    wo_number = generate_work_order_number(db, company_id)

    # Create work order. serial_numbers (PR 4) is validated by the schema (unique,
    # non-empty, count == quantity_ordered) and stored to the existing JSON-in-Text
    # column — the shop-floor capture endpoints then key step records per serial.
    wo_data = work_order_in.model_dump(exclude={"operations", "serial_numbers"})
    work_order = WorkOrder(**wo_data, work_order_number=wo_number, created_by=current_user.id)
    if work_order_in.serial_numbers is not None:
        work_order.serial_numbers = json.dumps(work_order_in.serial_numbers)
    work_order.company_id = company_id
    # The BOM this job is built from (migration 144), in the INSERT itself.
    pin_work_order_bom(db, work_order, company_id)
    db.add(work_order)
    db.flush()  # Get the work order ID

    # Auto-generate operations from routing if enabled and no operations provided

    process_sheet_snapshot: list[dict] = []
    supplied_link: Optional[work_order_process_sheet_service.SuppliedLinkResult] = None
    if auto_routing and not work_order_in.operations:
        # Copies routed operations AND snapshots attached process sheets (PR 3) in this
        # same pre-commit unit of work — a family with no released revision raises a
        # structured 409 here and the whole creation (WO included) rolls back atomically.
        process_sheet_snapshot = create_routing_operations_for_work_order(
            db, work_order, part, float(work_order_in.quantity_ordered), company_id
        )
    else:
        # Create operations from input
        supplied_rows: list[tuple[WorkOrderOperation, Optional[int]]] = []
        for op_data in work_order_in.operations:
            # Tenancy: the work center is caller-supplied, so it must be proven to
            # belong to the active company before it is written onto the row.
            _assert_work_center_in_company(db, op_data.work_center_id, company_id)
            operation = WorkOrderOperation(
                work_order_id=work_order.id,
                company_id=company_id,
                **op_data.model_dump(exclude={"routing_operation_id"}),
            )
            db.add(operation)
            supplied_rows.append((operation, op_data.routing_operation_id))
        # wo_change/2: a supplied row linked to its routing operation (by id, never by
        # sequence or name) keeps that step's process sheet -- the SAME snapshot the routed
        # path runs, so a family with no released revision is the same 409 and rolls the
        # whole creation back. A stale or foreign link is refused 409 before the snapshot.
        # Only when rows were actually supplied: ``auto_routing=false`` with no operations
        # is an empty job by request, not a planner who removed every routed step.
        if supplied_rows:
            supplied_link = work_order_process_sheet_service.link_supplied_operations(
                db, part, company_id, float(work_order_in.quantity_ordered), supplied_rows
            )
            process_sheet_snapshot = process_sheet_service.snapshot_steps_for_work_order(
                db, company_id, supplied_link.operation_sheet_pairs
            )

    work_order_id = work_order.id

    def load_created_work_order() -> WorkOrder:
        return (
            db.query(WorkOrder)
            .options(
                joinedload(WorkOrder.part),
                selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.component_part),
                selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.work_center),
                selectinload(WorkOrder.operations)
                .selectinload(WorkOrderOperation.laser_nest)
                .selectinload(LaserNest.document),
            )
            .filter(WorkOrder.id == work_order_id, WorkOrder.company_id == company_id)
            .one()
        )

    # The creation audit row commits in the SAME transaction as the work order (invariant 2).
    # It used to be written in a later transaction, after the work order had committed: a lost
    # lock race there answered the app-wide 409 ("nothing was saved") for a work order that
    # existed, so a retry duplicated it, and any audit failure left the creation unaudited. Now
    # a lost race at the audit write rolls back the work order with it, so the 409 is true.
    #
    # The snapshot reads the STORED row, exactly as it did when it was taken after the commit:
    # flush everything this request created, expire the identity map, and reload, so the values
    # are the ones the database holds (defaults applied), not the request's Python objects.
    db.flush()
    db.expire_all()
    work_order = load_created_work_order()
    creation_extra: dict[str, Any] = {
        "part_number": part.part_number,
        "quantity": float(work_order.quantity_ordered),
        "auto_routing": auto_routing,
        "operation_count": len(work_order.operations),
        # PR 3 traceability: which sheet families resolved to which released
        # revisions at snapshot time (empty when no operation carries a sheet).
        "process_sheet_snapshot": process_sheet_snapshot,
    }
    if supplied_link is not None:
        # Supplied-operations path only, so the routed path's audit row is unchanged.
        # ``removed_process_sheet_steps`` names every sheet-bearing routing step this job
        # does NOT carry (owner default: allowed, warned on screen, recorded here).
        creation_extra["operations_supplied"] = True
        creation_extra["linked_routing_operation_ids"] = supplied_link.linked_routing_operation_ids
        creation_extra["removed_process_sheet_steps"] = supplied_link.removed_process_sheet_steps
        # Routing inspection points a linked row was sent without (``requires_inspection``
        # false): the job never reaches inspection sign-off for them, so they are named here.
        creation_extra["dropped_inspection_points"] = supplied_link.dropped_inspection_points
    if supplied_link is not None and (
        supplied_link.removed_process_sheet_steps or supplied_link.dropped_inspection_points
    ):
        # This row is the ONLY record that the job was created without some of its routing's
        # required checks (the Sheet Gaps list shows only jobs that hold none at all), so it
        # is REQUIRED evidence: the work order and the row commit together, or neither does.
        unavailable = (
            MSG_REMOVED_SHEET_STEPS_AUDIT_UNAVAILABLE
            if supplied_link.removed_process_sheet_steps
            else MSG_DROPPED_INSPECTION_AUDIT_UNAVAILABLE
        )
        with required_audit(db, unavailable):
            audit.log_required(
                action=audit.ACTIONS["CREATE"],
                resource_type="work_order",
                resource_id=work_order.id,
                resource_identifier=work_order.work_order_number,
                description=f"Created work_order: {work_order.work_order_number}",
                new_values=audit._model_to_dict(work_order),
                extra_data=creation_extra,
            )
    else:
        audit.log_create(
            resource_type="work_order",
            resource_id=work_order.id,
            resource_identifier=work_order.work_order_number,
            new_values=work_order,
            extra_data=creation_extra,
        )
    db.commit()

    # Defensive reconcile, in its OWN transaction after the work order and its audit row are
    # durably committed. For a brand-new work order it is a no-op in practice (no TimeEntry
    # evidence, so no status transition to audit -- AUD-3 N/A, no transitions accumulator).
    # A concurrent conflict here -- a stale version or a lost lock race -- rolls back ONLY the
    # reconcile: answering 409 now would tell the client nothing was saved, and a retry would
    # duplicate the work order. Any other error still propagates.
    try:
        _reconcile_operation_component_quantities(db, work_order, company_id)
        reconcile_work_orders_from_completion_evidence(db, [work_order])
        db.commit()
    except StaleDataError:
        db.rollback()
        db.expire_all()
        work_order = load_created_work_order()
    except DBAPIError as exc:
        if not is_lost_lock_race(exc):
            raise
        db.rollback()
        report_absorbed_exception(
            logger,
            "Post-create reconcile lost a lock race; the work order and its audit row are already committed",
            exc,
            context={"work_order_id": work_order_id, "company_id": company_id},
        )
        db.expire_all()
        work_order = load_created_work_order()

    _enrich_work_order_operations(work_order, db=db, company_id=company_id, viewer=current_user)

    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "work_order_created",
            "work_order_id": work_order.id,
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
        },
        company_id=company_id,
    )

    return work_order


@router.post(
    "/{work_order_id}/duplicate",
    response_model=WorkOrderDuplicateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Duplicate a work order as a new DRAFT job",
)
def duplicate_work_order_endpoint(
    work_order_id: int,
    payload: WorkOrderDuplicateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Re-run a job's PLAN without re-entering it.

    The motivating case is a laser nest package: 40+ nests confirmed once through the
    AI import wizard, re-run next month without re-uploading the PDFs or re-confirming
    a single row. The new work order copies the header, every operation, the nests
    (each pointing at the SAME drawing Document — the reference is copied, the blob is
    not) and the OPEN material ties, and lands in DRAFT so a planner reviews it before
    release. Process-sheet step snapshots are RE-taken from each sheet family's
    currently-released revision, so the duplicate's traveler gates completion exactly as
    the source's did.

    What is deliberately NOT copied is the production record — quantities, actual hours
    and cost, actual timestamps, lot/serial numbers, who released it, consumed material,
    lot pins. Copying any of it would fabricate history on a job that has not run.
    ``parent_work_order_id`` is not copied either: the duplicate is an INDEPENDENT work
    order, and re-attaching it to the source's assembly parent would add a second child
    against demand the first one already satisfied. The field-by-field decisions and
    their reasons live in ``services/work_order_duplicate_service``.

    The response is an ENVELOPE, not a bare work order: ``work_order`` plus
    ``skipped_operations`` / ``skipped_material_allocations``. Both lists are normally
    empty; when they are not, the duplicate is a valid draft that is MISSING something
    the source had, and the planner has to be told — a skipped material tie that nobody
    surfaces means the job runs and stock is never deducted.

    **404** when the source work order is not in the active company or is soft-deleted —
    never 403, and never a leak of "exists elsewhere". There is no status gate: the
    headline case is duplicating a COMPLETE job, so a terminal source is expected.

    **409** when the duplicate would mint a work order the create path would have
    rejected: the source's produced part has been deleted, or one of its operations
    references a process-sheet family with no released revision (structured detail,
    ``code: PROCESS_SHEET_UNAVAILABLE`` — byte-identical to ``POST /work-orders``).
    Nothing is written in either case.
    """
    source = (
        tenant_query(db, WorkOrder, company_id)
        .filter(
            WorkOrder.id == work_order_id,
            WorkOrder.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if not source:
        raise HTTPException(status_code=404, detail="Work order not found")

    try:
        # ONE unit of work: header, operations, nest package, nests, material ties and
        # every audit row commit together or not at all. A header without its nests must
        # not survive — that is a plan the planner never approved.
        with atomic_transaction(db):
            result = duplicate_work_order(
                db,
                source=source,
                quantity_ordered=float(payload.quantity_ordered),
                due_date=payload.due_date,
                company_id=company_id,
                user_id=current_user.id,
                audit=audit,
            )
            new_work_order_id = result.work_order.id
            # Read the skips off the result INSIDE the block: the objects survive the
            # commit, but the lists are the only record of them outside the audit chain.
            skipped_operations = list(result.skipped_operations)
            skipped_material_allocations = list(result.skipped_allocations)
            bom_revision_warning = result.bom_revision_warning
            nest_part_changes = list(result.nest_part_changes)
    except IntegrityError as exc:
        # A uniqueness/constraint fault (a work-order-number race on a non-Postgres
        # deployment, a nest key collision) must not surface as a 500 on a poisoned
        # session. Nothing was committed.
        #
        # The message deliberately does NOT tell the planner to retry. Only ONE of the
        # faults that land here is transient — the work-order-number race, where a retry
        # picks the next number and succeeds. The rest (a nest key collision, a
        # violated CHECK on the copied data) are properties of the source work order and
        # will fail identically every time, so "try again" would send the planner into a
        # loop and hide a real data problem.
        logger.warning("Work order duplicate failed on a constraint error (source %s): %s", work_order_id, exc)
        raise HTTPException(
            status_code=409,
            detail="Could not duplicate this work order; a generated record conflicts with an existing one. "
            "If duplicating it again fails the same way, the source work order has data that cannot be "
            "copied — check its nests and material ties.",
        ) from exc

    work_order = (
        db.query(WorkOrder)
        .options(
            joinedload(WorkOrder.part),
            selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.component_part),
            selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.work_center),
            selectinload(WorkOrder.operations)
            .selectinload(WorkOrderOperation.laser_nest)
            .selectinload(LaserNest.document),
        )
        .filter(WorkOrder.id == new_work_order_id, WorkOrder.company_id == company_id)
        .first()
    )
    _enrich_work_order_operations(work_order, db=db, company_id=company_id, viewer=current_user)

    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "work_order_created",
            "work_order_id": work_order.id,
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
        },
        company_id=company_id,
    )

    return WorkOrderDuplicateResponse(
        work_order=WorkOrderResponse.model_validate(work_order),
        skipped_operations=skipped_operations,
        skipped_material_allocations=skipped_material_allocations,
        bom_revision_warning=bom_revision_warning,
        nest_part_changes=nest_part_changes,
    )


def _create_assembly_routing_operations(
    db: Session,
    work_order: WorkOrder,
    wo_quantity: float,
    company_id: int = None,
    *,
    bom_components: Optional[PrecomputedBomComponents] = None,
) -> list[tuple[WorkOrderOperation, Optional[int]]]:
    """Create assembly operations from BOM component routings, then assembly routing.

    Returns (wo_operation, attached process_sheet_id) pairs so the caller can snapshot
    process-sheet steps onto the new operations (PR 3).
    """

    sequence = 10
    company_id = company_id or work_order.company_id
    operation_sheet_pairs: list[tuple[WorkOrderOperation, Optional[int]]] = []
    # The pinned BOM (stamped before this runs at every create door), so the explosion and the
    # pin can never name two different BOMs.
    bom = bom_for_work_order(db, work_order, company_id)

    if bom:
        component_items = _bom_components_for(db, bom, company_id, bom_components)
        component_ids = [component.id for _, component, _ in component_items]

        routings_by_part_id = {}
        if component_ids:
            # ONE routing-selection rule, shared with the preview and the supplied-row link
            # validation (wo_change/2), so what is shown, validated and copied cannot differ.
            routings_by_part_id = work_order_process_sheet_service.released_routings_by_part(
                db, company_id, component_ids
            )

        quantity_by_component_id: dict[int, float] = {}
        for _, component_for_qty, qty_per_assembly in component_items:
            quantity_by_component_id[component_for_qty.id] = quantity_by_component_id.get(component_for_qty.id, 0.0) + (
                float(qty_per_assembly or 0) * float(wo_quantity or 0)
            )

        created_component_part_ids = set()
        for _, component, component_qty_per_assembly in component_items:
            if component.id in created_component_part_ids:
                continue
            created_component_part_ids.add(component.id)
            routing = routings_by_part_id.get(component.id)
            if not routing:
                continue

            component_qty = quantity_by_component_id.get(
                component.id,
                float(component_qty_per_assembly or 0) * float(wo_quantity or 0),
            )
            for rop in sorted(routing.operations, key=lambda operation: operation.sequence):
                if not rop.is_active:
                    continue

                work_center = rop.work_center
                description_parts = []
                if rop.description:
                    description_parts.append(rop.description)
                description_parts.append(f"Part: {component.name}")
                description_parts.append(f"Qty: {component_qty:g}")

                wo_op = WorkOrderOperation(
                    work_order_id=work_order.id,
                    sequence=sequence,
                    # Bare identifier, never a display label -- see the note in
                    # create_routing_operations_for_work_order below.
                    operation_number=str(sequence),
                    name=f"{component.part_number} - {rop.name}",
                    description=" | ".join(description_parts),
                    work_center_id=rop.work_center_id,
                    setup_time_hours=rop.setup_hours,
                    run_time_hours=float(rop.run_hours_per_unit or 0) * component_qty,
                    setup_instructions=rop.setup_instructions,
                    run_instructions=rop.work_instructions,
                    requires_inspection=rop.is_inspection_point,
                    inspection_type="final" if _is_inspection_operation(rop) else None,
                    status=OperationStatus.PENDING,
                    component_part_id=component.id,
                    component_quantity=component_qty,
                    operation_group=get_work_center_group(work_center) if work_center else None,
                    company_id=company_id,
                )
                db.add(wo_op)
                operation_sheet_pairs.append((wo_op, rop.process_sheet_id))
                sequence += 10

    assembly_routing = work_order_process_sheet_service.released_routings_by_part(
        db, company_id, [work_order.part_id]
    ).get(int(work_order.part_id))

    if not assembly_routing:
        return operation_sheet_pairs

    active_assembly_ops = [op for op in sorted(assembly_routing.operations, key=lambda x: x.sequence) if op.is_active]
    non_inspection_ops = [op for op in active_assembly_ops if not _is_inspection_operation(op)]
    inspection_ops = [op for op in active_assembly_ops if _is_inspection_operation(op)]

    for rop in non_inspection_ops + inspection_ops:
        work_center = rop.work_center
        wo_op = WorkOrderOperation(
            work_order_id=work_order.id,
            sequence=sequence,
            # Bare identifier, never a display label -- see the note in
            # create_routing_operations_for_work_order below.
            operation_number=str(sequence),
            name=rop.name,
            description=rop.description,
            work_center_id=rop.work_center_id,
            setup_time_hours=rop.setup_hours,
            run_time_hours=float(rop.run_hours_per_unit or 0) * wo_quantity,
            setup_instructions=rop.setup_instructions,
            run_instructions=rop.work_instructions,
            requires_inspection=rop.is_inspection_point,
            inspection_type="final" if _is_inspection_operation(rop) else None,
            status=OperationStatus.PENDING,
            operation_group=get_work_center_group(work_center) if work_center else None,
            company_id=company_id,
        )
        db.add(wo_op)
        operation_sheet_pairs.append((wo_op, rop.process_sheet_id))
        sequence += 10

    return operation_sheet_pairs


def create_routing_operations_for_work_order(
    db: Session,
    work_order: WorkOrder,
    part: Part,
    quantity: float,
    company_id: int,
    *,
    bom_components: Optional[PrecomputedBomComponents] = None,
) -> list[dict]:
    """Generate this work order's operations from the part's released routing.

    Single source of truth shared by POST /work-orders (auto_routing=True) and
    the A0.2 Excel-migration open-WO import (``migration_import_service``), so
    imported work orders get exactly the same routed operations as hand-entered
    ones. Assembly-aware: assemblies/BOM parts expand component routings first
    (``_create_assembly_routing_operations``); simple parts copy their released
    routing operations. No-op when no released routing exists (the caller
    decides whether that is an error).

    PR 3: routing operations with an attached process sheet get the sheet family's
    currently-RELEASED revision snapshotted into ``wo_operation_steps`` (both callers,
    inside the same pre-commit unit of work — atomic with the WO). A family with no
    released revision raises ``ProcessSheetUnavailableError`` (409) and the whole
    creation rolls back. Returns the snapshot summary for the WO-creation audit row.
    """
    has_bom = bom_for_work_order(db, work_order, company_id) is not None
    if part.part_type == PartType.ASSEMBLY or has_bom:
        operation_sheet_pairs = _create_assembly_routing_operations(
            db, work_order, float(quantity), company_id=company_id, bom_components=bom_components
        )
        return process_sheet_service.snapshot_steps_for_work_order(db, company_id, operation_sheet_pairs)

    routing = work_order_process_sheet_service.released_routings_by_part(db, company_id, [work_order.part_id]).get(
        int(work_order.part_id)
    )
    if not routing:
        return []

    operation_sheet_pairs: list[tuple[WorkOrderOperation, Optional[int]]] = []
    for rop in sorted(routing.operations, key=lambda x: x.sequence):
        if not rop.is_active:
            continue
        work_center = rop.work_center
        wo_op = WorkOrderOperation(
            work_order_id=work_order.id,
            sequence=rop.sequence,
            # ``operation_number`` is an IDENTIFIER column, not a display label: store the
            # bare sequence ("10"). Every UI adds the "Op " prefix at render time
            # (frontend/src/utils/operationLabel.ts::formatOperationLabel), so minting the
            # prefix here rendered "Op Op 10" on the kiosk (WO-20260807-006). Only a
            # fallback -- a routing operation that carries its own number is copied verbatim.
            #
            # FORWARD-ONLY BY DESIGN -- do NOT write a data migration to backfill this.
            # Rows written before this change keep "Op 10" and render identically, because
            # formatOperationLabel absorbs an existing prefix and both backend parsers of
            # this column key on the digits (work_order_state_service._normalized_operation_number
            # and the SPC critical-dims match in shop_floor.py). An UPDATE over live
            # multi-tenant production rows would buy nothing and would rewrite values the
            # office typed by hand.
            operation_number=rop.operation_number or str(rop.sequence),
            name=rop.name,
            description=rop.description,
            work_center_id=rop.work_center_id,
            setup_time_hours=rop.setup_hours,
            run_time_hours=float(rop.run_hours_per_unit or 0) * float(quantity),
            setup_instructions=rop.setup_instructions,
            run_instructions=rop.work_instructions,
            requires_inspection=rop.is_inspection_point,
            inspection_type="final" if _is_inspection_operation(rop) else None,
            status=OperationStatus.PENDING,
            operation_group=get_work_center_group(work_center) if work_center else None,
            company_id=company_id,
        )
        db.add(wo_op)
        operation_sheet_pairs.append((wo_op, rop.process_sheet_id))

    return process_sheet_service.snapshot_steps_for_work_order(db, company_id, operation_sheet_pairs)


@router.post("/import", response_model=WorkOrderImportResponse, summary="Import open work orders (CSV/XLSX)")
async def import_open_work_orders_endpoint(
    file: UploadFile = File(...),
    dry_run: bool = Query(False, description="Validate and preview only; guarantees no rows are written"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Import OPEN (in-flight) work orders for the Excel go-live migration.

    Columns: ``wo_number`` (optional, generated when blank), ``part_number``
    (must exist with a released routing), ``quantity``, ``due_date`` (optional,
    past dates allowed — open WOs can be overdue), ``customer`` (optional code
    or name), ``customer_po`` (optional), ``priority`` (optional 1-10),
    ``completed_through_seq`` (optional — last routing sequence already
    finished on paper; those operations are marked complete WITHOUT fabricated
    labor evidence and the next operation becomes READY in floor queues).

    Use ``dry_run=true`` to preview: every row is fully validated (including
    routing expansion) inside a savepoint that is rolled back.
    """
    content = await file.read()
    # Parse + import are CPU/DB-bound sync work; run them in the threadpool so a
    # large upload can't stall the event loop (the request-scoped Session/audit
    # are used sequentially from one worker thread — same as a sync endpoint).
    try:
        table = await run_in_threadpool(
            parse_import_file, file.filename, content, required_columns={"part_number", "quantity"}
        )
    except ImportFileError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return await run_in_threadpool(
        import_open_work_orders,
        db,
        table=table,
        current_user=current_user,
        company_id=company_id,
        audit=audit,
        dry_run=dry_run,
    )


async def _run_laser_nest_preview(
    *,
    file: Optional[UploadFile],
    source_path: Optional[str],
    company_id: int,
    db: Session,
) -> LaserNestPreviewResponse:
    """Shared preview flow for the ``{work_order_id}`` and standalone endpoints.

    Three upload shapes, auto-detected: a **bare PDF** (single- or multi-page --
    AI segmentation decides which pages form which nest, the PDF is split into
    per-segment files, and each segment runs the per-nest AI extraction), a
    ZIP/folder of nest-report **PDFs** (fields extracted by AI, one extraction
    per PDF, parallelized with bounded concurrency), or the legacy ZIP/folder of
    CNC **program files** (fields inferred from filenames). PDFs and CNC
    extensions are disjoint, so a package is treated as a PDF package iff it
    contains any ``*.pdf``.
    """
    package_name = _laser_package_name(file, source_path)
    temp_path = None
    source_page_count: Optional[int] = None
    segmentation_warning: Optional[str] = None
    skipped_pages: Optional[List[int]] = None
    if file:
        # 413 before a byte is copied when Starlette already counted too many; the streaming
        # copy in _save_upload_to_temp is the bound that holds when the count is missing or wrong.
        ensure_upload_within_limit(
            file, LASER_UPLOAD_MAX_BYTES, detail=_laser_upload_too_large_detail(LASER_UPLOAD_MAX_BYTES)
        )
    try:
        if file and is_bare_pdf_upload(file.filename or "", file.content_type):
            # Bare (possibly multi-page) PDF: segment (AI pass 0, degrades to
            # one-nest-per-page) -> deterministic split -> the same bounded
            # parallel per-segment extraction the ZIP path uses. Rows carry the
            # segment's page list so import can re-split without AI.
            temp_path = await _save_upload_to_temp(file, offload=True)
            page_count = await _read_bare_pdf_page_count_or_400(temp_path)
            segmentation = await run_in_threadpool(
                segment_nest_pdf, temp_path, file.filename or "nests.pdf", page_count, company_id
            )
            segments = [list(nest["pages"]) for nest in segmentation["nests"]]
            with TemporaryDirectory() as scan_dir:
                segment_names = await run_in_threadpool(split_pdf_segments, temp_path, segments, scan_dir)
                # Split names are synthetic ('nest-p001.pdf'), NOT CNC numbers:
                # extraction must not use them as hints or fallbacks. The
                # segmentation pass's per-nest cnc_number_hint (when it saw one
                # in a title block) is offered instead, keyed by split name.
                cnc_hints = {
                    name: nest["cnc_number_hint"]
                    for name, nest in zip(segment_names, segmentation["nests"])
                    if nest.get("cnc_number_hint")
                }
                parsed_nests = await _parse_laser_nest_pdf_package_async(
                    scan_dir, company_id, cnc_hints=cnc_hints, filename_is_cnc_hint=False
                )
            # Attach each segment's page list to its row. Split names are the
            # rows' rel paths, and both orders are ascending-first-page, so the
            # name->pages map realigns them even if glob order ever shifts.
            pages_by_name = dict(zip(segment_names, segments))
            nests = [
                dataclass_replace(
                    nest,
                    source_pages=(
                        tuple(pages_by_name[nest.cnc_file_path]) if nest.cnc_file_path in pages_by_name else None
                    ),
                ).as_dict()
                for nest in parsed_nests
            ]
            source_page_count = page_count
            segmentation_warning = segmentation.get("warning")
            skipped_pages = list(segmentation.get("skipped_pages") or [])
        elif file:
            temp_path = await _save_upload_to_temp(file, offload=True)
            # Extract once into a temp dir so we can inspect contents (PDF vs CNC)
            # and run the AI extraction over the materialized files. The zip-bomb
            # caps (member count, total unpacked size) are checked against the
            # central directory before anything is written, and the decompression
            # runs on the default threadpool, not the event loop.
            with TemporaryDirectory() as scan_dir:
                await run_in_threadpool(extract_laser_nest_zip_within_limits, temp_path, scan_dir)
                nests = await _preview_nests_from_folder(scan_dir, company_id)
        elif source_path:
            nests = await _preview_nests_from_folder(source_path, company_id)
        else:
            raise HTTPException(status_code=400, detail="Upload a zipped package or provide source_path")
    except LaserZipLimitError as exc:
        # Before the ValueError arm: the caps are a size refusal (413), not a malformed package (400).
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)

    # Sheet-stock suggestion pass. ADVISORY and BEST-EFFORT: it reads the tenant's
    # material catalog, tie history and on-hand to propose a sheet per row, then
    # (for ambiguous rows only) lets the AI resolver re-rank the shortlist. It
    # writes nothing and ties nothing.
    #
    # THE MATCHER CAN NEVER FAIL A PREVIEW. A planner who uploaded a 42-nest
    # package must get their rows even if the catalog read, the LLM, or the
    # resolver falls over -- degrading to "no suggestions" costs 42 manual picks,
    # which is exactly today's behavior; raising costs the whole upload.
    # Both calls are SYNCHRONOUS and BLOCKING -- three SQLAlchemy queries, then a
    # single Anthropic request with a 20-second ceiling -- so they run off the
    # event loop, exactly like every other blocking step in this function
    # (``segment_nest_pdf``, ``split_pdf_segments``, ``parse_laser_nest_folder``).
    # Left inline they would freeze the worker's loop for the whole LLM timeout,
    # stalling the kiosk polls, the wallboard refresh and /health for everyone
    # else on that process -- a cost paid by the shop, not by the planner whose
    # spinner it is.
    def _match_sheets() -> Optional[dict]:
        matches = match_sheet_parts(db, company_id=company_id, nests=nests)
        resolve_ambiguous_sheet_matches(matches, company_id=company_id)
        return matches

    sheet_matches = None
    try:
        sheet_matches = await run_in_threadpool(_match_sheets)
    except Exception:  # noqa: BLE001 - a suggestion is never worth failing the preview for
        logger.warning("sheet-stock matching failed; preview degrades to no suggestions", exc_info=True)
        sheet_matches = None

    # PR 6: propose which unit BOM line each parts-table row cuts. Same posture as the sheet
    # pass: advisory, tenant-scoped reads only, and it can never fail the preview -- on any
    # error the rows keep the parts table as read, every row unmatched.
    parts_quantity_warnings: List[str] = []
    try:
        nests, parts_quantity_warnings = await run_in_threadpool(
            annotate_preview_parts, db, company_id=company_id, nests=nests
        )
    except Exception:  # noqa: BLE001 - a proposal is never worth failing the preview for
        logger.warning("nest parts matching failed; preview degrades to no proposals", exc_info=True)

    # Response assembly is INSIDE the guard too. The schema caps
    # (``max_length=300`` on every diagnostic / reason) are validated here, not
    # above, and the matcher quotes the nest's own AI-extracted descriptors --
    # which carry no length bound anywhere on their path. Producing those strings
    # is clamped at the source as well (``_clamp_detail``), so this is the second
    # of two independent guards; without it a single garbled thickness cell turns
    # a 42-nest upload that already burned minutes of extraction into a 500.
    try:
        return _build_laser_preview_response(
            package_name,
            nests,
            source_page_count=source_page_count,
            segmentation_warning=segmentation_warning,
            skipped_pages=skipped_pages,
            sheet_matches=sheet_matches,
            parts_quantity_warnings=parts_quantity_warnings,
        )
    except ValidationError:
        logger.warning(
            "sheet-stock suggestions failed response validation; preview degrades to no suggestions",
            exc_info=True,
        )

    # Rebuilt with NO suggestions -- passing the same ``sheet_matches`` again is
    # what just failed. The planner gets their 42 rows and picks by hand.
    return _build_laser_preview_response(
        package_name,
        nests,
        source_page_count=source_page_count,
        segmentation_warning=segmentation_warning,
        skipped_pages=skipped_pages,
        parts_quantity_warnings=parts_quantity_warnings,
    )


# NOTE: the two static /laser-nest-packages/standalone/* routes are registered
# BEFORE the parametrized /{work_order_id}/laser-nest-packages/* routes. Their
# literal paths cannot collide with the parametrized patterns today, but keeping
# the static routes first documents the intent and stays robust to path tweaks.
@router.post("/laser-nest-packages/standalone/preview", response_model=LaserNestPreviewResponse)
async def preview_standalone_laser_nest_package(
    file: Optional[UploadFile] = File(None),
    source_path: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Preview a nest package for a STANDALONE laser-cutting work order.

    Identical parsing/extraction behavior to the ``{work_order_id}`` preview,
    just not anchored to any existing work order -- the wizard uses this before
    a standalone import that will create a fresh part-less laser WO. Same size
    limits too: uploads over 50 MB, and ZIPs listing more than 200 files and
    folders or unpacking to more than 200 MB, are refused with 413 before
    anything is unpacked.

    The ``db`` session is here for the sheet-stock suggestion pass only; it is
    used for tenant-scoped READS (``company_id`` from the token, never the body)
    and this endpoint still persists nothing.
    """
    return await _run_laser_nest_preview(file=file, source_path=source_path, company_id=company_id, db=db)


@router.post("/{work_order_id}/laser-nest-packages/preview", response_model=LaserNestPreviewResponse)
async def preview_laser_nest_package_import(
    work_order_id: int,
    file: Optional[UploadFile] = File(None),
    source_path: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Preview nest operations from a zipped Ermaksan package, a bare nest-report PDF, or a server folder.

    See ``_run_laser_nest_preview`` for the package-shape detection. The addressed
    WO may be an assembly parent or (since the standalone generalization) a
    laser-cutting WO itself. Uploads over 50 MB, and ZIPs listing more than 200
    files and folders or unpacking to more than 200 MB, are refused with 413
    before anything is unpacked.
    """
    _load_parent_work_order(db, work_order_id, company_id)
    return await _run_laser_nest_preview(file=file, source_path=source_path, company_id=company_id, db=db)


async def _run_laser_nest_import(
    *,
    db: Session,
    current_user: User,
    company_id: int,
    audit: AuditService,
    target_work_order: Optional[WorkOrder],
    file: Optional[UploadFile],
    source_path: Optional[str],
    work_center_id: Optional[int],
    rows: Optional[str],
    due_date: Optional[date] = None,
    sheet_match_provenance: Optional[str] = None,
    release: bool = False,
    parent_work_order_id: Optional[int] = None,
) -> dict:
    """Shared import flow for the ``{work_order_id}`` and standalone endpoints.

    ``target_work_order`` is the WO addressed in the path -- an assembly parent
    (classic child-laser-WO flow) or a laser-cutting WO itself (operated on
    directly; see ``_resolve_laser_target``). ``None`` means STANDALONE: create
    a fresh part-less DRAFT laser-cutting WO (no parent) and import into it
    (``release=true`` puts that job RELEASED immediately);
    ``due_date`` (standalone only) is stamped onto that fresh WO. Past dates are
    allowed -- an open WO can already be overdue at import, matching the WO
    import loader posture. On the ``{work_order_id}`` path the WO already exists
    and its due date is edited via ``PUT /work-orders/{id}``, so ``due_date`` is
    never passed there.

    Two paths, both honoring IMPORT-REPLACES-EVERYTHING:
    - ``rows`` provided (PDF confirm-and-commit): the re-sent upload -- a ZIP of
      per-nest PDFs, or a bare (possibly multi-page) PDF that is re-split
      deterministically by each row's confirmed ``source_pages`` -- supplies the
      PDF bytes only; the persisted field values are the planner-CONFIRMED ones
      from the JSON ``rows`` (no second AI call). Each nest's PDF (segment) is
      stored as a DRAWING Document and attached.
    - ``rows`` absent (legacy CNC-program import): unchanged -- fields inferred
      from filenames, no Documents. A bare PDF without ``rows`` is rejected.

    Both paths audit (DELETE per superseded nest, CREATE per new nest): the
    import wipes ALL prior nests/operations for the laser WO, so each wipe is
    recorded before the rebuild and each created nest is recorded after. The
    standalone path additionally audits the CREATE of the fresh work order.

    Both paths refuse a standing API token (403 API_TOKEN_NEST_REIMPORT) when the wipe
    would delete an operation with recorded work or zero a header count above zero --
    checked first, and again under the import's advisory lock and operation locks before the
    first write (``_refuse_api_token_reimport_over_recorded_work``). The standalone path wipes
    nothing and is never refused here.

    Lock order on an existing laser work order is the floor's (SFI-1): the operations the wipe
    deletes, then the work order -- taken only when free; while another writer holds it the
    import lets go of the operations and waits (``_lock_laser_import_rows``) -- then the audit
    chain, as the import's own statement before its first audit row
    (``AuditService.acquire_chain_lock``). That early chain lock is taken only when the import is
    replacing existing operations, i.e. holds their row locks; a standalone import, a classic
    parent's first import (a freshly created child) and a job with nothing to replace leave the
    chain lock to their first audit row (after the rebuild, or inside it from the first
    material-tied nest on), so on those paths the global all-tenant lock is not held across the
    nest-PDF blob writes that come before it. A concurrent edit to the job, a work order that stays
    busy through every try, or a lock race Postgres settles by rolling this import back
    (40P01 / 40001) answers 409 with the app-wide "refresh and try again" text; nothing of the
    import commits. That includes a race lost at the first audit row on an existing job with
    nothing to replace: ``AuditService.log`` re-raises it, and the ``except`` below classifies it
    like any other (see ``_lock_laser_import_rows``).
    """
    # Linking a standalone nest job to a parent is the same office judgment as
    # POST /work-orders/{id}/link-parent. Refuse before the upload is read.
    if parent_work_order_id is not None:
        from app.services.part_change_service import assert_not_badge_only

        if is_api_token_credential(current_user) or not is_interactive_person(current_user):
            raise HTTPException(status_code=403, detail=API_TOKEN_NEST_PARENT_LINK)
        assert_not_badge_only(current_user)
    # This PR's extension (see the helper): a standing API token may not re-import over nest
    # operations that carry recorded work. Checked FIRST -- before the rows parse, the upload
    # copy / extraction and any write -- against the laser work order the import would rebuild,
    # resolved read-only (the classic flow's live child; nothing is created here). Re-checked
    # under the import's advisory lock inside the transaction, since the floor may record work
    # while the package is being extracted. The credential is tested before the target is
    # resolved, so a person's import onto an assembly parent never reads its laser child here.
    if target_work_order is not None and is_api_token_credential(current_user):
        _refuse_api_token_reimport_over_recorded_work(
            db,
            current_user=current_user,
            laser_work_order=_existing_laser_target(db, work_order=target_work_order, company_id=company_id),
            company_id=company_id,
        )

    package_name = _laser_package_name(file, source_path)
    temp_path = None
    package_dir = os.path.join(_resolve_laser_upload_root(), str(uuid.uuid4()))

    is_pdf_import = rows is not None
    confirmed_rows: list[LaserNestImportRow] = []
    if is_pdf_import:
        try:
            parsed = json.loads(rows)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail="rows must be valid JSON") from exc
        if not isinstance(parsed, list):
            raise HTTPException(status_code=400, detail="rows must be a JSON array of nest rows")
        if len(parsed) > LASER_PDF_PACKAGE_MAX:
            raise HTTPException(
                status_code=400,
                detail=f"Too many nest rows ({len(parsed)}); the limit is {LASER_PDF_PACKAGE_MAX}.",
            )
        # Validate the raw rows through Pydantic BEFORE anything is persisted, so
        # a negative/huge/non-numeric planned_runs or an over-long string is a
        # clean 400 rather than a 500 or poisoned data.
        try:
            confirmed_rows = TypeAdapter(List[LaserNestImportRow]).validate_python(parsed)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid nest rows: {exc.errors()}") from exc
        # PR 6: confirming which part a nest cuts is a person's judgment. Refused before the
        # upload is read and before any write; a token's unconfirmed decisions still import.
        if is_api_token_credential(current_user) and any(
            decision.confirm for row in confirmed_rows for decision in (row.parts or [])
        ):
            raise HTTPException(status_code=403, detail=API_TOKEN_NEST_PART_CONFIRM)
        # PR 6d: rows read by AI come only from a person's explicit AI read (the read route refuses
        # every API token), so an API token carrying one is refused too -- before the upload is read.
        if is_api_token_credential(current_user) and any(row.ai_read_token for row in confirmed_rows):
            raise HTTPException(status_code=403, detail=API_TOKEN_NEST_PART_AI_READ)

    # Decoded HERE -- before ``atomic_transaction``, alongside the rows parse and
    # deliberately nowhere near the operation wipe or the tie machinery. It feeds
    # exactly one thing: a key on the WO-level audit row's ``extra_data``. It does
    # not reach ``_build_confirmed_pdf_nests``, ``row_material_parts``, or
    # ``create_nest_material_allocation``, so an untied import stays byte-identical
    # to its pre-feature behavior (invariant 6(d)) whatever this field says.
    # Intersected with the rows actually being imported, so the audit row can only
    # describe nests this import really carried. A claim about a file that is not
    # in the package is not a breadcrumb, it is a fabrication in an append-only
    # record. (Legacy CNC-program imports send no ``rows``; there is nothing to
    # intersect against and nothing sends provenance on that path either.)
    sheet_match_provenance_map = _parse_sheet_match_provenance(
        sheet_match_provenance,
        {row.source_file for row in confirmed_rows} if confirmed_rows else set(),
    )

    # Storage blobs for nest-PDF Documents are written by storage.save() INSIDE
    # the atomic_transaction, BEFORE it commits. On rollback they must be reaped
    # (they live outside package_dir, so shutil.rmtree(package_dir) misses them).
    saved_storage_keys: list[str] = []

    def _reap_saved_blobs() -> None:
        # Idempotent: the list is drained as it is reaped, so nested handlers
        # can each call this (the DB-error branch reaps, then raises a 400 that
        # the outer HTTPException handler also cleans up after) without
        # double-deleting a ref.
        while saved_storage_keys:
            key = saved_storage_keys.pop()
            try:
                delete_ref(key)
            except Exception:  # noqa: BLE001 - cleanup must not mask the original error
                logger.warning("Failed to reap orphaned laser-nest blob on rollback: %s", key)

    try:
        if file:
            temp_path = await _save_upload_to_temp(file)
            if is_bare_pdf_upload(file.filename or "", file.content_type):
                # Bare-PDF confirm-and-commit: rows are REQUIRED (the legacy
                # no-rows import is CNC-programs-only), and the re-sent PDF is
                # re-split deterministically by the rows' confirmed page lists
                # -- no AI call and no re-segmentation on the commit path. The
                # split writes the per-segment PDFs into package_dir under the
                # exact names the preview issued, so the confirmed-rows
                # machinery below resolves them like any PDF package.
                if not is_pdf_import:
                    raise HTTPException(status_code=400, detail="Preview the PDF first, then confirm the rows")
                await _read_bare_pdf_page_count_or_400(temp_path)
                segments = _confirmed_pdf_segments(confirmed_rows)
                await run_in_threadpool(split_pdf_segments, temp_path, segments, package_dir)
            else:
                extract_laser_nest_zip(temp_path, package_dir)
        elif source_path:
            copy_laser_nest_folder(source_path, package_dir)
        else:
            raise HTTPException(status_code=400, detail="Upload a zipped package or provide source_path")

        if is_pdf_import:
            # PDF path: persist the CONFIRMED values; do NOT re-run the AI.
            nests = _build_confirmed_pdf_nests(package_dir, confirmed_rows)
        else:
            # Legacy CNC-program import path, unchanged.
            nests = parse_laser_nest_folder(package_dir)
        # Package fallback is the pre-routing pick: an explicit machine, else
        # shop-wide auto-detect. Thickness rules stamp matching rows only, so an
        # unmatched nest must not inherit a laser chosen for a different thickness.
        laser_work_center = _find_laser_work_center(db, company_id, work_center_id)

        # Resolve every DISTINCT per-row work-center override BEFORE the atomic
        # build, with the same active + company-scoped semantics (and 404) as the
        # package-level pick, so a bad override fails cleanly with nothing
        # persisted. Only the PDF confirm-and-commit path carries overrides; the
        # legacy CNC-file path has no rows and stays package-level only.
        row_work_centers: dict[int, WorkCenter] = {}
        for nest in nests:
            if nest.work_center_id and nest.work_center_id not in row_work_centers:
                row_work_centers[nest.work_center_id] = _find_laser_work_center(db, company_id, nest.work_center_id)
        from app.services.laser_thickness_routing import apply_thickness_row_overrides

        nests, thickness_centers = apply_thickness_row_overrides(
            db, company_id, nests, package_work_center_id=work_center_id
        )
        row_work_centers.update(thickness_centers)

        # Same pre-resolution for every DISTINCT per-row MATERIAL TIE, and for the
        # same reason: a bad or cross-tenant part id must fail cleanly (404) with
        # nothing persisted, rather than mid-build where the rebuild has already
        # wiped the prior nests. Only the PDF confirm-and-commit path carries ties;
        # the legacy CNC-file path has no rows, so this loop is a no-op there and
        # those imports stay byte-identical to their pre-feature behavior.
        row_material_parts: dict[int, Part] = {}
        for nest in nests:
            if nest.material_part_id and nest.material_part_id not in row_material_parts:
                row_material_parts[nest.material_part_id] = _find_nest_material_part(
                    db, company_id, nest.material_part_id
                )
        from app.services.laser_nest_unit_service import resolve_live_unit

        for row in confirmed_rows:
            if row.unit_part_id is not None:
                resolve_live_unit(db, company_id, row.unit_part_id)

        # PR 6: the parts table of every row that sent ``parts`` (even an empty list). The rows
        # are RE-READ from the PDF being stored -- deterministic, no AI -- and only the planner's
        # per-row decisions come from the request; a stale or hand-made decision (a row the PDF
        # does not have, a part that is not this company's live part, an unknown unit) is a
        # clean 400 / 404 here, before the transaction, with nothing persisted. Rows that sent
        # no ``parts`` read nothing, so a pre-PR-6 client's import is byte-identical.
        planned_parts: dict[str, Any] = {}
        # PR 6d: per nest, the verified AI read its rows came from (``source: ai`` on the audit row).
        ai_reads: dict[str, Any] = {}
        package_sha256: Optional[str] = None
        rows_by_source = {row.source_file.strip(): row for row in confirmed_rows}
        for nest in nests:
            row = rows_by_source.get(nest.cnc_file_path or "")
            if row is not None and row.ai_read_token and not nest.pdf_source_path:
                # An AI read is bound to a PDF; with none stored for this nest its rows cannot be
                # verified, and dropping them without a word would hide the planner's AI read.
                raise HTTPException(
                    status_code=400,
                    detail=AI_READ_NO_PDF_DETAIL.format(label=nest.cnc_number or nest.nest_name or row.source_file),
                )
            if row is None or (row.parts is None and not row.ai_read_token) or not nest.pdf_source_path:
                continue
            report = await run_in_threadpool(read_nest_report_file, nest.pdf_source_path)
            label = nest.cnc_number or nest.nest_name
            if row.ai_read_token:
                # The rows come from the signed AI read, verified against THIS uploaded package and row;
                # a PDF whose text layer now gives a table never takes AI rows. Same matcher, and every
                # row stays a proposal (a decision confirming one is a 400).
                if temp_path is None:
                    raise HTTPException(status_code=400, detail=AI_READ_NEEDS_UPLOAD_DETAIL)
                assert_no_text_table(report)
                if package_sha256 is None:
                    package_sha256 = await run_in_threadpool(_file_sha256, temp_path)
                verified = verify_ai_read(
                    row.ai_read_token,
                    company_id=company_id,
                    user_id=current_user.id,
                    binding=ai_import_binding(
                        package_sha256=package_sha256,
                        source_file=row.source_file,
                        source_pages=list(row.source_pages) if row.source_pages else None,
                    ),
                )
                if any(decision.confirm for decision in (row.parts or [])):
                    raise HTTPException(status_code=400, detail=AI_ROWS_PROPOSED_ONLY_DETAIL)
                planned_parts[nest.cnc_file_path] = mark_ai_rows(
                    plan_nest_parts(
                        db,
                        company_id=company_id,
                        parse=verified.parse(),
                        unit_part_id=row.unit_part_id,
                        decisions=row.parts or [],
                        units=row.units,
                        label=label,
                    )
                )
                ai_reads[nest.cnc_file_path] = verified
                continue
            planned_parts[nest.cnc_file_path] = plan_nest_parts(
                db,
                company_id=company_id,
                parse=report,
                unit_part_id=row.unit_part_id,
                decisions=row.parts,
                units=row.units,
                label=label,
            )

        import_source = "pdf_import" if is_pdf_import else "cnc_file_import"

        try:
            with atomic_transaction(db):
                if target_work_order is None:
                    # STANDALONE: create the fresh part-less laser WO here so it
                    # commits (and audits) atomically with the package build.
                    parent_work_order: Optional[WorkOrder] = None
                    if parent_work_order_id is not None:
                        from app.services.laser_nest_unit_service import resolve_parent_assembly_for_link

                        parent_work_order = resolve_parent_assembly_for_link(
                            db,
                            company_id=company_id,
                            parent_work_order_id=parent_work_order_id,
                        )
                    child_work_order = WorkOrder(
                        company_id=company_id,
                        work_order_number=generate_work_order_number(db, company_id),
                        part_id=None,
                        parent_work_order_id=parent_work_order.id if parent_work_order is not None else None,
                        work_order_type=WorkOrderType.LASER_CUTTING.value,
                        # A nest package is a DISPATCH POOL by construction: pin the flag
                        # to pooled rather than inherit the sequenced create-default. Inert
                        # either way (the laser short-circuit sits above it), but it stops
                        # the row claiming a rule its own behavior contradicts.
                        sequential_operations=False,
                        # Re-derived to the package's total planned runs by
                        # build_laser_nest_child_work_order below.
                        quantity_ordered=1,
                        status=WorkOrderStatus.RELEASED if release else WorkOrderStatus.DRAFT,
                        priority=5,
                        # Planner-set at import (may be in the past -- open WOs
                        # can be overdue); editable later via PUT /work-orders/{id}.
                        due_date=due_date,
                        notes=f"Standalone laser nest work order for package {package_name}",
                        created_by=current_user.id,
                    )
                    db.add(child_work_order)
                    db.flush()
                    pre_import_wo_values = None  # fresh WO: creation is audited via log_create below
                    replaces_operations = False  # a fresh job: nothing to replace, no row locked
                else:
                    parent_work_order, child_work_order = _resolve_laser_target(
                        db, work_order=target_work_order, company_id=company_id
                    )
                    _refuse_terminal_laser_nest_write(child_work_order)
                    if target_work_order.id != child_work_order.id:
                        _refuse_terminal_laser_nest_write(target_work_order)
                    # SFI-1: row-lock every operation the wipe deletes FIRST, then the work
                    # order -- taken only when free, letting go of the operations to wait
                    # whenever another writer holds it -- and both before the audit-chain lock
                    # below. A nest completion landing mid-import queues behind the import, and
                    # a writer that locks the work order before its operations makes the
                    # import step back instead of deadlocking it. Nothing between here and the
                    # header check writes an operation: the token re-check and the
                    # work-center pick only read, and the release and the zeroing below write
                    # the header alone. False when there is nothing to replace (a classic parent's
                    # freshly created child included): nothing was locked here.
                    replaces_operations = _lock_laser_import_rows(
                        db, laser_work_order=child_work_order, company_id=company_id
                    )
                    # The token refusal again, now under the import's advisory lock and its row
                    # locks, judged on the rows just locked, and before the first write to this
                    # work order and the first audit row.
                    _refuse_api_token_reimport_over_recorded_work(
                        db, current_user=current_user, laser_work_order=child_work_order, company_id=company_id
                    )
                    # Snapshot BEFORE the rebuild mutates the WO: the import
                    # force-sets RELEASED and zeroes the produced quantities, and
                    # that WO-level change must be audited (invariant 2) -- the
                    # per-nest DELETE/CREATE rows alone don't record it.
                    pre_import_wo_values = _laser_wo_audit_values(child_work_order)
                    # A re-import onto a job ALREADY running on a machine keeps that
                    # machine. IMPORT-REPLACES-EVERYTHING rebuilds every operation onto
                    # `laser_work_center`, so without this the shop-wide auto-detect
                    # moves the WHOLE package -- not just the nest being added -- to
                    # whichever laser it happens to prefer. Resolved HERE because it is
                    # the first point where the target WO is known and the last before
                    # the wipe below deletes the operations it reads. Only when the
                    # caller named no machine: an explicit pick (package-level or
                    # per-row) still wins, and it was already validated above so a bad
                    # id still 404s with nothing persisted.
                    if work_center_id is None:
                        laser_work_center = _laser_work_center_for_added_nest(
                            db, laser_work_order=child_work_order, company_id=company_id
                        )
                # Default DRAFT (Release stays the authorization step). ``release=true``
                # keeps the born-RELEASED path, stamped as this importer's release,
                # unless the job is on hold -- see the helper.
                _apply_laser_nest_write_status(child_work_order, released_by=current_user.id, release=release)
                child_work_order.quantity_complete = 0
                child_work_order.quantity_scrapped = 0
                # The one point that covers every pending change to the header: the standalone
                # job and a freshly created classic child are already flushed, the target and
                # work-center resolution above only read, and the release and zeroing are the
                # writes just made. Before the first audit row, so a header someone else saved
                # mid-import answers the 409 below rather than the 400 -- see the helper.
                _check_laser_header_before_audit(db, work_order=child_work_order, company_id=company_id)
                # PR 6: ledger the confirmed nest <-> part links the wipe below destroys, BEFORE the
                # chain lock and the first audit row (the inserts take key-share locks on document /
                # part / user rows -- lock order, see ``record_import_superseded_links``).
                superseded_link_records = record_import_superseded_links(
                    db, child_work_order=child_work_order, company_id=company_id, created_by=current_user.id
                )
                # The global audit-chain lock as this import's OWN statement, once its row locks
                # are held and before the first audit row -- but only when it is replacing existing
                # operations, i.e. holds their row locks. This is lock ORDER (invariant 4): a writer
                # that holds the chain and waits for one of these rows meets the import here, before
                # the wipe and rebuild, not at whichever audit row comes first (with no superseded
                # nest to audit, that row falls inside or after the rebuild). Postgres settles that
                # cycle by rolling one side back; when it is the import, the error reaches the
                # lost-race 409 below, as it would from AuditService.log, which re-raises it. The
                # later audit rows stack on the lock (it is re-entrant). With nothing replaced there
                # is no operation lock for such a writer to wait on: a standalone job or a freshly
                # created classic child is not yet visible to any other writer, and an existing job
                # with no nest operation holds only the work order's row lock from the header check
                # (a writer holding the chain and waiting on that row can still meet the import at
                # its first audit row; the import's loss there answers the same 409). Taking
                # the all-tenant lock here would then only hold it across the whole rebuild -- every
                # nest PDF's blob write included -- and put it ahead of the work-center KEY SHARE the
                # rebuild's operation inserts take. There the first audit row takes it (a material
                # tie's, inside the rebuild, else after it).
                if replaces_operations:
                    audit.acquire_chain_lock()
                parent_work_order_id = parent_work_order.id if parent_work_order is not None else None

                # IMPORT-REPLACES-EVERYTHING wipes ALL prior non-deleted nests on
                # this child WO (cascade hard-delete via build_..._child_work_order).
                # Audit each superseded nest as a DELETE BEFORE the rebuild so the
                # wipe is traceable; the audit rows only flush, so they commit
                # atomically with the rebuild (mirrors the manual endpoint's
                # audit-before-commit ordering). Runs for BOTH import shapes.
                superseded_nests = (
                    db.query(LaserNest)
                    .join(WorkOrderOperation, LaserNest.work_order_operation_id == WorkOrderOperation.id)
                    .options(joinedload(LaserNest.operation))
                    .filter(
                        LaserNest.company_id == company_id,
                        WorkOrderOperation.work_order_id == child_work_order.id,
                        LaserNest.is_deleted == False,  # noqa: E712
                    )
                    .all()
                )
                superseded_by_nest: dict = {}
                for link_record in superseded_link_records:
                    superseded_by_nest.setdefault(link_record.laser_nest_id, []).append(link_record)
                for nest in superseded_nests:
                    audit.log_delete(
                        resource_type="laser_nest",
                        resource_id=nest.id,
                        resource_identifier=nest.cnc_number or nest.nest_name,
                        old_values={
                            "nest_name": nest.nest_name,
                            "cnc_number": nest.cnc_number,
                            "planned_runs": nest.planned_runs,
                            "completed_runs": nest.completed_runs,
                            "material": nest.material,
                            "thickness": nest.thickness,
                            "sheet_size": nest.sheet_size,
                            "document_id": nest.document_id,
                            "revision": nest.revision,
                            "work_order_operation_id": nest.work_order_operation_id,
                        },
                        soft_delete=False,
                        extra_data={
                            "reason": "superseded_by_reimport",
                            "parent_work_order_id": parent_work_order_id,
                            "child_work_order_id": child_work_order.id,
                            # PR 6: the confirmed part links this nest carried, ledgered as
                            # superseded above. Absent when it carried none.
                            **(
                                {
                                    "nest_part_links_superseded": len(nest_link_records),
                                    "nest_part_link_part_ids": sorted(
                                        {r.part_id for r in nest_link_records if r.part_id is not None}
                                    ),
                                }
                                if (nest_link_records := superseded_by_nest.get(nest.id))
                                else {}
                            ),
                        },
                    )

                package = build_laser_nest_child_work_order(
                    db,
                    parent_work_order=parent_work_order,
                    child_work_order=child_work_order,
                    package_name=package_name,
                    package_source_path=package_dir,
                    nests=nests,
                    laser_work_center=laser_work_center,
                    company_id=company_id,
                    created_by=current_user.id,
                    saved_storage_keys=saved_storage_keys,
                    row_work_centers=row_work_centers,
                    row_material_parts=row_material_parts,
                    audit=audit,
                    superseded_links_recorded=True,
                )
                # The rebuild re-derives quantity_ordered (and, for a classic child, the parent
                # link) after its last flush. Flush it HERE, before the work-order audit row below
                # (or the standalone CREATE row): AuditService.log flushes as it opens its savepoint
                # and swallows a StaleDataError there, so a header UPDATE that lost a version race
                # would otherwise surface on the next statement as the 400 for a conflicting nest row
                # (invariant 4: flush before audit). The row lock is already held from the header
                # check above.
                db.flush()
                _park_draft_laser_nest_operations(db, child_work_order)

                if pre_import_wo_values is not None:
                    # Audit the WO-level effect of the (re)import on an EXISTING
                    # laser WO: default DRAFT unless release=true (an on-hold job
                    # kept on hold), the release stamp written only when this
                    # import released a DRAFT or unstamped job, quantity_complete / quantity_scrapped zeroed,
                    # quantity_ordered re-derived to the package's total planned
                    # runs. A classic child WO freshly created by this very request
                    # records its first release stamp here (it has no CREATE row of
                    # its own). log_update self-suppresses when nothing actually
                    # changed, and only flushes, so it commits atomically with the
                    # rebuild.
                    audit.log_update(
                        resource_type="work_order",
                        resource_id=child_work_order.id,
                        resource_identifier=child_work_order.work_order_number,
                        old_values=pre_import_wo_values,
                        new_values=_laser_wo_audit_values(child_work_order),
                        extra_data={
                            "reason": "laser_nest_package_import",
                            "source": import_source,
                            "parent_work_order_id": parent_work_order_id,
                            "package_name": package_name,
                            # Absent (not empty) when the wizard sent nothing, so an
                            # import from a client that never heard of suggestions
                            # writes the exact extra_data it wrote before.
                            **(
                                {"sheet_match_provenance": sheet_match_provenance_map}
                                if sheet_match_provenance_map
                                else {}
                            ),
                        },
                    )

                if target_work_order is None:
                    # Audit the standalone WO creation AFTER the build so the
                    # snapshot carries the final quantity_ordered (= total
                    # planned runs) and the laser_cutting type/RELEASED status.
                    # AuditService.log only flushes, so this commits atomically
                    # with the WO + package.
                    audit.log_create(
                        resource_type="work_order",
                        resource_id=child_work_order.id,
                        resource_identifier=child_work_order.work_order_number,
                        new_values=child_work_order,
                        extra_data={
                            "work_order_type": WorkOrderType.LASER_CUTTING.value,
                            "quantity": float(child_work_order.quantity_ordered),
                            "source": "laser_nest_standalone_import",
                            "package_name": package_name,
                            # See the log_update above: omitted entirely when empty.
                            **(
                                {"sheet_match_provenance": sheet_match_provenance_map}
                                if sheet_match_provenance_map
                                else {}
                            ),
                        },
                    )

                # Audit each CREATED nest BEFORE commit, for BOTH import shapes
                # (the legacy CNC path previously created nests with only a WO
                # event). The SELECT filters company_id + package.id, so it works
                # regardless of source. AuditService.log only flushes, so these
                # commit atomically with the nests.
                created_nests = (
                    db.query(LaserNest)
                    .filter(
                        LaserNest.company_id == company_id,
                        LaserNest.package_id == package.id,
                    )
                    .order_by(LaserNest.id)
                    .all()
                )
                for nest in created_nests:
                    audit.log_create(
                        resource_type="laser_nest",
                        resource_id=nest.id,
                        resource_identifier=nest.cnc_number or nest.nest_name,
                        new_values={
                            "nest_name": nest.nest_name,
                            "cnc_number": nest.cnc_number,
                            "planned_runs": nest.planned_runs,
                            "material": nest.material,
                            "thickness": nest.thickness,
                            "sheet_size": nest.sheet_size,
                            "document_id": nest.document_id,
                            "work_order_operation_id": nest.work_order_operation_id,
                            "package_id": nest.package_id,
                        },
                        extra_data={
                            "parent_work_order_id": parent_work_order_id,
                            "child_work_order_id": child_work_order.id,
                            "source": import_source,
                        },
                    )

                # PR 6: each nest's parts-table rows, after the nest's CREATE row. A confirmed row
                # gets its ``confirmed`` ledger record and a REQUIRED audit row (AuditWriteError ->
                # the whole import rolls back, 503); an all-proposed table's audit is best-effort.
                for nest in created_nests:
                    plan = planned_parts.get(nest.cnc_file_path or "")
                    if plan is None:
                        continue
                    assert_confirmed_parts_still_live(db, plan, company_id=company_id)
                    part_rows = write_nest_parts(
                        db,
                        nest=nest,
                        planned=plan.rows,
                        runs=plan.runs,
                        company_id=company_id,
                        user_id=current_user.id,
                    )
                    record_new_confirmations(
                        db,
                        part_rows,
                        nest=nest,
                        company_id=company_id,
                        created_by=current_user.id,
                        work_order=child_work_order,
                    )
                    ai_read = ai_reads.get(nest.cnc_file_path or "")
                    nest_parts_extra: dict[str, Any] = {
                        "child_work_order_id": child_work_order.id,
                        "unit_part_id": plan.unit_part_id,
                        "units": plan.units,
                    }
                    if ai_read is not None:
                        nest_parts_extra.update(ai_read.audit_extra())
                        nest_parts_extra["import_source"] = import_source
                    audit_nest_parts(
                        audit,
                        nest=nest,
                        rows=part_rows,
                        source=AI_NEST_PARTS_SOURCE if ai_read is not None else import_source,
                        extra=nest_parts_extra,
                        # PR 6d: an AI-driven write is always attributable -- required, never best-effort.
                        required=ai_read is not None,
                    )

                from app.services.laser_nest_unit_service import stamp_imported_nest_unit

                rows_by_path = {row.source_file.strip(): row for row in confirmed_rows}
                for nest in created_nests:
                    row = rows_by_path.get(nest.cnc_file_path or "")
                    stamp_imported_nest_unit(
                        db,
                        nest,
                        company_id=company_id,
                        unit_part_id=row.unit_part_id if row is not None else None,
                        parent_work_order=parent_work_order,
                    )

                # Labor AI (spec 6.6): fill the new nest operations' blank estimates from learned
                # history, AFTER their CREATE audit rows. Contained in its own savepoint: it never
                # fails the import, and with no learned standard it writes nothing.
                fill_after_route_write(
                    db,
                    company_id,
                    [nest.work_order_operation_id for nest in created_nests],
                    trigger="laser_import",
                    triggered_by=current_user.id,
                )

                _emit_work_order_event(
                    db,
                    company_id=company_id,
                    current_user=current_user,
                    work_order=child_work_order,
                    event_type="laser_nest_package_imported",
                    payload={
                        "parent_work_order_id": parent_work_order_id,
                        "package_id": package.id,
                        "nest_count": len(nests),
                        "total_planned_runs": sum(nest.planned_runs for nest in nests),
                        "source": "pdf_import" if is_pdf_import else "cnc_files",
                    },
                )
        except AuditWriteError as exc:
            # A confirmed nest <-> part link's REQUIRED audit row could not be written. The
            # transaction already rolled back; reap its blobs and answer the required-audit 503.
            _reap_saved_blobs()
            raise HTTPException(
                status_code=REQUIRED_AUDIT_UNAVAILABLE_STATUS,
                detail="The audit record for the confirmed nest parts could not be saved; nothing was imported. "
                "Retry.",
            ) from exc
        except StaleDataError as exc:
            # A row the rebuild deletes or rewrites (a nest operation, the laser work
            # order) was changed by someone else after this request read it -- the
            # version_id_col check on the flush, or the header check before the first
            # audit row. That is a concurrent edit, not a bad row, so it answers the
            # app-wide handler's 409 and text rather than the 400 below, whose text
            # would send the caller hunting for a row conflict. StaleDataError is an
            # SQLAlchemyError, so it must be caught first.
            _reap_saved_blobs()
            logger.warning("Laser-nest import hit a concurrent edit: %s", exc)
            raise HTTPException(status_code=409, detail=STALE_WRITE_CONFLICT_DETAIL) from exc
        except (IntegrityError, SQLAlchemyError) as exc:
            # The transaction rolled back, so the just-written nest-PDF blobs are
            # now orphaned -- reap them.
            _reap_saved_blobs()
            if is_lost_lock_race(exc):
                # Postgres rolled this import back to settle a lock conflict with another
                # writer (40P01 deadlock victim, 40001 serialization failure): nothing of it
                # committed, and the other writer's change stands. That is a concurrent edit,
                # so it gets the same 409 "refresh and retry" as the StaleDataError branch --
                # not the 400 below, which tells the caller their rows are wrong. Checked
                # first because both are SQLAlchemyErrors; every other database error keeps
                # the 400.
                logger.warning("Laser-nest import lost a lock race and was rolled back: %s", exc)
                raise HTTPException(status_code=409, detail=STALE_WRITE_CONFLICT_DETAIL) from exc
            # Translate the DB/constraint fault to a clean 400 (a poisoned session must
            # not surface as a 500).
            logger.warning("Laser-nest import failed on a database/constraint error: %s", exc)
            raise HTTPException(
                status_code=400,
                detail="Could not import the nest package; a nest conflicts with an existing record "
                "or a value is invalid. Review the rows and try again.",
            ) from exc
    except MaterialAllocationConsumedError as exc:
        # A rebuild would destroy operations that already consumed tied material,
        # orphaning the ISSUE rows that carry their lot genealogy. Nothing was
        # deleted (the guard runs before the wipe) -- refuse with 409. The remedy is
        # a NEW work order: a material return does not un-write movement history, so
        # it does not unlock re-import.
        _reap_saved_blobs()
        if os.path.isdir(package_dir):
            shutil.rmtree(package_dir, ignore_errors=True)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        # A pre-commit validation failure (e.g. duplicate source_file, empty
        # package): no transaction committed. Reap any blobs written before the
        # raise, then clean the temp package dir.
        _reap_saved_blobs()
        if os.path.isdir(package_dir):
            shutil.rmtree(package_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        # A pre-commit HTTPException (per-row work-center 404, laser-WC lookup
        # failures, ...) raised AFTER the package was extracted would otherwise
        # orphan the extracted directory on disk forever -- same cleanup as the
        # ValueError branch, then let the response propagate unchanged.
        _reap_saved_blobs()
        if os.path.isdir(package_dir):
            shutil.rmtree(package_dir, ignore_errors=True)
        raise
    finally:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)

    # Requery by id: correct for all three flows (classic child, direct laser
    # target, standalone) -- the laser WO's id is known either way.
    child_work_order = (
        db.query(WorkOrder)
        .options(
            joinedload(WorkOrder.part),
            selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.work_center),
            selectinload(WorkOrder.operations)
            .selectinload(WorkOrderOperation.laser_nest)
            .selectinload(LaserNest.document),
        )
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.id == child_work_order.id,
        )
        .first()
    )
    _enrich_work_order_operations(child_work_order, db=db, company_id=company_id, viewer=current_user)

    safe_broadcast(
        broadcast_work_order_update,
        child_work_order.id,
        {
            "event": "laser_nest_package_imported",
            "status": child_work_order.status.value,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "laser_nest_package_imported",
            "work_order_id": child_work_order.id,
            "parent_work_order_id": parent_work_order_id,
        },
        company_id=company_id,
    )

    return {
        "package": _build_laser_preview_response(package_name, [nest.as_dict() for nest in nests]).model_dump(),
        "child_work_order": WorkOrderResponse.model_validate(child_work_order).model_dump(mode="json"),
    }


@router.post("/laser-nest-packages/standalone/import")
async def import_standalone_laser_nest_package(
    file: Optional[UploadFile] = File(None),
    source_path: Optional[str] = Form(None),
    work_center_id: Optional[int] = Form(None),
    rows: Optional[str] = Form(None),
    due_date: Optional[date] = Form(None),
    sheet_match_provenance: Optional[str] = Form(None),
    release: bool = Form(False),
    parent_work_order_id: Optional[int] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Import a nest package into a FRESH standalone laser-cutting work order.

    No parent work order and no part: the import creates a DRAFT
    ``work_order_type='laser_cutting'`` WO with ``part_id`` NULL and
    ``quantity_ordered`` = total planned sheet runs, sets the package's
    ``child_work_order_id`` to it (``parent_work_order_id`` NULL), and attaches
    nest-PDF Documents to the created WO itself. Same request shape and audit
    behavior as the ``{work_order_id}`` import, minus the WO id; the response
    exposes the created WO under the same ``child_work_order`` key.

    ``due_date`` (ISO date) is the planner-set due date for the created WO; past
    dates are allowed (an open WO can already be overdue at import).

    ``sheet_match_provenance`` is an optional JSON object mapping each row's
    ``source_file`` to how its sheet part was chosen (``auto`` | ``suggested`` |
    ``planner`` | ``prefill``). OBSERVATIONAL ONLY: it is recorded on the WO-level
    audit row and never used to resolve anything or to create a tie. A malformed
    value is discarded, not rejected.

    ``release`` defaults to false: the created job stays DRAFT with nest operations
    PENDING until ``POST /work-orders/{id}/release``. Pass ``release=true`` to put
    it on the floor immediately (RELEASED, nests READY, release stamped as the
    importer's).

    ``parent_work_order_id`` links the new part-less job to a production assembly.
    That is the same office judgment as ``POST /work-orders/{id}/link-parent``:
    any API token, badge token, or badge-only session is 403.
    """
    return await _run_laser_nest_import(
        db=db,
        current_user=current_user,
        company_id=company_id,
        audit=audit,
        target_work_order=None,
        file=file,
        source_path=source_path,
        work_center_id=work_center_id,
        rows=rows,
        due_date=due_date,
        sheet_match_provenance=sheet_match_provenance,
        release=release,
        parent_work_order_id=parent_work_order_id,
    )


@router.post("/{work_order_id}/laser-nest-packages/import")
async def import_laser_nest_package(
    work_order_id: int,
    file: Optional[UploadFile] = File(None),
    source_path: Optional[str] = Form(None),
    work_center_id: Optional[int] = Form(None),
    rows: Optional[str] = Form(None),
    sheet_match_provenance: Optional[str] = Form(None),
    release: bool = Form(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Create or update a laser work order from one nest package.

    Classic flow: the addressed WO is an assembly parent -> its LASER_CUTTING
    child is found-or-created and rebuilt. Generalized flow: the addressed WO is
    itself ``laser_cutting`` (e.g. a standalone nest WO) -> it is rebuilt
    directly, no child is nested under it. See ``_run_laser_nest_import`` for
    the PDF confirm-and-commit vs legacy CNC paths and the audit contract.

    By default the laser work order lands DRAFT (a new or previously DRAFT job)
    with nest operations PENDING; Release stays the authorization step. Pass
    ``release=true`` to set it RELEASED, with the release recorded as the
    caller's when it was a draft or carried no release stamp (an existing stamp is
    kept). A job already RELEASED or IN_PROGRESS stays on the floor. A laser work
    order that is ON HOLD stays on hold: its rebuilt nests are refused by clock-in
    and every start verb until the hold is lifted
    (``POST /work-orders/{id}/resume``).

    ``sheet_match_provenance`` is the same observational, audit-only breadcrumb
    documented on the standalone import: it never resolves anything and never
    creates a tie.

    The import REPLACES every nest operation on the laser work order and zeroes its
    produced counts, so a standing API token is refused **403** ("Re-importing a nest package
    replaces nests that already have recorded work ...", this PR's extension of the 2026-11-07
    decision) when any operation it would delete has recorded good, scrap, a start or any
    labor, or the laser work order's header already carries good or scrap -- before the upload
    is unpacked, before any write and before any audit row. A person's re-import is unchanged,
    and so is a token's import onto a job none of whose nest operations has been worked and
    whose header counts are zero. A row changed by someone else while the package is being
    rebuilt, or a lock race the import loses, answers **409** (refresh and retry).
    """
    target_work_order = _load_parent_work_order(db, work_order_id, company_id)
    return await _run_laser_nest_import(
        db=db,
        current_user=current_user,
        company_id=company_id,
        audit=audit,
        target_work_order=target_work_order,
        file=file,
        source_path=source_path,
        work_center_id=work_center_id,
        rows=rows,
        sheet_match_provenance=sheet_match_provenance,
        release=release,
    )


@router.post(
    "/{work_order_id}/laser-nests/manual",
    response_model=LaserNestManualResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Manually add one laser nest to an assembly work order",
)
def create_manual_laser_nest_endpoint(
    work_order_id: int,
    payload: LaserNestManualCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Manually key one laser nest onto a work order (standalone creation path).

    Classic flow: the addressed WO is an assembly parent -- the child laser WO is
    resolved (or created). Generalized flow: the addressed WO is itself
    ``laser_cutting`` (e.g. a standalone nest WO) -- the nest is appended to it
    directly. Delegates the state change to ``create_manual_laser_nest``.
    Untouched by, and does not touch, the import flow.

    By default a new or previously DRAFT laser work order stays DRAFT (the new
    nest parked PENDING). Pass ``release=true`` on the body to set it RELEASED
    the same way an immediate-release import does (release recorded as the
    caller's when it was a draft or unstamped). A job already on the floor stays
    there. One that is ON HOLD stays on hold, so the new nest cannot be started
    until the hold is lifted.

    An optional ``material_part_id`` ties the created nest's operation to a stock
    material part (``qty_per_run`` defaults to 1.0), so that material is deducted when
    the nest's operation completes (the work-order completion reconcile is the
    self-heal) -- the same tie, through the same ``create_nest_material_allocation``
    seam, that the package import creates. Omitting it leaves the nest untied and
    byte-identical to its pre-feature behavior. It must name material: an unknown,
    cross-tenant or soft-deleted part is **404**, and a part the shop PRODUCES
    (MANUFACTURED / ASSEMBLY) is **422** — both raised by ``_find_nest_material_part``
    before the transaction opens, so nothing is created either way.
    """
    target_work_order = _load_parent_work_order(db, work_order_id, company_id)
    # Resolve the material part BEFORE the transaction: it is a read-only,
    # tenant-scoped lookup, and a 404 here must not have to unwind a partial build.
    material_part = (
        _find_nest_material_part(db, company_id, payload.material_part_id) if payload.material_part_id else None
    )

    with atomic_transaction(db):
        parent_work_order, child_work_order = _resolve_laser_target(
            db, work_order=target_work_order, company_id=company_id
        )
        _refuse_terminal_laser_nest_write(child_work_order)
        if target_work_order.id != child_work_order.id:
            _refuse_terminal_laser_nest_write(target_work_order)
        # Snapshot BEFORE the mutations: the manual add force-sets RELEASED (stamped;
        # an on-hold job stays on hold) and re-derives quantity_ordered; that WO-level
        # change is audited below (invariant 2). log_update self-suppresses when
        # nothing changed.
        pre_add_wo_values = _laser_wo_audit_values(child_work_order)
        _apply_laser_nest_write_status(child_work_order, released_by=current_user.id, release=bool(payload.release))
        # The machine the rest of this job's nests already run on; the shop-wide
        # auto-detect only when there are none. Raises 400 when neither yields a
        # laser work center, and 404 on an unknown/inactive explicit choice.
        laser_work_center = _laser_work_center_for_added_nest(
            db,
            laser_work_order=child_work_order,
            company_id=company_id,
            work_center_id=payload.work_center_id,
        )

        nest = create_manual_laser_nest(
            db,
            parent_work_order=parent_work_order,
            child_work_order=child_work_order,
            laser_work_center=laser_work_center,
            data=payload,
            company_id=company_id,
            user_id=current_user.id,
        )
        _park_draft_laser_nest_operations(db, child_work_order)
        if material_part is not None:
            # Same operation-scoped tie the package import creates, through the same
            # seam, so both paths produce identical rows and identical hash-chain
            # entries. The nest's operation is already flushed by the call above.
            create_nest_material_allocation(
                db,
                work_order=child_work_order,
                operation=nest.operation,
                part=material_part,
                qty_per_run=payload.qty_per_run,
                planned_runs=nest.planned_runs,
                company_id=company_id,
                created_by=current_user.id,
                audit=audit,
            )
        # Audit BEFORE the atomic_transaction commit so the audit row commits
        # atomically with the nest (AuditService.log only flushes).
        audit.log_create(
            resource_type="laser_nest",
            resource_id=nest.id,
            resource_identifier=nest.cnc_number or nest.nest_name,
            new_values={
                "nest_name": nest.nest_name,
                "cnc_number": nest.cnc_number,
                "planned_runs": nest.planned_runs,
                "material": nest.material,
                "thickness": nest.thickness,
                "sheet_size": nest.sheet_size,
                "work_order_operation_id": nest.work_order_operation_id,
                "package_id": nest.package_id,
            },
            extra_data={
                "parent_work_order_id": parent_work_order.id if parent_work_order is not None else None,
                "child_work_order_id": child_work_order.id,
                "source": "manual",
            },
        )
        # WO-level audit for the status force-set / quantity re-derivation the
        # manual add performs on the laser WO (see the pre-mutation snapshot
        # above). Only flushes, so it commits atomically with the nest.
        audit.log_update(
            resource_type="work_order",
            resource_id=child_work_order.id,
            resource_identifier=child_work_order.work_order_number,
            old_values=pre_add_wo_values,
            new_values=_laser_wo_audit_values(child_work_order),
            extra_data={
                "reason": "manual_laser_nest_added",
                "source": "manual",
                "parent_work_order_id": parent_work_order.id if parent_work_order is not None else None,
            },
        )

        # Labor AI (spec 6.6): fill the new nest operation's blank estimate from learned history,
        # AFTER this route's audit rows. Contained in its own savepoint: it never fails the add.
        fill_after_route_write(
            db,
            company_id,
            [nest.work_order_operation_id],
            trigger="manual_nest",
            triggered_by=current_user.id,
        )

    db.refresh(nest)
    return LaserNestManualResponse(**manual_nest_response_dict(nest, current_user))


@router.get("/{work_order_id}/timeline", response_model=WorkOrderTimelineResponse)
def get_work_order_timeline(
    work_order_id: int,
    category: Optional[TimelineCategory] = None,
    actor_id: Optional[int] = Query(None, gt=0),
    start_at: Optional[datetime] = None,
    end_at: Optional[datetime] = None,
    cursor: Optional[str] = Query(None, max_length=1000),
    limit: int = Query(30, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Read this job's business history; same authorization as job detail."""
    return list_work_order_timeline(
        db,
        company_id,
        work_order_id,
        category=category,
        actor_id=actor_id,
        start_at=start_at,
        end_at=end_at,
        cursor=cursor,
        limit=limit,
    )


@router.get("/{work_order_id}", response_model=WorkOrderResponse)
def get_work_order(
    work_order_id: int,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get a specific work order with all operations.

    Each ``ON_HOLD`` operation additionally carries ``hold_context`` -- WHY it is
    held, WHO placed the hold and WHEN -- reconstructed by
    ``services/operation_hold_view`` (the same batched, PURE-READ view the kiosk's
    held list uses, so the office page and the floor cannot tell two different
    stories about one hold). Every other operation row carries ``hold_context:
    null``, every field inside it is nullable (``blocker`` is null for a BARE
    hold), and the blocker's free text rides this response because every caller
    here is an identified session -- see ``OperationHoldInfo`` in
    ``app/schemas/work_order.py``.

    Cost and hours (P1.3 / P1.4): ``job_cost_actuals`` (the JobCost's material / labor /
    burden / subcontract / total, null when the work order has no JobCost),
    ``issued_material_cost`` (net issued material from the inventory ledger -- a different
    basis), and per operation ``hours_source`` / ``recorded_setup_hours`` /
    ``recorded_run_hours`` / ``hours_include_backfill`` -- see the schema field comments.
    """
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    work_order = (
        _work_order_read_query(db)
        .filter(
            WorkOrder.id == work_order_id,
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
        )
        .first()
    )

    if not work_order:
        raise HTTPException(status_code=404, detail="Work order not found")

    _normalize_work_order_header(work_order)

    # Both reconcile-on-read commits below mutate version-mapped operation rows;
    # a concurrent-write conflict is benign on a GET (idempotent), so swallow
    # StaleDataError and serve the read against the freshest committed state
    # rather than 500'ing.
    #
    # Neither runs for a narrowed (read-only / AI-external) API token: its GET serves the
    # stored state and writes nothing (lead decision 2026-11-15; see _reconcile_and_commit,
    # which makes the same check). The component-quantity re-derivation is a write too.
    if not is_narrowed_api_token(current_user):
        try:
            if _reconcile_operation_component_quantities(db, work_order, company_id):
                db.commit()
        except StaleDataError:
            db.rollback()
            db.expire_all()
    # AUD-3: terminal reconcile-driven transitions are audited to the requesting user.
    _reconcile_and_commit(db, [work_order], current_user, company_id)
    _enrich_work_order_operations(work_order, db=db, company_id=company_id, viewer=current_user)
    inject_cost_figures(db, company_id=company_id, work_order=work_order)
    work_order.engineering_changes = _engineering_changes_payload(db, company_id, work_order, current_user)
    work_order.batch = batch_status_for_work_order(db, company_id, work_order.id)

    return work_order


def _engineering_changes_payload(
    db: Session, company_id: int, work_order: WorkOrder, viewer: User
) -> Optional[List[Dict[str, Any]]]:
    """Unit Change Log PR 5b: the office "changed -- verify" chip. One tenant-scoped read, pure.

    ``None`` (not computed) for an AI-external API token: a flag's ``title`` is change-log free text
    about a drawing, the part change log itself is refused to that token, and a change recorded on a
    controlled parent assembly can flag a component's job whose own links all clear.
    """
    if is_ai_external_credential(viewer):
        return None
    flags = work_order_change_flags(
        db, company_id=company_id, work_order=work_order, operations=list(work_order.operations)
    )
    return [flag.as_payload() for flag in flags]


def _work_order_read_query(db: Session):
    """The eager-load shape both single-work-order reads render from (by id, by number)."""
    return db.query(WorkOrder).options(
        joinedload(WorkOrder.part),
        selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.component_part),
        selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.work_center),
        selectinload(WorkOrder.operations).selectinload(WorkOrderOperation.laser_nest).selectinload(LaserNest.document),
    )


def _normalize_work_order_header(work_order: WorkOrder) -> None:
    """Normalize nullable numeric header fields for serialization safety (in memory only)."""
    work_order.quantity_complete = work_order.quantity_complete or 0
    work_order.quantity_scrapped = work_order.quantity_scrapped or 0
    work_order.estimated_hours = work_order.estimated_hours or 0
    work_order.actual_hours = work_order.actual_hours or 0
    work_order.estimated_cost = work_order.estimated_cost or 0
    work_order.actual_cost = work_order.actual_cost or 0


@router.get("/by-number/{wo_number}", response_model=WorkOrderResponse)
def get_work_order_by_number(
    wo_number: str,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get a work order by its number: the same body as ``GET /work-orders/{id}``.

    Computed operation figures (hold context, short-count figures, hours_source and the
    recorded hours), ``job_cost_actuals`` and ``issued_material_cost`` included. A
    soft-deleted work order is 404, as by id. Unlike the read by id it does NOT reconcile
    on read: it writes nothing, so it does not heal a stranded work order.
    """
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    work_order = (
        _work_order_read_query(db)
        .filter(
            WorkOrder.work_order_number == wo_number,
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
        )
        .first()
    )

    if not work_order:
        raise HTTPException(status_code=404, detail="Work order not found")
    _normalize_work_order_header(work_order)
    _enrich_work_order_operations(work_order, db=db, company_id=company_id, viewer=current_user)
    inject_cost_figures(db, company_id=company_id, work_order=work_order)
    work_order.engineering_changes = _engineering_changes_payload(db, company_id, work_order, current_user)
    work_order.batch = batch_status_for_work_order(db, company_id, work_order.id)
    return work_order


LINK_PARENT_AUDIT_UNAVAILABLE_DETAIL = (
    "The audit record for this nest parent link could not be saved; nothing was changed. Retry."
)


@router.post("/{work_order_id}/link-parent", response_model=WorkOrderResponse)
def link_laser_work_order_parent(
    work_order_id: int,
    payload: WorkOrderLinkParentRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Link or unlink a standalone laser nest work order to a parent assembly job.

    ``parent_work_order_id`` null clears the link. The laser job stays part-less.
    A parent that already has a live laser child is 409. Admin / Manager /
    Supervisor. Any API token is 403. Required audit: 503 if it cannot be written.
    """
    from app.services.laser_nest_unit_service import link_standalone_laser_work_order
    from app.services.part_change_service import assert_not_badge_only

    if is_api_token_credential(current_user) or not is_interactive_person(current_user):
        raise HTTPException(status_code=403, detail=API_TOKEN_NEST_PARENT_LINK)
    assert_not_badge_only(current_user)
    work_order = (
        tenant_query(db, WorkOrder, company_id)
        .filter(WorkOrder.id == work_order_id, WorkOrder.is_deleted == False)  # noqa: E712
        .first()
    )
    if work_order is None:
        raise HTTPException(status_code=404, detail="Work order not found")
    old_parent = work_order.parent_work_order_id
    with required_audit(db, LINK_PARENT_AUDIT_UNAVAILABLE_DETAIL):
        link_standalone_laser_work_order(
            db,
            company_id=company_id,
            work_order=work_order,
            parent_work_order_id=payload.parent_work_order_id,
        )
        audit.log_update(
            resource_type="work_order",
            resource_id=work_order.id,
            resource_identifier=work_order.work_order_number,
            old_values={"parent_work_order_id": old_parent},
            new_values={"parent_work_order_id": work_order.parent_work_order_id},
            extra_data={"source": "laser_nest_parent_link"},
        )
        db.commit()
    db.refresh(work_order)
    _normalize_work_order_header(work_order)
    _enrich_work_order_operations(work_order, db=db, company_id=company_id, viewer=current_user)
    return work_order


@router.put("/{work_order_id}", response_model=WorkOrderResponse)
def update_work_order(
    work_order_id: int,
    work_order_in: WorkOrderUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Update a work order. A standing API token may not change quantity_complete, quantity_scrapped
    or scrap_reason (403): a person reports scrap and judges counts. Re-sending the recorded values
    is accepted.

    The token refusals run right after the version check, before any other refusal and any
    write: a scrap rise gets the scrap text (owner decision 2026-11-07 -- a scrap count is
    quality evidence someone has to have seen), and so does a changed ``scrap_reason``; that
    half, and the count-judgment text for any other change to ``quantity_complete`` /
    ``quantity_scrapped``, are this PR's extension of the decision, matching the operation PUT.

    Optimistic locking: the required body ``version`` must equal the work order's
    current version (as returned on every work-order response) or the update is
    rejected with **409 Conflict** ("Work order was modified by someone else.
    Refresh and try again.") before any field is written — re-fetch and retry.
    A successful update increments ``version`` server-side. Also returns **409**
    when moving a terminal WO (COMPLETE/CLOSED/CANCELLED) back to a non-terminal
    status, and when setting ``status`` to COMPLETE/CLOSED from any status other
    than COMPLETE/CLOSED (completion must run its own endpoint's effect chain;
    a CANCELLED work order can never become complete/closed), and when putting a
    **draft** work order on hold (a draft has nothing on the floor to hold -- release
    it first; a hold is lifted with work_orders_resume_work_order).

    This is also the flip verb for ``sequential_operations``. Turning it ON returns
    **409** on a laser nest work order (its nests are a dispatch pool by type, so the
    flag would be inert), and **409** when any operation the sequenced rule would block
    has already been worked -- naming those operations, because every completion verb
    re-checks the gate at action time and they would otherwise become uncompletable.
    Both refusals run before any field is written. On success, operations the parallel
    rule had promoted but the sequenced rule forbids are returned READY -> PENDING, one
    audited status change each; operations anyone has worked are never touched. Turning
    it OFF (fully parallel: any operation, any work center, any order; no earlier
    operation ever blocks, a held one included) needs no repair -- the next reconciling read promotes every
    operation the parallel rule no longer blocks.

    Lowering ``quantity_ordered`` below the good + scrap a whole-order operation has already
    accounted for is refused **409** naming the operation: lower the order only by units no
    operation has started. A standing API token lowering it at all once any operation has
    recorded good, scrap, a start or any labor (``operation_has_recorded_work``) is refused
    **403** (this PR's extension, not the owner's decision); a person may, down to that floor.

    Moving a released / in-progress / on-hold work order to ``status: draft`` takes it off
    the floor: every un-worked READY operation (laser nests included) is returned to
    PENDING, one REQUIRED audited status change each (the resume-to-draft recipe), so a
    draft leaves no cards on the dispatch board or the kiosk. **409** when the job has
    recorded work (good, scrap, a start, labor, or header counts) -- return to draft is
    only for an unstarted job. **503** (nothing changed) when those audit rows cannot
    be written.

    A soft-deleted work order is **404**, like one that does not exist.
    """
    # Invariant 3: a tombstoned work order is not editable through the generic update (restore
    # is its own verb), so it answers the same 404 as an absent or foreign one.
    work_order = (
        db.query(WorkOrder)
        .filter(
            WorkOrder.id == work_order_id,
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if not work_order:
        raise HTTPException(status_code=404, detail="Work order not found")

    # Capture old values for audit
    audit = AuditService(db, current_user, request)
    old_values = {c.key: getattr(work_order, c.key) for c in work_order.__table__.columns}

    update_data = work_order_in.model_dump(exclude_unset=True)

    # Optimistic locking (invariant 4): the client's version must MATCH the row --
    # and must never be written through the setattr loop below, or a stale client
    # could silently overwrite a concurrent edit AND arbitrarily move the
    # version_id_col counter that SQLAlchemy's StaleDataError protection keys on.
    client_version = update_data.pop("version")
    if client_version != work_order.version:
        raise HTTPException(
            status_code=409,
            detail="Work order was modified by someone else. Refresh and try again.",
        )

    # Owner decision 2026-11-07: a standing API token may not declare scrap. The blind
    # setattr below would OVERWRITE the header's quantity_scrapped, so a value above what
    # is recorded is a declaration -- refused before any other check and before any write.
    # Re-sending the recorded value (or omitting it) is not, and a crew-station badge
    # token cannot reach this route.
    if update_data.get("quantity_scrapped") is not None and api_token_declares_scrap(
        current_user, float(update_data["quantity_scrapped"]) - float(work_order.quantity_scrapped or 0)
    ):
        raise HTTPException(status_code=403, detail=API_TOKEN_SCRAP)
    # The setattr would also re-label the header's recorded scrap with no quantity change --
    # the same evidence, so the same refusal. Sending no reason, or the stored one, is no change.
    if "scrap_reason" in update_data and api_token_changes_scrap_reason(
        current_user, (update_data["scrap_reason"], work_order.scrap_reason)
    ):
        raise HTTPException(status_code=403, detail=API_TOKEN_SCRAP)
    # This PR's credential rule (not part of the owner's decision): the header's counts are
    # what the FG receipt and every report read, so hand-editing them -- either direction --
    # is a person's judgment, exactly as on PUT /work-orders/operations/{id}. A scrap rise was
    # refused with the scrap text above; re-sending the recorded values is no change.
    if is_api_token_credential(current_user) and any(
        field in update_data and _differs_from_stored(update_data[field], getattr(work_order, field))
        for field in ("quantity_complete", "quantity_scrapped")
    ):
        raise HTTPException(status_code=403, detail=API_TOKEN_COUNT_JUDGMENT)

    # G6-A: this generic update applies `status` via a blind setattr with no
    # transition validation. Block the one dangerous transition -- resurrecting a
    # terminal WO (CANCELLED/CLOSED/COMPLETE) back to a non-terminal status -- with a
    # 409, consistent with how the release/start endpoints gate transitions. This is
    # intentionally minimal (not a full state machine); it only stops a terminal->
    # non-terminal flip that would reopen a finished/cancelled job.
    new_status = update_data.get("status")
    if new_status is not None and work_order.status in TERMINAL_WO_STATUSES and new_status not in TERMINAL_WO_STATUSES:
        current = work_order.status.value if hasattr(work_order.status, "value") else work_order.status
        target = new_status.value if hasattr(new_status, "value") else new_status
        raise HTTPException(
            status_code=409,
            detail=f"cannot move work order out of terminal status '{current}' to '{target}'",
        )

    # The other dangerous direction: a blind setattr to COMPLETE/CLOSED would mark the
    # job finished while PERMANENTLY bypassing every completion inventory effect (FG
    # receipt, tied-material consumption, backflush, cost rollup) -- every completion
    # verb and the reconcile refuse terminal WOs afterwards, so nothing ever heals it.
    # Completion must go through its own endpoint, which runs the full effect chain.
    # The source-status exemption is deliberately COMPLETE/CLOSED only, NOT all of
    # TERMINAL_WO_STATUSES: COMPLETE -> CLOSED is an archival move between two states
    # whose completion chain already ran (and a resend of the current status is
    # idempotent), but a CANCELLED WO never ran that chain -- so CANCELLED ->
    # COMPLETE/CLOSED is the exact fabricated completion this guard exists to stop,
    # and guard 1 above cannot catch it (the target is terminal too).
    if (
        new_status is not None
        and new_status in (WorkOrderStatus.COMPLETE, WorkOrderStatus.CLOSED)
        and work_order.status not in (WorkOrderStatus.COMPLETE, WorkOrderStatus.CLOSED)
    ):
        target = new_status.value if hasattr(new_status, "value") else new_status
        if work_order.status == WorkOrderStatus.CANCELLED:
            # Pointing at POST /complete would mislead here: the completion endpoint
            # (correctly) refuses terminal WOs, so a cancelled job can NEVER become
            # complete/closed -- it stays cancelled.
            raise HTTPException(
                status_code=409,
                detail=(
                    f"cannot mark a cancelled work order '{target}': its completion effect chain never ran "
                    "and never will. A cancelled work order stays cancelled."
                ),
            )
        raise HTTPException(
            status_code=409,
            detail=(
                f"cannot set status '{target}' through this generic update: completing a work order has "
                "inventory and audit side effects that would be permanently skipped. "
                f"Use POST /work-orders/{work_order.id}/complete instead."
            ),
        )

    # Owner ruling 2026-11-05: a hold stops work on the FLOOR, and a draft has nothing
    # on the floor to stop. Refusing DRAFT -> ON_HOLD here (the only writer of a
    # work-order ON_HOLD) means every hold placed from now on is on released work, so
    # POST /work-orders/{id}/resume never has to guess whether a held job was ever
    # authorized -- and an MCP-imported DRAFT laser job can no longer be laundered
    # into RELEASED through a hold and a resume. Re-sending on_hold on a job already on
    # hold stays a no-op; ON_HOLD -> DRAFT / CANCELLED stay allowed (restrictive moves).
    if new_status == WorkOrderStatus.ON_HOLD and work_order.status == WorkOrderStatus.DRAFT:
        raise HTTPException(status_code=409, detail=MSG_DRAFT_CANNOT_BE_HELD)

    # A finished job's due date is its PROMISE date: OTD scores against
    # `coalesce(must_ship_by, due_date)`, so moving it on a COMPLETE/CLOSED/CANCELLED
    # work order silently rewrites a delivery result that is already recorded -- and
    # the rewrite is indistinguishable, after the fact, from the job having always
    # been due then. Refuse it here rather than in the UI: this used to be hidden on
    # the work-order list and permitted on the detail page and the API, which made the
    # audit trail look like a restriction was holding when two other doors were open.
    #
    # Deliberately NARROW in three ways. It refuses only the `due_date` component, not
    # the whole request -- `notes` / `special_instructions` / `unit_number` stay
    # editable at any status, which is a documented posture (a correction written after
    # the fact is exactly what those fields are for). It refuses only an actual CHANGE,
    # so re-sending the value a terminal WO already has stays idempotent. And it runs
    # before the first setattr, so a refusal leaves the row untouched.
    #
    # The rule is ONE implementation (services/work_order_due_date.py), shared with Hank's
    # change_due_date task. Only the judgment runs here; the setattr loop below still writes
    # the value, exactly once.
    if "due_date" in update_data:
        assert_due_date_change_allowed(work_order, update_data["due_date"])

    # Owner ruling 1 (INT8): lowering the order below what a whole-order stage has already
    # accounted for (good + scrap) would turn that stage's surplus into a short close of
    # everything downstream, after the fact. Judged against the CURRENT order, before the
    # setattr loop writes the new one. Pieces never started are the legitimate case --
    # lowering by those is allowed. Laser nests (planned_runs) are untouched by design.
    old_quantity_ordered = float(work_order.quantity_ordered or 0)
    quantity_ordered_changed = (
        "quantity_ordered" in update_data
        and update_data["quantity_ordered"] is not None
        and abs(float(update_data["quantity_ordered"]) - old_quantity_ordered) > QTY_EPSILON
    )
    if quantity_ordered_changed:
        new_quantity_ordered = float(update_data["quantity_ordered"])
        if new_quantity_ordered < old_quantity_ordered:
            active_ops = active_work_order_operations(work_order)
            ordered_floor, floor_operation = quantity_ordered_floor(work_order, active_ops)
            if floor_operation is not None and new_quantity_ordered < ordered_floor - QTY_EPSILON:
                raise HTTPException(
                    status_code=409,
                    detail=quantity_ordered_floor_message(floor_operation, ordered_floor),
                )
            # This PR's credential rule (not part of the owner's decision): lowering the order
            # once work was recorded against it decides that the missing pieces were never
            # started -- the ruling-1 judgment behind every short close, so a person makes it,
            # not a standing API token. "Recorded" is the one per-operation rule the nest
            # lowering and the nest re-import use (good, scrap, a start, or ANY tenant-scoped
            # TimeEntry -- a clock-in with zero pieces is still work someone did), never an
            # inline twin of it. Pure reads, before the first setattr.
            if is_api_token_credential(current_user) and any(
                operation_has_recorded_work(db, op, company_id) for op in active_ops
            ):
                raise HTTPException(status_code=403, detail=API_TOKEN_COUNT_JUDGMENT)
        else:
            # RAISING it re-targets every whole-order and component stage, so one that already
            # COMPLETED at the old order would become a completed operation that is short.
            completed = completed_chain_operation(work_order, active_work_order_operations(work_order))
            if completed is not None:
                raise HTTPException(
                    status_code=409, detail=quantity_ordered_raise_message(completed, old_quantity_ordered)
                )

    # 081: remember which way sequencing moved BEFORE the setattr loop overwrites it.
    # Only parallel -> sequenced needs repair; the other direction heals itself, because
    # promotion is forward-only and the next reconciling read promotes what is now unblocked.
    sequencing_turned_on = (
        "sequential_operations" in update_data
        and bool(update_data["sequential_operations"])
        and not bool(work_order.sequential_operations)
    )
    sequencing_turned_off = (
        "sequential_operations" in update_data
        and not bool(update_data["sequential_operations"])
        and bool(work_order.sequential_operations)
    )

    # Owner ruling 1: whole-order upstream credit is read at the work order's CURRENT
    # setting, so a flip after a stage was closed short would re-interpret that declaration
    # -- withdraw the credit the later stages closed on (OFF), or credit a declaration the
    # later stages already covered themselves (ON, once one of them completed). Refused
    # before any write; with nothing declared (every flip before this rule) nothing changes.
    if (sequencing_turned_on or sequencing_turned_off) and not is_laser_dispatch_work_order(work_order):
        flip_ops = active_work_order_operations(work_order)
        flip_conflict = sequencing_flip_conflict(work_order, flip_ops, turning_on=sequencing_turned_on)
        if flip_conflict is not None:
            raise HTTPException(
                status_code=409,
                detail=sequencing_flip_blocked_message(*flip_conflict, turning_on=sequencing_turned_on),
            )
        if sequencing_turned_on:
            strand = accounting_change_strands(work_order, flip_ops, main_credit=True)
            if strand is not None:
                raise HTTPException(status_code=409, detail=accounting_strand_message(strand))

    # Likewise remembered before the setattr loop: a non-DRAFT -> DRAFT move takes the job
    # off the floor, so its un-worked READY operations are demoted below. Terminal -> DRAFT
    # was refused above; DRAFT -> DRAFT (a re-send) is not a move and demotes nothing.
    returning_to_draft = new_status == WorkOrderStatus.DRAFT and work_order.status != WorkOrderStatus.DRAFT
    if returning_to_draft and work_order_has_recorded_work(db, work_order, company_id):
        raise HTTPException(status_code=409, detail=MSG_RETURN_TO_DRAFT_WORK_STARTED)

    # Refuse BEFORE the first setattr, so a refused flip leaves the row untouched.
    # Every completion verb re-evaluates the predecessor gate at action time, so an
    # operation being worked ahead of its predecessors would become uncompletable the
    # instant this flag flips -- and nothing would ever heal it. Better to refuse and
    # name the operations than to brick live work on a tablet.
    if sequencing_turned_on:
        # A nest package pools by TYPE -- is_laser_dispatch_work_order short-circuits
        # above this flag at every seam, so accepting True here would persist a claim the
        # work order's own behavior contradicts and put "sequential" on a screen showing
        # every nest at once. Refuse rather than store a lie (the posture
        # POST /work-orders/{id}/operations already takes for laser WOs).
        if is_laser_dispatch_work_order(work_order):
            raise HTTPException(
                status_code=409,
                detail=(
                    "cannot switch a laser nest work order to sequential operations: its nests are a dispatch "
                    "pool and are deliberately startable in any order."
                ),
            )
        stranded = operations_worked_out_of_sequence(db, work_order)
        if stranded:
            names = ", ".join(f"OP{op.sequence} {op.name}" for op in stranded)
            raise HTTPException(
                status_code=409,
                detail=(
                    "cannot switch this work order to sequential operations: work is already under way out of "
                    f"sequence on {names}. Complete those operations (or the earlier ones they run ahead of) "
                    "first, then switch."
                ),
            )

    for field, value in update_data.items():
        setattr(work_order, field, value)

    # Whole-order targets the new-work-order wizard restated as component_quantity move
    # with the order; otherwise they would keep demanding the old count -- after ruling 1 an
    # uncloseable target, since never-started units are never scrap. Each move is audited.
    retargeted_operations = (
        rescale_restated_operation_targets(
            work_order,
            # A SKIPPED step's stored target moves with the order too, so a later restore
            # does not bring back a target the order no longer has.
            active_work_order_operations(work_order, include_skipped=True),
            old_quantity_ordered,
            float(work_order.quantity_ordered),
        )
        if quantity_ordered_changed
        else []
    )

    # Turning sequencing ON must fix THIS work order, not just the next one. Every
    # promotion seam is forward-only, so operations the parallel rule already promoted
    # would otherwise sit READY on the dispatch board and the kiosk under a rule that
    # forbids them. Never touches worked operations -- see the helper's docstring.
    demoted_operations = demote_operations_for_sequencing(db, work_order) if sequencing_turned_on else []
    # Turning sequencing OFF used to wait for the next reconciling read, and the
    # dashboard GET was one of those reads. The dashboard no longer reconciles, so
    # the flip itself re-runs THE promotion rule and the floor sees the newly
    # unblocked READY cards on the next board poll. promote_ready_operations still
    # refuses a DRAFT or terminal work order.
    if sequencing_turned_off:
        flip_operations = (
            db.query(WorkOrderOperation)
            .filter(
                WorkOrderOperation.work_order_id == work_order.id,
                WorkOrderOperation.company_id == company_id,
            )
            .all()
        )
        promote_ready_operations(work_order, flip_operations, db=db, user_id=current_user.id)
    if demoted_operations:
        # Flush the demotions BEFORE the first audit call, and this ordering is load-bearing
        # (invariant 4). WorkOrderOperation maps version_id_col, so a concurrent clock-in or
        # hold on one of these rows makes the UPDATE stale. AuditService.log() flushes the
        # whole session as it opens a begin_nested() savepoint -- in the caller's transaction,
        # before the savepoint exists -- and swallows every exception there but a database
        # (DBAPIError) one. So if the first log_status_change is what flushes them, the
        # StaleDataError is eaten there, the caller's transaction is left needing a rollback,
        # and the terminal flush below raises PendingRollbackError -- which no handler
        # matches, turning the 409 this endpoint promises into an opaque 500. Flushing here
        # raises StaleDataError to the app-wide handler instead, and mints audit rows only
        # for demotions that actually landed.
        db.flush()
    for demoted_op in demoted_operations:
        # Invariant 2: a rule-driven status change still gets an audit row, and this
        # endpoint HAS an actor, so it is attributed rather than left to a read path.
        audit.log_status_change(
            resource_type="work_order_operation",
            resource_id=demoted_op.id,
            resource_identifier=f"{work_order.work_order_number} OP{demoted_op.sequence}",
            old_status=OperationStatus.READY.value,
            new_status=OperationStatus.PENDING.value,
            description=(
                f"Operation returned to pending: work order {work_order.work_order_number} was switched to "
                "sequential operations, and an earlier operation is not complete."
            ),
            extra_data={
                "transition": "sequential_operations_enabled",
                # Every other work_order_operation audit row identifies the operation by
                # operation_number; carry it so a filter on that identifier still finds
                # the demotion beside the operation's completion history.
                "operation_number": demoted_op.operation_number,
                "sequence": demoted_op.sequence,
            },
        )

    if retargeted_operations:
        db.flush()
    for retargeted_op, old_target in retargeted_operations:
        audit.log_update(
            resource_type="work_order_operation",
            resource_id=retargeted_op.id,
            resource_identifier=f"{work_order.work_order_number} OP{retargeted_op.sequence}",
            old_values={"component_quantity": old_target},
            new_values={"component_quantity": float(retargeted_op.component_quantity or 0)},
            description=(
                f"Operation target moved with work order {work_order.work_order_number}'s quantity: "
                f"{old_target:g} -> {float(retargeted_op.component_quantity or 0):g}"
            ),
            extra_data={
                "transition": "work_order_quantity_changed",
                "operation_number": retargeted_op.operation_number,
                "sequence": retargeted_op.sequence,
            },
        )

    # A draft must not leave cards on the dispatch board or the kiosk, and every promotion
    # seam is forward-only (and never promotes a draft), so nothing else would ever take
    # these READY operations back off the floor before Release. The resume-to-DRAFT recipe,
    # exactly: the one demotion core with scope "all_unworked" (laser nests included), flush
    # BEFORE the first audit call (invariant 4 -- WorkOrder and WorkOrderOperation both map
    # version_id_col, so a concurrent clock-in surfaces as the app-wide 409, not a swallowed
    # StaleDataError), then one REQUIRED row per demotion, rolled back with the whole PUT
    # (503) when any row cannot be written. Worked operations are never touched.
    draft_demoted_operations = (
        demote_ready_operations(db, work_order, scope="all_unworked", exempt_laser=False) if returning_to_draft else []
    )
    if draft_demoted_operations:
        db.flush()
        with required_audit(db, MSG_RETURN_TO_DRAFT_AUDIT_UNAVAILABLE):
            log_demotions_required(
                audit,
                draft_demoted_operations,
                reason=f"work order {work_order.work_order_number} was returned to draft.",
                extra={"transition": "work_order_returned_to_draft"},
            )

    _emit_work_order_event(
        db,
        company_id=company_id,
        current_user=current_user,
        work_order=work_order,
        event_type="work_order_updated",
        payload={
            "updated_fields": list(update_data.keys()),
            "operations_returned_to_pending": len(demoted_operations) + len(draft_demoted_operations),
        },
    )

    # Audit log for update. Logged BEFORE the terminal commit so the audit row commits
    # atomically with the change — AuditService.log() only flushes and the request
    # session never commits on teardown.
    db.flush()
    audit.log_update(
        resource_type="work_order",
        resource_id=work_order.id,
        resource_identifier=work_order.work_order_number,
        old_values=old_values,
        new_values=work_order,
    )
    db.commit()
    db.refresh(work_order)

    safe_broadcast(
        broadcast_work_order_update,
        work_order.id,
        {
            "event": "work_order_updated",
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "work_order_updated",
            "work_order_id": work_order.id,
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
        },
        company_id=company_id,
    )

    _scope_operation_nests(work_order.operations, current_user)
    attach_work_order_nest_units(db, company_id, work_order)
    return work_order


@router.put("/{work_order_id}/priority")
def update_work_order_priority(
    work_order_id: int,
    priority_in: WorkOrderPriorityUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Update only work order priority for quick dispatch changes."""
    work_order = (
        db.query(WorkOrder)
        .options(joinedload(WorkOrder.operations))
        .filter(WorkOrder.id == work_order_id, WorkOrder.company_id == company_id)
        .first()
    )
    if not work_order:
        raise HTTPException(status_code=404, detail="Work order not found")

    old_priority = work_order.priority
    reason = (priority_in.reason or "").strip() or None

    with atomic_transaction(db):
        work_order.priority = priority_in.priority
        work_order.updated_at = datetime.utcnow()
        db.flush()

        audit = AuditService(db, current_user, request)
        audit.log_update(
            resource_type="work_order",
            resource_id=work_order.id,
            resource_identifier=work_order.work_order_number,
            old_values={"priority": old_priority},
            new_values={"priority": work_order.priority},
            description=(
                f"Updated work_order priority: {work_order.work_order_number}"
                + (f" (reason: {reason})" if reason else "")
            ),
            extra_data={"priority_reason": reason} if reason else None,
        )
        _emit_work_order_event(
            db,
            company_id=company_id,
            current_user=current_user,
            work_order=work_order,
            event_type="work_order_priority_updated",
            severity="medium" if work_order.priority <= 2 else "info",
            payload={"old_priority": old_priority, "new_priority": work_order.priority, "reason": reason},
        )

    db.refresh(work_order)

    safe_broadcast(
        broadcast_work_order_update,
        work_order.id,
        {
            "event": "work_order_priority_updated",
            "priority": work_order.priority,
            "reason": reason,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "work_order_priority_updated",
            "work_order_id": work_order.id,
            "priority": work_order.priority,
            "reason": reason,
        },
        company_id=company_id,
    )

    work_center_ids = list(
        {
            op.work_center_id
            for op in work_order.operations
            if op.work_center_id and not is_operation_finished(op.status)
        }
    )
    for wc_id in work_center_ids:
        safe_broadcast(
            broadcast_shop_floor_update,
            wc_id,
            {
                "event": "work_order_priority_updated",
                "work_order_id": work_order.id,
                "priority": work_order.priority,
                "reason": reason,
            },
            company_id=company_id,
        )

    return {
        "message": f"Priority updated for {work_order.work_order_number}",
        "work_order_id": work_order.id,
        "priority": work_order.priority,
        "reason": reason,
    }


@router.delete("/{work_order_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_work_order(
    work_order_id: int,
    request: Request,
    hard_delete: bool = Query(False, description="Permanently delete (only for draft/cancelled WOs)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
):
    """
    Soft delete or permanently delete a work order.

    Allowed for admins and managers.

    **Soft delete (default)**: Marks the work order as deleted but preserves data.

    **Hard delete**: Only allowed for draft or cancelled work orders.
    Permanently removes the record and associated operations. Refused **409** when
    inventory-ledger movement is tied to it, or when a work order template was saved
    from it — the template records this job as the one its stored plan was captured
    from (provenance, held by a plain foreign key), so the row has to outlive the template.
    A soft-deleted template still counts: its foreign key is just as real, and only
    Postgres would notice. Also refused **409** when the work
    order has comments (deleted ones included — their notification events still
    reference it), or when the part change log names it (where a change was made or
    verified). Every refusal names a remedy, and all leave soft delete available:
    soft-deleting a work order changes nothing a template produces and keeps its comment
    thread working.
    """
    work_order = db.query(WorkOrder).filter(WorkOrder.id == work_order_id, WorkOrder.company_id == company_id).first()
    if not work_order:
        raise HTTPException(status_code=404, detail="Work order not found")

    audit = AuditService(db, current_user, request)
    wo_number = work_order.work_order_number
    wo_id = work_order.id

    if hard_delete:
        # Only draft or cancelled can be hard deleted
        if work_order.status not in [WorkOrderStatus.DRAFT, WorkOrderStatus.CANCELLED]:
            raise HTTPException(
                status_code=400,
                detail="Only draft or cancelled work orders can be hard deleted. Use soft delete instead.",
            )

        # Material ties FK-reference this WO and its operations, so they must go with it
        # -- but a tie a ledger row points at CANNOT: inventory_transactions.allocation_id
        # has to keep resolving. Ask the LEDGER, not the qty_consumed cache: the cache is
        # documented as non-authoritative (model docstring) and the FK carries no
        # ON DELETE, so any drift between the two would surface as an IntegrityError 500
        # instead of this 409.
        tie_rows = allocations_on_work_order(db, work_order_id=wo_id, company_id=company_id)
        blocked_ids = ledger_backed_allocation_ids(
            db, allocation_ids=[row.id for row in tie_rows], company_id=company_id
        )
        if blocked_ids:
            # Name a remedy that EXISTS. This used to say "Reverse consumption first",
            # and PR 3's RETURN verb is deliberately NOT that remedy: a return APPENDS a
            # compensating row carrying the same ``allocation_id``, so a fully returned
            # tie is still ledger-backed and this guard still fires -- correctly, because
            # the hard delete would remove the tie those rows resolve through. Soft
            # delete is the answer, and it keeps the material history intact.
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Material movement is on the inventory ledger for {len(blocked_ids)} tied "
                    "allocation(s) on this work order, so it cannot be permanently deleted — returning "
                    "the material does not remove that history. Soft delete instead; the work order and "
                    "its material record stay intact."
                ),
            )

        # A saved TEMPLATE names this work order as the job its plan was captured from.
        # Since 2026-11-30 a template stores its own plan and no longer reads this row to
        # produce a job, but the link is kept (and so is this refusal): it is the
        # provenance the catalog discloses, and a pre-136 template not yet backfilled
        # still captures its plan from here. (It does NOT protect a captured nest's
        # drawing: documents are deleted independently of the job, and the build
        # re-checks every captured document_id before it writes -- see
        # work_order_duplicate_service._assert_plan_references_available.)
        #
        # work_order_templates.source_work_order_id is NOT NULL with a plain FK and no ON
        # DELETE, so without this branch the physical delete hits a ForeignKeyViolation
        # on Postgres and surfaces as a 500. Refuse legibly, naming what is in the way,
        # before the first mutation. Soft delete is deliberately unaffected: it changes
        # nothing a template produces.
        #
        # The probe reads TOMBSTONED templates too (``templates_pointing_at_work_order``,
        # not ``live_templates_query``). Postgres does not consult ``is_deleted`` before
        # refusing to drop a referenced row, so a soft-deleted template holds this FK
        # exactly as hard as a live one -- filtering it out would put the 500 back for
        # that population, and the in-memory SQLite the suite runs on could never show
        # it (foreign-key enforcement is off there). Only LIVE templates are NAMED: a
        # tombstone has no name the planner can act on, and "delete those templates
        # first" is not a remedy for one that is already deleted. Soft delete is, and it
        # is always available.
        blocking_templates = (
            templates_pointing_at_work_order(db, wo_id, company_id)
            .order_by(WorkOrderTemplate.name, WorkOrderTemplate.id)
            .all()
        )
        if blocking_templates:
            live_names = [t.name for t in blocking_templates if not t.is_deleted]
            named = f" ({', '.join(repr(name) for name in live_names)})" if live_names else ""
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{len(blocking_templates)} work order template(s) were saved from this work order"
                    f"{named}. A template records the job its plan was captured from, so it cannot be "
                    "permanently deleted. Soft delete instead — a soft-deleted work order changes nothing "
                    "any template produces."
                ),
            )

        # The PART CHANGE LOG names this work order (where a change was made or verified).
        # ``part_change_entries.work_order_id`` / ``verified_work_order_id`` and the immutable
        # ``part_change_events.work_order_id`` are plain FKs with no ON DELETE, so the delete would
        # hit a ForeignKeyViolation on Postgres (a 500). Refuse legibly, before the first mutation.
        change_log_refusal = work_order_reference_refusal(db, company_id, wo_id)
        if change_log_refusal is not None:
            raise HTTPException(status_code=409, detail=change_log_refusal)

        # A batch-release member row names this work order with a plain FK and no
        # ON DELETE. Without this refusal the physical delete is a ForeignKeyViolation
        # 500 on Postgres. Soft delete stays available.
        batch_member = (
            db.query(WorkOrderBatchMember)
            .filter(WorkOrderBatchMember.work_order_id == wo_id, WorkOrderBatchMember.company_id == company_id)
            .first()
        )
        if batch_member is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    "This work order belongs to a batch release, so it cannot be permanently deleted. "
                    "Soft delete instead — the batch group stays intact."
                ),
            )

        # A COMMENT THREAD is on this work order. Comments and watchers name it polymorphically
        # (no foreign key), so a physical delete would orphan them silently -- but every comment's
        # ``comment_added`` / ``comment_mentioned`` OperationalEvent carries
        # ``operational_events.work_order_id``, a plain FK with no ON DELETE, so on Postgres the
        # delete hits a ForeignKeyViolation and surfaces as a 500 (SQLite never enforces it).
        # Refuse legibly, before the first mutation, the way the template guard above does.
        #
        # TOMBSTONED comments count, for the template guard's reason: their events stay, and
        # Postgres does not consult ``is_deleted`` before refusing to drop a referenced row. Only
        # LIVE comments are counted in the message -- a deleted one is not on the thread the
        # planner can see. Soft delete is the remedy and stays available: the thread survives it.
        live_comments, all_comments = comment_counts_for_record(
            db, company_id=company_id, entity_type="work_order", entity_id=wo_id
        )
        if all_comments:
            what = (
                f"{live_comments} comment(s)"
                if live_comments
                else "deleted comments that are kept as records with their notifications"
            )
            raise HTTPException(
                status_code=409,
                detail=(
                    f"This work order has {what}, so it cannot be permanently deleted. Soft delete "
                    "instead — the work order and its comment thread stay intact."
                ),
            )

        # PR 6 (migration 143): a CONFIRMED nest <-> part link on this job's nests is a
        # traceability record, so it goes to the append-only ledger before the job is removed --
        # the ledger names the work order by number, not by FK, so it outlives the row. The live
        # rows go too: the nest itself survives the delete with no operation, and a live
        # (confirmed) link on it would contradict the ``work_order_deleted`` ledger row.
        nest_link_records: list = []
        nest_link_rows_removed = 0
        for job_nest in (
            db.query(LaserNest)
            .join(WorkOrderOperation, LaserNest.work_order_operation_id == WorkOrderOperation.id)
            .filter(
                LaserNest.company_id == company_id,
                WorkOrderOperation.company_id == company_id,
                WorkOrderOperation.work_order_id == wo_id,
            )
            .order_by(LaserNest.id)
            .all()
        ):
            job_records, job_removed = clear_nest_parts(
                db,
                job_nest,
                event=NestPartRecordEvent.WORK_ORDER_DELETED,
                company_id=company_id,
                created_by=current_user.id,
                work_order=work_order,
            )
            nest_link_records.extend(job_records)
            nest_link_rows_removed += job_removed

        for tie in tie_rows:
            audit.log_delete(
                "work_order_material_allocation",
                tie.id,
                f"WO {wo_number} / part {tie.part_id}",
                old_values={"status": tie.status.value, "qty_consumed": tie.qty_consumed},
                description=f"Removed material allocation with hard-deleted work order {wo_number}",
                extra_data={"reason": "work_order_hard_deleted", "work_order_id": wo_id},
            )
            db.delete(tie)

        # Delete operations first
        for op in work_order.operations:
            db.delete(op)

        db.delete(work_order)

        # Audit BEFORE the terminal commit so the audit row commits atomically with the
        # delete — AuditService.log() only flushes and the session never commits on teardown.
        audit.log_delete(
            "work_order",
            wo_id,
            wo_number,
            # PR 6: the nest parts-table rows removed with the job and the confirmed links the
            # ledger recorded for them. Absent when the job carried none.
            extra_data=(
                {
                    "nest_part_rows_removed": nest_link_rows_removed,
                    "nest_part_links_recorded": len(nest_link_records),
                    "nest_part_link_part_ids": sorted({r.part_id for r in nest_link_records if r.part_id is not None}),
                }
                if nest_link_rows_removed
                else None
            ),
        )
        db.commit()
        safe_broadcast(
            broadcast_dashboard_update,
            {
                "event": "work_order_deleted",
                "work_order_id": wo_id,
                "status": "deleted",
            },
            company_id=company_id,
        )
        safe_broadcast(
            broadcast_work_order_update,
            wo_id,
            {
                "event": "work_order_deleted",
                "status": "deleted",
            },
            company_id=company_id,
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    # Soft delete - allowed for any status
    work_order.soft_delete(current_user.id)

    # Close out forward-looking material demand: every OPEN tie is auto-CANCELLED
    # (audited). Consumption already posted STANDS -- the material was physically used
    # and the ledger is the compliance record -- so a consumed tie never refuses the
    # delete, it just stops accruing.
    cancel_open_allocations_for_work_order(db, work_order=work_order, company_id=company_id, audit=audit)

    # Audit BEFORE the terminal commit so the audit row commits atomically with the
    # soft delete — AuditService.log() only flushes and the session never commits on teardown.
    audit.log_delete("work_order", wo_id, wo_number, soft_delete=True)
    db.commit()
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "work_order_deleted",
            "work_order_id": wo_id,
            "status": "deleted",
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_work_order_update,
        wo_id,
        {
            "event": "work_order_deleted",
            "status": "deleted",
        },
        company_id=company_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{work_order_id}/restore",
    response_model=WorkOrderRestoreResponse,
    summary="Restore a soft-deleted work order",
)
def restore_work_order(
    work_order_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
) -> WorkOrderRestoreResponse:
    """Restore a soft-deleted work order.

    Returns an ENVELOPE rather than a bare message: the tie re-open below is allowed to
    leave a tie CANCELLED (its part was reclassified into something the shop PRODUCES
    while the work order was deleted), and a dropped tie with no channel is precisely the
    failure the duplicate path's skip envelope exists to prevent -- the job runs, no
    shortage shows, and stock is never deducted until the count disagrees. ``message`` is
    unchanged and still present, so existing callers are unaffected.
    """
    work_order = db.query(WorkOrder).filter(WorkOrder.id == work_order_id, WorkOrder.company_id == company_id).first()
    if not work_order:
        raise HTTPException(status_code=404, detail="Work order not found")

    if not work_order.is_deleted:
        raise HTTPException(status_code=400, detail="Work order is not deleted")

    audit = AuditService(db, current_user, request)

    work_order.restore()

    # "A restore returns the RECORD, not the permission" (invariant 3): a work
    # order deleted while it sat in the dispatch plan comes back NOT in the plan,
    # so it cannot silently reclaim a position -- or share one with a live job and
    # interleave with it -- that the planner never gave it back. Leaving the plan
    # also clears its operations' within-plan order (Core UPDATE: no version bump,
    # updated_at preserved), exactly as the plan verb does for a work order it
    # drops, so that stale order cannot float its operations up the unplanned tail.
    restored_from_plan_rank = work_order.dispatch_rank
    if restored_from_plan_rank is not None:
        work_order.dispatch_rank = None
        dispatch_service.clear_run_order_for_work_orders(db, company_id, [work_order.id])

    # Symmetry with the soft delete, which auto-CANCELLED every OPEN tie: put back
    # exactly those, so restored work keeps depleting its tied material. Leaving them
    # cancelled means the work order completes and material silently never moves — and
    # once `backflush_components` is exposed, a consumed-then-cancelled operation tie
    # stops suppressing the BOM backflush, double-issuing the same part. Ties cancelled
    # for ANY other reason (a manual untie, a nest re-import) are deliberately left
    # alone; the discriminator is the cancel's own audit reason.
    #
    # One tie it will NOT put back: one whose part is now a MANUFACTURED part or an
    # ASSEMBLY. Re-opening that would re-arm demand that issues finished goods to build
    # the job — the state `material_tie_part_gate` refuses 422 at both tie-write doors —
    # and it is reachable in three supported verbs (delete → reclassify → restore),
    # because the conversion gate counts only OPEN ties and this delete cancelled them.
    # Those skips are reported to the planner and recorded on the audit row below.
    tie_restore = reopen_allocations_cancelled_by_delete(db, work_order=work_order, company_id=company_id, audit=audit)

    # Audit BEFORE the terminal commit so the audit row commits atomically with the
    # restore — AuditService.log() only flushes and the session never commits on teardown.
    db.flush()
    restore_old_values: dict = {"is_deleted": True}
    restore_new_values: dict = {"is_deleted": False}
    if restored_from_plan_rank is not None:
        restore_old_values["dispatch_rank"] = restored_from_plan_rank
        restore_new_values["dispatch_rank"] = None
    audit.log_update(
        "work_order",
        work_order.id,
        work_order.work_order_number,
        old_values=restore_old_values,
        new_values=restore_new_values,
        action="restore",
        # Both lists unconditionally, the duplicate path's convention: an empty
        # `skipped_material_allocations` is a positive statement that nothing was dropped,
        # which is worth more on a tamper-evident chain than an absent key. `model_dump()`
        # rather than hand-built dicts, so the chain and the response can never describe a
        # skip differently. The SKIPS are audited here, on the verb's own row, because
        # nothing changed on the allocation itself and a chain row must describe something
        # that happened (invariant 2); each RE-OPEN wrote its own row already.
        extra_data={
            "reopened_material_allocations": tie_restore.reopened,
            "skipped_material_allocations": [entry.model_dump() for entry in tie_restore.skipped],
        },
    )
    db.commit()

    return WorkOrderRestoreResponse(
        message=f"Work order {work_order.work_order_number} restored",
        skipped_material_allocations=tie_restore.skipped,
    )


@router.post("/{work_order_id}/release", response_model=WorkOrderResponse)
def release_work_order(
    work_order_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Release a work order to production"""
    # Resolve (404), judge (400: not DRAFT / no operation), release, emit, flush and audit:
    # the one release implementation, shared with POST /work-orders/bulk-release.
    work_order = work_order_release_service.release_work_order(
        db,
        work_order_id=work_order_id,
        company_id=company_id,
        current_user=current_user,
        request=request,
    )

    db.commit()

    work_center_ids = list({op.work_center_id for op in work_order.operations if op.work_center_id})
    SchedulingService(db).run_scheduling(
        work_center_ids=work_center_ids or None, horizon_days=90, optimize_setup=False, work_order_ids=[work_order.id]
    )

    db.refresh(work_order)
    safe_broadcast(
        broadcast_work_order_update,
        work_order.id,
        {
            "event": "work_order_released",
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "work_order_released",
            "work_order_id": work_order.id,
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
        },
        company_id=company_id,
    )
    for wc_id in work_center_ids:
        safe_broadcast(
            broadcast_shop_floor_update,
            wc_id,
            {
                "event": "work_order_released",
                "work_order_id": work_order.id,
            },
            company_id=company_id,
        )
    _scope_operation_nests(work_order.operations, current_user)
    attach_work_order_nest_units(db, company_id, work_order)
    return work_order


def _work_order_detail(db: Session, work_order_id: int, company_id: int, viewer: User) -> WorkOrder:
    """The ``GET /work-orders/{id}`` body for a work order this request just wrote (no reconcile-on-read)."""
    work_order = (
        _work_order_read_query(db)
        .filter(
            WorkOrder.id == work_order_id,
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
        )
        .one()
    )
    _normalize_work_order_header(work_order)
    _enrich_work_order_operations(work_order, db=db, company_id=company_id, viewer=viewer)
    inject_cost_figures(db, company_id=company_id, work_order=work_order)
    work_order.engineering_changes = _engineering_changes_payload(db, company_id, work_order, viewer)
    return work_order


def _after_part_change(
    db: Session,
    company_id: int,
    outcomes: List["work_order_part_change_service.PartChangeOutcome"],
    work_center_ids: Set[int],
) -> None:
    """Post-commit side effects: scheduling availability for rebuilt steps, then the broadcasts."""
    if work_center_ids:
        try:
            SchedulingService(db, company_id).update_availability_rates(
                work_center_ids=sorted(work_center_ids), horizon_days=90
            )
        except Exception as exc:  # the change is committed; a scheduling refresh failure is reported, not raised
            db.rollback()
            report_absorbed_exception(
                logger,
                "Part change: post-commit availability refresh failed; the change is committed",
                exc,
                context={"company_id": company_id},
            )
    for outcome in outcomes:
        work_order_id = outcome.work_order.id
        safe_broadcast(
            broadcast_work_order_update,
            work_order_id,
            {"event": "work_order_part_changed"},
            company_id=company_id,
        )
        safe_broadcast(
            broadcast_dashboard_update,
            {"event": "work_order_part_changed", "work_order_id": work_order_id},
            company_id=company_id,
        )


def _rebuilt_work_center_ids(outcomes: Iterable["work_order_part_change_service.PartChangeOutcome"]) -> Set[int]:
    ids: Set[int] = set()
    for outcome in outcomes:
        if outcome.operations_rebuilt:
            for row in (*outcome.operations_before, *outcome.operations_after):
                if row.get("work_center_id"):
                    ids.add(int(row["work_center_id"]))
    return ids


@router.post(
    "/bulk-change-part",
    response_model=WorkOrderBulkChangePartResponse,
    summary="Change the part of several work orders (all-or-nothing, with a dry run)",
)
def bulk_change_work_order_part(
    payload: WorkOrderBulkChangePartRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
) -> Any:
    """Move up to 500 work orders onto another part in one all-or-nothing transaction (Admin/Manager).

    ``work_order_ids`` (1-500; duplicates ignored after the first, request order kept), ``new_part_id``,
    ``reason`` (required, 1-500 characters after trimming), ``rebuild_operations`` (give each job the
    new part's released routing: a draft's old steps are deleted, a released job's are skipped with
    the reason and the new steps appended after them; default false) and ``dry_run``.

    ``dry_run: true`` writes nothing and answers **200** with every work order's eligibility: its
    ``blockers`` (empty when eligible; "Work order not found" for another company's, a deleted or an
    absent id), ``old_part_id`` / ``old_part_number`` (the part it builds before the change, also on a
    committed run) and ``warnings`` (``uom_differs`` / ``customer_differs`` against that job's current
    part, ``operations_from_previous_part`` when its kept steps were planned for the old part). The
    top-level ``warnings`` describe the new part alone (``no_active_bom``).

    ``dry_run: false`` re-judges every work order under row locks and, if ANY is blocked, answers
    **409** with ``detail = {"message": "No work orders were changed: N of M are not eligible",
    "results": [...]}`` and changes nothing. Otherwise every work order changes and commits together
    (one REQUIRED audit row each, carrying the batch id; **503** and nothing saved when one cannot be
    written) and the answer is **200** with ``changed`` true on every row.

    Request-level refusals, in both modes (the dry run included), before anything is changed: **404**
    "Part not found" (another company's, deleted or absent); **409** an inactive part, a part that is
    not manufactured or assembly, ``rebuild_operations`` with nothing to rebuild from (no ACTIVE
    operation on a released routing of the part or a BOM component -- a rebuild never leaves a draft or
    a released job with zero steps), or ``rebuild_operations`` when a step would use a process sheet
    with no released revision; **403** any API token. Eligibility rules: see ``POST /work-orders/{id}/change-part``.

    ``correct_recorded_work: true`` (Admin only) is the record correction for jobs that already
    started: see ``POST /work-orders/{id}/change-part``. It is judged per row in both modes, each
    row's ``warnings`` carrying ``recorded_work_kept`` where work is kept; the batch stays
    all-or-nothing. Refused at request level in both modes: **403** for a Manager ("Only an Admin can
    correct the part number on a work order that already has recorded work."), then **409** with
    ``rebuild_operations``.
    """
    service = work_order_part_change_service
    service.refuse_api_token(current_user)
    service.refuse_record_correction(
        current_user,
        correct_recorded_work=payload.correct_recorded_work,
        rebuild_operations=payload.rebuild_operations,
    )
    new_part = service.resolve_target_part(db, company_id, payload.new_part_id)
    if payload.rebuild_operations:
        service.assert_rebuild_possible(db, company_id, new_part)
    ids = service.dedupe_ids(payload.work_order_ids)

    # A real run locks in ascending work-order id (each: its steps, then the work order), every lock
    # before any judging; the dry run reads without locking. Rows are reported in request order either way.
    loaded = service.load_work_orders_for_judging(db, ids, company_id=company_id, lock=not payload.dry_run)
    # The new part's BOM is the same for every row: walk it ONCE, not once per work order -- and only
    # after every lock is held, so it is no older than what one-at-a-time judging would have read.
    target = service.load_target_bom(db, company_id, new_part)
    top_warnings = service.target_warnings(db, company_id, new_part, target=target)
    judged = service.judge_work_orders(
        db,
        loaded,
        company_id=company_id,
        new_part=new_part,
        rebuild_operations=payload.rebuild_operations,
        target=target,
        record_correction=payload.correct_recorded_work,
    )
    rows = [judged[work_order_id] for work_order_id in ids]

    def result_row(row: "work_order_part_change_service.EligibilityRow", *, changed: bool) -> dict:
        work_order = row.work_order
        return {
            "work_order_id": row.work_order_id,
            "work_order_number": work_order.work_order_number if work_order is not None else None,
            # From the pre-change snapshot: after a committed run work_order.part_id is the NEW part.
            "old_part_id": row.old_part_id,
            "old_part_number": row.old_part.part_number if row.old_part is not None else None,
            "eligible": row.eligible,
            "blockers": list(row.blockers),
            "warnings": list(row.warnings),
            "changed": changed,
        }

    blocked = [row for row in rows if not row.eligible]
    if payload.dry_run:
        results = [result_row(row, changed=False) for row in rows]
        db.rollback()
        return WorkOrderBulkChangePartResponse(
            dry_run=True,
            new_part_id=new_part.id,
            new_part_number=new_part.part_number,
            warnings=[PartChangeWarning(**w) for w in top_warnings],
            results=[WorkOrderBulkChangePartResult(**r) for r in results],
            eligible_count=len(rows) - len(blocked),
            blocked_count=len(blocked),
            changed_count=0,
        )
    if blocked:
        results = [result_row(row, changed=False) for row in rows]
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail={
                "message": f"No work orders were changed: {len(blocked)} of {len(rows)} are not eligible",
                "results": results,
            },
        )

    batch_id = str(uuid.uuid4())
    outcomes = []
    # Read for the whole batch at once, every row already locked (the audit rows' unchanged-link counts).
    linked = service.linked_record_counts_by_work_order(db, company_id, [row.work_order_id for row in rows])
    try:
        with required_audit(db, service.PART_CHANGE_AUDIT_UNAVAILABLE):
            for row in rows:
                assert row.work_order is not None
                outcomes.append(
                    service.apply_part_change(
                        db,
                        row.work_order,
                        new_part,
                        company_id=company_id,
                        rebuild_operations=payload.rebuild_operations,
                        reason=payload.reason,
                        user=current_user,
                        record_correction=payload.correct_recorded_work,
                        target=target,
                        linked_records=linked.get(row.work_order_id),
                    )
                )
            # Every audit row after every mutation: the audit chain lock is global.
            for index, (row, outcome) in enumerate(zip(rows, outcomes)):
                service.audit_part_change(
                    audit,
                    outcome,
                    new_part,
                    reason=payload.reason,
                    warnings=[*top_warnings, *row.warnings],
                    batch={"batch_id": batch_id, "batch_size": len(rows), "batch_index": index},
                )
    except HTTPException:
        # apply_part_change flushes but never rolls back: one refused job undoes the whole batch.
        db.rollback()
        raise
    db.commit()
    results = [result_row(row, changed=True) for row in rows]
    _after_part_change(db, company_id, outcomes, _rebuilt_work_center_ids(outcomes))
    return WorkOrderBulkChangePartResponse(
        dry_run=False,
        new_part_id=new_part.id,
        new_part_number=new_part.part_number,
        warnings=[PartChangeWarning(**w) for w in top_warnings],
        results=[WorkOrderBulkChangePartResult(**r) for r in results],
        eligible_count=len(rows),
        blocked_count=0,
        changed_count=len(rows),
    )


@router.post(
    "/{work_order_id}/change-part",
    response_model=WorkOrderChangePartResponse,
    summary="Change the part a work order builds",
)
def change_work_order_part(
    work_order_id: int,
    payload: WorkOrderChangePartRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
) -> Any:
    """Move one work order onto another part, keeping everything that makes it this job (Admin/Manager).

    For a job built on the wrong part number: the customer, PO, unit number, notes, special
    instructions, due date, priority and serials stay exactly as they are. ``part_id`` changes,
    ``bom_id`` is re-pinned to the new part's active BOM (NULL when it has none) and the steps' stored
    component quantities are re-derived from it. Steps are untouched unless ``rebuild_operations`` is
    true, which copies the new part's released routing (process-sheet snapshots included): on a
    draft the old steps are deleted and replaced; on a released job they are never deleted -- each is
    SKIPPED with the ``reason`` as its skip reason, the new steps are appended after them (sequences
    above the highest old one) and the first become READY through the normal rule. The work order's
    ``version`` moves. One REQUIRED audit row records the old and new part and BOM, the ``reason``,
    the steps before and after, and the counts of other records still linked to the job (**503**,
    nothing saved, when it cannot be written). The stored cost estimate is not re-derived.

    Eligible: draft or released; not a laser nest job and no laser nest child; no recorded work on any
    step (a start, pieces or labor) and none on the job; zero completed / scrapped quantity; nothing on
    the inventory ledger; no live material tie; not named by the part change log; no first article
    inspection, live NCR, live shipment, certificate of conformance, customer complaint or RMA
    replacement naming it; and, when rebuilding a draft, nothing (labor, captured step values,
    receipts, SPC, cost entries, blockers, nests, ties or recorded shop-floor events) referring to the
    steps being deleted, or, when rebuilding a released job, every old step not started (or already
    skipped).

    Refused: **404** "Work order not found" / "Part not found" (another company's, deleted or absent);
    **409** stale ``version`` (the ``PUT /work-orders/{id}`` text), an inactive target part, one that is
    not manufactured or assembly, the part the job already builds, ``rebuild_operations`` with nothing
    to rebuild from (no ACTIVE operation on a released routing of the part or a BOM component, for a
    draft and a released job alike) or with a step whose process sheet has no released revision (both
    judged before anything changes), or an ineligible work order with
    ``detail = {"message": "This work order's part cannot be changed", "blockers": [...]}``; **403**
    any API token.

    **Record correction** (``correct_recorded_work: true``, Admin only): for a job that has already
    started where the floor built the NEW part and only the part number on the record was wrong. A
    draft, released or in-progress job (never on hold or finished) may then change part even with
    recorded work on its steps, labor, completed or scrapped quantity, ledger movement or live
    material ties -- all of it stays exactly as it is, listed in a ``recorded_work_kept`` warning and
    on the audit row (``record_correction: true`` and ``recorded_work``). Component quantities are
    never re-derived on a step with recorded work or a COMPLETE / SKIPPED status. Still refused: no
    part, laser jobs, the same part, a part change log reference, the quality and shipping records
    above, a finished-goods receipt of the current part, any SPC measurement on the job or a step, and
    a step with recorded work that is not finished whose component figures the new part's BOM would
    give differently (the blocker names the steps). Production replay receipts do not block.
    Request-level refusals, before anything else (after the API-token one): **403** for anyone
    but an Admin ("Only an Admin can correct the part number on a work order that already has
    recorded work."), and **409** with ``rebuild_operations`` (a correction never rebuilds steps).
    """
    service = work_order_part_change_service
    service.refuse_api_token(current_user)
    service.refuse_record_correction(
        current_user,
        correct_recorded_work=payload.correct_recorded_work,
        rebuild_operations=payload.rebuild_operations,
    )
    new_part = service.resolve_target_part(db, company_id, payload.new_part_id)
    if payload.rebuild_operations:
        service.assert_rebuild_possible(db, company_id, new_part)

    work_order = service.lock_live_work_order(db, work_order_id, company_id)
    if work_order is None:
        raise HTTPException(status_code=404, detail=service.WORK_ORDER_NOT_FOUND)
    if work_order.part_id is not None and work_order.part_id == new_part.id:
        raise HTTPException(status_code=409, detail=service.SAME_PART)
    if payload.version != work_order.version:
        raise HTTPException(status_code=409, detail=service.WORK_ORDER_VERSION_CONFLICT)
    blockers = service.work_order_blockers(
        db,
        work_order,
        company_id=company_id,
        new_part_id=new_part.id,
        rebuild_operations=payload.rebuild_operations,
        check_same_part=False,
        record_correction=payload.correct_recorded_work,
    )
    if blockers:
        db.rollback()
        raise HTTPException(status_code=409, detail={"message": service.INELIGIBLE_MESSAGE, "blockers": blockers})

    old_part = service.current_part(db, work_order)
    target = service.load_target_bom(db, company_id, new_part)
    warnings = [
        *service.pair_warnings(old_part, new_part),
        *service.operation_warnings(
            db, company_id, work_order, new_part, rebuild_operations=payload.rebuild_operations, target=target
        ),
        *service.target_warnings(db, company_id, new_part, target=target),
    ]
    if payload.correct_recorded_work:
        warnings.extend(service.recorded_work_warnings(service.recorded_work_summary(db, company_id, work_order)))
    try:
        with required_audit(db, service.PART_CHANGE_AUDIT_UNAVAILABLE):
            outcome = service.apply_part_change(
                db,
                work_order,
                new_part,
                company_id=company_id,
                rebuild_operations=payload.rebuild_operations,
                reason=payload.reason,
                user=current_user,
                record_correction=payload.correct_recorded_work,
                target=target,
            )
            service.audit_part_change(audit, outcome, new_part, reason=payload.reason, warnings=warnings)
    except HTTPException:
        # apply_part_change flushes but never rolls back: nothing it flushed may survive a refusal.
        db.rollback()
        raise
    db.commit()
    _after_part_change(db, company_id, [outcome], _rebuilt_work_center_ids([outcome]))

    detail = _work_order_detail(db, work_order_id, company_id, current_user)
    return WorkOrderChangePartResponse(
        work_order=WorkOrderResponse.model_validate(detail),
        old_part_id=outcome.old_part_id,
        old_part_number=outcome.old_part_number or str(outcome.old_part_id),
        new_part_id=new_part.id,
        new_part_number=new_part.part_number,
        old_bom_id=outcome.old_bom_id,
        new_bom_id=outcome.new_bom_id,
        operations_rebuilt=outcome.operations_rebuilt,
        warnings=[PartChangeWarning(**w) for w in warnings],
    )


@router.post("/bulk-release", response_model=WorkOrderBulkReleaseResponse)
def bulk_release_work_orders(
    payload: WorkOrderBulkReleaseRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
) -> WorkOrderBulkReleaseResponse:
    """Release several DRAFT work orders to production at once (Admin/Manager/Supervisor).

    Takes 1-50 work order ids (duplicates ignored after the first) and releases each one
    exactly as ``POST /work-orders/{id}/release`` would -- same rule, same refusal texts,
    same audit row and ``work_order_released`` event per work order -- in ONE transaction,
    each item in its own savepoint. Answers **200** with one result per distinct id,
    in request order: ``released``, or ``error`` with the reason ("Only draft work orders can
    be released", "Work order must have at least one operation", "Work order not found" for
    an id that is another company's, deleted or absent). One item's failure never undoes
    another's release; a failure after the per-item phase (the audit rows or the commit) fails
    the whole request (409 on a lost lock race) and saves nothing. Scheduling runs once over
    every released job after the commit.
    """
    outcome = work_order_release_service.bulk_release_work_orders(
        db,
        work_order_ids=payload.work_order_ids,
        company_id=company_id,
        current_user=current_user,
        request=request,
    )

    # One commit: every released work order, its operations, its events and its audit row.
    db.commit()

    released_ids = outcome.released_work_order_ids
    if released_ids:
        # One scheduling run over the union, tenant-scoped (with no company and no work
        # centers the service would initialize every tenant's work centers). The releases are
        # already committed, so a scheduling failure is reported, not raised: answering 500 here
        # would tell the client nothing was released when every success above is durable.
        try:
            SchedulingService(db, company_id).run_scheduling(
                work_center_ids=outcome.work_center_ids or None,
                horizon_days=90,
                optimize_setup=False,
                work_order_ids=released_ids,
            )
        except Exception as exc:
            db.rollback()
            report_absorbed_exception(
                logger,
                "Bulk release: post-commit scheduling run failed; the releases are committed",
                exc,
                context={"company_id": company_id, "released_work_order_ids": released_ids},
            )

        # Deliberately no is_deleted filter (invariant 3 exception): these are the ids this
        # request just released and committed live; the read only feeds same-tenant broadcasts.
        current_statuses = dict(
            tenant_filter(db.query(WorkOrder.id, WorkOrder.status), WorkOrder, company_id)
            .filter(WorkOrder.id.in_(released_ids))
            .all()
        )
        for released_id in released_ids:
            current_status = current_statuses.get(released_id)
            status_value = current_status.value if hasattr(current_status, "value") else current_status
            safe_broadcast(
                broadcast_work_order_update,
                released_id,
                {"event": "work_order_released", "status": status_value},
                company_id=company_id,
            )
            safe_broadcast(
                broadcast_dashboard_update,
                {"event": "work_order_released", "work_order_id": released_id, "status": status_value},
                company_id=company_id,
            )
        # One shop-floor push per DISTINCT work center, naming every released job there.
        for wc_id in outcome.work_center_ids:
            safe_broadcast(
                broadcast_shop_floor_update,
                wc_id,
                {"event": "work_order_released", "work_order_ids": outcome.work_order_ids_by_work_center[wc_id]},
                company_id=company_id,
            )

    return WorkOrderBulkReleaseResponse(
        results=[WorkOrderBulkReleaseResult(**dataclass_asdict(item)) for item in outcome.results],
        released_count=outcome.released_count,
        error_count=outcome.error_count,
    )


@router.post("/{work_order_id}/start")
def start_work_order(
    work_order_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Start a RELEASED work order (Admin/Manager/Supervisor): sets it IN_PROGRESS.

    Refuses **409** on a draft (release it first: release_work_order) or on-hold
    (work_orders_resume_work_order lifts a hold -- this verb no longer does) work
    order, **400** on any other non-released status, **404** when missing or
    soft-deleted.
    """
    work_order = (
        db.query(WorkOrder)
        .filter(
            WorkOrder.id == work_order_id,
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if not work_order:
        raise HTTPException(status_code=404, detail="Work order not found")

    # Owner ruling 2026-11-05: starting is for RELEASED work only. It used to accept
    # ON_HOLD and silently lift the hold -- open to ANY authenticated user, operators
    # included. A hold is lifted by POST /work-orders/{id}/resume, which records the
    # restore decision on the required audit chain.
    if work_order.status == WorkOrderStatus.DRAFT:
        raise HTTPException(status_code=409, detail=MSG_WORK_ORDER_NOT_RELEASED)
    if work_order.status == WorkOrderStatus.ON_HOLD:
        raise HTTPException(status_code=409, detail=MSG_WORK_ORDER_ON_HOLD)
    if work_order.status != WorkOrderStatus.RELEASED:
        raise HTTPException(status_code=400, detail="Work order must be released to start")

    old_status = work_order.status.value if work_order.status else None
    work_order.status = WorkOrderStatus.IN_PROGRESS
    if not work_order.actual_start:
        work_order.actual_start = datetime.utcnow()

    _emit_work_order_event(
        db,
        company_id=company_id,
        current_user=current_user,
        work_order=work_order,
        event_type="work_order_started",
        payload={"actual_start": to_utc_iso(work_order.actual_start)},
    )

    # Audit the status transition on the tamper-evident chain. Logged BEFORE the
    # terminal commit so the audit row commits atomically with the status change.
    db.flush()
    AuditService(db, current_user, request).log_status_change(
        resource_type="work_order",
        resource_id=work_order.id,
        resource_identifier=work_order.work_order_number,
        old_status=old_status,
        new_status=WorkOrderStatus.IN_PROGRESS.value,
    )
    try:
        db.commit()
    except StaleDataError as exc:
        # A concurrent writer bumped the work order's version between read and commit
        # (version_id_col mismatch). Surface a clean 409, not a 500.
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="This work order was modified concurrently. Refresh and retry.",
        ) from exc
    safe_broadcast(
        broadcast_work_order_update,
        work_order.id,
        {
            "event": "work_order_started",
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "work_order_started",
            "work_order_id": work_order.id,
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
        },
        company_id=company_id,
    )
    return {"message": "Work order started"}


RESUME_AUDIT_UNAVAILABLE_DETAIL = (
    "The audit record for resuming this work order could not be saved; nothing was changed. Retry."
)
RESUME_MESSAGES = {
    WorkOrderStatus.IN_PROGRESS: "Work order resumed — it is back in progress.",
    WorkOrderStatus.RELEASED: "Work order resumed — it is released and back on the floor.",
    WorkOrderStatus.DRAFT: (
        "No release is on record for this work order, so it returned to DRAFT — release it to put it back on "
        "the floor."
    ),
}


@router.post("/{work_order_id}/resume", response_model=WorkOrderResumeResponse)
def resume_work_order(
    work_order_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Resume Work Order: lift a WORK-ORDER hold (Admin/Manager/Supervisor).

    The one door out of a work-order ON_HOLD back to the floor; clock-in and every start
    verb refuse 409 on a held job until it runs. Resuming never RELEASES a job -- Release
    is the authorization step -- so the target comes from the release record:

    * released (``released_at`` / ``released_by`` set) and work already done -> IN_PROGRESS;
    * released, no work yet -> RELEASED;
    * no release on record -> DRAFT, with every un-worked READY operation returned to
      PENDING (one audited status change each); release it with release_work_order.

    Operation-level holds are untouched (lift them with Resume / Clear Hold). Refuses
    **400** when the work order is not on hold, **404** when missing or soft-deleted, and
    **503** (nothing changed) when the required audit record cannot be written. Returns
    ``status``, ``restore_basis`` and ``operations_returned_to_pending``.
    """
    work_order = (
        db.query(WorkOrder)
        .filter(
            WorkOrder.id == work_order_id,
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if not work_order:
        raise HTTPException(status_code=404, detail="Work order not found")
    if work_order.status != WorkOrderStatus.ON_HOLD:
        raise HTTPException(status_code=400, detail="Work order is not on hold")

    outcome = apply_work_order_resume(db, work_order)
    demoted = outcome.demoted_operations

    # Flush the status write and every demotion BEFORE the first audit call (invariant
    # 4): WorkOrder and WorkOrderOperation both map version_id_col, so a concurrent hold
    # / clock-in makes this flush raise StaleDataError to the app-wide 409 handler --
    # rather than being swallowed inside AuditService.log's savepoint and resurfacing as
    # an opaque 500 (the same ordering note as update_work_order's sequencing demotion).
    db.flush()

    # REQUIRED evidence: a resume that cannot be audited does not happen (503, rolled
    # back). The hold itself is still written by PUT's best-effort log_update; a resume
    # decides where a job goes back to, and that decision must be on the chain.
    with required_audit(db, RESUME_AUDIT_UNAVAILABLE_DETAIL):
        audit.log_required(
            action=AuditService.ACTIONS["STATUS_CHANGE"],
            resource_type="work_order",
            resource_id=work_order.id,
            resource_identifier=work_order.work_order_number,
            description=(
                f"Work order {work_order.work_order_number} resumed from hold to '{outcome.status.value}' "
                f"({outcome.restore_basis})"
            ),
            old_values={"status": outcome.previous_status.value},
            new_values={"status": outcome.status.value},
            extra_data={
                "transition": "work_order_hold_cleared",
                "restore_basis": outcome.restore_basis,
                "operations_returned_to_pending": len(demoted),
            },
        )
        log_demotions_required(
            audit,
            demoted,
            reason=(
                f"work order {work_order.work_order_number} was resumed with no release on record and returned "
                "to draft."
            ),
            extra={"transition": "work_order_resumed_to_draft"},
        )

    try:
        db.commit()
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="This work order was modified concurrently. Refresh and retry.",
        ) from exc

    status_value = outcome.status.value
    safe_broadcast(
        broadcast_work_order_update,
        work_order.id,
        {"event": "work_order_resumed", "status": status_value},
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {"event": "work_order_resumed", "work_order_id": work_order.id, "status": status_value},
        company_id=company_id,
    )
    # The work centers come from the operations apply_work_order_resume already read
    # (tenant-scoped, before the commit) -- no second query.
    for wc_id in outcome.work_center_ids:
        safe_broadcast(
            broadcast_shop_floor_update,
            wc_id,
            {"event": "work_order_resumed", "work_order_id": work_order.id},
            company_id=company_id,
        )
    return WorkOrderResumeResponse(
        work_order_id=work_order.id,
        message=RESUME_MESSAGES[outcome.status],
        status=outcome.status,
        restore_basis=outcome.restore_basis,
        operations_returned_to_pending=len(demoted),
    )


@router.get("/{work_order_id}/material-requirements")
def get_material_requirements(
    work_order_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get BOM material requirements for a work order with quantities calculated"""
    # (``BOM`` / ``BOMItem`` are imported at module scope; the local re-import that used to
    # sit here went unused once the BOM lookup moved to ``_get_active_bom``.)
    work_order = db.query(WorkOrder).filter(WorkOrder.id == work_order_id, WorkOrder.company_id == company_id).first()
    if not work_order:
        raise HTTPException(status_code=404, detail="Work order not found")

    # Get BOM for the part, through THE shared lookup: this hand-rolled query filtered
    # neither ``company_id`` (invariant 1 — it could resolve another tenant's BOM for the
    # same part id) nor ``is_deleted`` (invariant 3).
    # The BOM the job was BUILT from (migration 144), not whatever revision is active today.
    bom = bom_for_work_order(db, work_order, company_id)

    if not bom:
        return {
            "work_order_id": work_order_id,
            "work_order_number": work_order.work_order_number,
            "quantity_ordered": float(work_order.quantity_ordered),
            "has_bom": False,
            "materials": [],
        }

    # Get BOM items with component parts. Both predicates are invariant #1: the line query
    # carried no ``company_id``, and the components came off ``joinedload(BOMItem.
    # component_part)`` -- a relationship with no ``company_id`` predicate, which on a
    # mis-parented line rendered ANOTHER COMPANY's part number and name into this response.
    # Resolved TENANT-SCOPED and batched instead; see ``tenant_parts_by_id``.
    items = db.query(BOMItem).filter(BOMItem.bom_id == bom.id, BOMItem.company_id == company_id).all()
    components_by_id = tenant_parts_by_id(db, [item.component_part_id for item in items], company_id)

    materials = []
    for item in items:
        component = components_by_id.get(item.component_part_id)
        if component:
            qty_per_assembly = float(item.quantity)
            qty_required = qty_per_assembly * float(work_order.quantity_ordered)
            scrap_allowance = qty_required * float(item.scrap_factor or 0)
            total_required = qty_required + scrap_allowance

            materials.append(
                {
                    "bom_item_id": item.id,
                    "item_number": item.item_number,
                    "part_id": component.id,
                    "part_number": component.part_number,
                    "part_name": component.name,
                    "part_type": (
                        component.part_type.value if hasattr(component.part_type, 'value') else component.part_type
                    ),
                    "quantity_per_assembly": qty_per_assembly,
                    "quantity_required": round(qty_required, 3),
                    "scrap_factor": float(item.scrap_factor or 0),
                    "scrap_allowance": round(scrap_allowance, 3),
                    "total_required": round(total_required, 3),
                    # The one other place a BOM line's unit falls back to its component
                    # part's. Routed through ``uom_label`` so it agrees with
                    # ``uom_disagrees`` / ``GET /bom/uom-mismatches`` on what a part's unit
                    # IS, and so a part with a NULL ``unit_of_measure`` no longer 500s here
                    # on ``.value`` — the column is nullable and always has been.
                    "unit_of_measure": (
                        item.unit_of_measure or uom_label(component.unit_of_measure) or UnitOfMeasure.EACH.value
                    ),
                    "item_type": item.item_type.value if hasattr(item.item_type, 'value') else item.item_type,
                    "is_optional": item.is_optional,
                    "notes": item.notes,
                }
            )

    return {
        "work_order_id": work_order_id,
        "work_order_number": work_order.work_order_number,
        "quantity_ordered": float(work_order.quantity_ordered),
        "has_bom": True,
        "bom_id": bom.id,
        "bom_revision": bom.revision,
        "materials": sorted(materials, key=lambda x: x["item_number"]),
    }


# S2: cap on the per-step bypass entries stamped onto the force-complete audit row /
# response — the count is always exact; only the itemized list truncates (flagged).
STEPS_BYPASSED_AUDIT_CAP = 50


@router.post("/{work_order_id}/complete")
def complete_work_order(
    work_order_id: int,
    request: Request,
    quantity_complete: float,
    quantity_scrapped: Optional[float] = None,
    scrap_reason: Optional[str] = None,
    scrap_reason_code_id: Optional[int] = None,
    quantity_override_reason: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR, UserRole.QUALITY])
    ),
    company_id: int = Depends(get_current_company_id),
):
    """Manually complete a work order (privileged override), booking quantity_complete as its
    finished count. It may not exceed what the floor recorded without quantity_override_reason
    (409 names the binding operation), and a shortfall below the order must be covered by scrap
    the floor reported or by quantity_scrapped with a reason (409); an API token may not raise
    quantity_scrapped, change the scrap reason, or complete short (403).

    Owner decision 2026-11-07: a standing API token may not declare scrap. ``quantity_scrapped``
    overwrites the header, so a value above its recorded scrap is refused **403** right after the
    number checks -- before the scrap-reason **422**, the scrap-code checks and every quantity
    refusal. Omitting it is not a declaration. Sending it also REPLACES the header's
    ``scrap_reason`` / ``scrap_reason_code_id``, so a token that re-sends the recorded value with a
    different reason or code -- or with none, over a recorded one -- is refused **403** with the
    same text (re-categorizing scrap is the same judgment; this PR's extension of the decision).

    Owner ruling 1 (2026-11-05), enforced at the WORK-ORDER grain: a short is reported as scrap
    with a reason, or the work order stays open. The bounds come from the floor's own evidence
    (``work_order_state_service.work_order_completion_bounds``, fed by one grouped TimeEntry read):
    ``deliverable`` -- the most the recorded good supports at the binding operation (exceeding it
    needs ``quantity_override_reason``, written as REQUIRED audit evidence); ``physical_max`` -- the
    most that can exist once declared shorts are out (400 above it, even with a reason);
    ``floor_loss`` -- units the floor already accounted as lost. ``ordered - quantity_complete``
    must be covered by ``max(floor_loss, work-order scrap)``. The header is SET to
    ``quantity_complete`` -- never ``max()``'d with the pre-loop header, which on a routing whose
    first stage completed at the full order would re-inflate the FG receipt past a declared short.

    DUP-4: this override delegates to the SHARED rollup instead of blindly
    flipping the WO to COMPLETE. It force-completes every still-open operation
    through the shared finalizer -- each gets ``actual_end``/``completed_by``
    stamped, an audit row, and the WO ``actual_start``/qty-sync/scheduling refresh
    -- so it can no longer leave a COMPLETE WO with open operations and unreleased
    capacity. Open operations are closed WITHOUT invented per-operation counts.

    DUP-3 scrap parity (mirrors the op-level fix): ``quantity_scrapped`` is
    optional. When omitted (``None``) the WO's recorded scrap is left untouched so
    a defaulted call cannot ZERO previously-booked WO scrap; only an explicit value
    overwrites it.
    """
    # SFI-1 / LOCK-1: lock the WO row before this privileged manual read-modify
    # so two concurrent completers serialize. Then load+lock its operations so the
    # force-complete below runs against the freshest committed rows. Lock order is
    # WORK ORDER then OPERATIONS here (the manual override is WO-centric and starts
    # from a WO id); operations are locked in a deterministic id order.
    work_order = (
        db.query(WorkOrder)
        .filter(
            WorkOrder.id == work_order_id,
            WorkOrder.company_id == company_id,
            # Parity with every other completion path (invariant 3). Benign today
            # -- a soft delete cancels every open tie, so the consumption engine
            # this handler now drives finds nothing -- but that is a second-order
            # property of a different verb, not a guarantee this query should be
            # leaning on.
            WorkOrder.is_deleted == False,  # noqa: E712
        )
        .with_for_update()
        .first()
    )
    if not work_order:
        raise HTTPException(status_code=404, detail="Work order not found")

    # Idempotency guard (EVT-3 / e3): if this WO is ALREADY terminal (COMPLETE or
    # CLOSED) the completion already happened on a prior call. Re-running the body
    # would re-fire the work_order_completed event, write another COMPLETE/CLOSED
    # status-change audit row on the tamper-evident chain, and re-enqueue the outbound
    # completion signal -- a spurious duplicate per re-invoke. Return the existing
    # terminal state as a clean no-op so the signal/audit/event fire ONCE per real
    # transition. (A WO is only driven terminal AFTER every open op is force-completed
    # via the finalizer, so an already-terminal WO has no open ops to force-complete --
    # the "force-complete remaining open ops" path runs on a still-open WO below.)
    if work_order.status in (WorkOrderStatus.COMPLETE, WorkOrderStatus.CLOSED):
        return {
            "message": "Work order already completed",
            "already_completed": True,
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
            "quality_exceptions": [],
        }

    # G6-A: a CANCELLED WO is terminal and must NOT be silently completed. Unlike the
    # COMPLETE/CLOSED no-op above (the completion already happened), a CANCELLED WO was
    # deliberately taken out of production -- driving it to COMPLETE here would
    # resurrect a cancelled job, re-fire FG receipt/backflush/cost rollup, and write a
    # COMPLETE row onto the tamper-evident audit chain. Refuse with a 409 state conflict.
    if work_order.status == WorkOrderStatus.CANCELLED:
        raise HTTPException(status_code=409, detail="cannot complete a cancelled work order")

    # Bound the manager-supplied quantities (DUP-4): non-negative and not above the
    # quantity ordered. quantity_ordered is the natural cap for a finished WO.
    # quantity_complete is required; quantity_scrapped is optional (DUP-3) and only
    # bounded when explicitly provided.
    # Reject non-finite quantities (NaN/Inf) up front: a plain float query param accepts
    # "nan"/"inf", and NaN slips past every `> 0`/`< 0` guard below (including the scrap-
    # reason guard), which would persist a reasonless NaN scrap on Postgres (compliance
    # auditor). Mirrors the shop-floor /production isnan/isinf guard.
    if (quantity_complete is not None and not math.isfinite(quantity_complete)) or (
        quantity_scrapped is not None and not math.isfinite(quantity_scrapped)
    ):
        raise HTTPException(status_code=400, detail="Quantity must be a valid number")
    ordered_qty = float(work_order.quantity_ordered or 0)
    if quantity_complete is None or quantity_complete < 0:
        raise HTTPException(status_code=400, detail="quantity_complete cannot be negative")
    if quantity_scrapped is not None and quantity_scrapped < 0:
        raise HTTPException(status_code=400, detail="quantity_scrapped cannot be negative")
    # Owner decision 2026-11-07: a standing API token may not declare scrap. quantity_scrapped
    # here OVERWRITES the header, so what it would declare is the rise over the header's
    # recorded scrap -- refused before the reason is asked for and before every quantity
    # refusal below. Omitted, or a value at or below what is recorded, is not a declaration
    # (the token's full-count close still works; the short-close rule below still applies).
    if quantity_scrapped is not None and api_token_declares_scrap(
        current_user, float(quantity_scrapped) - float(work_order.quantity_scrapped or 0)
    ):
        raise HTTPException(status_code=403, detail=API_TOKEN_SCRAP)
    # An explicit quantity_scrapped also REPLACES the header's scrap_reason and code with what
    # this call sends (None when it sends none), so re-sending the recorded scrap is a re-label
    # -- or an erasure -- of the reason a person recorded: refused the same way. Omitting
    # quantity_scrapped writes neither, and sending the stored reason and code is no change.
    if quantity_scrapped is not None and api_token_changes_scrap_reason(
        current_user,
        (scrap_reason, work_order.scrap_reason),
        (scrap_reason_code_id, work_order.scrap_reason_code_id),
    ):
        raise HTTPException(status_code=403, detail=API_TOKEN_SCRAP)
    # AS9100D defect-traceability invariant (same rule as ClockOut/ProductionReportRequest):
    # any positive scrap MUST carry a reason. Lean Phase 1: EITHER a structured
    # scrap_reason_code_id OR non-blank free text satisfies the rule (code preferred;
    # text-only clients keep working). Query-param path, so the guard lives in the
    # handler (no Pydantic body validator). 422 matches the scrap-reason enforcement
    # semantics established this session; blank/whitespace counts as missing.
    has_scrap_reason = bool(scrap_reason and scrap_reason.strip()) or scrap_reason_code_id is not None
    if quantity_scrapped is not None and quantity_scrapped > 0 and not has_scrap_reason:
        raise HTTPException(
            status_code=422,
            detail="scrap_reason or scrap_reason_code_id is required when quantity_scrapped is greater than 0",
        )
    # Lean Phase 1: resolve+validate the structured code BEFORE any mutation
    # (404 unknown/cross-tenant, 422 inactive). None passes through untouched.
    scrap_code = resolve_scrap_reason_code_or_http(db, company_id, scrap_reason_code_id)
    if ordered_qty > 0 and quantity_complete > ordered_qty:
        raise HTTPException(
            status_code=400,
            detail=f"quantity_complete ({quantity_complete}) cannot exceed quantity ordered ({ordered_qty})",
        )

    operations = (
        db.query(WorkOrderOperation)
        .options(selectinload(WorkOrderOperation.laser_nest))
        .filter(WorkOrderOperation.work_order_id == work_order.id, WorkOrderOperation.company_id == company_id)
        .order_by(WorkOrderOperation.id)
        .with_for_update()
        .all()
    )
    work_order.operations = operations
    # Keep cancelled-nest history attached, but do not force-complete its held
    # operation or treat it as a live hold that prevents closing this order.
    operations = active_work_order_operations(work_order)
    if is_laser_dispatch_work_order(work_order) and not operations:
        raise HTTPException(status_code=409, detail="Cannot complete a laser work order with no active nests")

    # QG-5 / BLK-1 consistency: this privileged override force-completes every open
    # op, but it must NOT silently lift a quality/material hold -- that contradicts
    # the ON_HOLD refusal the op-complete endpoints now enforce. Refuse (409) up
    # front, before mutating anything, if any open op is ON_HOLD. (Batch 4 adds an
    # audited QUALITY-role override for clearing a hold during completion.)
    held = next(
        (op for op in operations if op.status == OperationStatus.ON_HOLD),
        None,
    )
    if held is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"cannot complete work order: operation {held.operation_number or held.sequence} "
                "is on hold; resolve the hold first"
            ),
        )

    # Owner ruling 1 at the WORK-ORDER grain (INT1), before the steps-bypass read and any
    # mutation. ONE grouped, tenant-scoped TimeEntry read feeds the shared bounds -- the
    # same figures the work-order read model shows as quantity_deliverable /
    # quantity_accounted_loss, so the screen and the verb cannot disagree.
    completion_bounds = work_order_completion_bounds_from_evidence(
        work_order,
        operations,
        operation_labor_evidence(db, company_id, [op.id for op in operations]),
    )
    requested_complete = float(quantity_complete)
    override_reason = (quantity_override_reason or "").strip() or None
    asserted_above_recorded = requested_complete > completion_bounds.deliverable + QTY_EPSILON
    binding_operation = next(
        (op for op in operations if op.id == completion_bounds.binding_operation_id),
        None,
    )
    completing_short = ordered_qty > 0 and requested_complete < ordered_qty - QTY_EPSILON
    # The credential rule, FIRST among the quantity refusals so a standing API token is
    # never told to add an override reason only to be refused for it next: completing short
    # (the owner decision of 2026-11-07, its close half) and booking more than the floor
    # recorded (this PR's extension of it) are both judgments a named person makes (a
    # crew-station badge token is a person and passes).
    if is_api_token_credential(current_user) and (completing_short or asserted_above_recorded):
        raise HTTPException(
            status_code=403,
            detail=API_TOKEN_SHORT_CLOSE if completing_short else API_TOKEN_COUNT_JUDGMENT,
        )
    if asserted_above_recorded and override_reason is None:
        raise HTTPException(
            status_code=409,
            detail=force_complete_exceeds_recorded_message(
                requested_complete, completion_bounds.deliverable, binding_operation
            ),
        )
    if asserted_above_recorded and requested_complete > completion_bounds.physical_max + QTY_EPSILON:
        raise HTTPException(
            status_code=400,
            detail=force_complete_exceeds_physical_message(
                requested_complete,
                completion_bounds.physical_max,
                max(0.0, ordered_qty - completion_bounds.physical_max),
            ),
        )
    # What the floor already reported LOST (declared shorts, scrap covering a shortfall) can
    # never also be finished: quantity + that loss may not exceed the order, reason or not.
    if ordered_qty > 0 and requested_complete + completion_bounds.hard_loss > ordered_qty + QTY_EPSILON:
        raise HTTPException(
            status_code=400,
            detail=force_complete_exceeds_physical_message(
                requested_complete,
                max(0.0, ordered_qty - completion_bounds.hard_loss),
                completion_bounds.hard_loss,
            ),
        )
    effective_scrap_claim = (
        float(quantity_scrapped) if quantity_scrapped is not None else float(work_order.quantity_scrapped or 0)
    )
    covered_loss = max(completion_bounds.floor_loss, effective_scrap_claim)
    unaccounted_short = ordered_qty - requested_complete - covered_loss
    if ordered_qty > 0 and unaccounted_short > QTY_EPSILON:
        raise HTTPException(
            status_code=409,
            detail=force_complete_unaccounted_message(unaccounted_short, ordered_qty, requested_complete, covered_loss),
        )

    # S2 (settled, user decision): this privileged override stays UNGATED by the
    # process-sheet steps gate — it is an audited EVIDENCE-OVERRIDE. Make the bypass
    # deliberate and visible, never silent: BEFORE mutating, compute the required
    # step records the force-complete is about to bypass (still-open operations
    # only — already-COMPLETE ops passed their own gate at their own completion)
    # and stamp them on the force-complete audit row + the response below.
    steps_bypassed_all: list[dict] = []
    for operation in operations:
        # Finished = COMPLETE or SKIPPED: a skipped step is never force-completed (``operations``
        # is the active set, which already leaves skipped steps out; this keeps it explicit).
        if is_operation_finished(operation.status):
            continue
        # ONE vocabulary per collection: the fallback yields the bare sequence, exactly like
        # the ON_HOLD refusal above -- never a display label. These entries are stamped on the
        # force-complete AUDIT row (permanent, on the tamper-evident chain), so a mix of "10"
        # and "Op 10" inside one steps_bypassed list would be un-fixable after the fact.
        op_identifier = str(operation.operation_number or operation.sequence)
        for item in process_sheet_service.missing_required_steps(db, company_id, operation, work_order):
            steps_bypassed_all.append({"operation": op_identifier, **item})
    steps_bypassed_count = len(steps_bypassed_all)
    steps_bypassed_truncated = steps_bypassed_count > STEPS_BYPASSED_AUDIT_CAP
    steps_bypassed_entries = steps_bypassed_all[:STEPS_BYPASSED_AUDIT_CAP]

    old_status = work_order.status.value if work_order.status else None
    old_quantity_complete = float(work_order.quantity_complete or 0)
    old_quantity_scrapped = float(work_order.quantity_scrapped or 0)
    old_scrap_reason = work_order.scrap_reason
    old_scrap_reason_code_id = work_order.scrap_reason_code_id

    db.flush()
    audit = AuditService(db, current_user, request)

    # Force-complete each still-open operation through the shared path so each is
    # stamped + audited and the route is genuinely closed (no COMPLETE WO over open
    # ops). The last force-complete drives the WO to COMPLETE via the finalizer.
    now = datetime.utcnow()
    affected_work_centers: set[int] = set()
    # PERF-5: tracks whether the scheduling refresh ran (it runs with commit=False,
    # so the WC cache must be invalidated by us after the terminal commit succeeds).
    work_centers_refreshed = False
    for operation in operations:
        # Finished = COMPLETE or SKIPPED: a skipped step is never force-completed (``operations``
        # is the active set, which already leaves skipped steps out; this keeps it explicit).
        if is_operation_finished(operation.status):
            continue
        op_old_status = operation.status.value if operation.status else None
        if not operation.actual_start:
            operation.actual_start = now
            operation.started_by = operation.started_by or current_user.id
        operation.status = OperationStatus.COMPLETE
        operation.actual_end = now
        operation.completed_by = current_user.id
        operation.updated_at = now
        sync_laser_nest_from_operation(operation)
        affected_work_centers |= finalize_operation_completion(db, work_order, operation)

        # Material consumption (incremental), for symmetry with the three other
        # operation-completion paths. Consumes only what the operation RECORDED (good +
        # scrap) -- force-complete never writes ``operation.quantity_complete`` and never
        # stamps ``quantity_short_declared`` (the work order goes terminal, so nothing
        # downstream reads a declaration), so an unreported operation's sum-delta is
        # non-positive and posts nothing. Deliberately NOT "fixed" here -- whether a
        # privileged force-complete should book produced quantity per operation is a
        # separate product decision, and inventing one would silently deplete material for
        # runs nobody reported. The work-order bounds above are where ruling 1 is enforced.
        # The tie still flushes through the whole-WO reconcile in
        # apply_completion_inventory_effects below if the operation does carry produced
        # quantity from an earlier partial report.
        #
        # The flush keeps an autoflush StaleDataError out of the engine's per-allocation
        # savepoint (where it would degrade into an ALLOCATION_CONSUMPTION_FAILED audit
        # row instead of a 409); see the shop-floor twins.
        db.flush()
        apply_operation_completion_inventory_effects(
            db, work_order, operation, user_id=current_user.id, company_id=company_id, audit=audit
        )
        audit.log_status_change(
            resource_type="work_order_operation",
            resource_id=operation.id,
            resource_identifier=operation.operation_number,
            old_status=op_old_status,
            new_status=OperationStatus.COMPLETE.value,
            description=(
                f"Force-completed operation {operation.operation_number} via manual "
                f"completion of WO {work_order.work_order_number}"
            ),
        )
        # EVT-2: each force-completed operation gets an operation_completed event,
        # uniform with the op-level completion paths.
        emit_operation_completed_event(
            db,
            company_id=company_id,
            work_order=work_order,
            operation=operation,
            user_id=current_user.id,
            source_module="work_orders",
        )

    # Ensure the WO is COMPLETE even when it had no operations to force-complete
    # (the finalizer only runs per-operation). actual_start is stamped before the
    # COMPLETE flip to avoid an actual_end-without-actual_start row (DUP-2).
    if work_order.status not in (WorkOrderStatus.COMPLETE, WorkOrderStatus.CLOSED):
        if not work_order.actual_start:
            work_order.actual_start = now
        work_order.status = WorkOrderStatus.COMPLETE
        work_order.current_operation_id = None
    if not work_order.actual_end:
        work_order.actual_end = now

    # The finished quantity is the DECLARED one, SET for every work-order type (INT1). It
    # used to be max()'d with the header the loop above computed -- which on any routing
    # whose first stage had completed at the full order re-inflated the header, the FG
    # receipt and the backflush basis past a short the floor declared. The bounds above are
    # what keep this honest: it can never exceed what the floor recorded without a stated,
    # audited override, and a shortfall below the order is covered by reported scrap.
    work_order.quantity_complete = requested_complete
    # DUP-3: only overwrite recorded WO scrap when an explicit value was supplied;
    # a defaulted (omitted) call must not zero previously-booked scrap. The
    # scrap-reason guard above (422) has already ensured a positive scrap carries a
    # non-blank reason, so persist it alongside the quantity.
    if quantity_scrapped is not None:
        work_order.quantity_scrapped = quantity_scrapped
        work_order.scrap_reason = scrap_reason
        # Lean Phase 1: the structured code rides the same explicit-scrap-write
        # semantics -- an explicit scrap write replaces the categorization wholly.
        work_order.scrap_reason_code_id = scrap_code.id if scrap_code else None
    work_order.updated_at = now
    # The effective scrap actually persisted (the existing value when omitted), used
    # in the event + audit payloads so they reflect what was stored, not the raw arg.
    effective_quantity_scrapped = float(work_order.quantity_scrapped or 0)

    # Release capacity for every affected work center (DUP-4: this override used to
    # emit no scheduling refresh, stranding capacity for the still-open operations).
    if affected_work_centers:
        # PERF-5: commit=False joins this scheduling refresh into the handler's single
        # unit of work, so the WO/op state change is committed atomically with the
        # audit rows / FG receipt / cost rollup written below (the old default
        # commit=True committed the state change mid-handler -- a crash before the
        # terminal commit left a completed WO with no audit/inventory/cost).
        # commit=False skips the in-service WC cache invalidation, so we do it
        # ourselves after the terminal commit succeeds.
        SchedulingService(db, company_id).update_availability_rates(
            work_center_ids=[wc_id for wc_id in affected_work_centers if wc_id],
            horizon_days=90,
            commit=False,
        )
        work_centers_refreshed = True

    _emit_work_order_event(
        db,
        company_id=company_id,
        current_user=current_user,
        work_order=work_order,
        event_type="work_order_completed",
        payload={"quantity_complete": work_order.quantity_complete, "quantity_scrapped": effective_quantity_scrapped},
    )

    # Batch 6 / rank 9 (INV-1/INV-2/INV-3/TRACE-2/TRACE-3): this privileged override
    # drives the WO to COMPLETE, so it too must receive the finished good (always,
    # lot-only, idempotent) and backflush components (only if part.backflush_components).
    # Atomic with the manual completion below; a backflush shortage never fails it.
    apply_completion_inventory_effects(db, work_order, user_id=current_user.id, company_id=company_id, audit=audit)
    # Batch 7 / rank 10 (COST-1/COST-2/COST-4/COST-5): OPT-IN labor hour + actual-cost +
    # JobCost rollup for this privileged manual completion. No-op + pre-Batch-7 behavior
    # when the flag is OFF; atomic with the manual completion when ON.
    apply_completion_cost_rollup(db, work_order, company_id=company_id, user_id=current_user.id, audit=audit)

    # Audit this privileged manual completion (status change + the quantities it set)
    # on the tamper-evident chain. Logged BEFORE the terminal commit so the audit rows
    # commit atomically with the status change.
    db.flush()
    audit.log_status_change(
        resource_type="work_order",
        resource_id=work_order.id,
        resource_identifier=work_order.work_order_number,
        old_status=old_status,
        new_status=WorkOrderStatus.COMPLETE.value,
        description=f"Manually completed work order {work_order.work_order_number}",
        # S2: the evidence-override trail — which required process-sheet step records
        # this force-complete bypassed (count is exact; the itemized list is capped).
        extra_data={
            "steps_bypassed_count": steps_bypassed_count,
            "steps_bypassed": steps_bypassed_entries,
            "steps_bypassed_truncated": steps_bypassed_truncated,
        },
    )
    quantity_old_values = {
        "quantity_complete": old_quantity_complete,
        "quantity_scrapped": old_quantity_scrapped,
        "scrap_reason": old_scrap_reason,
        "scrap_reason_code_id": old_scrap_reason_code_id,
    }
    quantity_new_values = {
        "quantity_complete": work_order.quantity_complete,
        "quantity_scrapped": effective_quantity_scrapped,
        "scrap_reason": work_order.scrap_reason,
        "scrap_reason_code_id": work_order.scrap_reason_code_id,
    }
    # The evidence the quantity was decided on, on the same row (owner ruling 1).
    bounds_extra = {
        "deliverable": completion_bounds.deliverable,
        "physical_max": completion_bounds.physical_max,
        "floor_loss": completion_bounds.floor_loss,
        "binding_operation_id": completion_bounds.binding_operation_id,
        "binding_operation": (
            str(binding_operation.operation_number or binding_operation.sequence)
            if binding_operation is not None
            else None
        ),
        "override_reason": override_reason if asserted_above_recorded else None,
        "asserted_above_recorded": asserted_above_recorded,
    }
    quantity_description = f"Recorded completion quantities for work order {work_order.work_order_number}"
    if completing_short or asserted_above_recorded:
        # REQUIRED evidence (invariant 2, fail-closed): a work order completed short, or
        # above what the floor recorded, must not land without its quantity row -- the whole
        # unit rolls back and the caller gets a 503.
        with required_audit(db, COMPLETION_AUDIT_UNAVAILABLE):
            audit.log_required(
                action=audit.ACTIONS["UPDATE"],
                resource_type="work_order",
                resource_id=work_order.id,
                resource_identifier=work_order.work_order_number,
                description=quantity_description,
                old_values=quantity_old_values,
                new_values=quantity_new_values,
                extra_data={
                    "changes": {
                        key: {"old": quantity_old_values[key], "new": quantity_new_values[key]}
                        for key in quantity_new_values
                        if quantity_old_values[key] != quantity_new_values[key]
                    },
                    **bounds_extra,
                },
            )
    else:
        audit.log_update(
            resource_type="work_order",
            resource_id=work_order.id,
            resource_identifier=work_order.work_order_number,
            old_values=quantity_old_values,
            new_values=quantity_new_values,
            description=quantity_description,
            extra_data=bounds_extra,
        )

    # Batch 4 / rank 7 (QG-1/3, BLK-2): warn-and-record for the privileged manual
    # completion. This force-completes EVERY open operation, so gather the gates at
    # the WO grain (NCR / FAI / open-blocker -- evaluated once with operation=None)
    # PLUS one inspection_incomplete per operation that still requires inspection.
    # Each unsatisfied gate gets a tamper-evident audit row + warning event that
    # commit atomically below. Warn-only: completion already succeeded above.
    quality_exceptions: list[QualityException] = list(
        evaluate_completion_quality_exceptions(db, work_order, None, company_id)
    )
    for operation in operations:
        inspection_exc = evaluate_inspection_exception(operation)
        if inspection_exc is not None:
            quality_exceptions.append(inspection_exc)
    if quality_exceptions:
        record_completion_quality_exceptions(
            db,
            company_id=company_id,
            work_order=work_order,
            operation=None,
            exceptions=quality_exceptions,
            audit=audit,
            user=current_user,
            source="complete_work_order",
        )
    # Batch 7 data-quality signal (no_labor_recorded): the manual override force-completes
    # EVERY open operation, so a zero-labor op is especially likely here. Flag it on the
    # SAME quality_exceptions channel (its own audit row + warning event). Fires
    # REGARDLESS of the cost-rollup flag; warn-only, never blocks.
    quality_exceptions = quality_exceptions + evaluate_and_record_labor_data_quality(
        db,
        company_id=company_id,
        work_order=work_order,
        audit=audit,
        user=current_user,
        source="complete_work_order",
    )

    try:
        db.commit()
    except StaleDataError as exc:
        # A concurrent completer committed a newer version of this WO/op between our
        # locked read and this commit (version_id_col mismatch).
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="This work order was modified concurrently. Refresh and retry the completion.",
        ) from exc

    # PERF-5: the scheduling refresh ran with commit=False (joined to this handler's
    # unit of work), so it skipped the in-service WC cache invalidation -- do it here,
    # after the terminal commit succeeded, so the cache reflects the freed capacity.
    if work_centers_refreshed:
        invalidate_work_centers_cache()

    # EVT-3: enqueue the tenant-scoped notification + webhook dispatch in the ARQ
    # worker. After commit + best-effort so it can never fail the completion.
    enqueue_work_order_completion_signals(work_order_id=work_order.id, company_id=company_id, status="COMPLETE")

    safe_broadcast(
        broadcast_work_order_update,
        work_order.id,
        {
            "event": "work_order_completed",
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "work_order_completed",
            "work_order_id": work_order.id,
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
        },
        company_id=company_id,
    )
    return {
        "message": "Work order completed",
        # Warn-and-record (Batch 4 / rank 7): unsatisfied quality gates at completion.
        "quality_exceptions": [exc.as_dict() for exc in quality_exceptions],
        # S2: evidence-override summary — the required process-sheet step records this
        # force-complete bypassed, so the office UI can say "completed with N step
        # records bypassed". Backward-compatible: null when nothing was bypassed.
        "steps_bypassed": (
            {
                "count": steps_bypassed_count,
                "steps": steps_bypassed_entries,
                "truncated": steps_bypassed_truncated,
            }
            if steps_bypassed_count
            else None
        ),
    }


# Operation endpoints
@router.post("/{work_order_id}/operations", response_model=WorkOrderOperationResponse)
def add_operation(
    work_order_id: int,
    operation_in: WorkOrderOperationAddRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Add one step to a work order's routing.

    On a DRAFT work order this is how the plan is built (``change_reason`` optional). Once the
    work order has been released (owner decision 2026-11-25) it is a routing change:
    ``change_reason`` is required (**422** without it) and written to the REQUIRED audit row
    (**503**, nothing saved, when it cannot be), a standing API token is refused **403**, and the
    new step's ``sequence`` may not collide with a step that is not skipped (**409**), nor sit in
    front of a step that already has recorded work under the work order's own predecessor rule
    (**409** -- on a sequenced routing any lower sequence; never on a work order with sequential
    operations OFF, where nothing blocks), nor strand a short-count close (**409**). Un-worked READY steps the
    new one now blocks go back to PENDING (audited); the new step itself becomes READY when its
    predecessors are finished. **404** for a missing or deleted work order or another company's
    work center; **409** for a complete / closed / cancelled work order; **400** for a laser
    nest work order (add a nest instead). **404** also for a ``component_part_id`` that is not one
    of this company's live parts.
    """
    # Row-locked: every routing change on one work order serializes, operation rows first and then
    # the work order row (routing_change_service.lock_work_order).
    work_order = routing_change_service.lock_work_order(db, work_order_id, company_id)
    if not work_order or work_order.is_deleted:
        raise HTTPException(status_code=404, detail="Work order not found")

    # Laser nest WOs are DISPATCH POOLS whose every op is a nest, exempt from
    # predecessor gating and promoted all-at-once. A free-form op added here
    # would inherit that exemption/promotion without being nest-backed --
    # keep laser WOs managed exclusively by the nest import / manual-nest paths.
    if work_order.work_order_type == WorkOrderType.LASER_CUTTING.value:
        raise HTTPException(
            status_code=400,
            detail="Laser nest work orders manage operations through the nest package import "
            "and manual nest entry; add a nest instead of a free-form operation.",
        )

    # Tenancy: the work center is caller-supplied, so it must be proven to belong
    # to the active company before it is written onto the row.
    _assert_work_center_in_company(db, operation_in.work_center_id, company_id)
    # The component part is caller-supplied too: a foreign (or deleted) part id must never be
    # written onto this company's routing. 404, like the work center: indistinguishable from none.
    if operation_in.component_part_id is not None:
        component = tenant_parts_by_id(db, [operation_in.component_part_id], company_id).get(
            operation_in.component_part_id
        )
        if component is None or component.is_deleted:
            raise HTTPException(status_code=404, detail="Component part not found")

    audit = AuditService(db, current_user, request)
    values = operation_in.model_dump(exclude={"change_reason"})
    with required_audit(db, routing_change_service.ROUTING_AUDIT_UNAVAILABLE):
        outcome = routing_change_service.add_operation(
            db,
            work_order,
            values,
            change_reason=operation_in.change_reason,
            user=current_user,
            audit=audit,
        )
    db.commit()
    operation = outcome.operation
    assert operation is not None
    db.refresh(operation)
    _scope_operation_nests([operation], current_user)
    return operation


def _routing_change_response(
    db: Session, outcome: "routing_change_service.RoutingChangeOutcome", work_order: WorkOrder, current_user: User
) -> WorkOrderRoutingChangeResponse:
    operation = outcome.operation
    assert operation is not None
    db.refresh(operation)
    db.refresh(work_order)
    _scope_operation_nests([operation], current_user)
    return WorkOrderRoutingChangeResponse(
        operation=WorkOrderOperationResponse.model_validate(operation),
        promoted_operation_ids=[op.id for op in outcome.promoted if op.id is not None],
        demoted_operation_ids=[op.id for op in outcome.demoted if op.id is not None],
        work_order_status=work_order.status,
    )


@router.post("/operations/{operation_id}/skip", response_model=WorkOrderRoutingChangeResponse)
def skip_operation(
    operation_id: int,
    body: WorkOrderOperationSkipRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Skip a step that has not started: it stays on the traveler as SKIPPED (who / when / why).

    Owner decision 2026-11-25: a step is never deleted from a released job. A skipped step counts
    as FINISHED -- the steps after it can proceed (they are promoted to READY when nothing else
    blocks them) -- and it produced nothing (no good, no scrap, no material consumed, no share of
    the finished quantity). Skipping the last open step of a job whose other steps are complete
    completes the work order, through the same reconcile a read of the work order runs.

    Body: the operation's current ``version`` and a ``reason`` (required, 1-500 characters),
    written to the REQUIRED audit row (**503**, nothing saved, when it cannot be). Works on a
    DRAFT work order too. Refused: **404** operation or work order missing / deleted; **409**
    stale version, a complete / closed / cancelled work order, a laser nest work order, a step
    that is not PENDING or READY, a step with recorded work (a start, pieces or any labor), the
    last step that is not skipped, a skip that would leave an ON_HOLD work order with no
    unfinished step (it would complete a held job: resume the work order first), or a skip that
    would strand a short-count close; **403** any API token (a routing change is a person's
    judgment).
    """
    operation = routing_change_service.load_operation(db, operation_id, company_id)
    audit = AuditService(db, current_user, request)
    with required_audit(db, routing_change_service.ROUTING_AUDIT_UNAVAILABLE):
        outcome = routing_change_service.skip_operation(
            db, operation, version=body.version, reason=body.reason, user=current_user, audit=audit
        )
    work_order = operation.work_order
    affected_wc_ids = {operation.work_center_id, *(op.work_center_id for op in outcome.promoted)}
    db.commit()
    # Skipping the last open step finishes the route: let the read-path reconcile complete the
    # work order exactly as the next GET would (audited transitions, FG receipt, cost rollup),
    # rather than a second implementation of work-order completion here.
    db.refresh(work_order)
    if all(is_operation_finished(op.status) for op in active_work_order_operations(work_order)):
        _reconcile_and_commit(db, [work_order], current_user, company_id)
    SchedulingService(db, company_id).update_availability_rates(
        work_center_ids=[wc_id for wc_id in affected_wc_ids if wc_id], horizon_days=90
    )
    return _routing_change_response(db, outcome, work_order, current_user)


@router.post("/operations/{operation_id}/unskip", response_model=WorkOrderRoutingChangeResponse)
def unskip_operation(
    operation_id: int,
    body: WorkOrderOperationUnskipRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Restore a SKIPPED step to PENDING (it is promoted to READY when its predecessors are finished).

    Un-worked READY steps the restored one now blocks, under the work order's own sequencing
    rule, go back to PENDING -- each with its own required audit row. Body: ``version`` and a
    ``reason`` (required, 1-500 characters), written to the REQUIRED audit row (**503**, nothing
    saved, when it cannot be). Refused: **404** missing / deleted; **409** stale version, a
    terminal or laser work order, a step that is not skipped, a restore that would put an
    unfinished step in front of a step that already has recorded work (it could then never be
    completed), or one that would strand a short-count close; **403** any API token.
    """
    operation = routing_change_service.load_operation(db, operation_id, company_id)
    audit = AuditService(db, current_user, request)
    with required_audit(db, routing_change_service.ROUTING_AUDIT_UNAVAILABLE):
        outcome = routing_change_service.unskip_operation(
            db, operation, version=body.version, reason=body.reason, user=current_user, audit=audit
        )
    work_order = operation.work_order
    affected_wc_ids = {
        operation.work_center_id,
        *(op.work_center_id for op in outcome.promoted),
        *(op.work_center_id for op in outcome.demoted),
    }
    db.commit()
    SchedulingService(db, company_id).update_availability_rates(
        work_center_ids=[wc_id for wc_id in affected_wc_ids if wc_id], horizon_days=90
    )
    return _routing_change_response(db, outcome, work_order, current_user)


@router.post("/{work_order_id}/operations/resequence", response_model=WorkOrderResequenceResponse)
def resequence_operations(
    work_order_id: int,
    body: WorkOrderOperationsResequenceRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Reorder steps that have not started by giving them new sequences.

    ``operations`` lists ``{id, version, sequence}`` for each step to move; every listed step must
    be on this work order (**404**), at its current version (**409**), PENDING or READY with no
    recorded work (**409**). The resulting sequences (10-990, multiples of 10) must be unique
    across the work order's steps that are not skipped, listed or not (**409**), no moved step may
    land in front of a step that already has recorded work under the work order's own predecessor
    rule (**409**), and the reorder may not strand a short-count close (**409**).
    ``operation_number`` is never rewritten -- it is the step's identifier on printed travelers and
    in SPC matching. Un-worked READY steps the new order now blocks go back to PENDING, and steps
    it unblocks become READY. ``reason`` (required, 1-500 characters) is written to one REQUIRED
    audit row per moved step (**503**, nothing saved, when one cannot be). **409** for a terminal
    or laser work order; **403** any API token.
    """
    # Operation rows first, then the work order row (routing_change_service.lock_work_order).
    work_order = routing_change_service.lock_work_order(db, work_order_id, company_id)
    if not work_order or work_order.is_deleted:
        raise HTTPException(status_code=404, detail="Work order not found")
    audit = AuditService(db, current_user, request)
    with required_audit(db, routing_change_service.ROUTING_AUDIT_UNAVAILABLE):
        outcome = routing_change_service.resequence_operations(
            db, work_order, body.operations, reason=body.reason, user=current_user, audit=audit
        )
    db.commit()
    db.refresh(work_order)
    operations = routing_change_service.route_operations(db, work_order)
    _scope_operation_nests(operations, current_user)
    return WorkOrderResequenceResponse(
        operations=[WorkOrderOperationResponse.model_validate(op) for op in operations],
        changed_operation_ids=[op.id for op in outcome.changed if op.id is not None],
        promoted_operation_ids=[op.id for op in outcome.promoted if op.id is not None],
        demoted_operation_ids=[op.id for op in outcome.demoted if op.id is not None],
    )


@router.post("/{work_order_id}/operations/move-work-center", response_model=WorkOrderOperationsMoveWorkCenterResponse)
def move_operations_to_work_center(
    work_order_id: int,
    body: WorkOrderOperationsMoveWorkCenterRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Move several of one work order's steps to the same work center in one action.

    The bulk twin of changing ``work_center_id`` through ``PUT /work-orders/operations/{id}`` --
    the same eligibility rule and the same move (``operation_work_center_move``), applied to every
    listed step at once, **all or nothing**. ``operations`` lists ``{id, version}`` for each step;
    every one must be on this work order (**404**) and at its current version (**409**). A listed
    step that is COMPLETE, SKIPPED or has an open time entry (someone clocked in) refuses the whole
    move **409**, naming the steps, before anything is written; a partly run IN_PROGRESS step
    nobody is clocked into moves. ``work_center_id`` must be an active
    work center of this company (**404**). A listed step already at that work center is left as it
    is and reported in ``unchanged_operation_ids``.

    Each moved step loses its machine run order (it lands at the tail of the new column, inside its
    work order's block under the dispatch plan), gets one audit row with the old->new diff -- carrying
    ``reason`` when one was given; like the single-step move, none is required -- and the dispatch
    notice is recorded for every machine whose queue changed. Promotion is not re-run here: as with
    the single-step move, the next reconciling read applies the work order's predecessor rule to
    the new placement. Same roles as the single-step move (ADMIN / MANAGER / SUPERVISOR).
    """
    work_order = db.query(WorkOrder).filter(WorkOrder.id == work_order_id, WorkOrder.company_id == company_id).first()
    if not work_order or work_order.is_deleted:
        raise HTTPException(status_code=404, detail="Work order not found")

    # Dispatch-order writers take this lock FIRST, before any read the notice snapshot compares against.
    dispatch_service.acquire_dispatch_order_lock(db, company_id)

    requested_ids = [item.id for item in body.operations]
    rows = (
        db.query(WorkOrderOperation)
        .filter(
            WorkOrderOperation.id.in_(requested_ids),
            WorkOrderOperation.work_order_id == work_order.id,
            WorkOrderOperation.company_id == company_id,
        )
        .all()
    )
    by_id = {row.id: row for row in rows}
    missing = [op_id for op_id in requested_ids if op_id not in by_id]
    if missing:
        raise HTTPException(status_code=404, detail="Operation not found on this work order")
    stale = [item.id for item in body.operations if by_id[item.id].version != item.version]
    if stale:
        raise HTTPException(
            status_code=409,
            detail="Operation was modified by someone else. Refresh and try again.",
        )

    new_work_center = operation_work_center_move.load_target_work_center(db, body.work_center_id, company_id)
    if not new_work_center:
        raise HTTPException(status_code=404, detail=operation_work_center_move.MSG_WORK_CENTER_NOT_FOUND)

    ordered = sorted((by_id[op_id] for op_id in requested_ids), key=lambda op: (op.sequence or 0, op.id))
    to_move = [op for op in ordered if op.work_center_id != new_work_center.id]
    unchanged = [op for op in ordered if op.work_center_id == new_work_center.id]

    # Every refusal is decided before the first write, so a refused request changes nothing. The
    # steps are row-locked first (ascending id, after the dispatch lock) so a concurrent clock-in
    # cannot land between the "anyone clocked in?" read and the move.
    operation_work_center_move.lock_operations_for_move(db, [op.id for op in to_move], company_id)
    blocked = []
    for op in to_move:
        blocker = operation_work_center_move.operation_move_blocker(db, op, company_id)
        if blocker:
            blocked.append(f"{routing_change_service.operation_label(op)} ({op.name}): {blocker}")
    if blocked:
        raise HTTPException(
            status_code=409,
            detail="Nothing was moved. These steps cannot change work center: " + "; ".join(blocked),
        )

    audit = AuditService(db, current_user, request)
    old_snapshots = {op.id: {c.key: getattr(op, c.key) for c in op.__table__.columns} for op in to_move}
    old_work_center_ids = {op.work_center_id for op in to_move}
    dispatch_before = None
    dispatch_change_kind: dict = {}
    if to_move:
        dispatch_before = dispatch_service.snapshot_queue_orders(
            db, company_id, [*old_work_center_ids, new_work_center.id]
        )
        dispatch_change_kind = {wc_id: DispatchChangeKind.MOVED_OUT for wc_id in old_work_center_ids}
        dispatch_change_kind[new_work_center.id] = DispatchChangeKind.MOVED_IN
        for op in to_move:
            operation_work_center_move.apply_work_center_move(op, new_work_center)
        db.flush()

    for index, op in enumerate(to_move):
        description = (
            f"Moved operation {op.operation_number} to {new_work_center.name} "
            f"with {len(to_move)} step(s) of work order {work_order.work_order_number}"
        )
        if body.reason:
            description += f": {body.reason}"
        audit.log_update(
            resource_type="work_order_operation",
            resource_id=op.id,
            resource_identifier=op.operation_number,
            old_values=old_snapshots[op.id],
            new_values=op,
            description=description,
            extra_data={
                "transition": "operations_moved_work_center",
                "work_order_id": work_order.id,
                "work_center_id": new_work_center.id,
                "batch_size": len(to_move),
                "batch_index": index,
                "reason": body.reason,
            },
        )

    dispatch_changed_wc_ids: list = []
    if dispatch_before is not None:
        dispatch_changed_wc_ids = dispatch_service.record_dispatch_change(
            db, company_id, current_user, dispatch_before, dispatch_change_kind
        )

    db.commit()
    dispatch_service.broadcast_dispatch_changes(company_id, dispatch_changed_wc_ids)
    if to_move:
        SchedulingService(db, company_id).update_availability_rates(
            work_center_ids=sorted({*old_work_center_ids, new_work_center.id}), horizon_days=90
        )

    db.refresh(work_order)
    operations = routing_change_service.route_operations(db, work_order)
    _scope_operation_nests(operations, current_user)
    return WorkOrderOperationsMoveWorkCenterResponse(
        operations=[WorkOrderOperationResponse.model_validate(op) for op in operations],
        moved_operation_ids=[op.id for op in to_move],
        unchanged_operation_ids=[op.id for op in unchanged],
    )


# The operation fields whose change on a released work order is a reasoned routing change (owner
# decision 2026-11-25) -- PUT /work-orders/operations/{id}. ``work_center_id`` is deliberately absent:
# the dispatch board and scheduling move operations between machines through the same PUT, reason-free.
# Named exception (owner ruling 2026-12-05 #3): Labor AI's system actor fills a blank (all-zero)
# ``setup_time_hours`` / ``run_time_hours`` from learned history, and refreshes a value it learned,
# on any non-complete operation, released work orders included -- only zero -> learned or
# learned -> learned, each with a required audit row carrying its reason and basis
# (``services/labor_estimate_fill_service.py``). No API token, agent or badge reaches that path.
ROUTING_CONTENT_FIELDS = (
    "name",
    "description",
    "setup_instructions",
    "run_instructions",
    "setup_time_hours",
    "run_time_hours",
    "run_time_per_piece",
    "requires_inspection",
    "inspection_type",
)


def _differs_from_stored(requested: Any, stored: Any) -> bool:
    """Would writing ``requested`` change ``stored``? Numbers compare as floats (Decimal vs float)."""
    if isinstance(requested, (int, float, Decimal)) and isinstance(stored, (int, float, Decimal)):
        return abs(float(requested) - float(stored)) > QTY_EPSILON
    return requested != stored


@router.put("/operations/{operation_id}", response_model=WorkOrderOperationResponse)
def update_operation(
    operation_id: int,
    operation_in: WorkOrderOperationUpdate,
    request: Request,
    db: Session = Depends(get_db),
    # RBAC matrix (docs/RBAC_PERMISSIONS.md): Work Orders Edit = Admin/Manager/Supervisor.
    # This path edits operation fields incl. quantity_scrapped, so it must match the
    # sibling update_work_order's gate -- previously it was get_current_user only, letting
    # any authenticated user (incl. Operator/Viewer) edit/scrap an operation (compliance auditor).
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Update an operation. A COMPLETE operation's good count and status are its completion
    record and are refused 409 here (scrap may rise only into units still unaccounted, with a
    reason); correct good with reduce_operation_production_office. Raising an open operation's
    good past what can reach it, or past the floor's labor count, is refused 409; an API token
    may not add scrap, change a scrap reason or edit counts (403).

    Requires the operation's current ``version`` (stale -> **409**). Also returns
    **409** when setting ``status`` to COMPLETE on a not-yet-complete operation:
    completion has finalization and inventory side effects (operation-scoped
    tied-material consumption included) that this generic update would skip — use
    ``POST /work-orders/operations/{id}/complete`` instead.

    On a COMPLETE operation, changing ``quantity_complete`` or ``status``, or LOWERING
    ``quantity_scrapped``, is refused **409**: those are the completion record. Correct the good
    count with reduce_operation_production_office, which can reopen the operation. Scrap found
    after the close may be ADDED (with ``scrap_reason``) into what is still unaccounted -- units
    that reached it and were recorded neither good nor scrapped, zero on an accounted close -- and
    the reason text corrected; neither can make it short, and a rise past that is refused **409**
    (it would count a piece the close counted good as scrap too, and consume its tied material a
    second time). Both are written as REQUIRED audit evidence (**503**, nothing saved, when it
    cannot be). Pieces counted good and found bad later, on a live work order: lower the good
    count with reduce-production (reopen), then complete the operation again with the scrap. On a
    complete / closed / cancelled work order no operation-level correction exists (the 409 says to
    record them as a nonconformance instead).

    On an OPEN operation, raising ``quantity_complete`` above what can reach it after an
    upstream short close, or above the good the floor's labor record shows (when anyone ever
    clocked in), is refused **409** -- the office Complete's ``quantity_override_reason`` is the
    door for the latter. A standing API token may not change ``quantity_complete`` /
    ``quantity_scrapped`` / ``scrap_reason`` at all (**403**, right after the version check): a
    scrap rise or a changed reason gets the scrap text (owner decision 2026-11-07 -- only a
    person declares scrap; the reason half is this PR's extension), any other count change the
    count-judgment text.

    Setting ``status`` to IN_PROGRESS starts the operation, so it is refused **409**
    with the start gate's text when the work order is a draft ("release first":
    release_work_order), on hold (work_orders_resume_work_order) or
    complete / closed / cancelled; setting ``status`` to READY on a draft work order is
    refused **409** too (it would put unreleased work on the dispatch board). Both are
    raised before any field is written. Re-sending the operation's current status is
    not a transition and is accepted.

    Raising ``quantity_complete`` on an operation that is (or this write leaves) PENDING
    or READY is refused **409** with the same start-gate text when the work order is a
    draft or on hold: recorded good quantity on a not-started operation is what the next
    reconciling read treats as a start. Both start-gate refusals answer BEFORE the open-operation
    count refusals above (the good-ceiling and labor-record 409s), so a draft or held job's
    not-started operation gets "release first" / "Resume Work Order" rather than a count text
    naming doors that job keeps shut. Returns **404** when the operation's work order is
    missing or soft-deleted.

    Routing changes on a released job (owner decision 2026-11-25): changing ``name``,
    ``description``, ``setup_instructions``, ``run_instructions``, ``setup_time_hours``,
    ``run_time_hours``, ``run_time_per_piece``, ``requires_inspection`` or ``inspection_type`` on a
    work order that is not a DRAFT needs ``change_reason`` (**422** without it), is written as
    REQUIRED audit evidence carrying it (**503**, nothing saved, when it cannot be), and is refused
    **403** to any API token (a routing change is a person's judgment). A work-center move alone
    needs no reason and stays open to a token, as does every edit on a DRAFT. Those fields are refused
    **409** on a COMPLETE operation (they are its record). A SKIPPED operation refuses every edit
    **409** (restore it with unskip first), and ``status: skipped`` is refused **409** (use skip).
    """
    operation = (
        db.query(WorkOrderOperation)
        .filter(WorkOrderOperation.id == operation_id, WorkOrderOperation.company_id == company_id)
        .first()
    )
    if not operation:
        raise HTTPException(status_code=404, detail="Operation not found")
    # Invariant 3: an operation of a soft-deleted work order is part of a tombstone, and
    # soft delete leaves the work order's status (e.g. RELEASED) as it was -- so without
    # this the start gate below passes and a supervisor could hand-start, re-count or
    # re-route a deleted job. Refused for the WHOLE verb, before the version check, the
    # start gate and the first setattr, exactly as every other start door 404s (clock-in,
    # both start verbs, /start, /release). The records-vs-selection exceptions do not
    # cover editing a deleted job's routing.
    if operation.work_order is None or operation.work_order.is_deleted:
        raise HTTPException(status_code=404, detail="Work order not found")

    # Capture old values for audit. This generic update writes domain data (including
    # quantity_scrapped/scrap_reason) via a blind setattr loop; previously it committed
    # with NO audit row at all (the compliance auditor flagged the gap). Snapshot the
    # full row up front, mirroring update_work_order, so log_update records old->new.
    audit = AuditService(db, current_user, request)
    old_values = {c.key: getattr(operation, c.key) for c in operation.__table__.columns}

    update_data = operation_in.model_dump(exclude_unset=True)

    # Optimistic locking (invariant 4): the client's version must MATCH the row --
    # and must never be written through the setattr loop below, or a stale client
    # could silently overwrite a concurrent edit AND arbitrarily move the
    # version_id_col counter that SQLAlchemy's StaleDataError protection keys on.
    client_version = update_data.pop("version")
    if client_version != operation.version:
        raise HTTPException(
            status_code=409,
            detail="Operation was modified by someone else. Refresh and try again.",
        )

    # Routing changes on a released job (owner decision 2026-11-25). A SKIPPED step is off the
    # route: nothing here may edit or revive it (restore it with /unskip, reasoned and audited),
    # and this blind setattr is not a way to skip one either (/skip is). Both before any write.
    change_reason = update_data.pop("change_reason", None)
    if operation.status == OperationStatus.SKIPPED:
        raise HTTPException(status_code=409, detail=MSG_OPERATION_SKIPPED)
    if update_data.get("status") == OperationStatus.SKIPPED:
        raise HTTPException(
            status_code=409,
            detail=f"Skip a step with POST /work-orders/operations/{operation.id}/skip, which records why.",
        )
    # Owner ruling 1 (INT3): a COMPLETE operation's counts and status ARE its completion
    # record -- the short it declared, what the next stage was credited and what consumed
    # material were all decided on them. This blind setattr used to rewrite them with no
    # bound at all, which could make a completed operation short after the fact. Refused
    # before any write; re-sending a value the row already holds is not a change. Counts
    # are corrected through reduce-production, which reopens the operation when it must.
    count_changes = [
        field
        for field in ("quantity_complete", "quantity_scrapped", "scrap_reason")
        if field in update_data and _differs_from_stored(update_data[field], getattr(operation, field))
    ]
    # Owner decision 2026-11-07: a standing API token may not declare scrap -- a rise of
    # quantity_scrapped (open or COMPLETE operation alike) is refused with the scrap text.
    # Judged on the raw value, NOT through count_changes: that list compares with
    # QTY_EPSILON, so a sub-epsilon rise would skip this refusal (and the count-judgment one
    # below) while the setattr loop still wrote it. For a person the predicate answers False
    # before it looks at the delta, and a token re-sending the stored value is an exact zero.
    if update_data.get("quantity_scrapped") is not None and api_token_declares_scrap(
        current_user, float(update_data["quantity_scrapped"]) - float(operation.quantity_scrapped or 0)
    ):
        raise HTTPException(status_code=403, detail=API_TOKEN_SCRAP)
    # Re-labelling scrap a person declared is the same evidence (the Pareto groups by it), so a
    # changed reason gets the scrap text too (this PR's extension of the decision).
    if "scrap_reason" in update_data and api_token_changes_scrap_reason(
        current_user, (update_data["scrap_reason"], operation.scrap_reason)
    ):
        raise HTTPException(status_code=403, detail=API_TOKEN_SCRAP)
    # This PR's credential rule: hand-editing an operation's counts is a judgment about
    # where pieces went -- a person signed in to the app, not a standing API token.
    if count_changes and is_api_token_credential(current_user):
        raise HTTPException(status_code=403, detail=API_TOKEN_COUNT_JUDGMENT)
    # A COMPLETE operation's good count and status may NOT change here. Scrap may still
    # RISE (with the reason the schema already requires) and its reason text may be
    # corrected: neither can make a completed operation short, and scrap found after an
    # office close has no other operation-level door (the clock-out refuses pieces on a
    # completed operation). Lowering scrap could make it short, so it stays refused. Such a
    # correction is REQUIRED audit evidence below.
    completed_scrap_correction = False
    if operation.status == OperationStatus.COMPLETE:
        locked_changes = [
            field
            for field in ("quantity_complete", "status")
            if field in update_data and _differs_from_stored(update_data[field], getattr(operation, field))
        ]
        if (
            "quantity_scrapped" in count_changes
            and float(update_data["quantity_scrapped"] or 0) < float(operation.quantity_scrapped or 0) - QTY_EPSILON
        ):
            locked_changes.append("quantity_scrapped")
        if locked_changes:
            raise HTTPException(status_code=409, detail=completed_counts_locked_message(operation))
        # A rise may only fill units that reached the operation and are recorded neither good
        # nor scrapped (zero on an accounted close, positive on a legacy short close). Past
        # that, this door would count a piece the close already counted GOOD as scrap as well:
        # good + scrap above what was received, and the whole-WO consumption reconcile would
        # deplete tied material a second time for it (consumption never auto-reverses). Pieces
        # counted good and found bad later go through reduce-production (reopen), then a
        # re-close with scrap -- on a live work order only (reduce-production refuses a terminal
        # one, so the text names an NCR there instead). This bounds the AFTER-CLOSE door only:
        # while an operation is open, scrap past what reached it is still accepted on every door
        # (clock-out, /production, this PUT, the office close) as replacement runs -- whether
        # that should be bounded the same way, and where unrecorded replacement scrap goes once
        # the operation is complete, are open owner questions, not settled by this check.
        if (
            "quantity_scrapped" in count_changes
            and update_data["quantity_scrapped"] is not None
            and operation.work_order is not None
        ):
            stored_acct = operation_accounting(operation.work_order, operation)
            scrap_rise = float(update_data["quantity_scrapped"]) - float(operation.quantity_scrapped or 0)
            if scrap_rise > stored_acct.unaccounted + QTY_EPSILON:
                terminal_status = (
                    str(getattr(operation.work_order.status, "value", operation.work_order.status))
                    if operation.work_order.status in TERMINAL_WO_STATUSES
                    else None
                )
                raise HTTPException(
                    status_code=409,
                    detail=completed_scrap_over_received_message(operation, stored_acct, terminal_status),
                )
        completed_scrap_correction = bool(count_changes)

    # Refuse status=COMPLETE via this generic PUT: it would be a FIFTH completion path
    # outside the four wired handlers -- no ``finalize_operation_completion``, no
    # operation-scoped tied-material consumption, no completion audit shape. Completion
    # goes through the completion endpoints (office/shop-floor complete-operation or the
    # kiosk clock-out), which run the full effect chain.
    new_op_status = update_data.get("status")
    if new_op_status == OperationStatus.COMPLETE and operation.status != OperationStatus.COMPLETE:
        raise HTTPException(
            status_code=409,
            detail=(
                "cannot mark an operation complete through this generic update: completion has "
                "finalization and inventory side effects that would be skipped. "
                f"Use POST /work-orders/operations/{operation.id}/complete instead."
            ),
        )

    # Owner ruling 2026-11-05 (ruling 2): this generic PUT must not be a way around the
    # start gate. Writing IN_PROGRESS here STARTS the operation, and the office complete
    # verb then accepts an IN_PROGRESS operation with no work-order gate (labor already
    # running on a held job must stay closable) -- so without this refusal the two calls
    # together would start AND complete work, tied-material consumption included, on a
    # job nobody released or a supervisor stopped. The shared helper decides it (no inline
    # twin); a terminal work order gets its existing "cannot start operation" text. READY
    # on a DRAFT is refused as well: Release is the authorization step and the record of
    # who put work on the floor, and resume-to-DRAFT demotes exactly those rows. Raised
    # before the dispatch lock and the first setattr, so a refusal writes nothing. A
    # re-sent CURRENT status is not a transition (the COMPLETE refusal above follows the
    # same rule), so an unrelated edit that echoes the status still lands.
    if new_op_status is not None and new_op_status != operation.status:
        status_blocked_reason: Optional[str] = None
        if new_op_status == OperationStatus.IN_PROGRESS:
            status_blocked_reason = work_order_start_blocker(operation.work_order)
        elif new_op_status == OperationStatus.READY and operation.work_order is not None:
            if operation.work_order.status == WorkOrderStatus.DRAFT:
                status_blocked_reason = MSG_WORK_ORDER_NOT_RELEASED
        if status_blocked_reason:
            raise HTTPException(status_code=409, detail=status_blocked_reason)

    # The same gate's other door: a quantity_complete RAISE on an operation nobody has
    # started. The reconciling read lifts a PENDING / READY operation carrying good
    # quantity to IN_PROGRESS, and the office complete verb then accepts it ungated -- so
    # without this, "PUT a count, GET, complete" started and finished work (tied material
    # included) on a job nobody released or a supervisor stopped. The read now withholds
    # that lift on a DRAFT / ON_HOLD job too (reconcile_work_orders_from_completion_
    # evidence); this refusal also covers readers that never reconcile. Narrow on purpose:
    # only a RAISE of good quantity, only on an operation this write leaves PENDING / READY,
    # only on a DRAFT / ON_HOLD work order (a terminal one is not this gate's business,
    # and scrap never triggers the lift). The text is the start gate's own (no inline twin).
    work_order_for_gate = operation.work_order
    if (
        work_order_for_gate.status in (WorkOrderStatus.DRAFT, WorkOrderStatus.ON_HOLD)
        and update_data.get("quantity_complete") is not None
        and float(update_data["quantity_complete"]) > float(operation.quantity_complete or 0)
        and (new_op_status if new_op_status is not None else operation.status)
        in (OperationStatus.PENDING, OperationStatus.READY)
    ):
        count_blocked_reason = work_order_start_blocker(work_order_for_gate)
        if count_blocked_reason:
            raise HTTPException(status_code=409, detail=count_blocked_reason)

    # An OPEN operation: this generic PUT may not raise good past the rules every
    # dedicated verb enforces -- above what can reach the operation after an upstream
    # short close (the header and FG receipt would book units that never existed), or
    # above the floor's labor record (INT7: that assertion needs the office Complete's
    # quantity_override_reason, which keeps the reason on the record). Lowering, and an
    # operation nobody clocked into, are unchanged. Deliberately AFTER the start gates
    # above: on a DRAFT / ON_HOLD job every door the labor-record text names (clock-out,
    # Report production, the office Complete) is shut to a not-started operation, so the
    # caller must read "release first" / "Resume Work Order" -- the one thing that unblocks
    # it -- not a count text that sends them to a refused verb. Nothing above reads what
    # this block computes. Never on a COMPLETE operation: its counts are judged by the
    # completion-record locks above. Pure reads, like every check before the first setattr.
    if (
        operation.status != OperationStatus.COMPLETE
        and "quantity_complete" in count_changes
        and update_data["quantity_complete"] is not None
    ):
        requested_good = float(update_data["quantity_complete"])
        if requested_good > float(operation.quantity_complete or 0) + QTY_EPSILON and operation.work_order is not None:
            put_acct = operation_accounting(operation.work_order, operation, good=requested_good)
            if put_acct.exceeds_ceiling:
                raise HTTPException(
                    status_code=409, detail=open_count_above_ceiling_message(operation, requested_good, put_acct)
                )
            if operation_has_labor_evidence(db, operation.id, company_id):
                recorded_good = resolve_absolute_operation_quantity(
                    db, operation, 0.0, operation_target_quantity(operation, operation.work_order)
                )
                if requested_good > recorded_good + QTY_EPSILON:
                    raise HTTPException(
                        status_code=409,
                        detail=open_count_above_recorded_message(operation, requested_good, recorded_good),
                    )

    # Judged AFTER every pre-existing refusal above, so their answers are unchanged. Editing a step's CONTENT (what the floor is told to do and how long it should take) on a work
    # order that is no longer a DRAFT is a routing change: it needs the reason a person typed, as
    # REQUIRED audit evidence. A work-center move alone
    # (the dispatch board and scheduling) and the count / status fields keep their own rules below.
    # A COMPLETE step's content is the record of what was done, so it is refused outright.
    content_changes = [
        field
        for field in ROUTING_CONTENT_FIELDS
        if field in update_data and _differs_from_stored(update_data[field], getattr(operation, field))
    ]
    reasoned_routing_edit = False
    if content_changes:
        if operation.status == OperationStatus.COMPLETE:
            raise HTTPException(
                status_code=409,
                detail="A completed step's name, instructions, time standards and inspection are the record of "
                "what was done and cannot be edited.",
            )
        if operation.work_order.status != WorkOrderStatus.DRAFT:
            # A routing change on a released job is a person's judgment (owner decision
            # 2026-11-25): a standing API token is refused, as on skip / unskip / add / resequence.
            # A work-center move alone and every DRAFT edit stay open to a token.
            if is_api_token_credential(current_user):
                raise HTTPException(status_code=403, detail=API_TOKEN_ROUTING_CHANGE)
            if not change_reason:
                raise HTTPException(
                    status_code=422,
                    detail="change_reason is required to change a step on a work order that has been released.",
                )
            reasoned_routing_edit = True

    # Work-center reassignment (planner action, e.g. re-dispatching a laser nest to
    # another laser -- but legitimate for any operation between compatible work
    # centers). Validated BEFORE the blind setattr loop so a bad target mutates
    # nothing. An explicit null is ignored: work_center_id is NOT NULL on the model.
    new_work_center_id = update_data.pop("work_center_id", None)
    dispatch_before = None
    dispatch_change_kind: dict = {}
    if new_work_center_id is not None and new_work_center_id != operation.work_center_id:
        # A move rewrites two machines' queue order, so it serializes with every
        # other dispatch-order writer (the plan verbs, the column rewrite) BEFORE
        # any read the notice snapshot compares against.
        dispatch_service.acquire_dispatch_order_lock(db, company_id)
        # The eligibility rule (nobody clocked in, not complete / skipped) and the move itself are
        # shared with the bulk move-work-center verb: operation_work_center_move is the one
        # implementation. Row-locked first, so a concurrent clock-in serializes with the check.
        operation_work_center_move.lock_operations_for_move(db, [operation.id], company_id)
        move_blocker = operation_work_center_move.operation_move_blocker(db, operation, company_id)
        if move_blocker:
            raise HTTPException(status_code=409, detail=move_blocker)
        new_work_center = operation_work_center_move.load_target_work_center(db, new_work_center_id, company_id)
        if not new_work_center:
            raise HTTPException(status_code=404, detail=operation_work_center_move.MSG_WORK_CENTER_NOT_FOUND)
        old_work_center_id = operation.work_center_id
        # Notice "before" snapshot of both machines, taken BEFORE anything mutates.
        dispatch_before = dispatch_service.snapshot_queue_orders(
            db, company_id, [old_work_center_id, new_work_center.id]
        )
        dispatch_change_kind = {
            old_work_center_id: DispatchChangeKind.MOVED_OUT,
            new_work_center.id: DispatchChangeKind.MOVED_IN,
        }
        # Clears the column-scoped run_order, re-points the operation and re-derives its
        # operation_group. All three are in the full-row audit snapshot above, so the
        # old->new diff records the move on the tamper-evident chain.
        operation_work_center_move.apply_work_center_move(operation, new_work_center)
        # Reserved load followed the op to the new work center: refresh BOTH
        # centers' persisted availability (matches the scheduling endpoint's
        # post-move refresh) so capacity views don't show stale load. Runs after
        # commit below via the flag -- the service commits its own updates.
        availability_refresh_wc_ids = {old_work_center_id, new_work_center.id}
    else:
        availability_refresh_wc_ids = None

    # Labor AI (migration 137): a person changing an estimate makes it theirs -- it is never
    # refreshed again. Unchanged values do not flip. ``estimate_source`` is in no request schema;
    # the flip lands in this route's full-row audit snapshot below.
    if any(
        field in update_data and _differs_from_stored(update_data[field], getattr(operation, field))
        for field in ("setup_time_hours", "run_time_hours", "run_time_per_piece")
    ):
        operation.estimate_source = "manual"

    for field, value in update_data.items():
        setattr(operation, field, value)
    sync_laser_nest_from_operation(operation)

    # Audit log for update. Logged BEFORE the terminal commit so the audit row commits
    # atomically with the change (AuditService.log() only flushes; the request session
    # never commits on teardown).
    db.flush()
    if completed_scrap_correction:
        # Scrap recorded (or its reason corrected) on a COMPLETE operation changes its
        # completion record: REQUIRED evidence, so it never lands without its row (503 and
        # nothing saved otherwise).
        with required_audit(db, COMPLETION_AUDIT_UNAVAILABLE):
            audit.log_required(
                action=audit.ACTIONS["UPDATE"],
                resource_type="work_order_operation",
                resource_id=operation.id,
                resource_identifier=operation.operation_number,
                description=(
                    f"Corrected scrap on completed operation {operation.operation_number}: "
                    f"{float(old_values.get('quantity_scrapped') or 0):g} -> {float(operation.quantity_scrapped or 0):g}"
                    f" ({operation.scrap_reason or 'no reason'})"
                ),
                old_values={
                    "quantity_scrapped": float(old_values.get("quantity_scrapped") or 0),
                    "scrap_reason": old_values.get("scrap_reason"),
                },
                new_values={
                    "quantity_scrapped": float(operation.quantity_scrapped or 0),
                    "scrap_reason": operation.scrap_reason,
                },
                extra_data={"transition": "completed_operation_scrap_correction"},
            )
    elif reasoned_routing_edit:
        # A content change on a released job: REQUIRED evidence carrying the person's reason.
        with required_audit(db, routing_change_service.ROUTING_AUDIT_UNAVAILABLE):
            audit.log_update(
                resource_type="work_order_operation",
                resource_id=operation.id,
                resource_identifier=operation.operation_number,
                old_values=old_values,
                new_values=operation,
                description=f"Changed operation {operation.operation_number} on a released work order: {change_reason}",
                extra_data={
                    "transition": "operation_content_changed",
                    "reason": change_reason,
                    "fields": content_changes,
                    "work_order_id": operation.work_order_id,
                },
                required=True,
            )
    else:
        audit.log_update(
            resource_type="work_order_operation",
            resource_id=operation.id,
            resource_identifier=operation.operation_number,
            old_values=old_values,
            new_values=operation,
        )
    dispatch_changed_wc_ids: list = []
    if dispatch_before is not None:
        # Notice seam: AFTER the flush above (so the after-snapshot sees the move)
        # and never with expire_all (it would discard nothing here, but the seam is
        # shared with paths that still hold un-flushed ORM writes).
        dispatch_changed_wc_ids = dispatch_service.record_dispatch_change(
            db, company_id, current_user, dispatch_before, dispatch_change_kind
        )

    db.commit()
    db.refresh(operation)
    dispatch_service.broadcast_dispatch_changes(company_id, dispatch_changed_wc_ids)

    if availability_refresh_wc_ids:
        SchedulingService(db, company_id).update_availability_rates(
            work_center_ids=list(availability_refresh_wc_ids), horizon_days=90
        )

    _scope_operation_nests([operation], current_user)
    return operation


@router.post("/operations/{operation_id}/reduce-production")
def reduce_operation_production_office(
    operation_id: int,
    reduction_data: ProductionReductionRequest,
    db: Session = Depends(get_db),
    # RBAC matrix (docs/RBAC_PERMISSIONS.md): same gate as update_operation -- this
    # verb corrects recorded production (other operators' labor records included),
    # which is a Work Orders Edit power, not operator self-service.
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """
    Supervisor/office over-count correction -- the role-gated twin of the operator's
    ``POST /shop-floor/operations/{id}/reduce-production``. A correction that would leave a
    COMPLETE operation short is refused 409 unless reopen_operation is sent (the operation
    returns to in progress). A standing API token may not correct counts here (403).

    Scope: walks the delta down ALL UNAPPROVED TimeEntry evidence on the operation
    (any operator), open entries first then newest-first. APPROVED entries are the
    immutability boundary (G5-A) and are excluded from the allowance -- unapprove
    them first via ``POST /shop-floor/time-entries/{id}/unapprove`` (the audited
    segregation-of-duties front door), then reduce. No open clock-in is required --
    the supervisor is correcting from the office, not working the operation. An
    operation **nobody ever clocked in to** (no TimeEntry at all, open or closed --
    the office's labor-less close) has no evidence to walk: its good count is the
    office's own entry, so the correction lowers it directly, up to that count (400
    above it), with the same reopen, strand and audit rules.

    Scope difference from the operator's twin: a **COMPLETE operation is correctable
    here** (``allow_completed_operation=True``). It used to 409 on both verbs, on the
    rationale that a completed operation's downstream inventory / cost / FG effects had
    fired and could not be walked back -- while telling the operator to "ask a
    supervisor" whose own endpoint hit the identical refusal. PR 3's reasoned RETURN
    verb is that walk-back: tied material a completed operation consumed comes back
    through ``POST /work-orders/{id}/material-allocations/{alloc}/return``, and lowering
    the completed operation's count HERE is exactly what opens the bounded
    ``correct_over_consumption`` allowance that return is measured against. Order
    matters: reduce first (the count is the record), then return the material the lower
    count no longer accounts for. A TERMINAL work order is still 409 on both verbs.

    Everything else is identical to the shop-floor twin (one shared core, see
    ``production_reduction_service``): terminal-WO 409 re-checked under the op->WO row
    locks in the completion paths' order, tenant-scoped 404, required correction
    ``reason``, per-entry audit trail on the tamper-evident chain, best-effort
    OperationalEvent, optimistic-lock 409, and the RECOMPUTED work-order rollup (max
    over non-component siblings -- or, on a laser dispatch-pool WO, the pooled SUM of
    per-nest progress -- only ever lowered). Scrap fields are never touched.

    Owner ruling 1 (2026-11-05): a COMPLETE operation cannot be short. A correction that
    keeps it accounted (good + scrap still cover every unit that reached it) leaves it
    COMPLETE with a truthful count. One that would leave it short is refused **409** unless
    the request sends ``reopen_operation: true``: the operation then returns to
    **IN_PROGRESS** (``actual_end`` / ``completed_by`` / ``quantity_short_declared`` cleared),
    the un-worked READY operations it now blocks return to PENDING, and the reopen is
    REQUIRED audit evidence (**503**, nothing saved, when it cannot be written). The reopen
    is refused **409** while a later operation of the same chain is COMPLETE -- correct that
    one first. Consumed material is never auto-returned; use the return verb.

    A standing API token is refused **403** on every correction, right after the 404 / 409
    scope checks and before any lock or write: ``Closing work short must be done by a person
    ...`` when the correction would re-declare a short (a re-stamp), the count-judgment text
    otherwise. That is this PR's extension of the owner's 2026-11-07 decision, not part of
    it -- the same reading under which the operation PUT refuses any count edit by a token.
    """
    scoped_operation, scoped_work_order = load_operation_for_reduction_or_http(
        db, operation_id, company_id, allow_completed_operation=True
    )
    # Before the source 422, the eligibility read and the allowance 400 -- and re-checked by
    # the shared core under the row locks.
    assert_reduction_credential_or_http(
        current_user, scoped_work_order, scoped_operation, reduction_data.quantity_delta
    )

    # Same loader-channel guard as the labor writes: 'import' is reserved for the
    # bulk-migration loaders and may never be claimed by an interactive correction.
    # (Kiosk-scoped tokens are path-fenced away from /work-orders, so no kiosk forcing
    # is needed here.) Resolved before any mutation.
    if reduction_data.source == TimeEntrySource.IMPORT:
        raise HTTPException(
            status_code=422,
            detail="source 'import' cannot be set on an interactive correction; "
            "it is reserved for the bulk-import loaders",
        )
    recorded_source = reduction_data.source.value if reduction_data.source else None

    # Eligible evidence: ALL unapproved entries on the operation (any operator), open
    # first then newest-first. Approved rows are excluded -- unapprove first.
    entries = eligible_reduction_entries(db, operation_id=operation_id, company_id=company_id, user_id=None)
    allowance = sum(float(e.quantity_produced or 0) for e in entries)

    # An operation nobody ever clocked in to (no TimeEntry at all -- the office's labor-less
    # close, which the owner kept on purpose) has no evidence to walk: its good count IS the
    # office's own entry, and the read-path reconcile has nothing to re-raise it from. So the
    # office corrects it directly, up to that count. Without this, pieces later found bad on
    # such an operation had no door at all once it completed: the operation PUT refuses its
    # good count and bounds a scrap rise to what is unaccounted. The shared core re-checks
    # both facts under the row locks.
    no_labor_recorded = not entries and not operation_has_labor_evidence(db, operation_id, company_id)
    if no_labor_recorded:
        recorded_good = float(scoped_operation.quantity_complete or 0)
        if reduction_data.quantity_delta > recorded_good + QTY_EPSILON:
            raise HTTPException(
                status_code=400, detail=no_labor_reduction_exceeds_message(scoped_operation, recorded_good)
            )
    elif reduction_data.quantity_delta > allowance:
        approved_qty = approved_produced_total(db, operation_id=operation_id, company_id=company_id, user_id=None)
        if approved_qty > 0:
            detail = (
                f"Only {allowance:g} piece(s) on this operation are unapproved and correctable; "
                f"{approved_qty:g} piece(s) are on approved labor -- unapprove it first."
            )
        else:
            detail = (
                f"Only {allowance:g} piece(s) are recorded on this operation's time entries; "
                "the correction cannot exceed the recorded evidence."
            )
        raise HTTPException(status_code=400, detail=detail)

    # Locks, TOCTOU re-check, walk, recomputed WO rollup, audit, event, commit/409 --
    # shared with the shop-floor twin. notes_entry=None: a supervisor's note belongs on
    # the audit row (and the event payload), not on another operator's labor record.
    outcome = perform_production_reduction(
        db,
        operation_id=operation_id,
        company_id=company_id,
        actor=current_user,
        audit=audit,
        entries=entries,
        delta=reduction_data.quantity_delta,
        reason=reduction_data.reason,
        notes=reduction_data.notes,
        recorded_source=recorded_source,
        notes_entry=None,
        event_source_module="work_orders",
        path="office",
        # Must match the pre-lock call above: the same gate runs again under the row
        # locks, so relaxing only one of the two would refuse under the lock instead.
        allow_completed_operation=True,
        reopen_operation=reduction_data.reopen_operation,
        no_labor_recorded=no_labor_recorded,
    )
    operation = outcome.operation
    work_order = outcome.work_order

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
        "work_order": {
            "id": work_order.id,
            "quantity_complete": work_order.quantity_complete,
        },
        # Per-entry paper trail of the walk (whose evidence was lowered, by how much).
        "reduced_time_entries": [s.as_dict() for s in outcome.reduction.time_entry_reductions],
    }


@router.post("/operations/{operation_id}/start")
def start_operation(
    operation_id: int,
    request: Request,
    db: Session = Depends(get_db),
    # Office verb, and it was open to ANY authenticated tenant user -- VIEWER
    # included. That was always wrong (starting an operation stamps actual_start /
    # started_by, moves the work order to IN_PROGRESS and writes the tamper-evident
    # chain), but it was masked while the predecessor gate refused nearly every
    # operation a read-only user could reach. With non-sequenced operations now
    # promoting together, the ops a Viewer can reach are exactly the ones the gate
    # no longer refuses, so the hole became reachable.
    #
    # The gate MATCHES its office twin ``complete_operation`` -- being able to start
    # an operation but not complete it (or vice versa) is incoherent.
    #
    # Operators are unaffected and deliberately NOT added: they start work through
    # PUT /shop-floor/operations/{id}/start and the kiosk, which stay operator-open
    # (docs/RBAC_PERMISSIONS.md).
    current_user: User = Depends(
        require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR, UserRole.QUALITY])
    ),
    company_id: int = Depends(get_current_company_id),
):
    """Start an operation (office verb).

    Stamps ``actual_start`` / ``started_by`` and lifts a RELEASED work order to
    IN_PROGRESS. Gated to **Admin / Manager / Supervisor / Quality**, matching the
    office twin ``POST /work-orders/operations/{id}/complete``; operators start work
    through ``PUT /shop-floor/operations/{id}/start`` and the kiosk, which stay open to
    any authenticated user.

    Refused before any write, in the shop-floor twin's order: unknown operation (404);
    already complete / already in progress (400 -- it never re-opens or re-stamps one);
    work order missing or soft-deleted (404); **409** when the work order is a draft
    ("release first": release_work_order), on hold (work_orders_resume_work_order), or
    complete / closed / cancelled; **409** when the operation itself is on hold --
    starting does not lift a hold.

    Predecessor gate (the same rule clock-in enforces): on a work order with sequential
    operations ON, refused **400** ("Previous operations must be completed first") while a
    lower-sequence operation of the same work order is unfinished. With sequential
    operations OFF (fully parallel) no earlier operation ever blocks, a held one included.
    Laser dispatch-pool work orders are exempt from the gate entirely.
    """
    # Row-locked before the predecessor gate is read (lock_operation_for_start): a concurrent
    # routing change cannot put an unfinished step in front of the start it judged.
    lock_operation_for_start(db, operation_id, company_id)
    operation = (
        db.query(WorkOrderOperation)
        .options(joinedload(WorkOrderOperation.work_order).joinedload(WorkOrder.part))
        .filter(WorkOrderOperation.id == operation_id, WorkOrderOperation.company_id == company_id)
        .first()
    )
    if not operation:
        raise HTTPException(status_code=404, detail="Operation not found")

    # Same order and text as PUT /shop-floor/operations/{id}/start. Without these two
    # the write below unconditionally set IN_PROGRESS and re-stamped actual_start /
    # started_by -- re-opening a COMPLETE operation and erasing who really started a
    # running one, with an audit row that recorded only the status.
    if operation.status == OperationStatus.COMPLETE:
        raise HTTPException(status_code=400, detail=MSG_ALREADY_COMPLETE)
    if operation.status == OperationStatus.SKIPPED:
        raise HTTPException(status_code=409, detail=MSG_OPERATION_SKIPPED)
    if operation.status == OperationStatus.IN_PROGRESS:
        raise HTTPException(status_code=400, detail=MSG_ALREADY_IN_PROGRESS)

    work_order = operation.work_order
    if not work_order or work_order.is_deleted:
        raise HTTPException(status_code=404, detail="Work order not found")

    # The work-order half of the start gate (terminal / draft / on hold) -- the shared
    # helper, 409. This verb had NO work-order status check: a DRAFT work order's
    # operation could be started while the work order stayed DRAFT.
    start_blocked_reason = work_order_start_blocker(work_order)
    if start_blocked_reason:
        raise HTTPException(status_code=409, detail=start_blocked_reason)

    # Starting is not how an operation's hold is lifted (Resume / Clear Hold is).
    if operation.status == OperationStatus.ON_HOLD:
        raise HTTPException(status_code=409, detail=MSG_OPERATION_ON_HOLD_NO_START)

    # One predicate, shared with the shop floor, so this gate cannot drift again.
    # It used to be an inline copy with no same-work-center waiver while the
    # shop-floor twin passed True, which meant the office refused an operation the
    # floor would happily start -- invisible while both surfaces only ever showed
    # one READY operation, and immediately contradictory once non-sequenced
    # operations began promoting together. (The laser dispatch-pool exemption
    # lives inside the predicate too.)
    if operation_blocked_by_predecessors(db, operation):
        raise HTTPException(status_code=400, detail=MSG_PREDECESSORS_INCOMPLETE)

    old_operation_status = operation.status.value if operation.status else None
    old_work_order_status = work_order.status.value if work_order.status else None

    operation.status = OperationStatus.IN_PROGRESS
    operation.actual_start = datetime.utcnow()
    operation.started_by = current_user.id

    # Also update work order status if needed
    work_order_started = False
    if work_order.status == WorkOrderStatus.RELEASED:
        work_order.status = WorkOrderStatus.IN_PROGRESS
        work_order.actual_start = datetime.utcnow()
        work_order_started = True

    # Audit the status transitions on the tamper-evident chain. Logged BEFORE the
    # terminal commit so the audit rows commit atomically with the status change.
    db.flush()
    audit = AuditService(db, current_user, request)
    audit.log_status_change(
        resource_type="work_order_operation",
        resource_id=operation.id,
        resource_identifier=operation.operation_number,
        old_status=old_operation_status,
        new_status=OperationStatus.IN_PROGRESS.value,
        description=(f"Started operation {operation.operation_number} on WO {work_order.work_order_number}"),
    )
    if work_order_started:
        audit.log_status_change(
            resource_type="work_order",
            resource_id=work_order.id,
            resource_identifier=work_order.work_order_number,
            old_status=old_work_order_status,
            new_status=WorkOrderStatus.IN_PROGRESS.value,
        )

    try:
        db.commit()
    except StaleDataError as exc:
        # A concurrent writer bumped the operation/WO version between read and
        # commit (version_id_col mismatch). Surface a clean 409, not a 500.
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="This operation was modified concurrently. Refresh and retry.",
        ) from exc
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
    return {"message": "Operation started"}


@router.post("/operations/{operation_id}/complete")
def complete_operation(
    operation_id: int,
    request: Request,
    quantity_complete: float,
    quantity_scrapped: Optional[float] = None,
    scrap_reason: Optional[str] = None,
    scrap_reason_code_id: Optional[int] = None,
    quantity_override_reason: Optional[str] = None,
    acknowledge_open_entries: bool = False,
    db: Session = Depends(get_db),
    # Office verb. Previously open to ANY authenticated tenant user, VIEWER and
    # SHIPPING included -- already wrong, and load-bearing once operation
    # completion started moving stock: a Viewer could decrement inventory and
    # write ledger + hash-chain rows from a page they were only meant to read.
    #
    # The gate MATCHES ``complete_work_order`` (its larger sibling, which
    # completes every operation on the work order) rather than
    # ``reduce-production``. QUALITY belongs here: excluding it would let a
    # Quality user complete a whole work order but not one of its operations,
    # which is incoherent. reduce-production is stricter for a reason that does
    # not apply here -- it rewrites other operators' recorded labor.
    #
    # Operators are unaffected: they complete work through
    # /shop-floor/operations/{id}/complete and the kiosk (docs/RBAC_PERMISSIONS.md).
    current_user: User = Depends(
        require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR, UserRole.QUALITY])
    ),
    company_id: int = Depends(get_current_company_id),
):
    """Record an operation's totals from the office; it closes only when good + scrap cover
    every unit that reached it, otherwise it saves progress and stays open. quantity_complete
    is the absolute good total and quantity_scrapped an absolute scrap total that never lowers
    (a rise needs scrap_reason or scrap_reason_code_id); good above the floor's labor count
    needs quantity_override_reason; an API token may not raise scrap or close short (403).

    Owner ruling 1 (2026-11-05): a short count is reported as scrap with a reason, or the operation
    stays open -- never closed at the counted quantity. The decision is
    ``work_order_state_service.OperationAccounting.is_accounted`` (good + scrap cover every unit
    that reached the operation, upstream declared shorts excluded); a close stamps the short it
    declared on ``quantity_short_declared``.

    Refused before any write, in order: non-finite quantity **400**; terminal work order **409**;
    predecessors incomplete **400** (sequenced routings only: with sequential operations OFF no
    earlier operation ever blocks, a held one included; laser pools are exempt); bad ``quantity_complete`` / missing target
    **400**; already complete **400**; operation ON_HOLD **409** (other non-startable status
    **400**); a READY operation under a **draft** / **on-hold** work order **409** (completing it
    starts it); negative scrap **400**; a scrap rise by an API token **403** (owner decision
    2026-11-07 -- only a person declares scrap; a call with no scrap rise is unaffected); unknown /
    inactive scrap code **404** / **422**; a scrap rise without a reason **422**; good above what
    can reach the operation after upstream short closes **400**; good above the floor's labor
    evidence without ``quantity_override_reason`` **422** (an operation nobody clocked into needs no
    reason -- desk cleanup stays reason-free, and there is deliberately no labor gate here, unlike
    the shop-floor twin). On a SHORT close only: an API token **403** (a short whose scrap is
    already on record); anyone still clocked in without ``acknowledge_open_entries`` **409** naming
    them; an APPROVED open time entry **409**; a serialized work order with missing per-serial step
    records **409**; a later stage already holding more good than the declaration lets through
    **409**. Then required process-sheet steps **409** ``STEPS_INCOMPLETE``. A scrap rise entered
    against a good count below what the floor has since recorded is refused **409** (stale screen),
    and a standing API token may not record good above the floor's count (**403**).

    Nothing to change (same good, no scrap rise, still short) is a **200** "No change" that writes
    nothing -- not even the auto-start. A short close with ``acknowledge_open_entries`` clocks the
    named operators out with their quantities untouched (pieces they never reported are not
    counted) and lists them in ``closed_time_entries``; a full-count close never auto-closes
    anyone. Every call writes one quantity audit row; it is REQUIRED evidence (``log_required``,
    **503** with nothing saved when it cannot be written) whenever scrap rose, the close was short
    or good exceeded the floor's evidence.
    """
    # Reject non-finite quantities (NaN/Inf) up front: a plain float query param accepts
    # "nan"/"inf", and NaN slips past every `> 0`/`< 0` guard below (including the scrap-
    # reason guard), which would persist a reasonless NaN scrap on Postgres (compliance
    # auditor). Mirrors the shop-floor /production isnan/isinf guard.
    if (quantity_complete is not None and not math.isfinite(quantity_complete)) or (
        quantity_scrapped is not None and not math.isfinite(quantity_scrapped)
    ):
        raise HTTPException(status_code=400, detail="Quantity must be a valid number")
    operation = (
        db.query(WorkOrderOperation)
        .options(joinedload(WorkOrderOperation.work_order).joinedload(WorkOrder.part))
        .filter(WorkOrderOperation.id == operation_id, WorkOrderOperation.company_id == company_id)
        .first()
    )
    if not operation:
        raise HTTPException(status_code=404, detail="Operation not found")

    # SFI-1: serialize concurrent completers on the office/admin op-complete path
    # the same way the shop_floor twin does. Re-fetch the operation and its parent
    # work order under SELECT ... FOR UPDATE (consistent lock order: OPERATION
    # first, then WORK ORDER) so the over-completion guard AND the remaining-ops
    # "WO COMPLETE" decision below run against the freshest committed rows. Both
    # re-fetches stay scoped to the active company.
    operation = (
        db.query(WorkOrderOperation)
        .filter(WorkOrderOperation.id == operation_id, WorkOrderOperation.company_id == company_id)
        .with_for_update()
        .first()
    )
    if not operation:
        raise HTTPException(status_code=404, detail="Operation not found")

    # Re-fetch the parent WO under a row lock, scoped to the active company and
    # excluding soft-deleted WOs -- matching the shop_floor complete_operation
    # twin (the safer default: never complete operations against a deleted WO).
    work_order = None
    if operation.work_order_id is not None:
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
    # PR 4 (ledger, re-audit note b): a soft-deleted/missing parent WO is a 404 here,
    # exactly like the shop-floor twin — previously this path `work_order and ...`-
    # guarded every gate and would complete an orphaned operation against a deleted WO
    # with no gates evaluated.
    if not work_order:
        raise HTTPException(status_code=404, detail="Work order not found for this operation")

    # G6-A: refuse to complete an operation against a TERMINAL parent WO
    # (CANCELLED/CLOSED/COMPLETE) before any mutation -- mirrors the ON_HOLD 409 the
    # op-complete handlers already enforce. Without this, finalizing the last op of a
    # CANCELLED WO would resurrect it to COMPLETE via the shared finalizer and re-fire
    # FG receipt/backflush/cost rollup plus a COMPLETE audit row.
    if work_order.status in TERMINAL_WO_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=f"cannot complete operation: work order is {work_order.status.value}",
        )

    # Same shared predicate as the office start verb and the shop floor -- see the
    # note there. No `work_order` guard: the 404 above already returned for a missing
    # one, so a truthiness check here would be dead code implying a reachable case.
    if operation_blocked_by_predecessors(db, operation):
        raise HTTPException(status_code=400, detail=MSG_PREDECESSORS_INCOMPLETE)

    target_qty = operation_target_quantity(operation, work_order)
    try:
        validate_operation_quantity(quantity_complete, target_qty)
    except WorkOrderStateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Re-checked under the lock so a concurrent completer that already flipped
    # this op to COMPLETE is rejected here rather than losing its update.
    if operation.status == OperationStatus.COMPLETE:
        raise HTTPException(status_code=400, detail="Operation is already complete")

    # QG-5 / BLK-1: refuse to complete an ON_HOLD (or otherwise non-startable)
    # operation, identical to the shop_floor twin. Previously this path force-set
    # ANY non-IN_PROGRESS status (incl. ON_HOLD) to IN_PROGRESS and completed it,
    # silently lifting a quality/material hold and leaving its blocker open.
    if operation.status not in (OperationStatus.IN_PROGRESS, OperationStatus.READY):
        if operation.status == OperationStatus.ON_HOLD:
            raise HTTPException(status_code=409, detail="Operation is on hold and cannot be completed")
        raise HTTPException(status_code=400, detail=f"Cannot complete operation with status: {operation.status.value}")

    # Completing a READY operation STARTS it (the auto-start below), so it passes the
    # start gate first -- identical to the shop-floor twin: a READY operation under a
    # DRAFT or ON_HOLD work order is refused 409 with the start verbs' text, before the
    # quantity and accounting checks below, any write and any inventory effect (this path
    # used to book stock on a held job). A "No change" or progress-only submit on such an
    # operation is refused here too: a state conflict outranks a no-op, and the partial
    # branch auto-starts. An IN_PROGRESS operation is NOT gated. Terminal was refused above.
    if operation.status != OperationStatus.IN_PROGRESS:
        start_blocked_reason = work_order_start_blocker(work_order)
        if start_blocked_reason:
            raise HTTPException(status_code=409, detail=start_blocked_reason)

    # ---- Input checks (owner ruling 1). Every one of them runs before the first write;
    # this path used to set quantity_complete and only then refuse a bad scrap value. ----
    if quantity_scrapped is not None and quantity_scrapped < 0:
        raise HTTPException(status_code=400, detail="quantity_scrapped cannot be negative")
    # The scrap TOTAL never lowers (it used to be an overwrite that could zero scrap the
    # floor had recorded, and null its reason). A value below what is recorded is a no-op
    # for scrap; a rise is the declared delta and must carry a reason or a code.
    stored_scrap = float(operation.quantity_scrapped or 0)
    new_scrap = max(stored_scrap, float(quantity_scrapped)) if quantity_scrapped is not None else stored_scrap
    scrap_delta = new_scrap - stored_scrap
    # Owner decision 2026-11-07: a standing API token may not declare scrap -- a rise is
    # refused here, before the scrap code is resolved, the reason asked for, or any
    # quantity / accounting refusal below (the gates' start rung above still answers
    # first). A token's call with no scrap rise is unchanged.
    if api_token_declares_scrap(current_user, scrap_delta):
        raise HTTPException(status_code=403, detail=API_TOKEN_SCRAP)
    # Lean Phase 1: resolve the structured code BEFORE any mutation (404 unknown /
    # cross-tenant, 422 inactive). None passes through untouched.
    scrap_code = resolve_scrap_reason_code_or_http(db, company_id, scrap_reason_code_id)
    has_reason_text = bool(scrap_reason and scrap_reason.strip())
    if scrap_delta > QTY_EPSILON and not (has_reason_text or scrap_code is not None):
        raise HTTPException(status_code=422, detail=MSG_SCRAP_REASON_OR_CODE_REQUIRED)

    # PR 4 (ledger): the good total is resolved ONCE under the lock and reused for the
    # accounting, the steps gate and the store below -- gating and storing can never
    # diverge. ABSOLUTE verb (DUP-3 / SFI-5): max(existing, requested, evidence), capped
    # at target, so the office can never lower an operation below durable evidence.
    stored_good = float(operation.quantity_complete or 0)
    resolved_quantity = resolve_absolute_operation_quantity(db, operation, quantity_complete, target_qty)
    acct = operation_accounting(work_order, operation, good=resolved_quantity, scrapped=new_scrap)
    # Good above what can reach the operation once upstream closes declared a short.
    if resolved_quantity > acct.ceiling + QTY_EPSILON:
        raise HTTPException(
            status_code=400,
            detail=ceiling_exceeded_message(operation, resolved_quantity, acct),
        )
    # INT7: recording more good than the floor counted is a desk assertion -- allowed, but
    # only with a stated reason, written as REQUIRED audit evidence below. An operation
    # nobody ever clocked into has no floor count to exceed: desk cleanup of never-clocked
    # work stays reason-free (the owner's floor-requires-labor / office-exempt asymmetry).
    recorded_good = resolve_absolute_operation_quantity(db, operation, 0.0, target_qty)
    # INT5 (office): a scrap rise submitted with a good count BELOW what the floor has since
    # recorded was worked out on a stale screen -- the scrap would cover units that are now
    # good. Refused rather than over-stating scrap (and the tied-material consumption read
    # from it). A rise with a current count is still free to record replacement scrap.
    if scrap_delta > QTY_EPSILON and quantity_complete < recorded_good - QTY_EPSILON:
        raise HTTPException(status_code=409, detail=stale_scrap_message(operation, quantity_complete, recorded_good))
    override_reason = (quantity_override_reason or "").strip() or None
    asserted_above_recorded = (
        resolved_quantity > recorded_good + QTY_EPSILON
        and operation.id is not None
        and operation_has_labor_evidence(db, operation.id, company_id)
    )
    # This PR's credential rule: booking more good than the floor counted is a judgment a
    # named person makes, like a short close -- refused for a standing API token before the
    # reason is even asked for (a crew-station badge token is a person and passes).
    if asserted_above_recorded and is_api_token_credential(current_user):
        raise HTTPException(status_code=403, detail=API_TOKEN_COUNT_JUDGMENT)
    if asserted_above_recorded and override_reason is None:
        raise HTTPException(status_code=422, detail=override_reason_required_message(operation, recorded_good))

    # ---- The accounting decision. ----
    is_fully_complete = acct.is_accounted
    if not is_fully_complete and abs(resolved_quantity - stored_good) <= QTY_EPSILON and scrap_delta <= QTY_EPSILON:
        # SF9: nothing would change and the operation stays open. Write NOTHING -- not
        # the auto-start, not an audit row -- so an unchanged desk submit can never
        # lift a READY operation (and its work order) onto the floor.
        return {
            "message": office_no_change_message(operation),
            "is_fully_complete": False,
            "operation": _office_completion_operation_payload(operation, acct),
            "closed_time_entries": [],
            "quality_exceptions": [],
        }
    closing_short = is_fully_complete and acct.closing_short > QTY_EPSILON

    open_entries: list[TimeEntry] = []
    missing_steps: Optional[list] = None
    if closing_short:
        # Owner decision 2026-11-07 (its close half): a standing API token may close a full
        # count, never short. Reached only when the short's scrap is already on record -- a
        # scrap rise was refused API_TOKEN_SCRAP above. (``is_api_token_credential`` -- a
        # crew-station badge token is a person.)
        if is_api_token_credential(current_user):
            raise HTTPException(status_code=403, detail=API_TOKEN_SHORT_CLOSE)
        # SF4: a short close must not land while anyone is still clocked in -- their
        # unreported pieces would silently become the shortfall. The office verb has no
        # caller entry of its own, so EVERY open entry counts. With the acknowledgement the
        # close clocks them out below, quantities untouched.
        open_entries = (
            db.query(TimeEntry)
            .options(joinedload(TimeEntry.user))
            .filter(
                TimeEntry.operation_id == operation.id,
                TimeEntry.company_id == company_id,
                TimeEntry.clock_out.is_(None),
            )
            .order_by(TimeEntry.clock_in.asc())
            .all()
        )
        if open_entries and not acknowledge_open_entries:
            names = [
                operator_display_name(entry.user.first_name, entry.user.last_name) if entry.user else None
                for entry in open_entries
            ]
            raise HTTPException(
                status_code=409,
                detail=others_clocked_in_message(
                    operation, [name or "Another operator" for name in names], office=True
                ),
            )
        # Approval is the immutability boundary: the acknowledged close writes clock_out and
        # duration on every open entry, so an APPROVED one is refused before any write.
        approved_open = [entry for entry in open_entries if entry.approved is not None]
        if approved_open:
            raise HTTPException(status_code=409, detail=approved_open_entry_message(operation, approved_open))
        # INT6: scrapped serials can never satisfy the per-serial step gate, and there is
        # no serial-level scrap record yet -- refuse explicitly rather than with the
        # generic STEPS_INCOMPLETE. Force-complete stays the supervisor path.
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
        # Declaring this short lowers what can reach the later stages of its chain (and the
        # assembly a component chain feeds): refused when one already holds more good.
        strand = accounting_change_strands(
            work_order,
            active_work_order_operations(work_order),
            changed=operation,
            status=OperationStatus.COMPLETE,
            quantity_short_declared=acct.closing_short,
            quantity_complete=resolved_quantity,
            quantity_scrapped=new_scrap,
        )
        if strand is not None:
            raise HTTPException(status_code=409, detail=accounting_strand_message(strand))

    # Process-sheet completion gate (PR 3): IDENTICAL to the shop-floor twin — an
    # ungated office/admin completion path would let anyone bypass the objective-
    # evidence requirement. When THIS request CLOSES the operation, every required
    # (non-INSTRUCTION) snapshot step must carry a live (non-superseded) conforming
    # record — per serial on a serialized WO. Evaluated under the same row lock;
    # progress updates and zero-step operations are unaffected.
    if is_fully_complete:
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
    old_operation_status = operation.status.value if operation.status else None
    old_work_order_status = work_order.status.value if work_order and work_order.status else None
    old_quantity_values = {
        "quantity_complete": stored_good,
        "quantity_scrapped": stored_scrap,
        "scrap_reason": operation.scrap_reason,
        "scrap_reason_code_id": operation.scrap_reason_code_id,
        "quantity_short_declared": operation.quantity_short_declared,
    }
    work_order_completed = False
    # PERF-5: tracks whether the scheduling refresh ran (it runs with commit=False,
    # so the WC cache must be invalidated by us after the terminal commit succeeds).
    work_centers_refreshed = False

    # Auto-start a READY op (consistent with the shop_floor twin). ON_HOLD is no
    # longer reachable here -- it was refused above. This IS a start, which is why the
    # work-order start gate ran above for a READY operation.
    if operation.status != OperationStatus.IN_PROGRESS:
        operation.status = OperationStatus.IN_PROGRESS
        if not operation.actual_start:
            operation.actual_start = datetime.utcnow()
            operation.started_by = current_user.id

    operation.quantity_complete = resolved_quantity
    if scrap_delta > QTY_EPSILON:
        operation.quantity_scrapped = new_scrap
        # Never-clear semantics, like every other scrap writer: a reason or code describes
        # the scrap this call ADDED and is never nulled by one that carries none.
        if has_reason_text:
            operation.scrap_reason = scrap_reason
        if scrap_code is not None:
            operation.scrap_reason_code_id = scrap_code.id
    operation.updated_at = datetime.utcnow()
    if is_fully_complete:
        record_short_declaration(operation, acct)
    sync_laser_nest_from_operation(operation)

    if is_fully_complete:
        operation.status = OperationStatus.COMPLETE
        operation.actual_end = datetime.utcnow()
        operation.completed_by = current_user.id

    # work_order is the row already locked above; don't re-derive it from the
    # (unlocked, unscoped) relationship. The shared finalizer owns the rollup
    # (DUP-5): remaining-ops decision, COMPLETE-vs-release, actual_start/actual_end
    # stamping, qty sync, current_operation_id; it returns the WCs to refresh.
    affected_work_centers = {operation.work_center_id}
    if is_fully_complete:
        affected_work_centers |= finalize_operation_completion(db, work_order, operation)
        work_order_completed = work_order.status == WorkOrderStatus.COMPLETE
    else:
        # Partial progress: lift a RELEASED WO to IN_PROGRESS / stamp actual_start
        # and roll partial qty up without forcing a completion rollup.
        begin_operation_progress(work_order, operation)

    sync_work_order_quantity_complete(
        work_order,
        operation,
        all_operations_complete=work_order.status == WorkOrderStatus.COMPLETE,
    )
    work_order.updated_at = datetime.utcnow()

    # A short close the caller acknowledged clocks everyone still on the operation out,
    # with their quantities UNTOUCHED (nothing is credited to anyone) -- exactly the
    # shop-floor twin's auto-close. A full-count office close never auto-closes: a stale
    # clock-out later is labor-only (the clock-out verb refuses pieces on a COMPLETE op).
    closed_time_entries: list[dict] = []
    if closing_short and open_entries:
        closed_at = datetime.utcnow()
        for entry in open_entries:
            entry.clock_out = closed_at
            entry.clock_out_source = "operation_complete"  # TimeEntryClockOutSource (provenance)
            if entry.clock_in:
                entry.duration_hours = (closed_at - entry.clock_in).total_seconds() / 3600.0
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
        # COST-3 (Batch 7, OPT-IN): the just-closed entries' hours roll into the
        # operation and work order, summed across every operator.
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
                "labor-cost flag read failed on office complete of WO %s; completion is unaffected",
                work_order.id,
            )
            rollup_hours = False
        if rollup_hours:
            rollup_labor_hours_for_closed_entries(work_order, operation, open_entries)

    if is_fully_complete:
        scheduling_service = SchedulingService(db, company_id)
        # PERF-5: commit=False joins this scheduling refresh into the handler's single
        # unit of work, so the WO/op state change is committed atomically with the
        # audit rows / FG receipt / cost rollup / quality exceptions written below (the
        # old default commit=True committed the state change mid-handler -- a crash
        # before the terminal commit left a completed WO with no audit/inventory/cost).
        # commit=False skips the in-service WC cache invalidation, so we do it
        # ourselves after the terminal commit succeeds.
        scheduling_service.update_availability_rates(
            work_center_ids=[wc_id for wc_id in affected_work_centers if wc_id],
            horizon_days=90,
            commit=False,
        )
        work_centers_refreshed = True

    # Audit on the tamper-evident chain, BEFORE the terminal commit so the rows commit
    # atomically with the change. The flush keeps a StaleDataError out of the audit
    # savepoint (invariant 4).
    db.flush()
    audit = AuditService(db, current_user, request)
    new_quantity_values = {
        "quantity_complete": float(operation.quantity_complete or 0),
        "quantity_scrapped": float(operation.quantity_scrapped or 0),
        "scrap_reason": operation.scrap_reason,
        "scrap_reason_code_id": operation.scrap_reason_code_id,
        "quantity_short_declared": operation.quantity_short_declared,
    }
    # ONE quantity row on every call (the full close used to record only a status change,
    # so the counts it was decided on were nowhere on the chain), carrying the accounting.
    quantity_row = {
        "action": audit.ACTIONS["UPDATE"],
        "resource_type": "work_order_operation",
        "resource_id": operation.id,
        "resource_identifier": operation.operation_number,
        "description": (
            f"{'Completed' if is_fully_complete else 'Updated'} operation {operation.operation_number} "
            f"from the office. Qty: {round(resolved_quantity, 6):g}/{round(target_qty, 6):g}, "
            f"scrapped {round(new_scrap, 6):g}"
            + (f". Override reason: {override_reason}" if asserted_above_recorded else "")
        ),
        "old_values": old_quantity_values,
        "new_values": new_quantity_values,
        "extra_data": {
            "changes": {
                key: {"old": old_quantity_values[key], "new": new_quantity_values[key]}
                for key in new_quantity_values
                if old_quantity_values[key] != new_quantity_values[key]
            },
            **accounting_extra_data(acct),
            "unaccounted_after": acct.unaccounted,
            "closed_short": closing_short,
            "asserted_above_recorded": asserted_above_recorded,
            "recorded": recorded_good,
            "override_reason": override_reason if asserted_above_recorded else None,
            "acknowledged_open_entries": [entry.id for entry in open_entries] if closing_short else [],
        },
    }
    # REQUIRED evidence (invariant 2, fail-closed) whenever this call declared scrap, closed
    # short, or asserted more good than the floor recorded: such a write landing without its
    # row is the outcome ruling 1 exists to prevent, so the whole unit rolls back with a 503.
    if scrap_delta > QTY_EPSILON or closing_short or asserted_above_recorded:
        with required_audit(db, COMPLETION_AUDIT_UNAVAILABLE):
            audit.log_required(**quantity_row)
    else:
        audit.log(**quantity_row)
    if is_fully_complete:
        audit.log_status_change(
            resource_type="work_order_operation",
            resource_id=operation.id,
            resource_identifier=operation.operation_number,
            old_status=old_operation_status,
            new_status=OperationStatus.COMPLETE.value,
            description=(f"Completed operation {operation.operation_number} on WO {work_order.work_order_number}"),
            extra_data=accounting_extra_data(acct),
        )

    # Material consumption (incremental): deplete THIS operation's tied material the
    # moment the operation is COMPLETE rather than at work-order completion (one laser
    # operation = one nest = one sheet). Its input is the accounted count (good + scrap),
    # never an asserted target. A terminal parent WO was refused with a 409 above, so a
    # finished / cancelled job never consumes. Writes NOTHING for an untied operation; the
    # whole-WO reconcile below stays the self-heal. Placed BEFORE the work-order-completion
    # block so apply_completion_cost_rollup picks up these ledger rows on this request. The
    # db.flush() above keeps an autoflush StaleDataError out of the engine's per-allocation
    # savepoint, where it would be recorded as an ALLOCATION_CONSUMPTION_FAILED row instead
    # of surfacing as a 409.
    if is_fully_complete:
        apply_operation_completion_inventory_effects(
            db, work_order, operation, user_id=current_user.id, company_id=company_id, audit=audit
        )

    if work_order_completed:
        audit.log_status_change(
            resource_type="work_order",
            resource_id=work_order.id,
            resource_identifier=work_order.work_order_number,
            old_status=old_work_order_status,
            new_status=WorkOrderStatus.COMPLETE.value,
        )

    # EVT-2: emit the uniform completion OperationalEvents in-process (before the
    # terminal commit). This office op-complete path previously emitted NO
    # OperationalEvent, so AI/realtime consumers never saw a completion from it.
    if is_fully_complete:
        emit_operation_completed_event(
            db,
            company_id=company_id,
            work_order=work_order,
            operation=operation,
            user_id=current_user.id,
            source_module="work_orders",
        )
    if work_order_completed:
        emit_work_order_completed_event(
            db,
            company_id=company_id,
            work_order=work_order,
            user_id=current_user.id,
            source_module="work_orders",
        )
        # Batch 6 / rank 9 (INV-1/INV-2/INV-3/TRACE-2/TRACE-3): FG receipt (always,
        # lot-only, idempotent) + gated backflush, atomic with this completion. The FG
        # quantity is the header the finalizer set -- after a declared short, what
        # actually left the last stage.
        apply_completion_inventory_effects(db, work_order, user_id=current_user.id, company_id=company_id, audit=audit)
        # Batch 7 / rank 10 (COST-1/COST-2/COST-4/COST-5): OPT-IN labor hour +
        # actual-cost + JobCost rollup, atomic with this completion. No-op + pre-Batch-7
        # behavior when the flag is OFF.
        apply_completion_cost_rollup(db, work_order, company_id=company_id, user_id=current_user.id, audit=audit)

    # Batch 4 / rank 7 (QG-1/3, BLK-2): warn-and-record on a true completion only.
    # Read-only evaluation against the locked op + WO; each unsatisfied gate gets a
    # tamper-evident audit row + warning event committed atomically below. Never blocks.
    quality_exceptions: list[QualityException] = []
    if is_fully_complete:
        quality_exceptions = evaluate_and_record_completion_quality_exceptions(
            db,
            company_id=company_id,
            work_order=work_order,
            operation=operation,
            audit=audit,
            user=current_user,
            source="complete_operation",
        )
    # Batch 7 data-quality signal (no_labor_recorded): on WO COMPLETE, flag any
    # zero-labor operation on the SAME quality_exceptions channel. Fires REGARDLESS of
    # the cost-rollup flag; warn-only.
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
    # parent iff every laser child is now terminal. Signal-only -- we do NOT
    # auto-complete the parent (parent/child WOs are not operation-coupled). Fires only
    # when ALL children are terminal, which becomes true exactly once (last child
    # flips); idempotent completion + non-reopening reconcile => records at most once.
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
        # A concurrent completer committed a newer version of the operation/WO
        # between our locked read and this commit (version_id_col mismatch).
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="This operation was modified concurrently. Refresh and retry the completion.",
        ) from exc

    # PERF-5: the scheduling refresh ran with commit=False (joined to this handler's
    # unit of work), so it skipped the in-service WC cache invalidation -- do it here,
    # after the terminal commit succeeded, so the cache reflects the freed capacity.
    if work_centers_refreshed:
        invalidate_work_centers_cache()

    # EVT-3: on WO COMPLETE, enqueue the tenant-scoped notification + webhook
    # dispatch in the ARQ worker. After commit + best-effort.
    if work_order_completed:
        enqueue_work_order_completion_signals(work_order_id=work_order.id, company_id=company_id, status="COMPLETE")

    safe_broadcast(
        broadcast_work_order_update,
        work_order.id,
        {
            "event": "operation_completed",
            "operation_id": operation.id,
            "status": work_order.status.value if hasattr(work_order.status, "value") else work_order.status,
            "is_fully_complete": is_fully_complete,
        },
        company_id=company_id,
    )
    safe_broadcast(
        broadcast_dashboard_update,
        {
            "event": "operation_completed",
            "work_order_id": work_order.id,
            "operation_id": operation.id,
            "is_fully_complete": is_fully_complete,
        },
        company_id=company_id,
    )
    if operation.work_center_id:
        safe_broadcast(
            broadcast_shop_floor_update,
            operation.work_center_id,
            {
                "event": "operation_completed",
                "work_order_id": work_order.id,
                "operation_id": operation.id,
                "is_fully_complete": is_fully_complete,
            },
            company_id=company_id,
        )
    return {
        "message": "Operation completed" if is_fully_complete else "Progress updated",
        # False means "saved, still open": the units still unaccounted are in
        # operation.quantity_unaccounted, and the client says so instead of "completed".
        "is_fully_complete": is_fully_complete,
        "operation": _office_completion_operation_payload(operation, acct),
        # The open entries a SHORT close the caller acknowledged clocked out ([] otherwise).
        "closed_time_entries": closed_time_entries,
        # Warn-and-record (Batch 4 / rank 7): unsatisfied quality gates at completion.
        "quality_exceptions": [exc.as_dict() for exc in quality_exceptions],
    }


def _office_completion_operation_payload(operation: WorkOrderOperation, acct: OperationAccounting) -> dict:
    """The ``operation`` block of the office op-complete response (owner ruling 1).

    ``acct`` is the accounting the call was decided on, so ``upstream_quantity_short``
    (units of the target that never reached the operation) and ``quantity_unaccounted``
    (received units still neither good nor scrapped) are the figures the server used.
    """
    status_value = operation.status.value if hasattr(operation.status, "value") else operation.status
    return {
        "id": operation.id,
        "status": status_value,
        "quantity_complete": float(operation.quantity_complete or 0),
        "quantity_scrapped": float(operation.quantity_scrapped or 0),
        "upstream_quantity_short": acct.upstream_short,
        "quantity_unaccounted": acct.unaccounted,
        "quantity_short_declared": operation.quantity_short_declared,
    }
