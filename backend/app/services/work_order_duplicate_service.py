"""Duplicate a work order — re-run the same job plan without re-entering it.

The motivating case is a laser nest package: 40+ nests confirmed once through the
AI import wizard, then run again next month. Re-uploading the package means
re-paying the extraction cost and re-confirming every row, so this copies the
PLAN (header, operations, nests, material ties) onto a fresh DRAFT work order and
leaves the PRODUCTION RECORD behind.

One engine, two halves: capture and build
-----------------------------------------
The copy is split (owner decision 2026-11-30) so a work order template can hold its OWN
copy of a plan without a second copy implementation:

* :func:`capture_work_order_plan` reads a source work order into a
  ``WorkOrderPlanSnapshot`` (``app/schemas/work_order_plan_snapshot.py``) — exactly what
  the copy reads off the source, nothing from the production record. Reads only.
* :func:`build_work_order_from_plan` turns a snapshot plus the caller's quantity / due
  date into a new DRAFT work order. EVERY rule below lives here and runs against LIVE
  master data — the produced part's retirement, each tie's part (deleted / not
  tieable / unit of measure), each component part (prefix re-mint), each process-sheet
  family's currently-released revision. It never reads the source work order row.
* :func:`duplicate_work_order` is capture-then-build in one call; a template stores the
  capture and calls build on every use. Same rules, one implementation — a new rule
  goes in build (or, if it is about what the source job says, in capture), never in a
  caller.

The rule that decides every field
---------------------------------
**Instructions carry; the production record does not.** Anything that describes
what to make and how to make it is copied. Anything that records what actually
happened — quantities produced or scrapped, actual hours and cost, actual/started
timestamps, who released or completed it, lot and serial numbers, the last kiosk
report, consumed material — is left at its zero/NULL default. Copying any of it
would fabricate history on a job that has not run, which an AS9100D reader would
read as a real record.

Four consequences of that rule are worth stating outright, because they are
decisions rather than omissions:

``parent_work_order_id`` is NOT carried.
    The duplicate is an INDEPENDENT work order. Re-attaching it to the source's
    assembly parent would add a second laser child against demand the first child
    already satisfied — the parent would then be waiting on two children to make
    one set of parts, and its completion rollup would count both. A duplicate of a
    child laser WO is therefore a standalone job; if the shop genuinely needs a
    second child under the same assembly, that is a nest import against the parent,
    not a duplicate.

``must_ship_by`` is NOT carried.
    It is the promise date of the ORIGINAL order and it takes precedence over
    ``due_date`` in the OTD/OTIF metric (``docs/LEAN_ROADMAP.md``). Carrying it
    forward would silently override the ``due_date`` the caller just supplied and
    score the new job against a promise nobody made for it. The duplicate starts
    with no must-ship date; set one on the work order if it has one.

``scheduled_start`` / ``scheduled_end`` are NOT carried (header or operation).
    They are ``SchedulingService`` OUTPUT for the source job's dates. Release runs
    scheduling again for the new work order, so copying them would only put stale
    slots on the board in the meantime.

``run_order`` is NOT carried (operation).
    Same class of thing, one layer down: it is a MANAGER'S DISPATCH RANKING for one
    machine's board (``dispatch_service``), not part of the plan. A 40-nest duplicate
    that arrived with its ranks pre-filled would, at release, drop 40 pre-ordered
    operations into the ordering set of a laser that already has queued work and
    displace the sequence the manager set for it. Advisory rather than gating, so this
    misplaces work rather than blocking it — but it is still the duplicate deciding
    something only the manager gets to decide. The new operations start unranked and
    the manager ranks them on the board like any other new work.

What the duplicate re-derives instead of copying
------------------------------------------------
Two things are recomputed rather than carried, because copying them would be copying a
number that was only ever true at the SOURCE's quantity:

*Process-sheet step snapshots* (``wo_operation_steps``) are RE-SNAPSHOTTED from each
sheet family's currently-RELEASED revision, exactly as ``create_work_order`` does — see
``_resnapshot_process_sheet_steps``. Copying the source's snapshot rows would freeze a
revision that may since have been superseded; copying nothing (the pre-fix behavior)
silently disarmed the operation-completion gate on a job whose whole premise is "same
plan as last time".

*Quantity-derived plan numbers* (operation ``run_time_hours`` and ``component_quantity``,
header ``estimated_hours`` / ``estimated_cost``) are SCALED — see
``_scale_quantity_derived_plan``. They are stored pre-multiplied by the ordered
quantity at creation, so an unscaled copy claims the source's hours — and the source's
whole-job component demand — at the duplicate's quantity.

The laser-nest document reference
---------------------------------
Nest ``document_id`` IS carried, and no new ``Document`` row or blob is created —
the duplicate points at the SOURCE work order's drawing. That is verified safe for
reading: ``api/endpoints/laser_nests.get_laser_nest_document`` resolves the PDF via
``nest.document_id`` and filters the ``Document`` by ``company_id`` only, never by
work order, so the operator preview works on the duplicate exactly as on the source.

**The Document row still belongs to the source work order.** Deleting the source's
drawing (or the source work order, if that ever cascades to its documents) breaks
the duplicate's preview — and a template's stored plan carries the same reference,
which is one reason ``DELETE /work-orders/{id}?hard_delete=true`` still refuses while a
template names the job. Copying the blob was rejected as the alternative: it
doubles storage per duplicate for a byte-identical PDF and creates a second
document number for one drawing, which is worse for traceability than a shared
reference.

What the duplicate REFUSES, and what it merely skips
----------------------------------------------------
The governing rule: **a duplicate must never mint a work order the create path would
have rejected.** One button is not a licence to route around a gate a planner would
have hit by hand. Two conditions therefore fail the whole call with a 409:

* the source's produced part has since been SOFT-DELETED
  (``_assert_source_part_available``) — a retired part must not go back into
  production in one click;
* an operation's process-sheet FAMILY has no released revision
  (``ProcessSheetUnavailableError``, code ``PROCESS_SHEET_UNAVAILABLE``) — byte-identical
  to what ``create_work_order`` raises for the same condition.

Everything else that cannot be copied faithfully is SKIPPED rather than guessed at, and
every skip is both recorded in the work order's audit ``extra_data`` (invariant 2 — an
omission belongs on the chain, not in a log line) and RETURNED to the caller on
``DuplicateResult`` so the endpoint can put it in front of the planner. A skip the
planner never sees is the failure mode that matters here: they release the job believing
it carries its material demand, no shortage shows, and stock is never deducted.

**That rule is structural, not a convention**, in two places:

* Each skip is built AS ITS RESPONSE SCHEMA (``WorkOrderDuplicateSkippedOperation`` /
  ``WorkOrderDuplicateSkippedAllocation``), here, inside the caller's transaction —
  never as a hand-rolled dict validated after the commit. A mistyped key is then a
  ``ValidationError`` that rolls the whole duplicate back, not a 500 on a work order
  that already exists and whose skips nobody will ever see. One definition also means
  the audit ``extra_data`` shape and the response shape cannot drift apart: the audit
  rows are ``model_dump()`` of the very objects the endpoint returns.
* An omission with NO channel to reach the planner through RAISES rather than logging.
  See ``_copy_laser_nests``: a nest whose source operation was not copied would reach
  neither list, so it is a hard failure instead of a dropped nest.

Tenancy, audit, atomicity
-------------------------
Every read here is company-scoped through ``tenant_query`` (invariant 1) — the
caller resolves the source work order the same way, and build re-scopes every master-data
read to the caller's company, so a stored plan can never pull another tenant's rows. Nothing commits: the work
order, its operations, their process-sheet step snapshots, the nest package, the
nests, the material ties and every ``audit_log`` row are flushed into ONE unit of
work that the CALLER commits, so a partial duplicate (a header with no nests, or
operations with no snapshot steps) cannot survive a failure mid-copy.
``AuditService.log`` only flushes, which is what makes that hold.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional, Union

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.db.tenant_filter import tenant_query
from app.models.bom import BOM
from app.models.document import Document
from app.models.laser_nest import LaserNest, LaserNestPackage
from app.models.part import Part
from app.models.part_number_alias import normalize_alias_key
from app.models.process_sheet import WOOperationStep
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.models.work_order_material import AllocationSource, AllocationStatus, WorkOrderMaterialAllocation
from app.schemas.work_order import (
    WorkOrderDuplicateNestPartChange,
    WorkOrderDuplicateSkippedAllocation,
    WorkOrderDuplicateSkippedOperation,
)
from app.schemas.work_order_plan_snapshot import (
    PlanLaserNest,
    PlanLaserNestPart,
    PlanMaterialTie,
    PlanOperation,
    WorkOrderPlanSnapshot,
)
from app.services import process_sheet_service
from app.services.audit_service import AuditService
from app.services.bom_revision_service import newer_active_bom_warning
from app.services.laser_nest_parts_service import carry_plan_nest_parts

# Both imported rather than reimplemented, so a duplicated work order can never
# disagree with the paths that created the thing it is copying:
#   _recompute_child_quantity_ordered — the ONE definition of a laser work order's
#     ordered quantity (sum of its non-deleted planned runs).
#   _uom_value — the unit snapshot every other tie-creating path takes.
from app.services.laser_nest_service import _recompute_child_quantity_ordered, _uom_value
from app.services.laser_nest_text import normalize_nest_descriptors
from app.services.material_tie_part_gate import PART_NOT_TIEABLE_REASON, part_is_tieable_material
from app.services.part_number_resolver import resolve_part_by_number
from app.services.work_order_state_service import is_batch_pool_work_order

# No module logger, deliberately. Every omission this service can produce has a channel
# that reaches the planner (the two ``skipped_*`` lists) and the audit chain; anything
# that has neither raises. A log line is exactly the outcome those rules exist to
# prevent, so there is nothing here for one to say.


@dataclass
class DuplicateResult:
    """What one duplicate produced, for the caller's audit/telemetry needs.

    The two ``skipped_*`` lists are part of the CONTRACT, not debug output: they are
    written to the work order's audit ``extra_data`` AND returned to the planner on the
    endpoint's response envelope. See the module docstring on refusals vs skips.

    They are typed as the RESPONSE SCHEMAS, not as ``list[dict]``, so the endpoint hands
    them straight to ``WorkOrderDuplicateResponse`` and the audit rows are their
    ``model_dump()``. That is what keeps a malformed skip from surviving to a 500 after
    the commit — see the module docstring.
    """

    work_order: WorkOrder
    operation_count: int = 0
    nest_count: int = 0
    allocation_count: int = 0
    package_id: Optional[int] = None
    # Ties on the source that were deliberately NOT copied, with the reason. Recorded
    # on the work order's audit row so an omission is on the chain rather than silent.
    skipped_allocations: list[WorkOrderDuplicateSkippedAllocation] = field(default_factory=list)
    # Source operations that were deliberately NOT copied, same channel, same reason.
    skipped_operations: list[WorkOrderDuplicateSkippedOperation] = field(default_factory=list)
    # Which sheet families resolved to which released revisions at snapshot time — the
    # same summary shape ``create_work_order`` stamps on its own audit row.
    process_sheet_snapshot: list[dict] = field(default_factory=list)
    # Set when the copy KEPT a BOM that is no longer the part's active one (owner decision 2,
    # 2026-12-11: a copy of an old-revision job keeps its BOM, with a warning that a newer
    # revision exists). Same two channels as the skips: the response and the audit row.
    bom_revision_warning: Optional[str] = None
    # Nest parts-table links that did not carry as captured (PR 6) -- same two channels.
    nest_part_changes: list[WorkOrderDuplicateNestPartChange] = field(default_factory=list)


@dataclass(frozen=True)
class _LaserNestBacking:
    """Which SOURCE operations back a laser nest, and which back only a dead one.

    Read once, up front, because two different decisions need it and they need it at
    different points in the copy:

    ``nest_backed_operation_ids``
        Every source operation with a nest row, live or soft-deleted. A tie on one of
        these plans against NEST RUNS, never against the work-order quantity — see
        ``_recomputed_qty_planned``, where getting that wrong is a ~40x planning error.

    ``deleted_only_operation_ids``
        Operations whose only nest is soft-deleted. ``soft_delete_laser_nest`` parks
        such an operation ON_HOLD *without* cancelling its material tie, so the source
        row is inert but still present. Copying it resets it to PENDING, and a laser WO
        promotes EVERY pending operation to READY at release
        (``work_order_state_service.release_first_ready_operation``) — so the duplicate
        would push a nest task with no nest, no CNC number and no drawing onto the kiosk
        queue. These operations are skipped entirely.

    ``uq_laser_nests_operation`` is unconditional on ``work_order_operation_id``, so an
    operation has at most one nest row ever and the two sets can only differ by live
    nests. The "no live nest" test is still written out rather than assumed, so the sets
    stay correct if that constraint is ever relaxed.
    """

    nest_backed_operation_ids: frozenset[int]
    deleted_only_operation_ids: frozenset[int]


def duplicate_work_order(
    db: Session,
    *,
    source: WorkOrder,
    quantity_ordered: float,
    due_date: Optional[date],
    company_id: int,
    user_id: int,
    audit: AuditService,
) -> DuplicateResult:
    """Copy ``source``'s plan onto a new DRAFT work order in the same company.

    Capture-then-build: :func:`capture_work_order_plan` reads the source's plan, and
    :func:`build_work_order_from_plan` creates the new work order from it. The two
    halves are the ONE copy engine; this function is the in-memory composition of
    them, and a work order template is the same composition with the snapshot stored
    in between.

    ``source`` must already be resolved company-scoped and non-deleted by the caller
    (the endpoint answers a miss with 404). Everything this function reads is
    re-scoped to ``company_id`` anyway — a duplicate that pulled another tenant's
    operations would be a security defect, not a copy bug.

    Raises ``HTTPException(409)`` when the source's part has been retired, and
    ``ProcessSheetUnavailableError`` (409, ``PROCESS_SHEET_UNAVAILABLE``) when a sheet
    family has no released revision — both BEFORE anything the caller would have to
    unwind, and both matching what the create path does. See the module docstring.

    Flushes but never commits. Wrap the call in ``atomic_transaction(db)``.
    """
    plan = capture_work_order_plan(db, source=source, company_id=company_id)
    return build_work_order_from_plan(
        db,
        plan=plan,
        quantity_ordered=quantity_ordered,
        due_date=due_date,
        company_id=company_id,
        user_id=user_id,
        audit=audit,
    )


def capture_work_order_plan(db: Session, *, source: WorkOrder, company_id: int) -> WorkOrderPlanSnapshot:
    """Read ``source``'s PLAN into a snapshot. Reads only; writes nothing.

    Captures exactly what the build half copies off the source work order — the header
    plan fields, every operation's instructions, the LIVE laser nests and the OPEN
    material ties — and nothing from the production record (module docstring: the
    instructions carry, the record does not). Master data is captured by id only and
    re-read at build time; see ``app.schemas.work_order_plan_snapshot``.

    Every read is scoped to ``company_id`` (invariant 1). The source WORK ORDER itself is
    NOT filtered for ``is_deleted``: the caller decides whether a tombstoned job may be
    captured (``resolve_catalogable_work_order`` refuses one for a NEW template; a
    legacy template's lazy backfill reads through it — see the template service).
    Laser nests ARE filtered (invariant 3): a soft-deleted nest is never captured, and
    an operation whose only nest is dead is captured flagged ``laser_nest_deleted`` so
    build can skip it with a reason.

    A ``batch_pool`` child is refused. Duplicate would copy the type with no batch
    membership, and a null ``bom_id`` would pin the set part's active BOM.
    """
    if is_batch_pool_work_order(source):
        raise HTTPException(
            status_code=409,
            detail=(
                "A batch-pool work order cannot be duplicated or saved as a template. "
                "Create another batch release instead."
            ),
        )
    nest_backing = _laser_nest_backing(db, source=source, company_id=company_id)

    source_operations = (
        tenant_query(db, WorkOrderOperation, company_id)
        .filter(WorkOrderOperation.work_order_id == source.id)
        .order_by(WorkOrderOperation.sequence, WorkOrderOperation.id)
        .all()
    )
    sheet_ids = _capture_process_sheet_ids(
        db, operation_ids=[operation.id for operation in source_operations], company_id=company_id
    )
    operations = [
        PlanOperation(
            source_operation_id=operation.id,
            sequence=operation.sequence,
            operation_number=operation.operation_number,
            name=operation.name,
            description=operation.description,
            operation_group=operation.operation_group,
            setup_instructions=operation.setup_instructions,
            run_instructions=operation.run_instructions,
            work_center_id=operation.work_center_id,
            component_part_id=operation.component_part_id,
            component_quantity=operation.component_quantity,
            setup_time_hours=operation.setup_time_hours,
            run_time_hours=operation.run_time_hours,
            run_time_per_piece=operation.run_time_per_piece,
            requires_inspection=operation.requires_inspection,
            inspection_type=operation.inspection_type,
            process_sheet_source_sheet_id=sheet_ids.get(operation.id),
            nest_backed=operation.id in nest_backing.nest_backed_operation_ids,
            laser_nest_deleted=operation.id in nest_backing.deleted_only_operation_ids,
        )
        for operation in source_operations
    ]

    nests, package_name = _capture_laser_nests(db, source=source, company_id=company_id)
    ties = _capture_material_ties(db, source=source, company_id=company_id)

    return WorkOrderPlanSnapshot(
        captured_at=datetime.utcnow(),
        source_work_order_id=source.id,
        source_work_order_number=source.work_order_number,
        part_id=source.part_id,
        work_order_type=getattr(source.work_order_type, "value", source.work_order_type),
        quantity_ordered=float(source.quantity_ordered or 0.0),
        priority=source.priority,
        customer_name=source.customer_name,
        customer_po=source.customer_po,
        po_line_item=source.po_line_item,
        po_date=source.po_date,
        sales_order_id=source.sales_order_id,
        notes=source.notes,
        special_instructions=source.special_instructions,
        sequential_operations=bool(source.sequential_operations),
        estimated_hours=source.estimated_hours,
        estimated_cost=source.estimated_cost,
        bom_id=source.bom_id,
        operations=operations,
        laser_nests=nests,
        laser_nest_package_name=package_name,
        material_ties=ties,
    )


def build_work_order_from_plan(
    db: Session,
    *,
    plan: WorkOrderPlanSnapshot,
    quantity_ordered: float,
    due_date: Optional[date],
    company_id: int,
    user_id: int,
    audit: AuditService,
    template_name: Optional[str] = None,
) -> DuplicateResult:
    """Create a new DRAFT work order from a captured plan. The rules live HERE.

    ``template_name`` is set when the plan came from a work order template; it only
    changes the wording of a master-data refusal (it tells the planner to refresh the
    template). The rules are identical either way.

    Every refusal, skip, rescale and re-snapshot this module documents is applied by
    this function, against LIVE master data at the moment it runs: the produced part
    (retired → 409), each tie's part (deleted / not tieable → skip, unit of measure
    re-snapshotted), each component part (prefix re-mint), each process-sheet family
    (currently-released revision, or 409). Only the source WORK ORDER's content is
    frozen in ``plan`` — and this function never reads the source work order row, so it
    builds identically whether that job is live, soft-deleted or since edited.

    Flushes but never commits. Wrap the call in ``atomic_transaction(db)``.
    """
    # Local import: ``generate_work_order_number`` lives in the work-orders ENDPOINT
    # module, which imports this service at load time. Importing it at module scope
    # would close the cycle. Same precedent as ``laser_nest_service._create_nest_document``
    # importing ``documents.generate_document_number``.
    from app.api.endpoints.work_orders import generate_work_order_number

    # Refusal gate first, before a single row is written: a duplicate must not be able
    # to put a retired part back into production.
    _assert_plan_part_available(db, plan=plan, company_id=company_id)
    # Every other captured master-data id the build writes into a new row, checked in
    # one batched pass, also before the first write.
    _assert_plan_references_available(db, plan=plan, company_id=company_id, template_name=template_name)

    new_work_order = _copy_header(
        db,
        plan=plan,
        quantity_ordered=quantity_ordered,
        due_date=due_date,
        company_id=company_id,
        user_id=user_id,
        work_order_number=generate_work_order_number(db, company_id),
    )

    operation_map, skipped_operations = _copy_operations(
        db,
        plan=plan,
        new_work_order=new_work_order,
        company_id=company_id,
    )

    # Re-snapshot the traveler BEFORE the nests and ties, so the 409 for an unreleasable
    # sheet family lands as early as the create path's does.
    process_sheet_snapshot = _resnapshot_process_sheet_steps(
        db, plan=plan, operation_map=operation_map, company_id=company_id
    )

    nest_part_changes: list[WorkOrderDuplicateNestPartChange] = []
    package, nests, planned_runs_by_source_operation = _build_laser_nests(
        db,
        nest_part_changes=nest_part_changes,
        nests=plan.laser_nests,
        package_name=plan.laser_nest_package_name,
        source_work_order_id=plan.source_work_order_id,
        source_work_order_number=plan.source_work_order_number,
        new_work_order=new_work_order,
        operation_map=operation_map,
        company_id=company_id,
        user_id=user_id,
        audit=audit,
    )

    # ------------------------------------------------------------------
    # A nest-bearing work order's quantity is DERIVED, not chosen.
    # ------------------------------------------------------------------
    # `_recompute_child_quantity_ordered` defines `quantity_ordered` as the sum of
    # the WO's non-deleted `planned_runs`, and every nest mutation path in
    # `laser_nest_service` re-asserts it. Honouring a caller-supplied quantity here
    # would leave the duplicate as the ONE laser work order in the system where that
    # is false — until the next nest edit silently "corrected" it out from under the
    # planner. Nests carry their runs across verbatim, so the sum is already the
    # right answer; the requested quantity is deliberately ignored in this case, and
    # the endpoint reports the derived value back so the UI never shows a number the
    # server did not store.
    effective_quantity = float(quantity_ordered)
    if nests:
        effective_quantity = _recompute_child_quantity_ordered(db, new_work_order, company_id)

    # ONE quantity ratio for the whole duplicate: the plan numbers below and every
    # non-nest-backed tie in ``_copy_material_allocations`` scale by the same factor, or
    # the duplicate would plan hours for one quantity and material for another.
    quantity_ratio = _scale_quantity_derived_plan(
        new_work_order,
        operation_map,
        source_quantity=float(plan.quantity_ordered or 0),
        new_quantity=effective_quantity,
        quantity_is_derived=bool(nests),
    )

    allocations, skipped = _copy_material_allocations(
        db,
        plan=plan,
        new_work_order=new_work_order,
        operation_map=operation_map,
        planned_runs_by_source_operation=planned_runs_by_source_operation,
        quantity_ratio=quantity_ratio,
        company_id=company_id,
        user_id=user_id,
        audit=audit,
    )

    result = DuplicateResult(
        work_order=new_work_order,
        operation_count=len(operation_map),
        nest_count=len(nests),
        allocation_count=len(allocations),
        package_id=package.id if package is not None else None,
        skipped_allocations=skipped,
        skipped_operations=skipped_operations,
        process_sheet_snapshot=process_sheet_snapshot,
        bom_revision_warning=newer_active_bom_warning(db, new_work_order, company_id),
        nest_part_changes=nest_part_changes,
    )

    # Lineage on the tamper-evident chain (invariant 2). The source work order's id AND
    # number are recorded so an auditor reading the new job can see it was DERIVED from
    # another one — the row on the new WO is the only place that fact exists, since the
    # duplicate carries no FK back to its source. Both come from the PLAN, i.e. the job
    # as it stood when the plan was captured.
    audit.log_create(
        resource_type="work_order",
        resource_id=new_work_order.id,
        resource_identifier=new_work_order.work_order_number,
        new_values=new_work_order,
        description=(f"Duplicated work order {plan.source_work_order_number} as {new_work_order.work_order_number}"),
        extra_data={
            "source": "work_order_duplicate",
            "source_work_order_id": plan.source_work_order_id,
            "source_work_order_number": plan.source_work_order_number,
            "part_id": new_work_order.part_id,
            "quantity": float(new_work_order.quantity_ordered),
            # Recorded only when the two differ, i.e. a nest-bearing WO whose
            # quantity was derived from its runs instead of taken from the caller.
            **(
                {"requested_quantity": float(quantity_ordered)}
                if float(new_work_order.quantity_ordered) != float(quantity_ordered)
                else {}
            ),
            "operation_count": result.operation_count,
            "laser_nest_count": result.nest_count,
            "laser_nest_package_id": result.package_id,
            "material_allocation_count": result.allocation_count,
            # ``model_dump()`` of the very objects the endpoint returns — one definition,
            # so the chain and the response can never describe a skip differently.
            "skipped_material_allocations": [entry.model_dump() for entry in result.skipped_allocations],
            # Source operations deliberately not copied (a soft-deleted laser nest), on
            # the chain for the same reason the tie skips are: an omission a planner can
            # act on must not exist only in a log line.
            "skipped_operations": [entry.model_dump() for entry in result.skipped_operations],
            # Same key and same shape ``create_work_order`` writes: which sheet families
            # resolved to which released revisions for this job's traveler. A duplicate
            # is snapshotted from the CURRENTLY-released revision, so this is how an
            # auditor sees that the duplicate's traveler may differ from the source's.
            "process_sheet_snapshot": result.process_sheet_snapshot,
            # Nest parts-table links that landed proposed / unmatched instead of as captured
            # (PR 6). Omitted when none, so a nest-less duplicate writes the extra_data it did.
            **(
                {"nest_part_changes": [entry.model_dump() for entry in result.nest_part_changes]}
                if result.nest_part_changes
                else {}
            ),
            # The factor the copied plan numbers were multiplied by (1.0 = unscaled).
            "quantity_ratio": quantity_ratio,
            # The BOM the copy builds from (migration 144), and the warning when it is not the
            # part's active one any more (PR 7b) -- the same text the planner is shown. Both keys
            # only when set, so an unpinned (pre-144 / part-less) copy's row stays byte-identical.
            **({"bom_id": new_work_order.bom_id} if new_work_order.bom_id is not None else {}),
            **({"bom_revision_warning": result.bom_revision_warning} if result.bom_revision_warning else {}),
        },
    )
    return result


def _assert_plan_part_available(db: Session, *, plan: WorkOrderPlanSnapshot, company_id: int) -> None:
    """Refuse (409) to build a work order whose produced part has been retired.

    Judged against the LIVE part row, never the plan: a part retired after a template
    captured its plan still refuses, exactly as a duplicate of the live source would.

    ``POST /work-orders`` has the same gap today — it resolves the part by id without a
    soft-delete predicate — so this is not fixing a regression, it is refusing to make
    the gap one click wide. Duplicate is the path where it matters: creating a work order
    by hand at least means typing the retired part number in, while duplicating a
    completed job puts a retired part back into production with a button.

    It is also the same rule the tie half of this service already applies. ``POST
    /work-orders/{id}/material-allocations`` refuses a deleted part outright, so
    ``_copy_material_allocations`` skips ties whose part is gone; refusing the tie's part
    while blindly copying the PRODUCED part would be the service contradicting itself.

    Part-less plans (standalone laser-cutting nest WOs) are a no-op here: the
    ``ck_work_orders_part_required_unless_laser`` CHECK is what makes ``part_id IS NULL``
    legal for them, and there is no part to retire.
    """
    if plan.part_id is None:
        return
    part = tenant_query(db, Part, company_id).filter(Part.id == plan.part_id).first()
    if part is not None and not getattr(part, "is_deleted", False):
        return

    identifier = part.part_number if part is not None else f"id {plan.part_id}"
    raise HTTPException(
        status_code=409,
        detail=(
            f"Cannot duplicate work order {plan.source_work_order_number}: its part {identifier} has been deleted. "
            "Restore the part, or create a new work order against a current part."
        ),
    )


def _assert_plan_references_available(
    db: Session,
    *,
    plan: WorkOrderPlanSnapshot,
    company_id: int,
    template_name: Optional[str] = None,
) -> None:
    """Refuse (409) a build whose captured master-data ids no longer resolve. Writes nothing.

    A plan names work centers, component parts and nest drawings BY ID, and the build
    writes those ids straight into new rows. A stored template plan can outlive them —
    a drawing detached from the source nest and then physically deleted (the document
    delete guard cannot see a snapshot), a component part hard-deleted or retired, a
    work center deactivated after the capture, or a legacy row pointing across tenants.
    Building anyway would mint a job that cannot run (an inactive work center), reference
    another company's row (invariant 1), or die on a foreign key at flush as an
    unexplained 409. So every id the build will write is checked HERE, batched and
    tenant-scoped, before the first mutation:

    * each built operation's ``work_center_id`` — exists in this company AND is active;
    * each built operation's ``component_part_id`` — exists in this company, not deleted;
    * each captured nest's ``document_id`` — exists in this company.

    Operations captured as ``laser_nest_deleted`` are skipped by the build, so they are
    not checked. A plain duplicate runs the same check against its fresh capture: a live
    source carrying one of these defects is refused too, rather than copied.

    ``sales_order_id`` is deliberately NOT checked — it is carried unvalidated, exactly as
    the duplicate path has always carried it.
    """
    built = [operation for operation in plan.operations if not operation.laser_nest_deleted]
    problems: list[str] = []

    work_center_ids = {operation.work_center_id for operation in built}
    if work_center_ids:
        work_centers = {
            work_center.id: work_center
            for work_center in tenant_query(db, WorkCenter, company_id).filter(WorkCenter.id.in_(work_center_ids)).all()
        }
        for work_center_id in sorted(work_center_ids):
            work_center = work_centers.get(work_center_id)
            if work_center is None:
                problems.append(f"work center id {work_center_id} no longer exists")
            elif work_center.is_active is False:
                problems.append(f"work center '{work_center.name}' is inactive")

    component_ids = {operation.component_part_id for operation in built if operation.component_part_id}
    if component_ids:
        components = {
            part.id: part for part in tenant_query(db, Part, company_id).filter(Part.id.in_(component_ids)).all()
        }
        for component_id in sorted(component_ids):
            component = components.get(component_id)
            if component is None:
                problems.append(f"component part id {component_id} no longer exists")
            elif getattr(component, "is_deleted", False):
                problems.append(f"component part {component.part_number} has been deleted")

    document_ids = {nest.document_id for nest in plan.laser_nests if nest.document_id is not None}
    if document_ids:
        present = {
            document_id
            for (document_id,) in tenant_query(db, Document, company_id)
            .with_entities(Document.id)
            .filter(Document.id.in_(document_ids))
            .all()
        }
        for nest in plan.laser_nests:
            if nest.document_id is not None and nest.document_id not in present:
                label = nest.cnc_number or nest.nest_name or f"id {nest.source_nest_id}"
                problems.append(f"the drawing for nest {label} no longer exists")

    if not problems:
        return

    if template_name is not None:
        subject = f"Cannot create a work order from template '{template_name}'"
        remedy = (
            "Refresh the template from a current work order to re-capture its plan, or fix the record and try again."
        )
    else:
        subject = f"Cannot duplicate work order {plan.source_work_order_number}"
        remedy = "Fix the work order's routing or nests, then duplicate it again."
    raise HTTPException(status_code=409, detail=f"{subject}: {'; '.join(problems)}. {remedy}")


def _laser_nest_backing(db: Session, *, source: WorkOrder, company_id: int) -> _LaserNestBacking:
    """One read of the source's nest rows, live and soft-deleted. See ``_LaserNestBacking``.

    Nests are reached through their OPERATION (the join
    ``laser_nest_service._recompute_child_quantity_ordered`` uses), which scopes to this
    work order and drops nests with a NULL ``work_order_operation_id`` — those back no
    operation, so they inform no decision here. Because that is an INNER join on
    ``LaserNest.work_order_operation_id == WorkOrderOperation.id``, every id the loop
    below sees is non-NULL by construction and no NULL guard is written for it. Unlike
    every other nest read in this module, this one does NOT filter ``is_deleted``: a dead
    nest is precisely what it is looking for.
    """
    rows = (
        db.query(LaserNest.work_order_operation_id, LaserNest.is_deleted)
        .join(WorkOrderOperation, LaserNest.work_order_operation_id == WorkOrderOperation.id)
        .filter(
            LaserNest.company_id == company_id,
            WorkOrderOperation.company_id == company_id,
            WorkOrderOperation.work_order_id == source.id,
        )
        .all()
    )

    nest_backed: set[int] = set()
    with_live_nest: set[int] = set()
    for operation_id, is_deleted in rows:
        nest_backed.add(operation_id)
        if not is_deleted:
            with_live_nest.add(operation_id)

    return _LaserNestBacking(
        nest_backed_operation_ids=frozenset(nest_backed),
        deleted_only_operation_ids=frozenset(nest_backed - with_live_nest),
    )


def _capture_process_sheet_ids(db: Session, *, operation_ids: list[int], company_id: int) -> dict[int, int]:
    """``{source_operation_id: source_sheet_id}`` — the sheet each operation's steps came from.

    ``WorkOrderOperation`` carries no ``process_sheet_id``, so the sheet FAMILY is
    resolved through the operation's own ``wo_operation_steps.source_sheet_id``. One id
    per operation: the snapshot writes every step of ONE resolved sheet onto an
    operation, so the lowest ``(sequence, id)`` step's sheet id identifies the family
    unambiguously. Operations with no snapshot steps contribute no entry — they had no
    sheet attached. This is the CAPTURE half of ``_resnapshot_process_sheet_steps``.
    """
    if not operation_ids:
        return {}
    steps = (
        tenant_query(db, WOOperationStep, company_id)
        .filter(WOOperationStep.work_order_operation_id.in_(operation_ids))
        .order_by(WOOperationStep.work_order_operation_id, WOOperationStep.sequence, WOOperationStep.id)
        .all()
    )
    sheet_id_by_source_operation: dict[int, int] = {}
    for step in steps:
        sheet_id_by_source_operation.setdefault(step.work_order_operation_id, step.source_sheet_id)
    return sheet_id_by_source_operation


def _resnapshot_process_sheet_steps(
    db: Session,
    *,
    plan: WorkOrderPlanSnapshot,
    operation_map: dict[int, WorkOrderOperation],
    company_id: int,
) -> list[dict]:
    """Re-snapshot each copied operation's process-sheet steps. Returns the audit summary.

    ``wo_operation_steps`` is the immutable per-operation snapshot of a released process
    sheet, and it is the input to the operation-completion gate
    (``process_sheet_service.missing_required_steps``). That gate is documented to return
    ``[]`` — complete freely — for an operation with ZERO snapshot steps, which is the
    correct answer for work that predates process sheets and the WRONG answer for a
    duplicate: a source operation that refuses completion without a conforming,
    gauge-attributed MEASUREMENT record would, on a duplicate carrying no steps, complete
    with no measurement, no SPC point, no gauge attribution, no OOT->NCR path and nothing
    to pre-fill the AS9102 FAI — on a job whose entire premise is "same plan as last
    time". Note that the deliberate escape hatch, force-complete, stamps the very steps it
    bypasses onto its audit row; a duplicate with no steps bypassed the same gate with no
    record at all.

    **Re-snapshot, never copy the source's snapshot rows.** ``WorkOrderOperation`` carries
    no ``process_sheet_id``, so the sheet FAMILY is resolved through the source
    operation's own ``wo_operation_steps.source_sheet_id`` — the released revision that
    was snapshotted onto the source. Handing that id to
    ``process_sheet_service.snapshot_steps_for_work_order`` is exactly what the routing
    hands it (a sheet row to resolve a family from), so the duplicate lands on whatever
    revision is released NOW. That is the settled snapshot semantics (scope doc
    2026-07-06: releasing Rev B flows to future WOs without re-attaching routings) and a
    duplicate is a future WO. Copying the source's rows verbatim would instead freeze a
    revision that may since have been superseded or obsoleted.

    The seam is reused rather than reimplemented, which is what buys the refusal:
    ``snapshot_steps_for_work_order`` raises ``ProcessSheetUnavailableError`` (409,
    ``PROCESS_SHEET_UNAVAILABLE``) for a family with no released revision, so the
    duplicate refuses exactly where ``create_work_order`` refuses. It also does its own
    flush for operation PKs, and only flushes — the caller's unit of work stays atomic.

    One ``source_sheet_id`` per source operation: the snapshot writes every step of ONE
    resolved sheet onto an operation, so the lowest ``(sequence, id)`` step's sheet id
    identifies the family unambiguously. Operations with no snapshot steps contribute no
    pair and are left with none, which is correct — they had no sheet attached.
    """
    if not operation_map:
        return []

    # The sheet ids were captured with the plan (``_capture_process_sheet_ids``); the
    # REVISION is resolved now, by the shared seam. Ordered by source operation id, the
    # order the pre-split read produced, so the audit summary reads the same.
    pairs: list[tuple[WorkOrderOperation, Optional[int]]] = [
        (operation_map[operation.source_operation_id], operation.process_sheet_source_sheet_id)
        for operation in sorted(plan.operations, key=lambda captured: captured.source_operation_id)
        if operation.source_operation_id in operation_map and operation.process_sheet_source_sheet_id is not None
    ]
    if not pairs:
        return []
    return process_sheet_service.snapshot_steps_for_work_order(db, company_id, pairs)


def _scale_quantity_derived_plan(
    new_work_order: WorkOrder,
    operation_map: dict[int, WorkOrderOperation],
    *,
    source_quantity: float,
    new_quantity: float,
    quantity_is_derived: bool,
) -> float:
    """Scale the copied plan numbers to the duplicate's quantity. Returns the ratio used.

    Three columns are stored PRE-MULTIPLIED by the ordered quantity, so copying them
    verbatim states the SOURCE's job at the duplicate's quantity:

    ``WorkOrderOperation.run_time_hours``
        ``create_routing_operations_for_work_order`` writes ``run_hours_per_unit x
        quantity``. Duplicate a 100-piece job at 10 and every operation still claims the
        100-piece run hours, which is not cosmetic: scheduling sizes capacity and slots
        from it, the dispatch board shows it, and ``completion_cost_service`` reads
        ``run_time_hours`` FIRST and only falls back to ``run_time_per_piece x
        ordered_qty`` when it is zero.

    ``WorkOrderOperation.component_quantity``
        The WHOLE-JOB total for a component operation — ``qty_per_assembly x
        work_order.quantity_ordered``, written that way by BOTH writers
        (``work_orders._create_assembly_routing_operations`` and
        ``work_orders._reconcile_operation_component_quantities``) and relied on as such
        by ``completion_inventory_service._routing_backflush_demand``. Duplicate a
        100-piece assembly at 10 and the component operations still carry the 100-piece
        total. Its readers are live, not archival: ``work_order_state_service
        .operation_target_quantity`` returns ``component_quantity`` IN PREFERENCE to the
        work-order quantity, so the kiosk, the dispatch board, the wallboard, the
        completion caps and the op-satisfied rollup would all target the source's total;
        and the backflush leg recovers a per-unit rate as ``stated / ordered``, which on
        an unscaled copy is off by ``source_qty / new_qty``.

    Header ``estimated_hours`` / ``estimated_cost``
        Stale the same way — the cost estimator integrates the operations at the ordered
        quantity.

    **Scaled, not recomputed.** Two recomputations were available and both are worse:

    * from ``run_time_per_piece`` — the routing copy never writes that column at all (it
      writes only ``run_time_hours``), so it is 0.0 on every routing-generated operation
      and recomputing would zero out the whole plan;
    * for ``component_quantity``, by calling ``work_orders
      ._reconcile_operation_component_quantities`` on the new work order, which is what
      ``create_work_order`` does. It only heals when the produced part still has an ACTIVE
      BOM that still contains the component — a component dropped from the BOM since the
      source ran keeps the stale whole-job total, silently — and none of the readers named
      above run it, so nothing else would ever correct it. It would also re-derive the
      plan from today's BOM rather than reproduce the source's, which contradicts this
      service's rule that the instructions CARRY. Multiplying by ``new_quantity /
      source_quantity`` needs no BOM, cannot partially apply, and reproduces
      ``qty_per_assembly x new_quantity`` (and ``run_hours_per_unit x new_quantity``)
      exactly, because that is what the copied value was divided into.

    ``setup_time_hours`` is deliberately NOT scaled — setup is per-job, and creation does
    not multiply it by quantity either.

    Two cases return 1.0 and touch nothing:

    * ``quantity_is_derived`` — a nest-bearing duplicate. Its quantity is not the
      caller's to choose; it is the sum of the nests' planned runs, and the nests carry
      their runs across VERBATIM, so per-run the plan is unchanged and the honest factor
      is exactly 1.0. Computing ``new / source`` here instead would let drift between the
      source's stored header quantity and its own runs sum leak in as a spurious rescale
      of a plan nothing about has changed. (Nest operations are born with
      ``run_time_hours = 0.0`` anyway, so this guard is about being right on purpose
      rather than by arithmetic accident.)
    * a non-positive ``source_quantity`` — legacy data that predates the ``> 0`` CHECK.
      Copy the plan unscaled rather than divide by zero or refuse a job the planner is
      trying to re-run. Same posture as the tie ratio this value now also serves.

    **Why scaling ``component_quantity`` cannot corrupt a nest operation.** On a nest
    operation the column is NOT a quantity-derived total at all — ``laser_nest_service``
    writes ``planned_runs`` into it (at import, at manual create, and on every edit via
    ``sync_laser_nest_to_operation``), and runs carry across verbatim, so scaling it by
    anything but 1.0 would be a corruption. It is unreachable rather than merely
    unlikely, on the ``quantity_is_derived`` guard above plus one structural fact:

    * ``quantity_is_derived`` is ``bool(nests)`` — the source's LIVE nests — and this
      function returns 1.0 before its first ``setattr``, so if even one live nest exists
      NOTHING on the work order is scaled;
    * and if NO live nest exists, every nest-backed operation is in
      ``deleted_only_operation_ids`` (``nest_backed - with_live_nest``), so
      ``_copy_operations`` skips it and it never enters ``operation_map`` — the loop below
      cannot reach it.

    So the two sets — operations whose ``component_quantity`` means runs, and operations
    this loop touches — are disjoint by construction, not by coincidence.
    """
    if quantity_is_derived or source_quantity <= 0:
        return 1.0
    ratio = float(new_quantity) / source_quantity
    if ratio == 1.0:
        return ratio

    new_work_order.estimated_hours = float(new_work_order.estimated_hours or 0.0) * ratio
    new_work_order.estimated_cost = float(new_work_order.estimated_cost or 0.0) * ratio
    for operation in operation_map.values():
        operation.run_time_hours = float(operation.run_time_hours or 0.0) * ratio
        # Whole-job component total, not a per-unit rate — see the docstring. Only the
        # component operations carry one; the rest are 0.0 and stay 0.0.
        operation.component_quantity = float(operation.component_quantity or 0.0) * ratio
    return ratio


def _copy_header(
    db: Session,
    *,
    plan: WorkOrderPlanSnapshot,
    quantity_ordered: float,
    due_date: Optional[date],
    company_id: int,
    user_id: int,
    work_order_number: str,
) -> WorkOrder:
    """The new work order row. Every omitted column is the production record.

    Deliberately NOT set (left at the column default / NULL): ``quantity_complete``,
    ``quantity_scrapped``, ``scrap_reason``, ``scrap_reason_code_id``, ``actual_start``,
    ``actual_end``, ``actual_hours``, ``actual_cost``, ``lot_number``,
    ``serial_numbers``, ``unit_number``, ``released_by``, ``released_at``,
    ``current_operation_id``, ``scheduled_start``, ``scheduled_end``, ``version``,
    ``parent_work_order_id``, ``must_ship_by``, ``dispatch_rank`` — see the module
    docstring for the three that are judgement calls.

    ``dispatch_rank`` (114) is the planner's position for THIS job in the shop-wide
    dispatch plan, the work-order twin of the operation-level ``run_order`` the
    module docstring explains: a decision about the source job, not part of its plan.
    A duplicate is a new job nobody has placed yet, so it lands outside the plan.

    ``unit_number`` (083) is the one omission that is about IDENTITY rather than
    about production history: a duplicate is the NEXT unit, not the same one, so
    carrying it would mint two work orders both claiming to build unit 2410048 and
    put that claim on the kiosk, the dispatch board and the TV wall. The planner
    types the new unit on the duplicate.

    ``sequential_operations`` carries (081): it is an instruction about how the route
    unlocks, not something the source job earned by running.

    ``bom_id`` carries (144, owner decision 2026-12-11): the BOM the source job was built
    from is plan, and its operations' ``component_quantity`` were derived from it, so the copy
    keeps building from it even after a newer revision is activated. Checked against live rows
    (this company, this part, not deleted); anything else -- including a pre-144 source with no
    pin -- pins the part's ACTIVE BOM, exactly as every create door does.

    ``part_id`` and ``work_order_type`` are copied as a PAIR, which is what keeps
    ``ck_work_orders_part_required_unless_laser`` satisfied by construction: a
    part-less source can only be a ``laser_cutting`` work order, and the duplicate
    stays one.
    """
    new_work_order = WorkOrder(
        company_id=company_id,
        work_order_number=work_order_number,
        part_id=plan.part_id,
        work_order_type=plan.work_order_type,
        quantity_ordered=float(quantity_ordered),
        due_date=due_date,
        status=WorkOrderStatus.DRAFT,
        priority=plan.priority,
        customer_name=plan.customer_name,
        customer_po=plan.customer_po,
        po_line_item=plan.po_line_item,
        po_date=plan.po_date,
        sales_order_id=plan.sales_order_id,
        notes=plan.notes,
        special_instructions=plan.special_instructions,
        # How this job's operations unlock is PLAN, not record: re-running the same weld
        # assembly must re-run it in the same order. Copied explicitly rather than left
        # to the column default, which is the OPPOSITE value for a pooled source -- a
        # duplicated batch/pool work order would otherwise come back as a sequenced
        # routing and show the floor one item of eighteen.
        sequential_operations=bool(plan.sequential_operations),
        # Estimates are part of the PLAN (what this job is expected to take), so they
        # carry; the actuals beside them are the record and do not. Both are stated at
        # the SOURCE's quantity, so ``_scale_quantity_derived_plan`` rescales them once
        # the duplicate's effective quantity is known.
        estimated_hours=plan.estimated_hours or 0.0,
        estimated_cost=plan.estimated_cost or 0.0,
        created_by=user_id,
    )
    _carry_bom_pin(db, new_work_order=new_work_order, plan=plan, company_id=company_id)
    db.add(new_work_order)
    db.flush()
    return new_work_order


def _carry_bom_pin(db: Session, *, new_work_order: WorkOrder, plan: WorkOrderPlanSnapshot, company_id: int) -> None:
    """Set the copy's ``bom_id`` (migration 144) before its INSERT. See ``_copy_header``."""
    # Local import for the same cycle reason as ``generate_work_order_number``.
    from app.api.endpoints.work_orders import pin_work_order_bom

    if plan.bom_id is not None and plan.part_id is not None:
        carried = (
            tenant_query(db, BOM, company_id)
            .filter(BOM.id == plan.bom_id, BOM.part_id == plan.part_id, BOM.is_deleted == False)  # noqa: E712
            .first()
        )
        if carried is not None:
            new_work_order.bom_id = carried.id
            return
    pin_work_order_bom(db, new_work_order, company_id)


def _remint_component_prefix(operation: WorkOrderOperation, company_id: int, db: Session) -> str:
    """The copied operation's name, with a stale component prefix refreshed.

    A BOM-exploded operation's ``name`` is minted ``f"{component.part_number} -
    {routing_op.name}"``. That prefix is a SNAPSHOT of the number the component
    carried when the SOURCE work order was raised, and copying it verbatim into a
    brand-new DRAFT job -- which will then be released and run -- injects a dead
    identifier into fresh production. Not a decaying legacy problem: every future
    duplicate of that work order would carry it.

    So the prefix is re-minted here, and ONLY under a proof:

        the existing prefix must itself resolve to THIS operation's component part

    resolved case-insensitively through the part's current number or one of its
    RETIRED numbers (``part_number_aliases``). That guard is the whole design. Without
    it this would rewrite a supervisor's hand-typed ``"Weld - Station 3"`` into
    ``"BRACKET-9 - Station 3"``, destroying an instruction -- ``PUT
    /work-orders/operations/{id}`` exposes ``name`` as free text, so any operation can
    legitimately hold a name that merely LOOKS minted.

    Anything unproven falls through VERBATIM. A copy that fails to refresh is a
    cosmetic staleness the floor can read past; a copy that rewrites a human's
    instruction is lost information.

    WHY THIS DOES NOT CONTRADICT THIS MODULE'S OWN RULE. ``_copy_operations``
    deliberately refuses to re-derive ``component_quantity`` from today's BOM, on the
    grounds that the instructions CARRY and the plan is reproduced, not recomputed.
    That objection does not reach here: this re-mints a DISPLAY IDENTIFIER for a
    ``component_part_id`` that is itself copied unchanged, so it names the same
    physical article the source named -- it does not consult a BOM, and it cannot
    change what the operation is for. The closer precedent is laser-nest descriptors,
    which this same service deliberately re-canonicalizes on the way across so a
    duplicate cannot re-inject a legacy spelling.

    The build half calls :func:`_remint_name` directly with the plan's captured name and
    the LIVE component part; this wrapper keeps the operation-shaped entry point.
    """
    return _remint_name(operation.name, operation.component_part, company_id, db)


def _remint_name(name: Optional[str], component: Optional[Part], company_id: int, db: Session) -> str:
    """The rule behind :func:`_remint_component_prefix`, over a name and a live component part."""
    name = name or ""
    if not component or " - " not in name:
        return name

    prefix, remainder = name.split(" - ", 1)
    prefix = prefix.strip()
    if not prefix:
        return name

    if normalize_alias_key(prefix) == normalize_alias_key(component.part_number):
        # Already current -- the overwhelmingly common case. Return the original
        # string rather than a rebuilt one so nothing else about it can drift.
        return name

    # The prefix is not the component's current number. Re-mint ONLY if it is a
    # number that component used to carry; otherwise it is somebody's own text.
    resolution = resolve_part_by_number(db, company_id, prefix)
    if resolution and resolution.part.id == component.id:
        return f"{component.part_number} - {remainder}"
    return name


def _copy_operations(
    db: Session,
    *,
    plan: WorkOrderPlanSnapshot,
    new_work_order: WorkOrder,
    company_id: int,
) -> tuple[dict[int, WorkOrderOperation], list[WorkOrderDuplicateSkippedOperation]]:
    """One fresh operation per captured operation. Returns ``({source_op_id: new_op}, skipped)``.

    ``WorkOrderOperation`` carries no ``SoftDeleteMixin`` (only ``TenantMixin``), so
    there is no ``is_deleted`` predicate to apply here — every operation row on the
    source is live by definition. That is exactly why capture records
    ``PlanOperation.laser_nest_deleted``: an operation whose LASER NEST was soft-deleted
    is a dead operation wearing a live row, and only the nest table knows it (see
    ``_LaserNestBacking``). Each skip is returned with its reason for the audit row and
    the caller's response.

    Carried (the instructions): ``sequence``, ``operation_number``, ``name``,
    ``description``, ``operation_group``, ``setup_instructions``, ``run_instructions``,
    ``setup_time_hours``, ``run_time_hours``, ``run_time_per_piece``, ``work_center_id``,
    ``component_part_id``, ``component_quantity``, ``requires_inspection``,
    ``inspection_type``.

    ``run_time_hours`` and ``component_quantity`` are carried here but rescaled
    afterwards by ``_scale_quantity_derived_plan`` — both are stored pre-multiplied by
    the ordered quantity, so both are plan numbers stated at the SOURCE's quantity. They
    are copied verbatim at this point because the duplicate's EFFECTIVE quantity is not
    known until the nests have been copied (a nest-bearing work order derives it from
    their runs), so the one ratio is applied in one place, once, afterwards.

    Reset (the record): ``status`` -> ``PENDING``, every ``quantity_*`` (including
    ``quantity_reworked``) -> 0, ``actual_setup_hours`` / ``actual_run_hours`` -> 0, and
    ``actual_start`` / ``actual_end`` / ``started_by`` / ``completed_by`` /
    ``last_reported_*`` / ``inspection_complete`` / ``scrap_reason`` /
    ``scrap_reason_code_id`` / ``scheduled_start`` / ``scheduled_end`` / ``version``
    left at their defaults. ``quantity_short_declared`` (migration 117) is the one
    ``quantity_*`` left NULL rather than 0: it is the short a named person declared when
    closing the SOURCE operation (owner ruling 1), NULL means never declared, and a
    fresh copy has declared nothing.

    Reset (scheduling OUTPUT, not the plan): ``run_order``. See the module docstring —
    it is the manager's dispatch ranking for one machine's board, the same class of thing
    as ``scheduled_start`` / ``scheduled_end``, and carrying it would let a duplicate
    displace the run order the manager set for work already queued at that machine.

    PENDING is right even for a laser dispatch pool whose source nest ops were born
    READY: the duplicate is DRAFT, and ``release_first_ready_operation`` promotes EVERY
    pending nest op to READY at release for a laser work order (for a routed job it
    promotes every pending op whose predecessor gate passes under the clock-in rule —
    all the ops sharing one work center, but not one at a downstream work center).
    Birthing them READY here would put un-released work on the kiosk queue.
    """
    # The component parts the prefix re-mint reads, LIVE and in one batched read --
    # otherwise one SELECT per operation on a 40-nest package.
    component_ids = {operation.component_part_id for operation in plan.operations if operation.component_part_id}
    components: dict[int, Part] = {}
    if component_ids:
        components = {
            part.id: part for part in tenant_query(db, Part, company_id).filter(Part.id.in_(component_ids)).all()
        }

    operation_map: dict[int, WorkOrderOperation] = {}
    skipped_operations: list[WorkOrderDuplicateSkippedOperation] = []
    for operation in plan.operations:
        if operation.laser_nest_deleted:
            # The nest this operation exists to run was soft-deleted. Copying it would
            # put a nest task with no nest on the kiosk queue at release.
            #
            # Built as the RESPONSE SCHEMA, not a dict: this runs inside the caller's
            # transaction, so a malformed skip fails here and rolls the duplicate back,
            # instead of 500-ing on the response of a work order that already committed.
            skipped_operations.append(
                WorkOrderDuplicateSkippedOperation(
                    source_operation_id=operation.source_operation_id,
                    operation_number=operation.operation_number,
                    sequence=operation.sequence,
                    reason="laser_nest_deleted",
                )
            )
            continue
        new_operation = WorkOrderOperation(
            company_id=company_id,
            work_order_id=new_work_order.id,
            work_center_id=operation.work_center_id,
            component_part_id=operation.component_part_id,
            component_quantity=operation.component_quantity,
            sequence=operation.sequence,
            operation_number=operation.operation_number,
            # Re-minted when (and only when) the existing prefix provably names this
            # operation's own component part -- see _remint_component_prefix. Anything
            # else copies verbatim.
            name=_remint_name(
                operation.name,
                components.get(operation.component_part_id) if operation.component_part_id else None,
                company_id,
                db,
            ),
            description=operation.description,
            operation_group=operation.operation_group,
            setup_instructions=operation.setup_instructions,
            run_instructions=operation.run_instructions,
            setup_time_hours=operation.setup_time_hours or 0.0,
            run_time_hours=operation.run_time_hours or 0.0,
            run_time_per_piece=operation.run_time_per_piece or 0.0,
            actual_setup_hours=0.0,
            actual_run_hours=0.0,
            status=OperationStatus.PENDING,
            quantity_complete=0.0,
            quantity_scrapped=0.0,
            quantity_reworked=0.0,
            requires_inspection=operation.requires_inspection,
            inspection_type=operation.inspection_type,
            inspection_complete=False,
        )
        db.add(new_operation)
        operation_map[operation.source_operation_id] = new_operation

    # Flush before the snapshots, nests and ties are built: all three scope themselves
    # to an operation id, and the session runs with autoflush off.
    db.flush()
    return operation_map, skipped_operations


def _capture_laser_nests(
    db: Session, *, source: WorkOrder, company_id: int
) -> tuple[list[PlanLaserNest], Optional[str]]:
    """The source's LIVE nests, in id order, plus the name their copy's package takes.

    Nests are reached through their OPERATION (the same join
    ``laser_nest_service._recompute_child_quantity_ordered`` uses), which does three
    things at once: it scopes to this work order, it drops soft-deleted nests
    (``is_deleted == False`` — invariant 3), and it drops any nest whose
    ``work_order_operation_id`` is NULL. That last one is deliberate: a nest with no
    operation has nothing to attach to on the duplicate and would be invisible anyway
    (``WorkOrderResponse`` surfaces nests through operations).

    The package name is resolved here, at capture, because it is a fact about the
    SOURCE's packages (see ``_source_package_name``). ``None`` when there are no nests.
    """
    source_nests = (
        db.query(LaserNest)
        .join(WorkOrderOperation, LaserNest.work_order_operation_id == WorkOrderOperation.id)
        .filter(
            LaserNest.company_id == company_id,
            LaserNest.is_deleted == False,  # noqa: E712
            WorkOrderOperation.company_id == company_id,
            WorkOrderOperation.work_order_id == source.id,
        )
        .order_by(LaserNest.id)
        .all()
    )
    if not source_nests:
        return [], None

    captured = [
        PlanLaserNest(
            source_nest_id=nest.id,
            source_operation_id=nest.work_order_operation_id,
            nest_name=nest.nest_name,
            cnc_file_name=nest.cnc_file_name,
            cnc_file_path=nest.cnc_file_path,
            cnc_number=nest.cnc_number,
            document_id=nest.document_id,
            planned_runs=nest.planned_runs,
            material=nest.material,
            thickness=nest.thickness,
            sheet_size=nest.sheet_size,
            revision=nest.revision,
            unit_part_id=nest.unit_part_id,
            # PR 6: the parts-table rows as they stand, re-resolved at build (owner decision Q3).
            parts=[
                PlanLaserNestPart(
                    row_index=row.row_index,
                    reference_raw=row.reference_raw,
                    find_number=row.find_number,
                    find_flags=list(row.find_flags or []),
                    part_id=row.part_id,
                    unit_part_id=row.unit_part_id,
                    bom_item_id=row.bom_item_id,
                    sheet_qty=row.sheet_qty,
                    total_qty=row.total_qty,
                    missing_qty=row.missing_qty,
                    runs_at_parse=row.runs_at_parse,
                    stated_qty_per_unit=row.stated_qty_per_unit,
                    match_source=row.match_source,
                    status=row.status,
                    document_id=nest.document_id,
                    confirmed_by=row.confirmed_by if row.status == "confirmed" else None,
                    confirmed_at=row.confirmed_at if row.status == "confirmed" else None,
                )
                for row in nest.parts
            ],
        )
        for nest in source_nests
    ]
    return captured, _source_package_name(db, source_nests, company_id, source)


def _copy_laser_nests(
    db: Session,
    *,
    source: WorkOrder,
    new_work_order: WorkOrder,
    operation_map: dict[int, WorkOrderOperation],
    company_id: int,
    user_id: int,
    audit: AuditService,
) -> tuple[Optional[LaserNestPackage], list[LaserNest], dict[int, int]]:
    """Capture ``source``'s live nests and build them onto ``new_work_order`` in one step.

    The nest-only composition of :func:`_capture_laser_nests` and
    :func:`_build_laser_nests` — the same two halves ``duplicate_work_order`` runs,
    scoped to the nests. Kept as the narrow entry point for driving the nest copy
    against a hand-built ``operation_map`` (which is how the unreachable
    "live nest whose operation was not copied" refusal is pinned). Not a second copy
    implementation: it adds no rule of its own.
    """
    nests, package_name = _capture_laser_nests(db, source=source, company_id=company_id)
    return _build_laser_nests(
        db,
        nest_part_changes=[],
        nests=nests,
        package_name=package_name,
        source_work_order_id=source.id,
        source_work_order_number=source.work_order_number,
        new_work_order=new_work_order,
        operation_map=operation_map,
        company_id=company_id,
        user_id=user_id,
        audit=audit,
    )


def _build_laser_nests(
    db: Session,
    *,
    nest_part_changes: list[WorkOrderDuplicateNestPartChange],
    nests: list[PlanLaserNest],
    package_name: Optional[str],
    source_work_order_id: int,
    source_work_order_number: str,
    new_work_order: WorkOrder,
    operation_map: dict[int, WorkOrderOperation],
    company_id: int,
    user_id: int,
    audit: AuditService,
) -> tuple[Optional[LaserNestPackage], list[LaserNest], dict[int, int]]:
    """Copy the captured live nests onto ONE new package on the duplicate.

    Returns ``(package, new_nests, {source_op_id: planned_runs})`` — the last map is
    the run basis the material-tie copy scales an operation-scoped ``qty_planned`` by.

    ONE package for all of them, regardless of how many the source had. The two unique
    constraints both hold by construction: ``uq_laser_nests_operation`` because every
    new nest gets a freshly-created operation, and ``uq_laser_nests_package_file``
    (``package_id``, ``nest_name``, ``cnc_file_name``) because at most one package per
    work order can hold IMPORTED nests — an import wipes every prior package on the
    child WO — and manual nests carry ``cnc_file_name IS NULL``, which both Postgres
    and SQLite treat as distinct in a unique constraint.

    A live nest whose source operation is somehow absent from ``operation_map`` RAISES
    (``RuntimeError``) rather than being logged and dropped. It is unreachable today —
    the only operations ``_copy_operations`` skips are ones with no live nest — but it is
    the single omission in this service with no channel to the planner: there is no
    "skipped nest" list, so a dropped nest would reach neither the response envelope nor
    the audit ``extra_data``. Raising makes an unreachable case that later becomes
    reachable fail loudly instead of silently shipping a short laser job.

    ``source_path`` is deliberately NULL on the new package: the duplicate was not
    imported from a package directory, it was derived from another work order, and
    pointing at the source's (temporary) extract path would be a false provenance.
    That NULL does NOT make this package reusable by
    ``laser_nest_service.create_manual_laser_nest`` — its lookup matches on
    ``package_name == "Manual entry"`` AND ``source_path IS NULL``, and this package
    carries the SOURCE's package name (see ``_source_package_name``). A planner who
    later adds a nest by hand to the duplicate therefore gets a second, separate
    "Manual entry" package on the same work order, exactly as they would on any
    imported one. That is the existing behavior for imported packages, not a
    regression introduced here.

    ``document_id`` is carried as a REFERENCE (module docstring). Nothing here reads the
    source work order row, so a captured plan builds the same nests whether that job is
    live or soft-deleted.
    """
    if not nests:
        return None, [], {}

    package = LaserNestPackage(
        company_id=company_id,
        # Independent job: the duplicate's package hangs off the NEW work order only.
        parent_work_order_id=None,
        child_work_order_id=new_work_order.id,
        package_name=package_name or f"Duplicated from {source_work_order_number}",
        source_path=None,
        import_status="imported",
        created_by=user_id,
    )
    db.add(package)
    db.flush()

    new_nests: list[LaserNest] = []
    planned_runs_by_source_operation: dict[int, int] = {}
    for nest in nests:
        new_operation = operation_map.get(nest.source_operation_id)
        if new_operation is None:
            # Unreachable today: the only operations ``_copy_operations`` skips are those
            # with no LIVE nest, and capture records live nests only.
            #
            # It RAISES rather than logging-and-continuing because this is the one
            # omission in the whole service with no channel to the planner: there is no
            # "skipped nest" list on ``DuplicateResult``, so a dropped nest would reach
            # neither the response envelope nor the audit ``extra_data``, and the planner
            # would release a laser job silently short one nest. Failing the call rolls
            # the whole duplicate back (the caller's ``atomic_transaction``) and leaves a
            # 500 someone has to explain — which is the correct cost for an invariant
            # that was supposed to be impossible to violate.
            raise RuntimeError(
                f"Cannot duplicate work order {source_work_order_number}: live nest {nest.source_nest_id} is "
                f"backed by source operation {nest.source_operation_id}, which was not copied. A nest that "
                "reaches neither the response nor the audit chain must not be silently dropped."
            )
        planned_runs_by_source_operation[nest.source_operation_id] = int(nest.planned_runs or 0)
        # The sheet descriptors are canonicalized on the way across, NOT copied
        # byte-for-byte -- the one field group on this path where faithful
        # copying works against the caller. Duplicating a pre-normalization job
        # would re-inject a legacy spelling ("144x60") into new data and
        # re-fragment the grouping key `laser_nest_text` exists to keep whole.
        # The transform is meaning-preserving (case / whitespace / separator
        # only), so the copied plan still describes the same sheet.
        copied_material, copied_thickness, copied_sheet_size = normalize_nest_descriptors(
            nest.material, nest.thickness, nest.sheet_size
        )
        new_nest = LaserNest(
            company_id=company_id,
            package_id=package.id,
            work_order_operation_id=new_operation.id,
            nest_name=nest.nest_name,
            cnc_file_name=nest.cnc_file_name,
            cnc_file_path=nest.cnc_file_path,
            cnc_number=nest.cnc_number,
            # The REFERENCE, not the blob — see the module docstring.
            document_id=nest.document_id,
            planned_runs=nest.planned_runs,
            completed_runs=0,
            material=copied_material,
            thickness=copied_thickness,
            sheet_size=copied_sheet_size,
            # The program's revision label carries (it describes the program, not the run);
            # a snapshot stored before migration 138 has none and reads as "A".
            revision=nest.revision or "A",
            unit_part_id=nest.unit_part_id,
        )
        db.add(new_nest)
        new_nests.append(new_nest)

    # Flush so every nest has a real PK before the audit rows name it.
    db.flush()
    plan_nest_by_new_id = {new_nest.id: plan_nest for new_nest, plan_nest in zip(new_nests, nests)}

    # One CREATE row per nest, in the same shape the package import writes
    # (``work_orders._run_laser_nest_import``), plus the source lineage.
    for new_nest in new_nests:
        audit.log_create(
            resource_type="laser_nest",
            resource_id=new_nest.id,
            resource_identifier=new_nest.cnc_number or new_nest.nest_name,
            new_values={
                "nest_name": new_nest.nest_name,
                "cnc_number": new_nest.cnc_number,
                "planned_runs": new_nest.planned_runs,
                "material": new_nest.material,
                "thickness": new_nest.thickness,
                "sheet_size": new_nest.sheet_size,
                "document_id": new_nest.document_id,
                "revision": new_nest.revision,
                "work_order_operation_id": new_nest.work_order_operation_id,
                "package_id": new_nest.package_id,
            },
            extra_data={
                "child_work_order_id": new_work_order.id,
                "source": "work_order_duplicate",
                "source_work_order_id": source_work_order_id,
                "source_work_order_number": source_work_order_number,
                # The drawing is SHARED with the source work order, not re-uploaded.
                "document_shared_with_source": new_nest.document_id is not None,
            },
        )
        # PR 6: the nest's parts table, re-resolved against LIVE master data (owner decision
        # Q3), after the nest's CREATE row. A carried confirmation is required evidence.
        plan_nest = plan_nest_by_new_id[new_nest.id]
        if plan_nest.parts:
            nest_part_changes.extend(
                carry_plan_nest_parts(
                    db,
                    plan_nest=plan_nest,
                    new_nest=new_nest,
                    new_work_order=new_work_order,
                    company_id=company_id,
                    user_id=user_id,
                    audit=audit,
                )
            )

    return package, new_nests, planned_runs_by_source_operation


def _source_package_name(
    db: Session,
    source_nests: list[LaserNest],
    company_id: int,
    source: WorkOrder,
) -> str:
    """Name for the duplicate's single package: the source's earliest package name.

    Read off the NESTS' own ``package_id`` rather than off
    ``LaserNestPackage.child_work_order_id`` — the nests are the rows being copied, so
    their package is the one whose name describes them, whichever work order the
    package happens to be linked to. Tenant-scoped, with a derived fallback so a name
    always exists (``package_name`` is NOT NULL).
    """
    package_ids = {nest.package_id for nest in source_nests if nest.package_id is not None}
    if package_ids:
        package = (
            tenant_query(db, LaserNestPackage, company_id)
            .filter(LaserNestPackage.id.in_(package_ids))
            .order_by(LaserNestPackage.id)
            .first()
        )
        if package is not None and package.package_name:
            return package.package_name
    return f"Duplicated from {source.work_order_number}"


def _capture_material_ties(db: Session, *, source: WorkOrder, company_id: int) -> list[PlanMaterialTie]:
    """The source's OPEN material ties, in id order. See ``_copy_material_allocations``.

    Only ``status == OPEN`` ties are captured. CANCELLED/CLOSED rows are tombstones
    (``work_order_material.py``: status IS the tombstone, there is no ``is_deleted``
    here) — a tie the planner untied, or one a nest re-import superseded, is not part
    of the plan being re-run. Lot pins, consumption and the unit snapshot are NOT
    captured: build clears the first two and re-snapshots the third from the live part.
    """
    source_allocations = (
        tenant_query(db, WorkOrderMaterialAllocation, company_id)
        .filter(
            WorkOrderMaterialAllocation.work_order_id == source.id,
            WorkOrderMaterialAllocation.status == AllocationStatus.OPEN,
        )
        .order_by(WorkOrderMaterialAllocation.id)
        .all()
    )
    return [
        PlanMaterialTie(
            source_allocation_id=allocation.id,
            part_id=allocation.part_id,
            work_order_operation_id=allocation.work_order_operation_id,
            source=getattr(allocation.source, "value", allocation.source),
            qty_per_run=allocation.qty_per_run,
            qty_planned=allocation.qty_planned,
            notes=allocation.notes,
        )
        for allocation in source_allocations
    ]


def _copy_material_allocations(
    db: Session,
    *,
    plan: WorkOrderPlanSnapshot,
    new_work_order: WorkOrder,
    operation_map: dict[int, WorkOrderOperation],
    planned_runs_by_source_operation: dict[int, int],
    quantity_ratio: float,
    company_id: int,
    user_id: int,
    audit: AuditService,
) -> tuple[list[WorkOrderMaterialAllocation], list[WorkOrderDuplicateSkippedAllocation]]:
    """Copy the OPEN material ties. Returns ``(new_allocations, skipped)``.

    Only ``status == OPEN`` ties are copied. CANCELLED/CLOSED rows are tombstones
    (``work_order_material.py``: status IS the tombstone, there is no ``is_deleted``
    here) — a tie the planner untied, or one a nest re-import superseded, is not part
    of the plan being re-run.

    Scope follows the source: an operation-scoped tie attaches to the CORRESPONDING new
    operation, a work-order-scoped tie (``work_order_operation_id IS NULL``) attaches to
    the new work order. The two are not interchangeable — a work-order-scoped tie with a
    ``qty_per_run`` is a 422 on the tie API — so a tie whose operation was somehow not
    copied is SKIPPED rather than silently re-scoped to the work order.

    Reset, and this is the load-bearing one: ``pinned_inventory_item_id`` /
    ``pinned_lot_number`` are ALWAYS cleared. A lot pin says "consume from THIS lot",
    and the lot the source job pinned was very likely consumed by the source job. The
    duplicate would then point at stock that no longer exists, or — worse — at a lot
    that has since been re-received under the same row and has nothing to do with this
    work. Unpinned means FIFO picks at consume time, which is the correct default for a
    job that has not started. ``qty_consumed`` resets to 0 and ``status`` to OPEN for the
    same reason: the ledger, not this row, is the record of what moved.

    ``qty_planned`` is re-derived for a nest-backed tie and SCALED for every other one, so
    a duplicate at a different quantity plans a different amount of material:

    * operation-scoped, nest-backed — RE-DERIVED as ``COALESCE(qty_per_run, 1.0) x
      planned_runs``, byte-identical to what
      ``laser_nest_service.create_nest_material_allocation`` computes when a nest tie is
      first created. This is the one branch that does not scale the source value, and it
      has the better basis for it: the runs came across verbatim and the nest-tie creator
      is the definition of what such a tie should hold. NEVER the work-order quantity —
      see ``_recomputed_qty_planned`` for why substituting it there is a ~40x error.
    * everything else (operation-scoped without a nest, and work-order-scoped) — the
      source's ``qty_planned`` scaled by ``quantity_ratio``, the one factor
      ``_scale_quantity_derived_plan`` also applied to the plan hours, so the duplicate
      cannot plan hours for one quantity and material for another. A same-quantity
      duplicate (the common case) multiplies by exactly 1.0 and reproduces the source
      value bit-for-bit.

      **``qty_planned`` is caller-supplied and INDEPENDENT of ``qty_per_run``**, which is
      why it is scaled rather than recomputed from the rate. ``MaterialAllocationCreate``
      requires ``qty_planned`` and leaves ``qty_per_run`` optional (defaulted to 1.0 on an
      operation-scoped tie when omitted — ``api/endpoints/work_order_materials``), so
      "500 lb of bar to OP20" is a perfectly ordinary tie with ``qty_per_run = 1.0`` and
      ``qty_planned = 500``. Recomputing it as ``qty_per_run x quantity_ordered`` — which
      this branch used to do — silently rewrote that to the work-order quantity, with no
      skip, nothing on the response and nothing on the chain to say the number changed.

    ``unit_of_measure`` is RE-SNAPSHOTTED from the part, not carried from the source
    tie. The model documents the column as a snapshot of ``Part.unit_of_measure`` *at
    tie time*, and this tie's time is now — a part restocked in a different unit since
    the source job would otherwise hand the new tie a label its own quantity is no
    longer expressed in, which is the one way a copied tie can quietly mis-state how
    much material a nest draws. Falls back to the source value only when the part row
    carries no unit at all.

    Four conditions SKIP a tie rather than guess at it — THREE of them producible. Each
    appends a ``WorkOrderDuplicateSkippedAllocation`` carrying the source allocation id,
    the part, the source operation and a machine-readable ``reason``; the list is recorded
    in the work order's audit ``extra_data`` AND returned to the caller, which is what
    puts the omission in front of the planner rather than only on the chain:

    ``part_not_available``
        The tie's part has since been SOFT-DELETED. ``POST
        /work-orders/{id}/material-allocations`` refuses a deleted part outright, so
        re-creating one here would mint a tie no planner could have made by hand.
    ``part_not_tieable``
        The tie's part is one the shop PRODUCES — a MANUFACTURED part or an ASSEMBLY.
        Reachable only from a LEGACY tie: both live tie-write doors run
        ``material_tie_part_gate.assert_part_is_tieable_material`` and refuse 422, but ties
        predating that gate were never backfilled. This is the same argument as
        ``part_not_available`` one class of defect over — copying such a row would mint a
        tie no planner could make by hand, and it would land OPEN on a DRAFT work order
        where completion draws against it, depleting finished goods to build the job.
        Consumption never auto-reverses (invariant 6b), so the copy is the last cheap
        moment to refuse. This path asks the predicate directly rather than the 422
        wrapper: a duplicate is not a tie-creation request, and aborting the whole copy
        over one legacy row would be a worse answer than telling the planner which tie to
        re-make by hand.
    ``operation_not_copied``
        The tie's operation was not copied — in practice its laser nest was
        soft-deleted, so the operation was skipped (see ``_copy_operations``). Re-scoping
        the tie to the work order instead is not available: a work-order-scoped tie with
        a ``qty_per_run`` is a 422 on the tie API, so the two scopes are not
        interchangeable.
    ``nest_runs_unavailable`` — DEFENSIVE; NOT CURRENTLY PRODUCIBLE.
        The tie is operation-scoped and nest-backed, but no run count came across for it.
        No caller can see this today and clients should not be told to expect it: an
        operation in ``nest_backed_operation_ids`` with no live nest is by construction in
        ``deleted_only_operation_ids``, so ``_copy_operations`` skips it and its tie hits
        ``operation_not_copied`` first; and every operation with a live nest gets an entry
        in ``planned_runs_by_source_operation`` (``_copy_laser_nests`` writes one per nest
        it copies, and raises rather than skipping if it cannot). The branch is kept
        because the alternative if it ever DID become reachable — substituting the
        work-order quantity — is a ~40x planning error, and refusing beats that. See
        ``_recomputed_qty_planned``.
    """
    source_allocations = plan.material_ties
    if not source_allocations:
        return [], []

    # Which source operations a NEST backs (live or dead) — captured with the plan.
    nest_backed_operation_ids = frozenset(
        operation.source_operation_id for operation in plan.operations if operation.nest_backed
    )

    # No ``part_id is not None`` filter: ``work_order_material_allocations.part_id`` is
    # NOT NULL, so every row has one and a guard here would be dead code that also made
    # the response schema pretend the field is nullable.
    part_ids = {allocation.part_id for allocation in source_allocations}
    parts = {part.id: part for part in tenant_query(db, Part, company_id).filter(Part.id.in_(part_ids)).all()}

    new_allocations: list[WorkOrderMaterialAllocation] = []
    skipped: list[WorkOrderDuplicateSkippedAllocation] = []

    def _skip(allocation: PlanMaterialTie, reason: str) -> None:
        # The RESPONSE SCHEMA, not a dict — validated here, inside the caller's
        # transaction, rather than at response-build time after the commit.
        skipped.append(
            WorkOrderDuplicateSkippedAllocation(
                source_allocation_id=allocation.source_allocation_id,
                part_id=allocation.part_id,
                # Named so a chain reader can join a skipped tie to the skipped
                # operation entry that explains it.
                source_work_order_operation_id=allocation.work_order_operation_id,
                reason=reason,
            )
        )

    for allocation in source_allocations:
        part = parts.get(allocation.part_id)
        if part is None or getattr(part, "is_deleted", False):
            _skip(allocation, "part_not_available")
            continue

        # The THIRD tie constructor, behind the same predicate as the other two. The part
        # is re-read here (it has to be, for the UoM re-snapshot), so asking what class it
        # is now costs nothing — and it is the only moment this path can ask: after the
        # copy, the new tie is standing demand nothing re-checks.
        if not part_is_tieable_material(part):
            # The shared literal, not a copy of it: the RESTORE seam reports the same
            # reason for the same predicate, and the two envelopes are documented as
            # having the same shape.
            _skip(allocation, PART_NOT_TIEABLE_REASON)
            continue

        new_operation_id: Optional[int] = None
        if allocation.work_order_operation_id is not None:
            new_operation = operation_map.get(allocation.work_order_operation_id)
            if new_operation is None:
                _skip(allocation, "operation_not_copied")
                continue
            new_operation_id = new_operation.id

        qty_planned = _recomputed_qty_planned(
            allocation,
            nest_backed=allocation.work_order_operation_id in nest_backed_operation_ids,
            planned_runs=planned_runs_by_source_operation.get(allocation.work_order_operation_id),
            quantity_ratio=quantity_ratio,
        )
        if qty_planned is None:
            _skip(allocation, "nest_runs_unavailable")
            continue

        new_allocation = WorkOrderMaterialAllocation(
            company_id=company_id,
            work_order_id=new_work_order.id,
            work_order_operation_id=new_operation_id,
            part_id=allocation.part_id,
            source=AllocationSource(allocation.source),
            status=AllocationStatus.OPEN,
            qty_per_run=allocation.qty_per_run,
            qty_planned=qty_planned,
            # Snapshot of the part's unit AS OF NOW — see the docstring. Routed through
            # the same helper the nest and hand-created tie paths use, so all three
            # snapshot the unit identically (lowercase enum value, "each" fallback).
            unit_of_measure=_uom_value(part),
            qty_consumed=0.0,
            # Never carry a lot pin — see the docstring.
            pinned_inventory_item_id=None,
            pinned_lot_number=None,
            notes=allocation.notes,
            created_by=user_id,
        )
        db.add(new_allocation)
        new_allocations.append(new_allocation)

    db.flush()

    # Same audit shape as ``laser_nest_service.create_nest_material_allocation`` and
    # ``POST /work-orders/{id}/material-allocations`` — the three tie-creation paths are
    # kept in lock-step so a chain reader sees one consistent record per tie.
    for new_allocation in new_allocations:
        part = parts.get(new_allocation.part_id)
        part_number = part.part_number if part is not None else new_allocation.part_id
        audit.log_create(
            "work_order_material_allocation",
            new_allocation.id,
            f"WO {new_work_order.work_order_number} / part {part_number}",
            new_values=new_allocation,
            description=(
                f"Tied {new_allocation.qty_planned} {new_allocation.unit_of_measure} of part {part_number} "
                f"to work order {new_work_order.work_order_number} (duplicated from "
                f"{plan.source_work_order_number})"
            ),
            extra_data={
                "work_order_id": new_work_order.id,
                "work_order_operation_id": new_allocation.work_order_operation_id,
                "part_id": new_allocation.part_id,
                "source": new_allocation.source.value,
                "pinned_inventory_item_id": None,
                "duplicated_from_work_order_id": plan.source_work_order_id,
                "duplicated_from_work_order_number": plan.source_work_order_number,
            },
        )

    return new_allocations, skipped


def _recomputed_qty_planned(
    allocation: Union[WorkOrderMaterialAllocation, PlanMaterialTie],
    *,
    nest_backed: bool,
    planned_runs: Optional[int],
    quantity_ratio: float,
) -> Optional[float]:
    """The duplicate's planning demand for one tie, or ``None`` to SKIP it.

    Exactly ONE branch re-derives the number from scratch — the nest-backed one, which
    has a better basis than the stored value: ``COALESCE(qty_per_run, 1.0) x
    planned_runs`` is what ``laser_nest_service.create_nest_material_allocation`` writes
    when a nest tie is first created, and the runs came across verbatim. Every other tie
    SCALES the source's own ``qty_planned`` by ``quantity_ratio``.

    **Why the non-nest operation-scoped tie scales rather than recomputing.**
    ``qty_planned`` is caller-supplied and independent of ``qty_per_run``:
    ``MaterialAllocationCreate`` requires ``qty_planned`` (``gt=0``) and leaves
    ``qty_per_run`` optional, and the endpoint stores ``qty_planned`` verbatim while
    defaulting ``qty_per_run`` to 1.0 on an operation-scoped tie when it is omitted. So
    "500 lb of bar to OP20" is an ordinary tie holding ``qty_per_run = 1.0``,
    ``qty_planned = 500``. Recomputing it as ``qty_per_run x quantity_ordered`` — the
    previous behavior — turned that into the work-order quantity: a silent rewrite, with
    no skip, nothing on the response and nothing on the chain. Scaling also makes this
    function's contract uniform, which the recomputation broke: a SAME-quantity duplicate
    now reproduces the source value bit-for-bit on every non-nest tie, not just the
    work-order-scoped ones.

    **Why the nest-backed branch REFUSES instead of substituting.** A nest-backed
    operation's run basis is ``planned_runs``, which is a per-nest number (a nest runs 3
    sheets) and has nothing to do with the work order's ordered quantity, which for a
    laser WO is the SUM of every nest's runs (40 nests x 3 = 120). Falling back to the
    work-order quantity therefore does not degrade gracefully — it inflates one nest's
    sheet demand by roughly the nest count. ``qty_planned`` is planning demand only, so
    nothing over-consumes on the back of it (the consumption engine reconciles to
    ``qty_per_run x (complete + scrapped)``, not to this column), but the shortage and MRP
    views read it and would show a ~40x material requirement for that nest. A missing tie
    the planner is told about beats a present tie that is wrong by two orders of
    magnitude. That refusal is defence, not a live path — see ``_copy_material_allocations``
    on ``nest_runs_unavailable``.

    ``planned_runs == 0`` is a legitimate value and is honoured as 0.0, not treated as
    "unknown". Only ``None`` — nest-backed but no run count came across at all — refuses.
    The distinction matters because the caller passes ``dict.get(...)``, where a truthiness
    test would have swallowed a real zero.
    """
    # The branch predicate stated in full — "operation-scoped AND nest-backed" — rather
    # than leaning on the caller deriving ``nest_backed`` from the operation id. That
    # keeps this pure function correct when called on its own (a work-order-scoped tie
    # has no runs to multiply, so answering ``qty_per_run x planned_runs`` for one would
    # be nonsense), which is how the defensive branch below is tested at all.
    if nest_backed and allocation.work_order_operation_id is not None:
        if planned_runs is None:
            return None
        # NULL qty_per_run on an operation-scoped tie means "not run-scaled"; readers
        # treat it as 1.0 (COALESCE(qty_per_run, 1.0)) — work_order_material.py.
        effective_qty_per_run = float(allocation.qty_per_run) if allocation.qty_per_run is not None else 1.0
        return effective_qty_per_run * float(planned_runs)
    return float(allocation.qty_planned or 0.0) * quantity_ratio
