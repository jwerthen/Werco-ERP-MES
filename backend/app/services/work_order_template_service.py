"""Named work-order templates — save a job's plan under a name, run it again in one click.

THE WHOLE FEATURE IN ONE SENTENCE
---------------------------------
A template is a NAME plus its OWN captured copy of a work order's plan, and "use
template" hands that plan to ``work_order_duplicate_service.build_work_order_from_plan``
— the build half of the same copy engine ``POST /work-orders/{id}/duplicate`` uses,
landing a new ``DRAFT`` with ``PENDING`` operations.

THE RULE THIS MODULE EXISTS TO KEEP
-----------------------------------
**A template must never mint a work order the duplicate path would not have.** It
adds a name and a lookup; it adds no authority. Concretely, and each of these is a
property a test pins rather than a convention:

* The role gate is the duplicate endpoint's own trio (ADMIN / MANAGER / SUPERVISOR),
  enforced in the router.
* Every refusal the build half raises propagates untouched — the retired produced
  part (409) and ``ProcessSheetUnavailableError`` (409 ``PROCESS_SHEET_UNAVAILABLE``),
  both judged against LIVE master data at use time. This module catches neither.
* The skip envelope propagates untouched. ``DuplicateResult.skipped_operations`` /
  ``.skipped_allocations`` are safety information, not telemetry: a skipped material
  tie means the new job carries NO demand for that material, so no shortage is
  raised, the work runs, and stock is never deducted. The use endpoint returns the
  SAME ``WorkOrderDuplicateResponse`` envelope, so the planner sees the omission on
  the same result view the Duplicate dialog shows.
* The result lands ``DRAFT``. ``_copy_header`` hard-codes it, and
  :func:`_assert_landed_as_draft` re-checks it before the caller commits — see that
  function for why a redundant check earns its keep here.

THE PLAN IS CAPTURED AT SAVE, AND ONLY THE SOURCE JOB IS FROZEN
---------------------------------------------------------------
Owner decision 2026-11-30, reversing the original pointer design: **a catalog entry
must not drift when somebody edits the job it came from.** Saving a template runs
``capture_work_order_plan`` on the source and stores the result
(``work_order_templates.plan_snapshot``); every use builds from that stored plan.
Editing, re-nesting or soft-deleting the source job afterwards changes nothing a
template produces.

**The last run's order references are not part of a template's plan** (owner decision
2026-11-30): ``customer_po``, ``po_line_item``, ``po_date`` and ``sales_order_id`` are
cleared whenever a template stores a plan and again when it builds
(:func:`plan_for_template`). ``customer_name`` is kept — a template is often per
customer. A plain duplicate still copies all four.

What is frozen is the source WORK ORDER's content only. Build re-reads master data
when it runs: a produced part retired since the save refuses 409, so does a work center
that is gone or inactive, a component part that is gone or deleted, or a nest drawing
that no longer exists (with a message telling the planner to refresh), a tie whose part was
deleted (or is one the shop produces) is skipped and reported, every tie's unit of
measure is re-snapshotted, and process-sheet steps come from each family's
currently-RELEASED revision. That is the same split a duplicate of the source would
apply today, because it is the same build function.

**One engine, kept by splitting it, not by copying it.** The pointer design rejected a
frozen plan because it "would need a second copy service". The engine was split
instead — capture / build — and ``duplicate_work_order`` is capture-then-build, so every
rule still lives in exactly one place.

**Refresh** (:func:`refresh_template`, ``POST /{id}/refresh``) is how a planner takes a
newer version of the job into the template: it re-captures from a LIVE work order (the
same source or another one), moves ``source_work_order_id`` to it, and writes a REQUIRED
audit row. It is the only verb that changes what a template produces.

**Legacy rows** (saved before migration 136) have a NULL snapshot.
:func:`ensure_plan_snapshot` captures them from their source the first time a person
reads or uses them, under a required audit row, so none keeps silently following its
source after rollout. Until then every read summarises an in-memory capture — exactly
what the backfill will store. The legacy capture reads through a soft-deleted source,
because the template already named that job; that is the one remaining read of a
tombstoned work order in this module.

The catalog summary (:class:`TemplatePlanSummary`) is computed from the STORED plan,
net of the skips build will apply against today's master data, so what the planner is
shown is what they will get. ``source_work_order_deleted`` / ``source_status`` describe
the source job as it is NOW — provenance, disclosed, never a gate.

SEVERAL DRAFTS FROM ONE TEMPLATE, EACH ITS OWN UNIT
---------------------------------------------------
:func:`use_template` takes a ``count`` and creates that many SEPARATE work orders, each
with its own number and its own optional ``unit_number``. It is not a quantity feature:
a weld assembly is built one unit per work order, so "five of these" is five work
orders at the SAME quantity, never one work order at five.

Three properties of the batch are decisions, not implementation details:

* **It is one transaction, all-or-nothing.** ``build_work_order_from_plan`` flushes and never
  commits, and ``atomic_transaction`` is not re-entrant, so the ROUTER's single
  ``with atomic_transaction(db):`` wraps the whole LOOP — never each copy. A batch that
  failed on the fourth draft and left three behind would leave the planner reconciling
  a half-run form against a work order list, which is worse than repeating the entry.
* **The numbers stay sequential inside that one transaction only because
  ``_copy_header`` does ``db.add()`` + ``db.flush()`` before returning.** The session
  runs ``autoflush=False`` and ``generate_work_order_number`` picks the next number by
  reading the highest existing one, so an unflushed predecessor would be invisible and
  every copy in the batch would mint the SAME number. The advisory lock does not save
  this: it is re-entrant, so it gives no protection between two calls inside one
  transaction. That property belongs to another module, so it is pinned by a test here.
* **A nest-bearing template refuses ``count > 1`` (409).** A laser work order's quantity
  is DEFINED as the sum of its nests' planned runs, so "five copies" is the wrong shape
  for the ask — more of that job means more runs on the nests, on one work order.

**Unit numbers are supplied, never generated.** The planner types or pastes one per row
and blanks are legal (they store NULL). There is no auto-increment and no fill-down: the
owner was asked, and real unit numbers do not walk a trailing digit. A fabricated unit
number is indistinguishable, on the kiosk and the TV wall, from one somebody typed.

TENANCY, AUDIT, ATOMICITY
-------------------------
Every read is company-scoped through ``tenant_query`` (invariant 1). Every write goes
through ``AuditService`` (invariant 2) — including USE, which writes ONE row PER CREATED
WORK ORDER against the template naming the work order it produced, so "which template
made this job" and "how often is this template run" are both answerable from the chain.
The batch keys those rows together with ``batch_id`` / ``batch_size`` / ``batch_index``,
and stamps them for a single use too, so there is one code path rather than a special
case that only the batch exercises. A draft that is given a Unit # gets a SECOND row,
scoped to the WORK ORDER, because the copy engine's CREATE snapshot is taken before the
stamp — see :func:`_apply_unit_number` for why the template-scoped row does not cover it.
Nothing here commits; the router wraps each write in ``atomic_transaction``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Optional
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func
from sqlalchemy.orm import Query, Session

from app.db.tenant_filter import tenant_query
from app.models.part import Part
from app.models.work_center import WorkCenter
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.models.work_order_template import WorkOrderTemplate
from app.schemas.work_order import WorkOrderDuplicateSkippedAllocation, WorkOrderDuplicateSkippedOperation
from app.schemas.work_order_plan_snapshot import WorkOrderPlanSnapshot
from app.services.audit_service import AuditService
from app.services.material_tie_part_gate import part_is_tieable_material
from app.services.work_order_duplicate_service import (
    DuplicateResult,
    build_work_order_from_plan,
    capture_work_order_plan,
)

# Machine-readable reasons a template cannot be used at all. Returned on the summary so
# the list can disable the button WITH the cause, and echoed in the 409 detail so the
# two cannot disagree.
#
# ``source_work_order_missing``: the template has NO stored plan yet (a pre-136 row
# awaiting its lazy backfill) AND its source row cannot be resolved to capture one. A
# template WITH a stored plan never needs its source again, so it can never be in this
# state. (``source_work_order_deleted`` was retired as an unavailability reason
# 2026-08-27; deletion is a disclosure flag, not a refusal.)
UNAVAILABLE_SOURCE_MISSING = "source_work_order_missing"
# ``plan_snapshot_unreadable``: the stored plan does not validate against this code's
# ``WorkOrderPlanSnapshot`` (a newer schema_version after a code rollback, or a
# hand-edited row). Refused rather than half-read — a partially understood plan is a
# job nobody approved. Refresh the template to re-capture it.
UNAVAILABLE_PLAN_UNREADABLE = "plan_snapshot_unreadable"

# The 409 a nest-bearing template answers when asked for more than one copy. Kept beside
# the probe that raises it, in the shape of the other refusals in this system: it names
# the template, says what the shape mismatch IS, and ends with the action that actually
# gets the planner what they wanted. "More of a laser job" is more runs on its nests, on
# ONE work order -- five copies of a 21-nest package would be 105 nest operations across
# five jobs for a quantity the shop expressed as a run count.
NEST_BEARING_BATCH_REFUSAL = (
    "Template '{name}' cuts sheets: its quantity is the sum of its nests' planned runs, so running more of "
    "it means more runs on the nests, not more work orders. Create one draft and raise the nests' planned "
    "runs on it."
)


@dataclass
class TemplatePlanSummary:
    """What using this template would produce, computed from its STORED plan.

    Since 2026-11-30 a template holds its own captured plan, so the summary describes
    that plan — net of the skips the build half will apply against TODAY's master data
    (a tie on a since-deleted part, a part the shop produces, an operation whose nest
    was dead at capture). Nothing about the source job's later edits moves it; what the
    planner is shown is what they will get.

    ``available`` is False only when there is no plan to build from: a pre-136 template
    whose source row cannot be resolved to capture one (``source_work_order_missing``),
    or a stored plan this code cannot read (``plan_snapshot_unreadable``).

    The ``source_*`` fields describe the source job as it is NOW — provenance, never a
    gate. ``source_work_order_deleted`` stays the disclosure it has been since
    2026-08-27; it no longer affects anything the template produces.
    """

    available: bool = True
    unavailable_reason: Optional[str] = None
    # True means the job this template was captured from has been soft-deleted. The
    # template produces exactly what it did before; the flag says the exemplar is in
    # the archive, so the planner can restore it (or refresh from a current job).
    source_work_order_deleted: bool = False

    source_work_order_number: Optional[str] = None
    source_status: Optional[str] = None
    work_order_type: Optional[str] = None
    # False = a dispatch POOL (press-brake / weld-sub batches promote together);
    # True = a sequenced routing. Carried by the copy, so it is part of what the
    # planner is picking. Inert on a laser work order, whose pooling comes from
    # ``is_laser_dispatch_work_order`` instead — surfaced anyway rather than hidden,
    # because the column is what the copy will carry.
    sequential_operations: Optional[bool] = None
    priority: Optional[int] = None

    operation_count: int = 0
    # Captured live nests. A nest-BEARING template is the laser case: its quantity is
    # derived from the sum of these nests' planned runs, not typed.
    nest_count: int = 0
    planned_runs_total: int = 0
    # Captured OPEN ties the build will actually carry.
    open_material_tie_count: int = 0
    # Distinct work centers the operations sit on, in sequence order. This is what
    # makes "the press-brake set" recognisable in a list of names.
    work_centers: list[str] = field(default_factory=list)
    # The SOURCE's ordered quantity at capture — the last-resort quantity of a use.
    source_quantity_ordered: Optional[float] = None

    # When the STORED plan was captured (naive UTC) and its schema version. Both None
    # while ``plan_stored`` is False — an in-memory capture's time is not a value the
    # refresh compare-and-swap can match.
    plan_captured_at: Optional[datetime] = None
    plan_snapshot_version: Optional[int] = None
    # False = a pre-136 template whose plan is not stored yet: this summary is an
    # in-memory capture of its source (exactly what the lazy backfill will store), so it
    # can still move until the first person reads or uses the template.
    plan_stored: bool = True

    @property
    def nest_bearing(self) -> bool:
        """True when the produced work order's quantity will be DERIVED, not typed."""
        return self.nest_count > 0


def union_skipped_operations(
    duplicates: list[DuplicateResult],
) -> list[WorkOrderDuplicateSkippedOperation]:
    """Every source operation the batch left behind, reported ONCE.

    Deduplicated by ``source_operation_id``, and the key is the point. Every copy in a
    batch builds the SAME stored plan, so a source operation whose laser nest is
    soft-deleted is skipped by all of them and would otherwise appear five times for one
    omission. A skip list is safety information the planner acts on — "five operations
    were dropped" when one was is the same class of error as reporting none.

    First occurrence wins and order is preserved, so the list reads in the source's own
    sequence order (``_copy_operations`` walks by ``sequence``, and every copy walks it
    identically).
    """
    seen: set[int] = set()
    merged: list[WorkOrderDuplicateSkippedOperation] = []
    for result in duplicates:
        for entry in result.skipped_operations:
            if entry.source_operation_id in seen:
                continue
            seen.add(entry.source_operation_id)
            merged.append(entry)
    return merged


def union_skipped_allocations(
    duplicates: list[DuplicateResult],
) -> list[WorkOrderDuplicateSkippedAllocation]:
    """Every source material tie the batch left behind, reported ONCE.

    The allocation twin of :func:`union_skipped_operations`, deduplicated by
    ``source_allocation_id`` for the same reason. This is the list with the worst
    failure mode behind it: a skipped tie means each draft carries NO demand for that
    material, so no shortage is raised, the work runs, and stock is never deducted.
    Reporting it once per copy would bury that in repetition; reporting it not at all
    would be silent.
    """
    seen: set[int] = set()
    merged: list[WorkOrderDuplicateSkippedAllocation] = []
    for result in duplicates:
        for entry in result.skipped_allocations:
            if entry.source_allocation_id in seen:
                continue
            seen.add(entry.source_allocation_id)
            merged.append(entry)
    return merged


def union_nest_part_changes(duplicates: list[DuplicateResult]) -> list:
    """Every nest parts-table link the batch could not carry as captured, reported ONCE.

    Deduplicated by (captured nest, row): every copy builds the same stored plan against the
    same live master data, so a change is the same change on each draft.
    """
    seen: set[tuple[int, int]] = set()
    merged: list = []
    for result in duplicates:
        for entry in result.nest_part_changes:
            key = (entry.source_nest_id, entry.row_index)
            if key in seen:
                continue
            seen.add(key)
            merged.append(entry)
    return merged


@dataclass
class TemplateUseResult:
    """One use of a template: every duplicate it produced, plus which template ran it.

    ``duplicates`` is a LIST even for the ordinary one-click case, so there is a single
    code path rather than a batch special case beside a singular one — the shape that
    let the office and floor sequencing gates drift apart in this system once already.
    It is in CREATION ORDER, which is also work-order-number order.

    ``batch_id`` is minted once per request and stamped on every ``USE_TEMPLATE`` audit
    row, including a batch of one. It is what makes "these five drafts were one action"
    answerable from the chain, where five independent rows minutes apart are not
    distinguishable from five separate clicks.
    """

    template: WorkOrderTemplate
    duplicates: list[DuplicateResult]
    batch_id: str

    @property
    def created_count(self) -> int:
        return len(self.duplicates)

    @property
    def work_order_ids(self) -> list[int]:
        """The created work orders' ids, in creation order."""
        return [result.work_order.id for result in self.duplicates]

    @property
    def skipped_operations(self) -> list[WorkOrderDuplicateSkippedOperation]:
        """The batch's skipped operations, deduped — see :func:`union_skipped_operations`."""
        return union_skipped_operations(self.duplicates)

    @property
    def skipped_allocations(self) -> list[WorkOrderDuplicateSkippedAllocation]:
        """The batch's skipped material ties, deduped — see :func:`union_skipped_allocations`."""
        return union_skipped_allocations(self.duplicates)

    @property
    def bom_revision_warning(self) -> Optional[str]:
        """The batch's newer-BOM-revision warning (PR 7b). Every copy of one use builds from the same
        stored plan, so they carry the same warning; the first non-empty one is the batch's."""
        return next((result.bom_revision_warning for result in self.duplicates if result.bom_revision_warning), None)

    @property
    def nest_part_changes(self) -> list:
        """The batch's nest part-link changes, deduped -- see :func:`union_nest_part_changes`."""
        return union_nest_part_changes(self.duplicates)


# --------------------------------------------------------------------------- #
# Reads
# --------------------------------------------------------------------------- #


def live_templates_query(db: Session, company_id: int) -> Query:
    """Every LIVE template in this company. The one place the tombstone filter lives.

    ``tenant_query`` scopes ``company_id`` and nothing else (invariant 3), so the
    ``is_deleted == False`` predicate is written here explicitly and every read goes
    through this function rather than re-deriving it. The deliberate NON-users are
    named rather than left to be discovered:

    * :func:`create_template`'s duplicate-name probe reads LIVE rows only — which is
      correct here and is NOT the usual "a duplicate probe must see tombstones"
      exception, because the unique index is PARTIAL
      (``uq_work_order_templates_company_name_live``, ``WHERE NOT is_deleted``). A
      deleted template does not own its name, so probing tombstones would refuse a
      name the database would happily accept.
    * :func:`delete_template` resolves through :func:`_live_template_or_404`, so a
      second delete answers 404 rather than re-deleting. There is no restore verb to
      need the other direction — see the model docstring.
    """
    return tenant_query(db, WorkOrderTemplate, company_id).filter(WorkOrderTemplate.is_deleted == False)  # noqa: E712


def templates_pointing_at_work_order(db: Session, work_order_id: int, company_id: int) -> Query:
    """Every template row whose FK names ``work_order_id`` — **tombstones included**.

    The one read in this module scoped to the FOREIGN KEY rather than to what a user
    can see, and that is the whole point. ``work_order_templates.source_work_order_id``
    is ``NOT NULL`` with a plain FK and no ``ON DELETE``, and Postgres does not consult
    ``is_deleted`` before refusing to drop the row it points at. A soft-deleted
    template is invisible in the catalog and still holds that reference just as hard as
    a live one.

    So the hard-delete guard in ``work_orders.py`` MUST come through here and not
    through :func:`live_templates_query`: filtering tombstones out would let the
    physical delete proceed into a ``ForeignKeyViolation`` — a 500 on prod that no test
    on this repo's in-memory SQLite can reproduce, since SQLite runs with foreign-key
    enforcement off. Refusing legibly is the behavior; soft-deleting the work order is
    the remedy, and it is unaffected.

    Company-scoped like every other probe on that path. A template in ANOTHER company
    naming this work order is not a state any verb here can create (the save path
    resolves the source company-scoped), and naming one in a refusal would leak that it
    exists (invariant 1).
    """
    return tenant_query(db, WorkOrderTemplate, company_id).filter(
        WorkOrderTemplate.source_work_order_id == work_order_id
    )


def _live_template_or_404(db: Session, template_id: int, company_id: int) -> WorkOrderTemplate:
    """Resolve one live template, or 404.

    404 and never 403: a template in another company must be indistinguishable from
    one that does not exist, or the response leaks that it does (invariant 1).
    """
    template = live_templates_query(db, company_id).filter(WorkOrderTemplate.id == template_id).first()
    if template is None:
        raise HTTPException(status_code=404, detail="Work order template not found")
    return template


def resolve_source_work_order(db: Session, work_order_id: int, company_id: int) -> Optional[WorkOrder]:
    """The work order a template was captured from — **soft-deleted or not**.

    Provenance, not plan: since 2026-11-30 a template builds from its own stored plan
    and never needs this row to produce a job. Two readers remain, and both
    deliberately carry no ``is_deleted`` predicate:

    * :func:`plan_summaries_for` reads it to DISCLOSE the job's current status and
      whether it has been deleted (``source_work_order_deleted``);
    * :func:`ensure_plan_snapshot` captures a pre-136 template's plan from it, once —
      the template already named that job (it was usable over a tombstone since
      2026-08-27), so its backfill reads through the tombstone too. This is the
      invariant-3 historical-record exception, and after the backfill it never recurs.

    **Tenancy is unchanged.** ``tenant_query`` still scopes ``company_id``, so a
    cross-tenant id resolves to ``None`` (invariant 1). Returning ``None`` rather than
    raising means "the row could not be resolved at all".

    The SELECTION half — which work order a NEW template may be saved (or refreshed)
    FROM — is :func:`resolve_catalogable_work_order`, and that one does filter.
    """
    return tenant_query(db, WorkOrder, company_id).filter(WorkOrder.id == work_order_id).first()


def resolve_catalogable_work_order(db: Session, work_order_id: int, company_id: int) -> Optional[WorkOrder]:
    """The **live** work order a new template may be saved (or refreshed) FROM, or ``None``.

    Keeps invariant 3's explicit tombstone filter, because pointing a brand-new
    template at a work order is SELECTION, not reading a record: a job somebody has
    deleted is not a job the shop should be able to catalogue as one to re-run.

    The asymmetry with :func:`resolve_source_work_order` is the design, not an
    inconsistency — an already-saved template reads through a tombstone, a new one
    cannot be created over one. Written as a wrapper so there is exactly one place that
    knows how a template's source is fetched, with the predicate visible on top.
    """
    source = resolve_source_work_order(db, work_order_id, company_id)
    if source is None or source.is_deleted:
        return None
    return source


class PlanSnapshotUnreadable(Exception):
    """The stored plan does not validate against ``WorkOrderPlanSnapshot``."""


def stored_plan(template: WorkOrderTemplate) -> Optional[WorkOrderPlanSnapshot]:
    """The template's stored plan, parsed; ``None`` for a pre-136 row not yet captured.

    Raises :class:`PlanSnapshotUnreadable` when the stored JSON does not validate (an
    unknown ``schema_version`` after a code rollback, or a hand-edited row) — never a
    half-read plan.
    """
    raw = template.plan_snapshot
    if raw is None:
        return None
    try:
        return WorkOrderPlanSnapshot.model_validate(raw)
    except ValidationError as exc:
        raise PlanSnapshotUnreadable(str(exc)) from exc


# Header fields that belong to the LAST RUN'S ORDER, not to the job's plan. Owner
# decision 2026-11-30: a template must not carry the previous customer PO (or its line,
# date or sales order) onto new jobs — a new job is a new order. ``customer_name`` is
# deliberately NOT here: a template is often per customer. A plain duplicate still copies
# all four (it re-runs one specific job); only the template path clears them.
TEMPLATE_CLEARED_ORDER_FIELDS = ("customer_po", "po_line_item", "po_date", "sales_order_id")


def plan_for_template(plan: WorkOrderPlanSnapshot) -> WorkOrderPlanSnapshot:
    """``plan`` with the last run's order references cleared — the form a template holds.

    Applied wherever a template STORES a plan (save, refresh, lazy backfill — all through
    :func:`_store_plan`) and again when a template BUILDS (:func:`use_template`), so a
    stored snapshot that somehow still holds them cannot leak them onto a new job.
    Idempotent.
    """
    return plan.model_copy(update={name: None for name in TEMPLATE_CLEARED_ORDER_FIELDS})


def _store_plan(
    template: WorkOrderTemplate, plan: WorkOrderPlanSnapshot, *, written_at: Optional[datetime] = None
) -> WorkOrderPlanSnapshot:
    """Write ``plan`` onto the template row — the ONE writer of the three snapshot columns.

    Stores :func:`plan_for_template` of it, and returns what was stored so callers keep
    using exactly that.

    ``plan_captured_at`` is "when the STORED plan last changed", and it is the value the
    refresh / nest-replace compare-and-swap reads. A capture (save, refresh, backfill) sets it
    to the snapshot's own ``captured_at``; an edit of the stored plan that is NOT a capture --
    a template nest replace -- passes ``written_at`` (now), so the column moves while the
    snapshot's ``captured_at`` keeps saying when the plan was read from its source job. That
    is what makes a concurrent refresh and a nest replace detect each other.
    """
    plan = plan_for_template(plan)
    template.plan_snapshot = plan.model_dump(mode="json")
    template.plan_captured_at = written_at or plan.captured_at
    template.plan_snapshot_version = plan.schema_version
    return plan


def store_revised_plan(
    template: WorkOrderTemplate, plan: WorkOrderPlanSnapshot, *, written_at: datetime
) -> WorkOrderPlanSnapshot:
    """Store an EDITED plan (a template nest replace) through the one writer. See :func:`_store_plan`."""
    return _store_plan(template, plan, written_at=written_at)


def lock_live_template_or_404(db: Session, template_id: int, company_id: int) -> WorkOrderTemplate:
    """Resolve one live template under a row lock (``SELECT ... FOR UPDATE``), or 404.

    The lock the refresh verb takes for its compare-and-swap, so a refresh and a nest replace
    on the same template queue rather than overwrite each other.
    """
    template = (
        live_templates_query(db, company_id)
        .filter(WorkOrderTemplate.id == template_id)
        .with_for_update()
        .populate_existing()
        .first()
    )
    if template is None:
        raise HTTPException(status_code=404, detail="Work order template not found")
    return template


def _plan_audit_facts(plan: Optional[WorkOrderPlanSnapshot]) -> dict[str, Any]:
    """The facts about a captured plan an audit row records (raw captured counts)."""
    if plan is None:
        return {
            "plan_captured_at": None,
            "plan_snapshot_version": None,
            "plan_source_work_order_id": None,
            "plan_operation_count": None,
            "plan_laser_nest_count": None,
            "plan_material_tie_count": None,
        }
    return {
        "plan_captured_at": plan.captured_at.isoformat(),
        "plan_snapshot_version": plan.schema_version,
        "plan_source_work_order_id": plan.source_work_order_id,
        "plan_operation_count": len(plan.operations),
        "plan_laser_nest_count": len(plan.laser_nests),
        "plan_material_tie_count": len(plan.material_ties),
    }


def plan_summaries_for(
    db: Session,
    templates: list[WorkOrderTemplate],
    company_id: int,
) -> dict[int, TemplatePlanSummary]:
    """Plan summaries for a whole page of templates, computed from their STORED plans.

    Bounded queries for a page whose plans are stored: the source rows (provenance),
    the tied parts and the work-center names — every one tenant-scoped. A pre-136
    template with no stored plan is summarised from an in-memory capture of its source
    (a handful of queries for that row only, and only until its lazy backfill runs).

    THE COUNTS MUST MATCH WHAT THE BUILD ACTUALLY PRODUCES
    -----------------------------------------------------
    A row reading "2 ops · 21 nests · 4 open ties" when the build will carry one fewer
    tie is a planner releasing a job believing it carries material demand it does not
    have. So the counts are reduced by exactly the skips ``build_work_order_from_plan``
    will apply, using the SAME rules rather than a second opinion:

    * an operation captured as ``laser_nest_deleted`` is not built, so it is not counted,
      and neither is its work center or a tie scoped to it (``operation_not_copied``);
    * a tie whose part is now soft-deleted (``part_not_available``) or is one the shop
      PRODUCES (``part_not_tieable``) is not built, so it is not counted. The second test
      is ``material_tie_part_gate.part_is_tieable_material`` — the shared predicate the
      build itself calls, imported rather than restated, so the two cannot drift.

    The parts and work centers are read LIVE because build reads them live; only the
    plan is frozen. The remaining skip reason, ``nest_runs_unavailable``, is documented
    as defensive and unreachable, so there is nothing to subtract for it.

    A soft-deleted SOURCE changes nothing here except the disclosure flag: the plan is
    stored on the template. The source read carries no ``is_deleted`` predicate for that
    reason — it is provenance, and a tombstone is exactly what it must be able to name.

    A template that cannot produce anything (``available=False``) is still NOT dropped
    from the list: hiding it is the mask trap invariant 3 documents — the planner's
    template silently vanishes and nothing says why.
    """
    summaries: dict[int, TemplatePlanSummary] = {}
    if not templates:
        return summaries

    source_ids = {template.source_work_order_id for template in templates}
    # Provenance read. No ``is_deleted`` filter (see the docstring); ``tenant_query``
    # still scopes ``company_id``, so it reads through a tombstone, never across a tenant.
    sources = {
        work_order.id: work_order
        for work_order in tenant_query(db, WorkOrder, company_id).filter(WorkOrder.id.in_(source_ids)).all()
    }

    plans: dict[int, WorkOrderPlanSnapshot] = {}
    plan_stored: dict[int, bool] = {}
    unavailable: dict[int, str] = {}
    for template in templates:
        try:
            plan = stored_plan(template)
        except PlanSnapshotUnreadable:
            unavailable[template.id] = UNAVAILABLE_PLAN_UNREADABLE
            continue
        if plan is not None:
            plans[template.id] = plan
            plan_stored[template.id] = True
            continue
        # Pre-136 row, not yet backfilled: summarise what the backfill WILL store.
        source = sources.get(template.source_work_order_id)
        if source is None:
            unavailable[template.id] = UNAVAILABLE_SOURCE_MISSING
            continue
        try:
            plans[template.id] = capture_work_order_plan(db, source=source, company_id=company_id)
        except ValidationError:
            # A source whose data does not validate as a plan: report it, never 500 a list.
            unavailable[template.id] = UNAVAILABLE_PLAN_UNREADABLE
            continue
        plan_stored[template.id] = False

    # One batched read of every tied part and every work center the plans name.
    tie_part_ids = {tie.part_id for plan in plans.values() for tie in plan.material_ties}
    tieable_part_ids: set[int] = set()
    if tie_part_ids:
        for part in tenant_query(db, Part, company_id).filter(Part.id.in_(tie_part_ids)).all():
            if getattr(part, "is_deleted", False):
                continue  # part_not_available
            if not part_is_tieable_material(part):
                continue  # part_not_tieable — the SHARED predicate, not a restatement
            tieable_part_ids.add(part.id)

    work_center_ids = {operation.work_center_id for plan in plans.values() for operation in plan.operations}
    work_center_names: dict[int, str] = {}
    if work_center_ids:
        # Tenant-scoped (invariant 1): an operation pointing at another company's work
        # center (``_assert_work_center_in_company`` exists because that write really
        # happened) must not render that tenant's name here or in the catalog's CSV.
        work_center_names = {
            work_center.id: work_center.name
            for work_center in tenant_query(db, WorkCenter, company_id).filter(WorkCenter.id.in_(work_center_ids)).all()
        }

    for template in templates:
        source = sources.get(template.source_work_order_id)
        status_value = None
        if source is not None:
            status_value = source.status.value if hasattr(source.status, "value") else source.status

        if template.id in unavailable:
            summaries[template.id] = TemplatePlanSummary(
                available=False,
                unavailable_reason=unavailable[template.id],
                source_work_order_deleted=bool(source.is_deleted) if source is not None else False,
                source_work_order_number=source.work_order_number if source is not None else None,
                source_status=status_value,
                plan_stored=template.plan_snapshot is not None,
            )
            continue

        plan = plans[template.id]
        built_operations = [operation for operation in plan.operations if not operation.laser_nest_deleted]
        dead_operation_ids = {
            operation.source_operation_id for operation in plan.operations if operation.laser_nest_deleted
        }
        names: list[str] = []
        for operation in built_operations:
            name = work_center_names.get(operation.work_center_id)
            # Distinct, but in first-appearance (sequence) order — a set would scramble
            # the route into an arbitrary order on every read.
            if name and name not in names:
                names.append(name)
        tie_count = sum(
            1
            for tie in plan.material_ties
            if tie.part_id in tieable_part_ids
            and not (tie.work_order_operation_id is not None and tie.work_order_operation_id in dead_operation_ids)
        )

        summaries[template.id] = TemplatePlanSummary(
            available=True,
            source_work_order_deleted=bool(source.is_deleted) if source is not None else False,
            # The job's CURRENT number when it still resolves, else the number it had
            # when the plan was captured — provenance either way.
            source_work_order_number=(
                source.work_order_number if source is not None else plan.source_work_order_number
            ),
            source_status=status_value,
            work_order_type=plan.work_order_type,
            sequential_operations=bool(plan.sequential_operations),
            priority=plan.priority,
            operation_count=len(built_operations),
            nest_count=len(plan.laser_nests),
            planned_runs_total=sum(int(nest.planned_runs or 0) for nest in plan.laser_nests),
            open_material_tie_count=tie_count,
            work_centers=names,
            source_quantity_ordered=float(plan.quantity_ordered or 0.0),
            # Only a STORED capture has a time a client may echo back as the refresh
            # compare-and-swap value; an in-memory capture of a legacy row would 409
            # every refresh, since the stored column is NULL until the backfill runs.
            # The COLUMN, not the snapshot's ``captured_at``: it is the value the refresh /
            # nest-replace compare-and-swap reads, and a template nest replace moves it
            # without re-capturing (``_store_plan``).
            plan_captured_at=(template.plan_captured_at or plan.captured_at) if plan_stored[template.id] else None,
            plan_snapshot_version=plan.schema_version if plan_stored[template.id] else None,
            plan_stored=plan_stored[template.id],
        )

    return summaries


# --------------------------------------------------------------------------- #
# Writes
# --------------------------------------------------------------------------- #


def _normalized_name(name: str) -> str:
    """The stored form of a template name: trimmed, inner whitespace collapsed.

    Normalises SPELLING, never MEANING — the same rule
    ``laser_nest_text.normalize_*`` follows. Case is preserved (the planner's
    capitalisation is theirs), and nothing is stripped or escaped: this system does
    no ingest-time sanitisation, and the name is never rendered as raw HTML.

    Collapsing matters because the uniqueness rule is a database index over the
    stored bytes: without it ``"Miratech  nest"`` and ``"Miratech nest"`` are two
    templates that look identical in a list.
    """
    return " ".join((name or "").split())


def _assert_name_available(
    db: Session,
    *,
    name: str,
    company_id: int,
    exclude_template_id: Optional[int] = None,
) -> None:
    """Refuse (409) a name another LIVE template in this company already holds.

    Case-insensitive, which is DELIBERATELY STRICTER than the database index
    (``uq_work_order_templates_company_name_live`` is over the stored bytes, so
    Postgres and SQLite would both accept "Miratech Nest" beside "Miratech nest").
    Two templates whose names differ only in case are indistinguishable in a picker,
    and the picker is the entire feature. The index stays as the backstop against a
    race this probe cannot close; this is the message a planner can act on.

    Probes LIVE rows only — see :func:`live_templates_query` on why that is right
    here rather than the usual tombstone-matching duplicate probe.
    """
    probe = live_templates_query(db, company_id).filter(func.lower(WorkOrderTemplate.name) == (name or "").lower())
    if exclude_template_id is not None:
        probe = probe.filter(WorkOrderTemplate.id != exclude_template_id)
    existing = probe.first()
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"A work order template named '{existing.name}' already exists. "
                "Pick a different name, or rename the existing template."
            ),
        )


def create_template(
    db: Session,
    *,
    source: WorkOrder,
    name: str,
    notes: Optional[str],
    default_quantity: Optional[float],
    company_id: int,
    user_id: int,
    audit: AuditService,
) -> WorkOrderTemplate:
    """Save ``source``'s plan under a name: capture it, store it, write ONE row.

    ``source`` must already be resolved company-scoped and non-deleted by the caller.

    **The plan is captured NOW** (``capture_work_order_plan``) and stored on the
    template, so later edits to the source job never change what this template produces
    (owner decision 2026-11-30). Capture only reads.

    **The source work order is not modified.** Not its status, not its quantities, not
    its ties, not its dispatch position. That is worth stating because "save as
    template" reads like an action on the work order, and the acceptance criterion for
    this feature is that the exemplar comes through untouched.

    There is deliberately no validity gate here beyond the name. A template may capture
    a job whose part is currently retired or whose process-sheet family has no released
    revision — the build half refuses both at USE time, against live master data, which
    is the right moment: refusing to SAVE would block cataloguing a job that will be
    perfectly fine next month, and the refusal would name a condition the planner cannot
    see from the save dialog.

    Flushes but never commits. Wrap the call in ``atomic_transaction(db)``.
    """
    stored_name = _normalized_name(name)
    _assert_name_available(db, name=stored_name, company_id=company_id)

    plan = capture_work_order_plan(db, source=source, company_id=company_id)
    template = WorkOrderTemplate(
        company_id=company_id,
        name=stored_name,
        notes=notes,
        source_work_order_id=source.id,
        default_quantity=float(default_quantity) if default_quantity is not None else None,
        created_by=user_id,
    )
    plan = _store_plan(template, plan)
    db.add(template)
    db.flush()

    audit.log_create(
        resource_type="work_order_template",
        resource_id=template.id,
        resource_identifier=template.name,
        new_values=template,
        description=(f"Saved work order {source.work_order_number} as template '{template.name}'"),
        extra_data={
            "source": "work_order_template_save",
            "source_work_order_id": source.id,
            "source_work_order_number": source.work_order_number,
            "default_quantity": template.default_quantity,
            **_plan_audit_facts(plan),
        },
    )
    return template


def ensure_plan_snapshot(
    db: Session,
    *,
    template: WorkOrderTemplate,
    company_id: int,
    audit: AuditService,
) -> Optional[WorkOrderPlanSnapshot]:
    """The template's plan — capturing and storing it first if this is a pre-136 row.

    THE LAZY BACKFILL. Migration 136 added ``plan_snapshot`` NULL on every existing
    template rather than capturing in SQL (that would be a second copy implementation,
    and a migration must not import app services). This is where those rows freeze: the
    first person to read or use the template captures its source as it is at that
    moment, inside that request's transaction, under a REQUIRED audit row — so a snapshot
    can never land without the record of it, and no template keeps silently following
    its source after rollout. Idempotent: a stored plan is returned untouched, with no
    write and no audit row.

    The legacy capture reads THROUGH a soft-deleted source (``resolve_source_work_order``)
    — the template already named that job, and its plan is exactly what the pre-136
    template would have produced. Returns ``None`` when the source row cannot be resolved
    at all (nothing to capture); raises :class:`PlanSnapshotUnreadable` for a stored plan
    this code cannot read.

    Raises ``AuditWriteError`` when the required row cannot be written; the caller rolls
    back (``app.api.audit_guard.required_audit``). Flushes but never commits.
    """
    plan = stored_plan(template)
    if plan is not None:
        return plan

    # Re-read the row UNDER A LOCK before capturing. The in-memory row may be stale: a
    # concurrent refresh (which takes the same row lock) may have stored a plan — and
    # moved ``source_work_order_id`` — since this request loaded it. Without the lock and
    # the re-check, this backfill would overwrite that refresh with a capture of the OLD
    # source. ``populate_existing`` refreshes this same identity-map instance in place.
    locked = (
        tenant_query(db, WorkOrderTemplate, company_id)
        .filter(WorkOrderTemplate.id == template.id)
        .with_for_update()
        .populate_existing()
        .first()
    )
    if locked is None:
        return None
    plan = stored_plan(locked)
    if plan is not None:
        # Somebody else captured it first: use theirs, write nothing.
        return plan

    # The row's CURRENT source, read after the lock.
    source = resolve_source_work_order(db, locked.source_work_order_id, company_id)
    if source is None:
        return None

    plan = capture_work_order_plan(db, source=source, company_id=company_id)
    plan = _store_plan(template, plan)
    db.flush()

    audit.log_update(
        resource_type="work_order_template",
        resource_id=template.id,
        resource_identifier=template.name,
        old_values={"plan_snapshot_version": None, "plan_captured_at": None},
        new_values={"plan_snapshot_version": plan.schema_version, "plan_captured_at": plan.captured_at.isoformat()},
        description=(
            f"Captured the plan of work order template '{template.name}' from work order "
            f"{source.work_order_number} (one-time backfill of a template saved before plans were stored)"
        ),
        extra_data={
            "source": "work_order_template_plan_backfill",
            "source_work_order_id": source.id,
            "source_work_order_number": source.work_order_number,
            # A pre-136 template kept working over a tombstoned source; its backfill reads
            # through it too. Recorded so a chain reader can tell.
            "source_work_order_deleted": bool(source.is_deleted),
            **_plan_audit_facts(plan),
        },
        required=True,
    )
    return plan


def refresh_template(
    db: Session,
    *,
    template: WorkOrderTemplate,
    source: WorkOrder,
    reason: Optional[str],
    company_id: int,
    audit: AuditService,
) -> WorkOrderTemplate:
    """Re-capture the template's plan from ``source`` and point the template at it.

    The ONE verb that changes what a template produces. ``source`` must already be
    resolved company-scoped and LIVE by the caller (``resolve_catalogable_work_order`` —
    the same selection gate as saving: a deleted job cannot be catalogued). It may be the
    template's current source (take the job's latest edits) or another work order (the
    planner built a better exemplar); either way ``source_work_order_id`` moves to it in
    the same write, so provenance always names the job the stored plan came from.

    The source is not modified. The previous plan is replaced, not versioned — the
    REQUIRED audit row records both captures' facts (when, from which job, how many
    operations / nests / ties) and the optional ``reason``. Raises ``AuditWriteError`` if
    that row cannot be written; the caller rolls back (``required_audit``) so a refresh
    never lands without its record.

    Flushes but never commits.
    """
    previous_plan_unreadable = False
    try:
        previous_plan = stored_plan(template)
    except PlanSnapshotUnreadable:
        # Refresh is the documented remedy for an unreadable plan, so it must not refuse
        # one; the audit row records that the plan it replaced could not be read.
        previous_plan = None
        previous_plan_unreadable = True
    previous_source_id = template.source_work_order_id

    plan = capture_work_order_plan(db, source=source, company_id=company_id)
    template.source_work_order_id = source.id
    plan = _store_plan(template, plan)
    db.flush()

    old_facts = _plan_audit_facts(previous_plan)
    new_facts = _plan_audit_facts(plan)
    audit.log_update(
        resource_type="work_order_template",
        resource_id=template.id,
        resource_identifier=template.name,
        old_values={"source_work_order_id": previous_source_id, **old_facts},
        new_values={"source_work_order_id": source.id, **new_facts},
        description=(
            f"Refreshed the plan of work order template '{template.name}' from work order {source.work_order_number}"
        ),
        extra_data={
            "source": "work_order_template_refresh",
            "reason": reason,
            "previous_source_work_order_id": previous_source_id,
            "source_work_order_id": source.id,
            "source_work_order_number": source.work_order_number,
            # True when the plan this replaced could not be read (the remedy case).
            "previous_plan_unreadable": previous_plan_unreadable,
        },
        required=True,
    )
    return template


def update_template(
    db: Session,
    *,
    template: WorkOrderTemplate,
    name: Optional[str],
    notes: Optional[str],
    default_quantity: Optional[float],
    notes_provided: bool,
    default_quantity_provided: bool,
    company_id: int,
    audit: AuditService,
) -> WorkOrderTemplate:
    """Rename a template / edit its note or default quantity.

    The two ``*_provided`` flags exist because ``None`` is a MEANINGFUL value for both
    nullable fields — "clear the note", "no default quantity" — and a partial update
    that could not express clearing would leave a planner unable to undo a typo. The
    router derives them from ``model_fields_set`` so an omitted key and an explicit
    ``null`` stay distinguishable.

    Deliberately NOT editable here: ``source_work_order_id`` and the stored plan.
    Changing what a template produces is :func:`refresh_template` (``POST
    /work-order-templates/{id}/refresh``) — an explicitly named verb that re-captures the
    plan and moves the source together under a REQUIRED audit row — never a side effect
    of editing the label.

    Flushes but never commits.
    """
    old_values = {
        "name": template.name,
        "notes": template.notes,
        "default_quantity": template.default_quantity,
    }

    if name is not None:
        stored_name = _normalized_name(name)
        _assert_name_available(db, name=stored_name, company_id=company_id, exclude_template_id=template.id)
        template.name = stored_name
    if notes_provided:
        template.notes = notes
    if default_quantity_provided:
        template.default_quantity = float(default_quantity) if default_quantity is not None else None

    db.flush()

    audit.log_update(
        resource_type="work_order_template",
        resource_id=template.id,
        resource_identifier=template.name,
        old_values=old_values,
        new_values={
            "name": template.name,
            "notes": template.notes,
            "default_quantity": template.default_quantity,
        },
        description=f"Updated work order template '{template.name}'",
        extra_data={"source_work_order_id": template.source_work_order_id},
    )
    return template


def delete_template(
    db: Session,
    *,
    template: WorkOrderTemplate,
    user_id: int,
    audit: AuditService,
) -> WorkOrderTemplate:
    """Soft-delete a template (invariant 3). Nothing it ever produced is affected.

    The work orders this template created are ordinary work orders and are not
    touched, and neither is the source work order it pointed at. What disappears is a
    name in a picker.

    No reason is required, unlike the destructive verbs elsewhere in this system
    (receipt void, NCR void, vendor delete, part renumber). Those all unwind or
    re-identify a PRODUCTION record; this removes a shortcut. Demanding a written
    justification for tidying a list would train people to type "x" — which is worse
    for the chain than not asking, because it makes every other required reason in the
    system look like a formality.

    Flushes but never commits.
    """
    # Snapshot BEFORE the mutation. ``soft_delete`` sets is_deleted/deleted_at/
    # deleted_by, so passing the live object afterwards would record the POST-delete
    # state as ``old_values`` -- an audit row whose "before" says it was already
    # deleted. The house precedent (purchasing.py) sidesteps this by passing no
    # old_values at all; a real before-image is better, so take it here.
    old_values = {
        "name": template.name,
        "notes": template.notes,
        "source_work_order_id": template.source_work_order_id,
        "default_quantity": template.default_quantity,
        "is_deleted": bool(template.is_deleted),
    }
    template.soft_delete(user_id)
    db.flush()

    audit.log_delete(
        resource_type="work_order_template",
        resource_id=template.id,
        resource_identifier=template.name,
        old_values=old_values,
        description=f"Deleted work order template '{template.name}'",
        extra_data={
            "source_work_order_id": template.source_work_order_id,
            # The name is freed for reuse the moment this commits -- the unique index
            # is partial (WHERE NOT is_deleted). Recorded so a chain reader can tell a
            # later template of the same name from this one.
            "name_released_for_reuse": True,
        },
        soft_delete=True,
    )
    return template


def _assert_landed_as_draft(work_order: WorkOrder, template: WorkOrderTemplate) -> None:
    """Refuse to hand back anything that is not a DRAFT. Rolls the whole use back.

    This is a redundant check today — ``_copy_header`` hard-codes
    ``status=WorkOrderStatus.DRAFT`` and nothing between here and there changes it —
    and it is kept anyway, which is a deliberate exception to "don't write dead code".

    The reason is the failure mode. The ENTIRE point of routing templates through the
    duplicate path rather than through the nest importer is that the importer
    force-sets ``RELEASED`` and puts a job on the dispatch board before anyone has
    reviewed it. If a future change to ``_copy_header`` — or a new keyword argument
    threaded through it — ever made the copy land RELEASED, a template would silently
    become the third release-forcing door in this system, and it would look identical
    to the planner right up to the moment unreviewed work appeared on the floor. That
    is not a defect a test on some other file would catch at the right time, and it is
    not one the chain would explain after the fact.

    So the guarantee is asserted where it is relied upon, and it fails LOUDLY: the
    caller's ``atomic_transaction`` rolls back, so a work order that broke the promise
    does not survive the request that made it.
    """
    status = work_order.status
    if status is WorkOrderStatus.DRAFT or status == WorkOrderStatus.DRAFT.value:
        return
    actual = status.value if hasattr(status, "value") else status
    raise RuntimeError(
        f"Work order template '{template.name}' produced work order "
        f"{work_order.work_order_number} with status {actual!r}, not DRAFT. A template must never "
        "put work on the dispatch board without a planner releasing it; refusing rather than "
        "committing an unreviewed released job."
    )


def _apply_unit_number(
    db: Session,
    work_order: WorkOrder,
    raw: Optional[str],
    *,
    audit: AuditService,
) -> Optional[str]:
    """Stamp one created draft's Unit #, trimmed, blank stored as NULL. Returns the value.

    **Applied HERE rather than in the copy engine, and that is load-bearing.**
    ``work_order_duplicate_service._copy_header`` deliberately does NOT carry
    ``unit_number`` across, because a duplicate is the NEXT unit and not the same one —
    carrying it would mint two work orders both claiming to build unit 2410048 and put
    that claim on the kiosk, the dispatch board and the TV wall. That omission is pinned
    by ``TestUnitNumberIsNotCarried``, which is the only thing pinning it. So the batch
    does not relax it: the copy still lands with no unit, and the unit the PLANNER
    supplied is written afterwards, here, where it is an input rather than an inheritance.

    Trimmed and blank-to-NULL, matching ``core.validation.UnitNumber`` at the request
    boundary. Restated rather than assumed because this function takes a raw ``str`` and
    a service must not depend on a caller's schema for a storage invariant.

    The row was already flushed by ``_copy_header``, so an assignment here issues an
    UPDATE and moves the new work order's ``version`` (invariant 4: ``WorkOrder`` maps
    ``version_id_col``). Harmless — the row is seconds old, still DRAFT, and nobody
    holds a version for it; the endpoint re-reads every created work order after the
    commit, so the version the caller is handed is the one that is stored.

    Which is why the no-op is SKIPPED rather than written. SQLAlchemy records an
    attribute set as history without comparing values, so assigning ``None`` over the
    ``None`` ``_copy_header`` left would still emit an UPDATE and still bump the
    version. Guarding it keeps the click-once path — no ``unit_numbers`` at all — byte
    identical to its pre-batch behavior, which is worth more than the two lines: it
    means the existing verb writes exactly the rows it always wrote.

    **The stamp writes its OWN work-order-scoped audit row, and it is not redundant with
    the copy engine's CREATE row — do not delete it.** ``AuditService.log_create``
    snapshots the model EAGERLY (``_model_to_dict``), and ``duplicate_work_order`` takes
    that snapshot before this function runs, so the work order's CREATE row is written
    with ``unit_number`` unset. Without the row below, the ONLY record of the value being
    set lives in ``extra_data`` on a ``work_order_template``-scoped USE_TEMPLATE row —
    which the natural audit query, ``resource_type='work_order' AND resource_id=N`` (the
    one the Audit Log page builds), never returns. An auditor would read "created with no
    unit, never changed" against a traveler, kiosk card and TV tile all displaying
    2410048. Unit # is the build identity, so that gap is an AS9100D traceability defect,
    not a cosmetic one. The row is also the shape ``PUT /work-orders/{id}`` already writes
    for this same column, so the two writers of ``unit_number`` land the fact in the same
    place instead of disagreeing about where it lives.

    Written INSIDE this function rather than beside its call site so the stamp and the
    record of the stamp cannot drift apart at a future second caller — the same
    one-audit-row-per-side-effect coupling ``cancel_allocations_for_operations`` uses in
    the nest-removal path. It fires only when a NON-NULL value was actually stored: the
    skipped no-op writes nothing, which is what keeps the click-once path byte identical.
    """
    value = (raw or "").strip() or None
    if work_order.unit_number == value:
        return value

    work_order.unit_number = value
    db.flush()

    if value is not None:
        audit.log_update(
            resource_type="work_order",
            resource_id=work_order.id,
            resource_identifier=work_order.work_order_number,
            # The literal pre-stamp state rather than a snapshot of the model: the copy
            # engine never carries ``unit_number``, so the value this row supersedes is
            # always NULL, and a dict keeps the diff to the one field that moved.
            old_values={"unit_number": None},
            new_values={"unit_number": value},
            description=(
                f"Unit number {value} assigned to work order {work_order.work_order_number} "
                "on creation from a work order template"
            ),
            extra_data={"reason": "work_order_template_use"},
        )

    return value


def _assert_batch_shape_allowed(
    *,
    template: WorkOrderTemplate,
    plan: WorkOrderPlanSnapshot,
    count: int,
) -> None:
    """Refuse ``count > 1`` on a nest-bearing template (409), before anything is written.

    A laser work order's ``quantity_ordered`` is DEFINED as the sum of its nests'
    planned runs (``laser_nest_service._recompute_child_quantity_ordered``), and
    the build half re-derives it on every copy. So "five of this template" is
    not five times the work: it is five work orders each carrying the same 21 nests at
    the same run counts — 105 nest operations for a quantity the shop expresses as a run
    count on ONE job. The remedy in the message is the one that actually produces more
    parts.

    There is a cost argument underneath it too. Each copy writes 2 + n_nests + n_ties
    audit rows, and the audit chain's advisory lock is GLOBAL across tenants and held
    for the transaction's life, so a five-copy nest batch would serialise every other
    company's writes behind it for the duration.

    Judged from the STORED plan (``plan.laser_nests``) — the same captured nests the
    catalog summary counts and the build will copy, so the button's disclosure and the
    endpoint's refusal cannot disagree about whether a template carries nests, and an
    edit to the source job after the save cannot change the answer.
    """
    if count <= 1:
        return
    if plan.laser_nests:
        raise HTTPException(status_code=409, detail=NEST_BEARING_BATCH_REFUSAL.format(name=template.name))


def use_template(
    db: Session,
    *,
    template: WorkOrderTemplate,
    quantity_ordered: Optional[float],
    due_date: Optional[date],
    company_id: int,
    user_id: int,
    audit: AuditService,
    count: int = 1,
    unit_numbers: Optional[list[Optional[str]]] = None,
) -> TemplateUseResult:
    """Create ``count`` DRAFT work orders from ``template``'s STORED plan. Build does the work.

    ``count`` defaults to 1, so every existing caller keeps its exact behavior. Above 1
    it produces that many SEPARATE work orders, each with its own number, each a full
    copy of the plan — never one work order at a multiplied quantity. That is the shape
    of the ask: a weld assembly is built one unit per work order.

    ``unit_numbers``, when given, is one entry per created work order in creation order;
    the request schema has already checked the length and refused a repeat inside the
    batch. Entries are trimmed and a blank stores NULL, so a gap is expressible — the
    third of five units may not be known yet. Omit it and every draft lands without one,
    exactly as before. Nothing here generates a unit number (module docstring).

    ``quantity_ordered`` is OPTIONAL, which is what makes the click-once case
    click-once, and it is the quantity of EACH work order rather than a total to split.
    Resolved ONCE for the whole batch. Resolution order — first positive value wins:

    1. the caller's value, when they supplied one;
    2. ``template.default_quantity``, the number the planner saved with the template;
    3. the source work order's ``quantity_ordered`` AS CAPTURED in the plan.

    If all three are non-positive the call is refused 422 rather than defaulted to 1:
    a fabricated quantity of one on a job that should have run fifty is a plan the
    planner never approved, and a legacy source with a zero quantity is the only way
    to get here.

    For a NEST-BEARING template none of this matters and that is not a bug: a laser
    work order's ``quantity_ordered`` is DEFINED as the sum of its nests' planned runs
    (``laser_nest_service._recompute_child_quantity_ordered``), the build half
    derives it, and the resolved value above is overruled. It is still resolved and
    still sent, because the underlying call requires a positive number — and the
    response reports what was actually STORED, so no planner is shown a quantity the
    server did not keep.

    ``due_date`` is never inherited. The source's due date belongs to the run that
    already happened; carrying it forward would make the new job overdue the moment it
    exists — red on the dispatch board and counted against OTD — for a promise nobody
    made. ``None`` means unscheduled, which reads as "not promised yet" everywhere,
    where a stale date reads as "late". (``must_ship_by`` is not carried either; that
    refusal lives in the duplicate service.)

    **The source work order is never read to build.** The plan is the template's own
    (``ensure_plan_snapshot`` — which, for a pre-136 template, first captures and stores
    it under a required audit row, inside this same transaction). So a soft-deleted or
    since-edited source changes nothing here.

    Raises 409 when there is no plan to build from (a pre-136 template whose source row
    cannot be resolved, or a stored plan this code cannot read) and when ``count > 1``
    on a nest-bearing template — both before the first work order is written, and the
    caller's transaction rolls back on any refusal (a lazy backfill included), so a
    refusal leaves nothing behind. Every refusal the build half raises propagates
    untouched. Flushes but never commits;
    the caller wraps the WHOLE loop in ONE ``atomic_transaction(db)``, never each
    iteration — ``atomic_transaction`` is not re-entrant, and an all-or-nothing batch is
    the point (module docstring).

    A ``unit_numbers`` list whose length is not exactly ``count`` raises ``ValueError``
    here, before anything is read or written. Over HTTP that is unreachable —
    ``WorkOrderTemplateUseRequest`` refuses it 422 with a message the planner can act on —
    but this function is exported in ``__all__``, and the list is POSITIONAL, so a short
    list reaching the loop would raise ``IndexError`` mid-batch (a 500 on a half-built
    transaction) while a long one would silently drop the tail. Both are the misalignment
    the schema validator exists to prevent; a direct caller gets the same refusal rather
    than a worse version of the same bug.
    """
    if unit_numbers is not None and len(unit_numbers) != count:
        raise ValueError(
            f"use_template received {len(unit_numbers)} unit numbers for count={count}: unit_numbers is "
            "positional and must hold exactly one entry per work order (None for a work order whose unit "
            "is not known yet), or be omitted entirely"
        )

    try:
        plan = ensure_plan_snapshot(db, template=template, company_id=company_id, audit=audit)
    except PlanSnapshotUnreadable as exc:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Template '{template.name}' cannot be used: its saved plan could not be read by this version "
                "of the system. Refresh the template from a current work order to re-capture its plan."
            ),
        ) from exc
    if plan is None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Template '{template.name}' cannot be used: the work order it was saved from "
                f"(#{template.source_work_order_id}) could not be found in this company. Delete this "
                "template and save a new one from a current job."
            ),
        )

    # Both gates run before the first work order is written: the shape refusal, then
    # the quantity one.
    # Belt and braces: whatever the stored snapshot holds, a template never builds with
    # the last run's order references (``plan_for_template``).
    plan = plan_for_template(plan)
    _assert_batch_shape_allowed(template=template, plan=plan, count=count)
    effective_quantity = _resolve_quantity(template, plan, quantity_ordered)

    # Minted ONCE for the whole request, and stamped on a batch of one as well, so the
    # chain has a single shape to read rather than a key that appears only sometimes.
    batch_id = uuid4().hex

    duplicates: list[DuplicateResult] = []
    for index in range(count):
        # Each iteration is a full, independent build of the SAME stored plan (a frozen
        # object nothing here mutates), so the second copy builds exactly what the first
        # one built. What it MUST see is the first
        # copy's header row, and it does: ``_copy_header`` flushes before returning, so
        # ``generate_work_order_number``'s "highest number so far" read finds it even
        # though the session runs autoflush=False. The advisory lock does not provide
        # that; it is re-entrant and gives no protection inside one transaction.
        result = build_work_order_from_plan(
            db,
            plan=plan,
            quantity_ordered=effective_quantity,
            due_date=due_date,
            company_id=company_id,
            user_id=user_id,
            audit=audit,
            template_name=template.name,
        )

        # The promise this whole feature rests on, checked where it is relied upon --
        # per copy, because a batch that landed one RELEASED work order among four
        # drafts is exactly the failure this assertion exists to make impossible.
        _assert_landed_as_draft(result.work_order, template)

        # The planner's value, applied AFTER the copy: ``_copy_header`` deliberately does
        # not carry ``unit_number`` and this must not become a back door around that.
        unit_number = _apply_unit_number(
            db,
            result.work_order,
            unit_numbers[index] if unit_numbers is not None else None,
            audit=audit,
        )

        # A second row, against the TEMPLATE rather than the work order -- ONE PER
        # CREATED WORK ORDER. The duplicate service already wrote each work order's own
        # CREATE row naming its source work order; this one names the TEMPLATE, which is
        # the only place the fact that a catalog entry (rather than a planner browsing
        # the list) produced this job exists. It is also what makes "how often do we run
        # this template" answerable from the chain instead of from nothing.
        audit.log(
            action="USE_TEMPLATE",
            resource_type="work_order_template",
            resource_id=template.id,
            resource_identifier=template.name,
            description=(
                f"Created work order {result.work_order.work_order_number} as a draft from template "
                f"'{template.name}'"
            ),
            extra_data={
                "source": "work_order_template_use",
                "template_id": template.id,
                "template_name": template.name,
                # Provenance of the PLAN that was built: the job it was captured from, and
                # when. Not the template's current pointer read live -- the plan is what
                # produced this work order.
                "source_work_order_id": plan.source_work_order_id,
                "source_work_order_number": plan.source_work_order_number,
                "plan_captured_at": plan.captured_at.isoformat(),
                # When the STORED plan last changed (the column): a capture, a refresh or a
                # template nest replace. ``plan_captured_at`` above only moves on a capture, so
                # this is what tells drafts built before and after a nest replace apart.
                "plan_written_at": (
                    template.plan_captured_at.isoformat() if template.plan_captured_at is not None else None
                ),
                "plan_snapshot_version": plan.schema_version,
                "created_work_order_id": result.work_order.id,
                "created_work_order_number": result.work_order.work_order_number,
                "created_work_order_status": WorkOrderStatus.DRAFT.value,
                "quantity": float(result.work_order.quantity_ordered),
                # The build identity this draft was given, or null. On the chain because
                # it is the one field of the new work order the TEMPLATE path supplies
                # that the copy engine does not, so nothing else records who set it.
                "unit_number": unit_number,
                # Which action this row belongs to, how big it was, and where in it this
                # draft sits (1-based). Stamped for a single use too -- one code path --
                # so a reader never has to infer "these were one click" from timestamps.
                "batch_id": batch_id,
                "batch_size": count,
                "batch_index": index + 1,
                # Recorded only when the two differ, i.e. a nest-bearing template whose
                # quantity was derived from its runs rather than taken from the request.
                # Same key and same condition the duplicate service uses.
                **(
                    {"requested_quantity": effective_quantity}
                    if float(result.work_order.quantity_ordered) != effective_quantity
                    else {}
                ),
                "operation_count": result.operation_count,
                "laser_nest_count": result.nest_count,
                "material_allocation_count": result.allocation_count,
                # The same omissions the response envelope carries, on the chain too --
                # ``model_dump()`` of the very objects the endpoint returns, so the two
                # can never describe a skip differently. THIS COPY's skips, not the
                # batch's deduplicated union: a per-work-order row must describe the work
                # order it names, and the union is a presentation of the batch.
                "skipped_material_allocations": [entry.model_dump() for entry in result.skipped_allocations],
                "skipped_operations": [entry.model_dump() for entry in result.skipped_operations],
                **({"bom_revision_warning": result.bom_revision_warning} if result.bom_revision_warning else {}),
            },
        )

        duplicates.append(result)

    return TemplateUseResult(template=template, duplicates=duplicates, batch_id=batch_id)


def _resolve_quantity(
    template: WorkOrderTemplate,
    plan: WorkOrderPlanSnapshot,
    requested: Optional[float],
) -> float:
    """The quantity the duplicate is asked for. See :func:`use_template` for the order.

    Each candidate must be POSITIVE to win, not merely present: ``quantity_ordered``
    has a ``> 0`` CHECK on new rows, so a zero or negative candidate would only fail
    deeper in with a message about a constraint rather than about the template.
    """
    for candidate in (requested, template.default_quantity, plan.quantity_ordered):
        if candidate is None:
            continue
        value = float(candidate)
        if value > 0:
            return value

    raise HTTPException(
        status_code=422,
        detail=(
            f"Template '{template.name}' has no quantity to run: it carries no default quantity and "
            f"work order {plan.source_work_order_number} has none either. Enter a quantity for this run."
        ),
    )


def summary_for_one(db: Session, template: WorkOrderTemplate, company_id: int) -> TemplatePlanSummary:
    """The single-template convenience over :func:`plan_summaries_for`.

    Routed through the batched implementation rather than given its own queries, so a
    detail page and a list row can never report a template differently.
    """
    return plan_summaries_for(db, [template], company_id).get(
        template.id,
        # Fail CLOSED. ``TemplatePlanSummary()`` defaults to ``available=True`` with
        # zero counts, so a fallback that used it would present an unresolvable
        # template as usable and then 409 on the click. Unreachable today --
        # ``plan_summaries_for`` writes an entry per template -- but the safe answer
        # to "I could not resolve this" is the one that disables the button.
        TemplatePlanSummary(available=False, unavailable_reason=UNAVAILABLE_SOURCE_MISSING),
    )


__all__ = [
    "NEST_BEARING_BATCH_REFUSAL",
    "UNAVAILABLE_SOURCE_MISSING",
    "TEMPLATE_CLEARED_ORDER_FIELDS",
    "UNAVAILABLE_PLAN_UNREADABLE",
    "PlanSnapshotUnreadable",
    "TemplatePlanSummary",
    "TemplateUseResult",
    "create_template",
    "delete_template",
    "ensure_plan_snapshot",
    "refresh_template",
    "stored_plan",
    "live_templates_query",
    "plan_for_template",
    "templates_pointing_at_work_order",
    "plan_summaries_for",
    "resolve_catalogable_work_order",
    "resolve_source_work_order",
    "summary_for_one",
    "union_skipped_allocations",
    "union_skipped_operations",
    "update_template",
    "use_template",
    "_live_template_or_404",
]
