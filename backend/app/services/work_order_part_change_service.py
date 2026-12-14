"""Changing the part a work order builds (``POST /work-orders/{id}/change-part`` and ``/bulk-change-part``).

Until this verb a work order's ``part_id`` was never rewritten. It exists because whole batches of
DRAFT jobs get built on a mistyped part number: each one already carries its own unit #, customer
PO, serials in notes and due date, so recreating them is the expensive and error-prone repair. The
change re-points the job at the right part instead -- and only while nothing has happened to it that
belongs to the old part.

**Eligibility** (each failed rule is one plain-English blocker; every one that applies is reported):

1. the work order is live and in the active company (else "Work order not found");
2. it is DRAFT or RELEASED;
3. it is not a laser nest work order and has no live laser child work order;
4. no operation has recorded work (``operation_action_gates.operation_ids_with_recorded_work`` --
   good, scrap, a start, any labor), and no labor is booked against the work order itself;
5. the header's ``quantity_complete`` and ``quantity_scrapped`` are zero;
6. nothing moved on the inventory ledger for it, in any of the work-order ledger shapes
   (``app.db.ledger_filter.work_order_ledger_filter``);
7. it carries no live (not CANCELLED) material tie -- lot pins and reservations live there;
8. it does not already build the requested part;
9. the part change log does not name it (where a change to its current part was made or
   verified: that record would otherwise describe a job that no longer builds that part);
10. no quality or shipping record names it (:func:`record_blockers`: a first article inspection, a
    live NCR, a live shipment, a certificate of conformance, a customer complaint, or an RMA that
    names it as the replacement job) -- each records the part the job builds now;
11. with ``rebuild_operations``: on a DRAFT, nothing else refers to the steps that would be deleted
    (:func:`rebuild_blockers`); on a RELEASED job, every old step can be skipped
    (:func:`released_rebuild_blockers`).

**Record correction** (``correct_recorded_work``, owner decision 2026-12-14). A job that has
already STARTED may have its part number corrected when the floor physically built the right part
and only the ERP record named the wrong one -- a traceable record correction (AS9100D 7.5.3), not a
product change. Request level, before anything else (after the API-token refusal): **403**
:data:`RECORD_CORRECTION_ADMIN_ONLY` unless the caller is an Admin (a superuser / Platform Admin
passes, as ``require_role`` lets them), and **409** :data:`RECORD_CORRECTION_NO_REBUILD` with
``rebuild_operations`` -- a correction never rebuilds the steps. With the flag:

* WAIVED (reported in the ``recorded_work_kept`` warning instead, never a blocker): an IN_PROGRESS
  status (DRAFT / RELEASED stay allowed); rule 4 (recorded work on the steps, labor on the job);
  rule 5 (header quantities); rule 6, except the finished-goods receipt of the work order's CURRENT
  part (``reference_type='work_order'`` on its ``part_id`` -- :data:`FG_OF_CURRENT_PART`, still a
  blocker); rule 7 (ties name material for the job, not the part).
* STILL BLOCKED, unchanged text: rules 1, 3, 8, 9 and 10. ON_HOLD and every terminal status are
  refused (:data:`CORRECTABLE_STATUSES`). Also blocked: any SPC measurement naming the job or a
  step (:data:`SPC_MEASUREMENTS_RECORDED` -- it sits on the old part's characteristic and control
  chart), and any step with recorded work that is NOT finished whose component figures the new
  part's BOM would give differently (:func:`kept_step_figure_conflicts`, naming the steps).
  ``/production`` replay receipts do not block: they name an operation, not a part.

The change itself is the no-rebuild change. The component re-derivation never rewrites the
``component_quantity`` of a step with recorded work or a finished status (COMPLETE / SKIPPED) -- for
every caller, the reconciling GET included, so the kept figures survive the next read. Only the
QUANTITY is kept: linking a NULL ``component_part_id`` from the step's name, and refreshing the
component number / name, still apply to every step that is not SKIPPED. The required audit row
additionally carries ``record_correction: true`` and ``recorded_work``
(:func:`recorded_work_summary`: each worked step's id, number, status, counts and component part /
quantity; the labor, ledger, tie, captured-value, inspection sign-off and production-receipt counts;
the distinct parts the ledger rows moved; and the header quantities). Nothing recorded moves: no
step status, count, time entry, ledger row or tie is touched, no step is promoted.
Without the flag every rule above applies exactly as written.

**Target part** (request level): same company, not deleted, active, manufactured or assembly. With
``rebuild_operations`` the new part must give the rebuild something to copy -- at least one ACTIVE
operation on its own released routing, or (an assembly or a part with an active BOM) on a BOM
component's -- and every process sheet those steps attach must have a released revision.

**What the change does**: ``part_id`` (and the relationship), ``bom_id`` through the create doors'
``pin_work_order_bom``, the stored component requirements through
``_reconcile_operation_component_quantities``. With ``rebuild_operations`` (owner decision
2026-12-14) the new part's routing is copied through ``create_routing_operations_for_work_order`` --
the create door's own function, so process-sheet snapshots and the assembly expansion come along --
and the old steps go two different ways:

* **DRAFT**: deleted and replaced (with their process-sheet snapshot, which is plan, not record). A
  draft's plan is still being built; :func:`rebuild_blockers` refuses when any record refers to them.
* **RELEASED**: never deleted. Every old step that is not already SKIPPED is skipped through
  ``routing_change_service.mark_operation_skipped`` (the routing-change verbs' one stamp: who, when,
  and the change ``reason`` as ``skip_reason``), and the new steps are appended AFTER them (their
  sequences shifted above the highest old one; ``operation_number`` is an identifier and is copied
  as the routing has it). The released traveler keeps its history. The job then promotes through
  ``promote_ready_operations`` (the one rule).

A rebuild that would create no step -- the new part's routing has no ACTIVE operation to copy -- or
that would hit a process sheet with no released revision is refused 409 at request level, before
any mutation and in the dry run too (:func:`assert_rebuild_possible`), for a draft and a released job
alike: no job is ever left with zero steps.

Material requirements and MRP demand read ``bom_for_work_order`` at read time, so they follow the
new pin with nothing stored to recompute. The stored cost estimates do NOT follow:
``WorkOrder.estimated_cost`` and any ``JobCost`` estimate are not re-derived (the audit row of a
released job says so). Nothing else on the header moves: customer, PO, unit number, notes, special
instructions, due date, priority and serials are the reason the job is kept rather than recreated.
Other rows that still point at the job (MRP supply links and actions, quotes and quote lines, job-
filed documents) are not touched; their counts are recorded on the audit row.

Locks: each work order's operation rows (ascending id), then the work order row, through
``routing_change_service.lock_work_order``; a batch takes them in ascending work-order id. Eligibility
is re-judged under the locks -- the preview is never the authorization. The service flushes but never
commits; the audit rows (one REQUIRED row per work order) are written after every mutation, because
the audit chain lock is global.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_WORK_ORDER_PART_CHANGE, is_api_token_credential
from app.db.ledger_filter import work_order_ledger_filter
from app.db.tenant_filter import tenant_query
from app.models.bom import BOM
from app.models.customer_complaint import CustomerComplaint, ReturnMaterialAuthorization
from app.models.document import Document
from app.models.inventory import InventoryTransaction
from app.models.job_costing import CostEntry, JobCost
from app.models.laser_nest import LaserNest
from app.models.mrp import MRPAction, MRPSupplyLink
from app.models.operational_event import OperationalEvent
from app.models.part import ENGINEERING_PART_TYPES, Part, normalize_part_type_value, uom_label
from app.models.process_sheet import OperationStepRecord, WOOperationStep
from app.models.production_receipt import ProductionReceipt
from app.models.quality import FirstArticleInspection, NonConformanceReport
from app.models.quote import Quote, QuoteLine
from app.models.shipping import CertificateOfConformance, Shipment
from app.models.spc import SPCMeasurement
from app.models.time_entry import TimeEntry
from app.models.user import User, UserRole
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus, WorkOrderType
from app.models.work_order_blocker import WorkOrderBlocker
from app.models.work_order_material import AllocationStatus, WorkOrderMaterialAllocation
from app.services import routing_change_service
from app.services.audit_service import AuditService
from app.services.operation_action_gates import operation_ids_with_recorded_work
from app.services.part_change_service import work_order_reference_refusal
from app.services.work_order_process_sheet_service import released_routing_steps
from app.services.work_order_state_service import (
    QTY_EPSILON,
    active_operation_id,
    is_laser_dispatch_work_order,
    promote_ready_operations,
)

PART_CHANGE_AUDIT_UNAVAILABLE = "The audit record for this part change could not be saved; nothing was changed. Retry."
WORK_ORDER_NOT_FOUND = "Work order not found"
PART_NOT_FOUND = "Part not found"
INELIGIBLE_MESSAGE = "This work order's part cannot be changed"
WORK_ORDER_VERSION_CONFLICT = "Work order was modified by someone else. Refresh and try again."
TARGET_INACTIVE = "The new part is inactive. Activate it before moving work orders onto it."
TARGET_WRONG_TYPE = "A work order can only build a manufactured or assembly part; the new part is a {part_type} part."
SAME_PART = "This work order already builds that part."
NO_ROUTING_TO_REBUILD = (
    "The new part has no released routing with an active operation (and no BOM component with one), so there "
    "are no steps to rebuild from. Release a routing for it, or change the part without rebuilding the steps."
)
REBUILD_SHEET_UNAVAILABLE = (
    "The new part's routing step {operation} uses process sheet {sheet_number}, which has no released revision, "
    "so the steps cannot be rebuilt. Nothing was changed. Release a revision or detach the sheet from the "
    "routing, or change the part without rebuilding the steps."
)
REBUILD_NO_STEPS = (
    "{work_order}: the new part's routing produced no steps, and a work order may not be left with no step. "
    "Nothing was changed. Change the part without rebuilding the steps."
)
CHANGEABLE_STATUSES = (WorkOrderStatus.DRAFT, WorkOrderStatus.RELEASED)
# A record correction may also correct a job that is running (owner decision 2026-12-14).
CORRECTABLE_STATUSES = (WorkOrderStatus.DRAFT, WorkOrderStatus.RELEASED, WorkOrderStatus.IN_PROGRESS)
RECORD_CORRECTION_ADMIN_ONLY = (
    "Only an Admin can correct the part number on a work order that already has recorded work."
)
RECORD_CORRECTION_NO_REBUILD = (
    "A record correction keeps the work order's steps as they are; it cannot rebuild them. Turn off rebuilding the "
    "steps."
)
FG_OF_CURRENT_PART = "Finished goods of the current part have been received for this work order."
SPC_MEASUREMENTS_RECORDED = (
    "{n} SPC measurement(s) were recorded on this work order under its current part's characteristics; correcting "
    "the part would leave them on the wrong part's control chart."
)
KEPT_STEP_FIGURES_DIFFER = (
    "{steps} {verb} recorded work and {verb_not} finished, and the component figures {pronoun} carry differ from "
    "what {part_number}'s BOM gives ({details}). A record correction keeps a worked step's component quantity, so "
    "the step would keep counting against the old part's figure: finish or correct {object} first."
)
CORRECTION_STATUS_BLOCKER = (
    "Only a draft, released or in-progress work order can have its part number corrected; this one is {status}."
)


@dataclass
class PartChangeOutcome:
    """What one work order's change wrote (flushed, not yet audited or committed)."""

    work_order: WorkOrder
    old_part_id: Optional[int]
    old_part_number: Optional[str]
    old_bom_id: Optional[int]
    new_bom_id: Optional[int]
    operations_rebuilt: bool
    operations_before: list[dict] = field(default_factory=list)
    operations_after: list[dict] = field(default_factory=list)
    process_sheet_snapshot: list[dict] = field(default_factory=list)
    promoted_operation_ids: list[int] = field(default_factory=list)
    skipped_operation_ids: list[int] = field(default_factory=list)
    # "deleted" (DRAFT rebuild) or "skipped" (RELEASED rebuild); None without a rebuild.
    old_operations_disposition: Optional[str] = None
    linked_records: dict[str, int] = field(default_factory=dict)
    estimates_not_rederived: Optional[dict] = None
    old_version: Optional[int] = None
    # Record correction only (``correct_recorded_work``): the recorded work kept as it is.
    record_correction: bool = False
    recorded_work: Optional[dict] = None


@dataclass
class EligibilityRow:
    """One requested id's eligibility, judged by :func:`judge_work_order`."""

    work_order_id: int
    work_order: Optional[WorkOrder]
    old_part: Optional[Part]
    blockers: list[str]
    warnings: list[dict]
    # Captured when the job is judged: after a committed change ``work_order.part_id`` is the NEW part.
    old_part_id: Optional[int] = None

    @property
    def eligible(self) -> bool:
        return not self.blockers


def _status_value(status: Any) -> str:
    return str(getattr(status, "value", status))


def refuse_api_token(user: User) -> None:
    """403 every standing API token -- the dry run included (a person's judgment, like a routing change)."""
    if is_api_token_credential(user):
        raise HTTPException(status_code=403, detail=API_TOKEN_WORK_ORDER_PART_CHANGE)


def _is_admin(user: User) -> bool:
    """Admin, or a superuser / Platform Admin -- the principals ``require_role`` always waves through."""
    return bool(user.is_superuser) or user.role in (UserRole.ADMIN, UserRole.PLATFORM_ADMIN)


def refuse_record_correction(user: User, *, correct_recorded_work: bool, rebuild_operations: bool) -> None:
    """The record correction's request-level refusals (the dry run included); a no-op without the flag.

    403 :data:`RECORD_CORRECTION_ADMIN_ONLY` for anyone but an Admin (the routes admit Managers), then
    409 :data:`RECORD_CORRECTION_NO_REBUILD` with ``rebuild_operations``.
    """
    if not correct_recorded_work:
        return
    if not _is_admin(user):
        raise HTTPException(status_code=403, detail=RECORD_CORRECTION_ADMIN_ONLY)
    if rebuild_operations:
        raise HTTPException(status_code=409, detail=RECORD_CORRECTION_NO_REBUILD)


# --------------------------------------------------------------------------- target part


def resolve_target_part(db: Session, company_id: int, new_part_id: int) -> Part:
    """The live target part, or 404 (another company's / deleted / absent) / 409 (inactive, wrong type)."""
    part = (
        tenant_query(db, Part, company_id)
        .filter(Part.id == new_part_id, Part.is_deleted == False)  # noqa: E712
        .first()
    )
    if part is None:
        raise HTTPException(status_code=404, detail=PART_NOT_FOUND)
    if not part.is_active:
        raise HTTPException(status_code=409, detail=TARGET_INACTIVE)
    part_type = normalize_part_type_value(part.part_type)
    if part_type not in {t.value for t in ENGINEERING_PART_TYPES}:
        raise HTTPException(status_code=409, detail=TARGET_WRONG_TYPE.format(part_type=part_type or "unknown"))
    return part


def _active_bom(db: Session, part_id: int, company_id: int) -> Optional[BOM]:
    from app.api.endpoints.work_orders import _get_active_bom  # deferred: router <-> service cycle

    return _get_active_bom(db, part_id, company_id)


@dataclass
class TargetBom:
    """The target part's active BOM and its multi-level walk, read ONCE per request.

    Request-invariant: every work order in a request moves onto the same part. Walking a large
    multi-level BOM costs several queries per node, so doing it per work order made a 50-job
    batch take minutes. Judging reads ``bom`` / ``component_ids``; the change hands
    ``precomputed`` to the router helpers, which use it only when the BOM they resolve for the
    job (its new pin) has the same id -- otherwise they walk the BOM themselves, as before.
    """

    bom: Optional[BOM]
    components: list = field(default_factory=list)

    @property
    def component_ids(self) -> set[int]:
        return {int(component.id) for _, component, _ in self.components}

    @property
    def precomputed(self) -> Optional[tuple[int, list]]:
        return (int(self.bom.id), self.components) if self.bom is not None else None


def load_target_bom(db: Session, company_id: int, part: Part) -> TargetBom:
    """The target part's active BOM, walked once (see :class:`TargetBom`)."""
    bom = _active_bom(db, part.id, company_id)
    if bom is None:
        return TargetBom(bom=None)
    from app.api.endpoints.work_orders import _collect_bom_components  # deferred: router <-> service cycle

    return TargetBom(bom=bom, components=list(_collect_bom_components(db, bom, company_id)))


def assert_rebuild_possible(db: Session, company_id: int, part: Part) -> None:
    """409, before any mutation, when ``rebuild_operations`` cannot rebuild the job's steps.

    Judged from ``released_routing_steps`` -- the reader that mirrors exactly what
    ``create_routing_operations_for_work_order`` copies (the part's own released routing, or for an
    assembly / a part with an active BOM, each component's released routing then its own), ACTIVE
    routing operations only, with each attached process sheet's release resolved the way the
    snapshot resolves it. Two refusals, the same for a draft and a released job and in the dry run:

    * no active routing operation to copy (:data:`NO_ROUTING_TO_REBUILD`) -- a rebuild may never
      leave a job with zero steps (a draft's old steps would be deleted, a released job's skipped);
    * a step whose process sheet has no released revision (:data:`REBUILD_SHEET_UNAVAILABLE`) --
      the snapshot would refuse it mid-change.
    """
    steps = released_routing_steps(db, part, company_id)
    if not steps:
        raise HTTPException(status_code=409, detail=NO_ROUTING_TO_REBUILD)
    for step in steps:
        if step.process_sheet_released is False:
            raise HTTPException(
                status_code=409,
                detail=REBUILD_SHEET_UNAVAILABLE.format(
                    operation=step.operation_number,
                    sheet_number=step.process_sheet_number or f"id {step.process_sheet_id}",
                ),
            )


def target_warnings(db: Session, company_id: int, part: Part, *, target: Optional[TargetBom] = None) -> list[dict]:
    """Warnings about the target part alone (the bulk response's top-level list)."""
    bom = target.bom if target is not None else _active_bom(db, part.id, company_id)
    if bom is None:
        return [
            {
                "code": "no_active_bom",
                "message": f"{part.part_number} has no active BOM: the work order will carry no BOM, so it lists no "
                "material requirements and creates no MRP demand until one is activated.",
            }
        ]
    return []


def _customer_key(part: Part) -> Optional[tuple[str, Any]]:
    if part.customer_id is not None:
        return ("id", part.customer_id)
    name = (part.customer_name or "").strip().casefold()
    return ("name", name) if name else None


def pair_warnings(old_part: Optional[Part], new_part: Part) -> list[dict]:
    """Warnings that compare the work order's CURRENT part with the target (per work order)."""
    if old_part is None:
        return []
    warnings: list[dict] = []
    old_uom, new_uom = uom_label(old_part.unit_of_measure), uom_label(new_part.unit_of_measure)
    if old_uom != new_uom:
        warnings.append(
            {
                "code": "uom_differs",
                "message": f"{old_part.part_number} is counted in {old_uom or 'no unit'}, {new_part.part_number} in "
                f"{new_uom or 'no unit'}: check the work order's quantity still means what it should.",
            }
        )
    old_customer, new_customer = _customer_key(old_part), _customer_key(new_part)
    differs = False
    if old_customer is not None and new_customer is not None:
        if old_customer[0] == new_customer[0]:
            differs = old_customer != new_customer
        else:
            # One part is linked to a customer record, the other only names one: compare the names.
            old_name = (old_part.customer_name or "").strip().casefold()
            new_name = (new_part.customer_name or "").strip().casefold()
            differs = bool(old_name and new_name and old_name != new_name)
    if differs:
        warnings.append(
            {
                "code": "customer_differs",
                "message": f"{old_part.part_number} and {new_part.part_number} are built for different customers.",
            }
        )
    return warnings


def operation_warnings(
    db: Session,
    company_id: int,
    work_order: WorkOrder,
    new_part: Part,
    *,
    rebuild_operations: bool,
    target: Optional[TargetBom] = None,
    operations: Optional[Sequence[WorkOrderOperation]] = None,
) -> list[dict]:
    """``operations_from_previous_part`` when the steps are KEPT and some were planned for the old part.

    A kept step that carries a process-sheet snapshot or an inspection requirement, or names a
    component the new part's active BOM does not contain, still describes the old part. With no
    active BOM on the new part, every component step's stored quantity is stale (the re-derivation
    has nothing to read). Never blocks; the person reviews the steps or rebuilds them.
    """
    if rebuild_operations:
        return []
    if operations is None:
        operations = _operations(db, work_order)
    if not operations:
        return []
    op_ids = [op.id for op in operations]
    with_sheet = {
        row[0]
        for row in tenant_query(db, WOOperationStep, company_id)
        .filter(WOOperationStep.work_order_operation_id.in_(op_ids))
        .with_entities(WOOperationStep.work_order_operation_id)
        .distinct()
        .all()
    }
    if target is None:
        target = load_target_bom(db, company_id, new_part)
    bom = target.bom
    bom_components = target.component_ids
    sheet_steps = sum(1 for op in operations if op.id in with_sheet)
    inspection_steps = sum(1 for op in operations if op.requires_inspection)
    foreign_components = sum(
        1 for op in operations if op.component_part_id is not None and op.component_part_id not in bom_components
    )
    reasons: list[str] = []
    if sheet_steps:
        reasons.append(f"{sheet_steps} carry a process sheet copied for the old part")
    if inspection_steps:
        reasons.append(f"{inspection_steps} require an inspection set for the old part")
    if foreign_components:
        if bom is None:
            reasons.append(
                f"{foreign_components} name a component part and {new_part.part_number} has no active BOM, so their "
                "component quantities are left as they were"
            )
        else:
            reasons.append(f"{foreign_components} name a component part that is not on {new_part.part_number}'s BOM")
    if not reasons:
        return []
    return [
        {
            "code": "operations_from_previous_part",
            "message": f"The steps are kept, and {'; '.join(reasons)}: review the steps, or rebuild them from "
            f"{new_part.part_number}'s routing.",
        }
    ]


# --------------------------------------------------------------------------- eligibility


def current_part(db: Session, work_order: WorkOrder) -> Optional[Part]:
    """The part the work order builds now, tombstoned or not.

    Deliberately no ``is_deleted`` filter (invariant 3, the historical-record exception): this names
    the part the job WAS built on, for the blocker texts, the warnings and the audit row.
    """
    if work_order.part_id is None:
        return None
    return tenant_query(db, Part, work_order.company_id).filter(Part.id == work_order.part_id).first()


def _live_laser_child(db: Session, work_order: WorkOrder) -> bool:
    return (
        tenant_query(db, WorkOrder, work_order.company_id)
        .filter(
            WorkOrder.parent_work_order_id == work_order.id,
            WorkOrder.work_order_type == WorkOrderType.LASER_CUTTING.value,
            WorkOrder.is_deleted == False,  # noqa: E712
        )
        .first()
        is not None
    )


def _operations(db: Session, work_order: WorkOrder) -> list[WorkOrderOperation]:
    return routing_change_service.route_operations(db, work_order)


def rebuild_blockers(db: Session, company_id: int, operation_ids: Sequence[int]) -> list[str]:
    """What would stop a DRAFT's old steps from being deleted cleanly -- one blocker per kind of row.

    DRAFT rebuild only: a RELEASED job's old steps are skipped, never deleted
    (:func:`released_rebuild_blockers`). Every foreign key into ``work_order_operations`` was checked. Rebuilding deletes the steps and,
    with them, their process-sheet snapshot (``wo_operation_steps`` -- plan copied from the released
    sheet, not a record). Anything that RECORDS something about a step refuses the rebuild instead of
    being deleted or re-pointed: captured step values, labor, production receipts, SPC measurements,
    job-cost entries, blockers (open or resolved), laser nests, material ties (cancelled ones
    included -- a tie is never deleted, its status is the tombstone) and operational events (each
    ``operation_ready`` the floor saw, the flow-metrics anchor). Labor is also eligibility rule 4.
    ``work_orders.current_operation_id`` is re-pointed, not a blocker.
    """
    ids = [op_id for op_id in operation_ids if op_id is not None]
    if not ids:
        return []

    def count(model: Any, column: Any) -> int:
        return int(tenant_query(db, model, company_id).filter(column.in_(ids)).count())

    probes = (
        (OperationStepRecord, OperationStepRecord.work_order_operation_id, "process-sheet step values captured"),
        (TimeEntry, TimeEntry.operation_id, "labor entries"),
        (ProductionReceipt, ProductionReceipt.operation_id, "production receipts"),
        (SPCMeasurement, SPCMeasurement.operation_id, "SPC measurements"),
        (CostEntry, CostEntry.work_order_operation_id, "job-cost entries"),
        (WorkOrderBlocker, WorkOrderBlocker.operation_id, "blockers (open or resolved)"),
        (LaserNest, LaserNest.work_order_operation_id, "laser nests"),
        (
            WorkOrderMaterialAllocation,
            WorkOrderMaterialAllocation.work_order_operation_id,
            "material ties (cancelled ones included)",
        ),
        (OperationalEvent, OperationalEvent.operation_id, "recorded shop-floor events (for example a step made ready)"),
    )
    blockers: list[str] = []
    for model, column, label in probes:
        n = count(model, column)
        if n:
            blockers.append(
                f"Its steps cannot be rebuilt: {n} {label} refer to them and are kept as records. Change the part "
                "without rebuilding the steps."
            )
    return blockers


def _record_probes() -> tuple[tuple[Any, Any, tuple, str], ...]:
    """``(model, work-order column, extra predicates, label)`` for :func:`record_blockers`, in blocker order."""
    return (
        (FirstArticleInspection, FirstArticleInspection.work_order_id, (), "first article inspection(s)"),
        (
            NonConformanceReport,
            NonConformanceReport.work_order_id,
            (NonConformanceReport.is_deleted == False,),  # noqa: E712
            "NCR(s)",
        ),
        (Shipment, Shipment.work_order_id, (Shipment.is_deleted == False,), "shipment(s)"),  # noqa: E712
        (CertificateOfConformance, CertificateOfConformance.work_order_id, (), "certificate(s) of conformance"),
        (CustomerComplaint, CustomerComplaint.work_order_id, (), "customer complaint(s)"),
        (
            ReturnMaterialAuthorization,
            ReturnMaterialAuthorization.replacement_wo_id,
            (),
            "RMA(s) naming it as the replacement job",
        ),
    )


def record_counts_by_work_order(
    db: Session, company_id: int, work_order_ids: Sequence[int]
) -> dict[int, dict[str, int]]:
    """:func:`record_blockers`' counts for many work orders at once: one grouped query per kind of record.

    ``{work_order_id: {label: count}}``; a work order with no records of a kind has no entry for it.
    The same tenant scope and predicates as the per-row probe.
    """
    ids = [int(i) for i in work_order_ids if i is not None]
    counts: dict[int, dict[str, int]] = {i: {} for i in ids}
    if not ids:
        return counts
    for model, column, extra, label in _record_probes():
        rows = (
            tenant_query(db, model, company_id)
            .filter(column.in_(ids), *extra)
            .with_entities(column, func.count())
            .group_by(column)
            .all()
        )
        for work_order_id, n in rows:
            if work_order_id is not None and int(work_order_id) in counts:
                counts[int(work_order_id)][label] = int(n)
    return counts


def record_blockers(
    db: Session, company_id: int, work_order_id: int, *, counts: Optional[dict[str, int]] = None
) -> list[str]:
    """Quality and shipping records that name the job -- one blocker per kind, with its count.

    Each records the part the job builds NOW (an inspection of it, a nonconformance on it, a shipment
    and certificate of it, a complaint or RMA about it); moving the job onto another part would leave
    the record describing a job that no longer builds what it says. Tenant-scoped; a soft-deleted
    NCR or shipment is not a live record and does not block (invariant 3).

    ``counts``: this job's entry from :func:`record_counts_by_work_order`, read for the whole batch
    at once; without it each kind is counted here.
    """
    blockers: list[str] = []
    for model, column, extra, label in _record_probes():
        if counts is not None:
            n = int(counts.get(label, 0))
        else:
            n = int(tenant_query(db, model, company_id).filter(column == work_order_id, *extra).count())
        if n:
            blockers.append(
                f"{n} {label} refer to this work order and record the part it builds now; a job with quality or "
                "shipping records cannot change part."
            )
    return blockers


def released_rebuild_blockers(operations: Sequence[WorkOrderOperation], recorded: set[int]) -> list[str]:
    """What stops a RELEASED job's old steps from being skipped (they are never deleted).

    Only a step that has not started can be skipped (``routing_change_service.SKIPPABLE_STATUSES``);
    an already-SKIPPED step stays as it is. A step with recorded work is reported by rule 4 already.
    """
    blockers: list[str] = []
    for operation in operations:
        if operation.id in recorded or operation.status == OperationStatus.SKIPPED:
            continue
        if operation.status not in routing_change_service.SKIPPABLE_STATUSES:
            blockers.append(
                f"Its steps cannot be replaced: {routing_change_service.operation_label(operation)} is "
                f"{_status_value(operation.status)}, and only a step that has not started can be skipped. Change "
                "the part without rebuilding the steps."
            )
    return blockers


def _labor_counts(db: Session, company_id: int, work_order_id: int, operation_ids: Sequence[int]) -> tuple[int, int]:
    """(entries booked on the work order itself, entries booked on its steps) -- tenant-scoped."""
    on_job = int(
        tenant_query(db, TimeEntry, company_id)
        .filter(TimeEntry.work_order_id == work_order_id, TimeEntry.operation_id.is_(None))
        .count()
    )
    ids = [op_id for op_id in operation_ids if op_id is not None]
    on_steps = (
        int(tenant_query(db, TimeEntry, company_id).filter(TimeEntry.operation_id.in_(ids)).count()) if ids else 0
    )
    return on_job, on_steps


def recorded_work_summary(db: Session, company_id: int, work_order: WorkOrder) -> dict:
    """What a record correction keeps as it is -- the ``recorded_work`` audit block and warning input.

    Reads only. ``operations`` lists each step with recorded work
    (``operation_ids_with_recorded_work``) with the component figures it keeps; the counts are every
    labor entry, every work-order ledger row (``work_order_ledger_filter``, with the distinct parts
    they moved), every live (not CANCELLED) material tie, every captured process-sheet value, every
    in-process inspection sign-off and every ``/production`` replay receipt on the job's steps.
    """
    operations = _operations(db, work_order)
    op_ids = [op.id for op in operations if op.id is not None]
    recorded = operation_ids_with_recorded_work(db, operations, company_id)
    on_job, on_steps = _labor_counts(db, company_id, work_order.id, op_ids)
    ledger_part_ids = sorted(
        {
            int(row[0])
            for row in tenant_query(db, InventoryTransaction, company_id)
            .filter(work_order_ledger_filter(work_order.id, company_id))
            .with_entities(InventoryTransaction.part_id)
            .all()
            if row[0] is not None
        }
    )
    ledger_rows = int(
        tenant_query(db, InventoryTransaction, company_id)
        .filter(work_order_ledger_filter(work_order.id, company_id))
        .count()
    )

    def per_step(model: Any, column: Any) -> int:
        if not op_ids:
            return 0
        return int(tenant_query(db, model, company_id).filter(column.in_(op_ids)).count())

    ties = int(
        tenant_query(db, WorkOrderMaterialAllocation, company_id)
        .filter(
            WorkOrderMaterialAllocation.work_order_id == work_order.id,
            WorkOrderMaterialAllocation.status != AllocationStatus.CANCELLED,
        )
        .count()
    )
    return {
        "operations": [
            {
                "id": op.id,
                "operation_number": op.operation_number,
                "status": _status_value(op.status),
                "quantity_complete": float(op.quantity_complete or 0),
                "quantity_scrapped": float(op.quantity_scrapped or 0),
                "component_part_id": op.component_part_id,
                "component_quantity": op.component_quantity,
            }
            for op in operations
            if op.id in recorded
        ],
        "work_order_time_entries": on_job,
        "operation_time_entries": on_steps,
        "ledger_rows": ledger_rows,
        "ledger_part_ids": ledger_part_ids,
        "material_ties": ties,
        "step_values_captured": per_step(OperationStepRecord, OperationStepRecord.work_order_operation_id),
        "inspection_sign_offs": sum(1 for op in operations if op.inspection_complete),
        "production_receipts": per_step(ProductionReceipt, ProductionReceipt.operation_id),
        "header_quantity_complete": float(work_order.quantity_complete or 0),
        "header_quantity_scrapped": float(work_order.quantity_scrapped or 0),
    }


def recorded_work_warnings(summary: dict) -> list[dict]:
    """``recorded_work_kept`` when a record correction keeps any recorded work (never a blocker)."""
    parts: list[str] = []
    if summary["operations"]:
        parts.append(f"{len(summary['operations'])} step(s) with work")
    entries = summary["work_order_time_entries"] + summary["operation_time_entries"]
    if entries:
        parts.append(f"{entries} time entr{'y' if entries == 1 else 'ies'}")
    if summary["ledger_rows"]:
        parts.append(f"{summary['ledger_rows']} ledger row(s)")
    if summary["material_ties"]:
        parts.append(f"{summary['material_ties']} material tie(s)")
    if summary["step_values_captured"]:
        parts.append(f"{summary['step_values_captured']} captured process-sheet value(s)")
    if summary["inspection_sign_offs"]:
        parts.append(f"{summary['inspection_sign_offs']} inspection sign-off(s)")
    complete, scrapped = summary["header_quantity_complete"], summary["header_quantity_scrapped"]
    if complete > QTY_EPSILON or scrapped > QTY_EPSILON:
        parts.append(f"{complete:g} complete and {scrapped:g} scrapped on the work order")
    if not parts:
        return []
    return [
        {
            "code": "recorded_work_kept",
            "message": f"Recorded work stays as it is: {', '.join(parts)}. It was recorded under the old part number.",
        }
    ]


def _spc_measurement_count(db: Session, company_id: int, work_order_id: int, operation_ids: Sequence[int]) -> int:
    """SPC measurements naming the job or one of its steps (tenant-scoped)."""
    ids = [op_id for op_id in operation_ids if op_id is not None]
    clause = SPCMeasurement.work_order_id == work_order_id
    if ids:
        clause = or_(clause, SPCMeasurement.operation_id.in_(ids))
    return int(tenant_query(db, SPCMeasurement, company_id).filter(clause).count())


def kept_step_figure_conflicts(
    db: Session,
    company_id: int,
    work_order: WorkOrder,
    operations: Sequence[WorkOrderOperation],
    new_part_id: int,
    *,
    target: Optional[TargetBom] = None,
) -> Optional[str]:
    """The record correction's blocker for UNFINISHED worked steps whose component figures would change.

    The reconcile keeps a worked step's ``component_quantity`` (it is the figure the counts were booked
    against). On a finished step that is the record; on a step still running it would keep counting
    against the old part's figure. So: for each step with recorded work that is not COMPLETE /
    SKIPPED and carries a component (stored, or linkable from its name the way the reconcile links),
    refuse when the new part's active BOM -- the BOM the change pins -- gives a different quantity or
    does not contain that component. ``None`` when nothing differs. Reads only. ``target``: the new
    part's BOM walk the bulk verb already holds, reused only when it is of that same BOM.
    """
    from app.api.endpoints.work_orders import _bom_required_quantities_for_bom  # deferred: router <-> service

    running = [op for op in operations if op.status not in (OperationStatus.COMPLETE, OperationStatus.SKIPPED)]
    worked = operation_ids_with_recorded_work(db, running, company_id)
    candidates = [op for op in running if op.id in worked]
    if not candidates:
        return None
    new_part = tenant_query(db, Part, company_id).filter(Part.id == new_part_id).first()
    if new_part is None:
        return None
    bom = _active_bom(db, new_part.id, company_id)
    quantity_by_part_id, part_id_by_number, _ = _bom_required_quantities_for_bom(
        db, bom, work_order, company_id, bom_components=target.precomputed if target is not None else None
    )
    differing: list[str] = []
    for op in candidates:
        component_id = op.component_part_id
        if component_id is None and op.name and " - " in op.name:
            component_id = part_id_by_number.get(op.name.split(" - ", 1)[0].strip().upper())
        if component_id is None:
            continue
        stored = op.component_quantity
        label = routing_change_service.operation_label(op)
        if component_id not in quantity_by_part_id:
            differing.append(f"{label}: its component is not on the BOM")
        elif stored is None or abs(float(stored) - quantity_by_part_id[component_id]) > QTY_EPSILON:
            stored_text = "none" if stored is None else f"{float(stored):g}"
            differing.append(f"{label}: {stored_text} now, {quantity_by_part_id[component_id]:g} from the BOM")
    if not differing:
        return None
    many = len(differing) > 1
    return KEPT_STEP_FIGURES_DIFFER.format(
        steps=", ".join(d.split(":", 1)[0] for d in differing),
        verb="have" if many else "has",
        verb_not="are not" if many else "is not",
        pronoun="they" if many else "it",
        part_number=new_part.part_number,
        details="; ".join(differing),
        object="them" if many else "it",
    )


def work_order_blockers(
    db: Session,
    work_order: WorkOrder,
    *,
    company_id: int,
    new_part_id: int,
    rebuild_operations: bool,
    check_same_part: bool = True,
    record_correction: bool = False,
    operations: Optional[Sequence[WorkOrderOperation]] = None,
    record_counts: Optional[dict[str, int]] = None,
    target: Optional[TargetBom] = None,
) -> list[str]:
    """Every rule ``work_order`` fails (empty = eligible). Reads only; judged again under the locks.

    ``record_correction`` waives the recorded-work rules (see the module docstring); without it the
    rules and their texts are exactly the plain change's.

    ``operations``: the job's steps as :func:`_operations` reads them, when the caller already has
    them (``judge_work_order`` shares one read with :func:`operation_warnings`). ``record_counts``:
    this job's entry from :func:`record_counts_by_work_order` (the bulk verb reads them in one pass).
    ``target``: the new part's BOM walked once for the request (the record correction's figure check).
    """
    blockers: list[str] = []
    if record_correction:
        if work_order.status not in CORRECTABLE_STATUSES:
            blockers.append(CORRECTION_STATUS_BLOCKER.format(status=_status_value(work_order.status)))
    elif work_order.status not in CHANGEABLE_STATUSES:
        blockers.append(
            f"Only a draft or released work order can change part; this one is {_status_value(work_order.status)}."
        )
    if work_order.part_id is None:
        blockers.append("This work order does not build a part.")
    if is_laser_dispatch_work_order(work_order):
        blockers.append("Laser nest work orders build nests, not a part; their part cannot be changed.")
    elif _live_laser_child(db, work_order):
        blockers.append("A laser nest work order is attached to this job; its nests were cut for the current part.")

    if operations is None:
        operations = _operations(db, work_order)
    if record_correction:
        # Waived: recorded work, labor, header quantities, the ledger and ties stay as they are. Still
        # blocked: finished goods of the CURRENT part (the FG receipt shape), SPC measurements, and an
        # unfinished worked step whose component figures the new BOM would give differently.
        recorded: set[int] = set()
        if (
            work_order.part_id is not None
            and tenant_query(db, InventoryTransaction, company_id)
            .filter(
                InventoryTransaction.reference_type == "work_order",
                InventoryTransaction.reference_id == work_order.id,
                InventoryTransaction.part_id == work_order.part_id,
            )
            .first()
            is not None
        ):
            blockers.append(FG_OF_CURRENT_PART)
        spc = _spc_measurement_count(db, company_id, work_order.id, [op.id for op in operations])
        if spc:
            blockers.append(SPC_MEASUREMENTS_RECORDED.format(n=spc))
        figures = kept_step_figure_conflicts(db, company_id, work_order, operations, new_part_id, target=target)
        if figures:
            blockers.append(figures)
        live_ties = 0
    else:
        recorded = operation_ids_with_recorded_work(db, operations, company_id)
        if recorded:
            blockers.append(
                f"Work has been recorded on {len(recorded)} of its steps (a start, pieces or labor); a job that has "
                "started building its part cannot switch to another."
            )
        elif (
            tenant_query(db, TimeEntry, company_id).filter(TimeEntry.work_order_id == work_order.id).first() is not None
        ):
            blockers.append("Labor has been recorded on this work order.")
        if (
            float(work_order.quantity_complete or 0) > QTY_EPSILON
            or float(work_order.quantity_scrapped or 0) > QTY_EPSILON
        ):
            blockers.append("The work order already reports completed or scrapped quantity.")
        if (
            tenant_query(db, InventoryTransaction, company_id)
            .filter(work_order_ledger_filter(work_order.id, company_id))
            .first()
            is not None
        ):
            blockers.append("Material has moved on the inventory ledger for this work order.")
        live_ties = (
            tenant_query(db, WorkOrderMaterialAllocation, company_id)
            .filter(
                WorkOrderMaterialAllocation.work_order_id == work_order.id,
                WorkOrderMaterialAllocation.status != AllocationStatus.CANCELLED,
            )
            .count()
        )
    if live_ties:
        blockers.append(
            f"Material is tied to this work order ({live_ties} tie(s), with any lot pins and reservations): cancel the "
            "ties first."
        )
    if check_same_part and work_order.part_id is not None and work_order.part_id == new_part_id:
        blockers.append(SAME_PART)
    if work_order_reference_refusal(db, company_id, work_order.id) is not None:
        blockers.append(
            "The part change log records a change made or verified on this work order for its current part."
        )
    blockers.extend(record_blockers(db, company_id, work_order.id, counts=record_counts))
    if rebuild_operations:
        if work_order.status == WorkOrderStatus.DRAFT:
            blockers.extend(rebuild_blockers(db, company_id, [op.id for op in operations]))
        elif work_order.status == WorkOrderStatus.RELEASED:
            blockers.extend(released_rebuild_blockers(operations, recorded))
    return blockers


def _load_live_work_order(db: Session, work_order_id: int, company_id: int) -> Optional[WorkOrder]:
    return (
        tenant_query(db, WorkOrder, company_id)
        .filter(WorkOrder.id == work_order_id, WorkOrder.is_deleted == False)  # noqa: E712
        .first()
    )


def lock_live_work_order(db: Session, work_order_id: int, company_id: int) -> Optional[WorkOrder]:
    """Row-lock the work order's steps (ascending id) then the work order, the routing-change order.

    ``None`` for another company's, a deleted or an absent work order.
    """
    work_order = routing_change_service.lock_work_order(db, work_order_id, company_id)
    if work_order is None or work_order.is_deleted:
        return None
    return work_order


def _load_for_judging(db: Session, work_order_id: int, company_id: int, *, lock: bool) -> Optional[WorkOrder]:
    return (
        lock_live_work_order(db, work_order_id, company_id)
        if lock
        else _load_live_work_order(db, work_order_id, company_id)
    )


def _judge_loaded(
    db: Session,
    work_order_id: int,
    work_order: Optional[WorkOrder],
    *,
    company_id: int,
    new_part: Part,
    rebuild_operations: bool,
    target: Optional[TargetBom],
    record_counts: Optional[dict[str, int]],
    record_correction: bool = False,
) -> EligibilityRow:
    if work_order is None:
        return EligibilityRow(work_order_id, None, None, [WORK_ORDER_NOT_FOUND], [])
    old_part = current_part(db, work_order)
    operations = _operations(db, work_order)
    blockers = work_order_blockers(
        db,
        work_order,
        company_id=company_id,
        new_part_id=new_part.id,
        rebuild_operations=rebuild_operations,
        record_correction=record_correction,
        operations=operations,
        record_counts=record_counts,
        target=target,
    )
    warnings = [
        *pair_warnings(old_part, new_part),
        *operation_warnings(
            db,
            company_id,
            work_order,
            new_part,
            rebuild_operations=rebuild_operations,
            target=target,
            operations=operations,
        ),
    ]
    if record_correction:
        warnings.extend(recorded_work_warnings(recorded_work_summary(db, company_id, work_order)))
    return EligibilityRow(work_order_id, work_order, old_part, blockers, warnings, old_part_id=work_order.part_id)


def judge_work_order(
    db: Session,
    work_order_id: int,
    *,
    company_id: int,
    new_part: Part,
    rebuild_operations: bool,
    lock: bool,
    record_correction: bool = False,
    target: Optional[TargetBom] = None,
) -> EligibilityRow:
    """One id's eligibility row. ``lock`` takes the routing-change row locks first (a real run).

    ``target``: the new part's BOM walked once for the whole request (:func:`load_target_bom`).
    """
    work_order = _load_for_judging(db, work_order_id, company_id, lock=lock)
    return _judge_loaded(
        db,
        work_order_id,
        work_order,
        company_id=company_id,
        new_part=new_part,
        rebuild_operations=rebuild_operations,
        target=target,
        record_counts=None,
        record_correction=record_correction,
    )


def load_work_orders_for_judging(
    db: Session, work_order_ids: Sequence[int], *, company_id: int, lock: bool
) -> dict[int, Optional[WorkOrder]]:
    """The bulk verb's first pass: every id, ascending, locked (a real run) or read (the dry run).

    A real run takes every row lock here -- in ascending work-order id, each: its steps, then the
    work order (the routing-change order, as one-at-a-time judging took them) -- BEFORE anything is
    judged or the new part's BOM is walked, so both read a state the whole batch holds locked.
    ``None`` for another company's, a deleted or an absent id.
    """
    return {
        work_order_id: _load_for_judging(db, work_order_id, company_id, lock=lock)
        for work_order_id in sorted(dedupe_ids(work_order_ids))
    }


def judge_work_orders(
    db: Session,
    loaded: dict[int, Optional[WorkOrder]],
    *,
    company_id: int,
    new_part: Part,
    rebuild_operations: bool,
    target: Optional[TargetBom] = None,
    record_correction: bool = False,
) -> dict[int, EligibilityRow]:
    """Every id's eligibility row, keyed by id -- the bulk verb's judging pass.

    ``loaded`` comes from :func:`load_work_orders_for_judging` (every lock already held on a real
    run). The quality and shipping record counts are read for the whole batch in one grouped query
    per kind (:func:`record_counts_by_work_order`) and the new part's BOM is walked once
    (``target``, loaded after the locks); every rule, blocker text and warning is the one
    :func:`judge_work_order` gives.
    """
    counts = record_counts_by_work_order(db, company_id, [wo.id for wo in loaded.values() if wo is not None])
    return {
        work_order_id: _judge_loaded(
            db,
            work_order_id,
            work_order,
            company_id=company_id,
            new_part=new_part,
            rebuild_operations=rebuild_operations,
            target=target,
            record_counts=counts.get(work_order.id) if work_order is not None else None,
            record_correction=record_correction,
        )
        for work_order_id, work_order in loaded.items()
    }


def dedupe_ids(ids: Iterable[int]) -> list[int]:
    """Request order, first occurrence wins."""
    seen: set[int] = set()
    out: list[int] = []
    for value in ids:
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out


# --------------------------------------------------------------------------- the change


def _snapshot_sources(db: Session, company_id: int, operation_ids: Sequence[int]) -> dict[int, list[dict]]:
    """Per operation: the released sheets its process-sheet snapshot was copied from (id + revision)."""
    ids = [op_id for op_id in operation_ids if op_id is not None]
    if not ids:
        return {}
    rows = (
        tenant_query(db, WOOperationStep, company_id)
        .filter(WOOperationStep.work_order_operation_id.in_(ids))
        .with_entities(
            WOOperationStep.work_order_operation_id,
            WOOperationStep.source_sheet_id,
            WOOperationStep.source_sheet_revision,
        )
        .distinct()
        .order_by(WOOperationStep.work_order_operation_id, WOOperationStep.source_sheet_id)
        .all()
    )
    sources: dict[int, list[dict]] = {}
    for op_id, sheet_id, revision in rows:
        sources.setdefault(int(op_id), []).append({"source_sheet_id": sheet_id, "source_sheet_revision": revision})
    return sources


def _operation_summary(operation: WorkOrderOperation, sources: Optional[dict[int, list[dict]]] = None) -> dict:
    """What the audit row keeps of one step: enough to know what the traveler said, deleted or not."""
    return {
        "id": operation.id,
        "sequence": operation.sequence,
        "operation_number": operation.operation_number,
        "name": operation.name,
        "work_center_id": operation.work_center_id,
        "status": _status_value(operation.status),
        "component_part_id": operation.component_part_id,
        "component_quantity": operation.component_quantity,
        "setup_time_hours": operation.setup_time_hours,
        "run_time_hours": operation.run_time_hours,
        "setup_instructions": operation.setup_instructions,
        "run_instructions": operation.run_instructions,
        "requires_inspection": bool(operation.requires_inspection),
        "inspection_type": operation.inspection_type,
        "process_sheet_sources": list((sources or {}).get(int(operation.id), [])) if operation.id is not None else [],
    }


def _summaries(db: Session, company_id: int, operations: Sequence[WorkOrderOperation]) -> list[dict]:
    sources = _snapshot_sources(db, company_id, [op.id for op in operations])
    return [_operation_summary(op, sources) for op in operations]


def _linked_probes() -> tuple[tuple[str, Any, Any], ...]:
    return (
        ("mrp_supply_links", MRPSupplyLink, MRPSupplyLink.work_order_id),
        ("mrp_actions", MRPAction, MRPAction.result_wo_id),
        ("quotes", Quote, Quote.work_order_id),
        ("quote_lines", QuoteLine, QuoteLine.work_order_id),
        ("documents", Document, Document.work_order_id),
    )


def linked_record_counts(db: Session, company_id: int, work_order_id: int) -> dict[str, int]:
    """Rows that still point at the job and are deliberately left alone -- counted for the audit row."""
    return {
        key: int(tenant_query(db, model, company_id).filter(column == work_order_id).count())
        for key, model, column in _linked_probes()
    }


def linked_record_counts_by_work_order(
    db: Session, company_id: int, work_order_ids: Sequence[int]
) -> dict[int, dict[str, int]]:
    """:func:`linked_record_counts` for many work orders: one grouped query per kind (zeros included)."""
    ids = [int(i) for i in work_order_ids if i is not None]
    counts: dict[int, dict[str, int]] = {i: {key: 0 for key, _, _ in _linked_probes()} for i in ids}
    if not ids:
        return counts
    for key, model, column in _linked_probes():
        rows = (
            tenant_query(db, model, company_id)
            .filter(column.in_(ids))
            .with_entities(column, func.count())
            .group_by(column)
            .all()
        )
        for work_order_id, n in rows:
            if work_order_id is not None and int(work_order_id) in counts:
                counts[int(work_order_id)][key] = int(n)
    return counts


def _delete_draft_operations(db: Session, work_order: WorkOrder, company_id: int, old_operations: list) -> None:
    """DRAFT rebuild: delete the old steps and their process-sheet snapshot (plan, not record)."""
    old_ids = [op.id for op in old_operations]
    # current_operation_id is a FK (ON DELETE SET NULL on Postgres); clear it in the ORM too so the
    # flush never orders the delete ahead of the header update.
    work_order.current_operation_id = None
    db.flush()
    if old_ids:
        # rebuild_blockers already refused any captured value that references the snapshot.
        for step in tenant_query(db, WOOperationStep, company_id).filter(
            WOOperationStep.work_order_operation_id.in_(old_ids)
        ):
            db.delete(step)
        db.flush()
        for operation in old_operations:
            db.delete(operation)
        db.flush()


def apply_part_change(
    db: Session,
    work_order: WorkOrder,
    new_part: Part,
    *,
    company_id: int,
    rebuild_operations: bool,
    reason: str,
    user: User,
    record_correction: bool = False,
    target: Optional[TargetBom] = None,
    linked_records: Optional[dict[str, int]] = None,
) -> PartChangeOutcome:
    """Re-point ``work_order`` at ``new_part``. The caller holds the locks and has judged eligibility.

    ``record_correction`` (never with ``rebuild_operations``; the routes refuse the pair) records
    the recorded work on the outcome. The component re-derivation never rewrites the
    ``component_quantity`` of a step with recorded work or a finished status (COMPLETE / SKIPPED), for
    every caller -- only the quantity: linking a NULL component from the step name, and refreshing
    the component number / name, still apply.

    ``target``: the new part's BOM walked once for the whole request (:func:`load_target_bom`); the
    rebuild and the component-quantity pass reuse that walk only when the job's new pin is the
    same BOM, so a bulk run does not re-walk it per work order. ``linked_records``: this job's entry
    from :func:`linked_record_counts_by_work_order`, read for the whole (locked) batch at once.

    Flushes, writes no audit row (see :func:`audit_part_change`), and never commits or rolls back. A
    rebuild that would create no step raises 409 (:data:`REBUILD_NO_STEPS`) with the session dirty;
    the caller rolls it back (the routes do, and so does ``get_db``). ``assert_rebuild_possible``
    refuses that case before any mutation, so this is a backstop.
    """
    from app.api.endpoints.work_orders import (  # deferred: router <-> service cycle
        _reconcile_operation_component_quantities,
        create_routing_operations_for_work_order,
        pin_work_order_bom,
    )

    old_part = current_part(db, work_order)
    released = work_order.status == WorkOrderStatus.RELEASED
    outcome = PartChangeOutcome(
        work_order=work_order,
        old_part_id=work_order.part_id,
        old_part_number=old_part.part_number if old_part is not None else None,
        old_bom_id=work_order.bom_id,
        new_bom_id=None,
        operations_rebuilt=bool(rebuild_operations),
        old_version=work_order.version,
    )
    outcome.linked_records = (
        dict(linked_records) if linked_records is not None else linked_record_counts(db, company_id, work_order.id)
    )
    if record_correction:
        if rebuild_operations:  # backstop: refused at request level, before any mutation
            raise HTTPException(status_code=409, detail=RECORD_CORRECTION_NO_REBUILD)
        outcome.record_correction = True
        outcome.recorded_work = recorded_work_summary(db, company_id, work_order)
    # Every non-draft job (released, or in progress under a record correction) states its estimates.
    if work_order.status != WorkOrderStatus.DRAFT:
        outcome.estimates_not_rederived = {
            "work_order_estimated_cost": work_order.estimated_cost,
            "job_cost_records": int(
                tenant_query(db, JobCost, company_id).filter(JobCost.work_order_id == work_order.id).count()
            ),
        }

    work_order.part_id = new_part.id
    work_order.part = new_part
    outcome.new_bom_id = pin_work_order_bom(db, work_order, company_id)
    precomputed = target.precomputed if target is not None else None

    if rebuild_operations:
        old_operations = _operations(db, work_order)
        outcome.operations_before = _summaries(db, company_id, old_operations)
        old_ids = {op.id for op in old_operations}
        highest_old_sequence = max((int(op.sequence or 0) for op in old_operations), default=0)
        outcome.old_operations_disposition = "skipped" if released else "deleted"
        if released:
            # Never deleted on a released job: each old step is skipped with the change reason, through
            # the routing-change verbs' one stamp. Eligibility left only not-started (or already
            # skipped) steps with no recorded work.
            for operation in old_operations:
                if operation.status != OperationStatus.SKIPPED:
                    routing_change_service.mark_operation_skipped(operation, reason=reason, user_id=user.id)
                    outcome.skipped_operation_ids.append(int(operation.id))
            db.flush()
        else:
            _delete_draft_operations(db, work_order, company_id, old_operations)
        db.expire(work_order, ["operations"])
        outcome.process_sheet_snapshot = create_routing_operations_for_work_order(
            db,
            work_order,
            new_part,
            float(work_order.quantity_ordered or 0),
            company_id,
            bom_components=precomputed,
        )
        db.flush()
        # A draft's old steps are deleted (and a deleted id may be reused), so every step now is new;
        # a released job's old steps are still there, skipped.
        new_operations = [op for op in _operations(db, work_order) if not released or op.id not in old_ids]
        if not new_operations:
            # Defensive: assert_rebuild_possible refuses this before any mutation. The caller's
            # session rolls back (this function never commits or rolls back on its own).
            raise HTTPException(
                status_code=409,
                detail=REBUILD_NO_STEPS.format(work_order=work_order.work_order_number),
            )
        if released:
            # Appended AFTER the old (now skipped) steps, keeping the routing's own relative order.
            lowest_new_sequence = min(int(op.sequence or 0) for op in new_operations)
            offset = highest_old_sequence + max(0, 1 - lowest_new_sequence)
            for operation in new_operations:
                operation.sequence = int(operation.sequence or 0) + offset
            db.flush()
        db.expire(work_order, ["operations"])

    # The stored component requirements (component part / quantity on each step) -- the create door's
    # own post-create pass. Material requirements and MRP demand read bom_for_work_order at read time.
    # It never rewrites component_quantity on a COMPLETE / SKIPPED step or one with recorded work
    # (their figures are record), which is what a record correction relies on to keep them.
    _reconcile_operation_component_quantities(db, work_order, company_id, bom_components=precomputed)
    db.flush()

    if rebuild_operations:
        if released:
            promoted = promote_ready_operations(work_order, _operations(db, work_order), db=db, user_id=user.id)
            outcome.promoted_operation_ids = [op.id for op in promoted if op.id is not None]
            db.flush()
            db.expire(work_order, ["operations"])
            work_order.current_operation_id = active_operation_id(work_order)
            db.flush()
        outcome.operations_after = _summaries(db, company_id, _operations(db, work_order))
    return outcome


def audit_part_change(
    audit: AuditService,
    outcome: PartChangeOutcome,
    new_part: Part,
    *,
    reason: str,
    warnings: list[dict],
    batch: Optional[dict] = None,
) -> None:
    """ONE required audit row for one work order's change (raises ``AuditWriteError``; caller 503s).

    A released rebuild's skips are recorded here (``skipped_operation_ids`` and the before / after
    lists), not as separate rows: every audit row is written after every mutation, because the audit
    chain lock is global.
    """
    work_order = outcome.work_order
    extra: dict[str, Any] = {
        "transition": "part_changed",
        "reason": reason,
        "rebuild_operations": outcome.operations_rebuilt,
        "work_order_status": _status_value(work_order.status),
        "warnings": warnings,
        "previous_version": outcome.old_version,
        "linked_records_unchanged": outcome.linked_records,
    }
    if outcome.estimates_not_rederived is not None:
        extra["estimates_not_rederived"] = outcome.estimates_not_rederived
    if outcome.operations_rebuilt:
        extra["operations_before"] = outcome.operations_before
        extra["operations_after"] = outcome.operations_after
        extra["process_sheet_snapshot"] = outcome.process_sheet_snapshot
        extra["promoted_operation_ids"] = outcome.promoted_operation_ids
        extra["skipped_operation_ids"] = outcome.skipped_operation_ids
        extra["old_operations"] = outcome.old_operations_disposition
    if outcome.record_correction:
        extra["record_correction"] = True
        extra["recorded_work"] = outcome.recorded_work
    if batch:
        extra.update(batch)
    audit.log_required(
        action=audit.ACTIONS["UPDATE"],
        resource_type="work_order",
        resource_id=work_order.id,
        resource_identifier=work_order.work_order_number,
        description=f"Changed the part of {work_order.work_order_number} from "
        f"{outcome.old_part_number or outcome.old_part_id} to {new_part.part_number}: {reason}",
        old_values={
            "part_id": outcome.old_part_id,
            "part_number": outcome.old_part_number,
            "bom_id": outcome.old_bom_id,
        },
        new_values={"part_id": new_part.id, "part_number": new_part.part_number, "bom_id": outcome.new_bom_id},
        extra_data=extra,
    )
