"""The captured PLAN of a work order — what ``work_order_duplicate_service`` copies, frozen.

``work_order_duplicate_service`` is ONE copy engine split in two halves:

* **capture** (``capture_work_order_plan``) reads a source work order — header plan
  fields, operations and their instructions, live laser nests, open material ties — into
  a :class:`WorkOrderPlanSnapshot`;
* **build** (``build_work_order_from_plan``) turns a snapshot plus the caller's inputs
  (quantity, due date) into a new DRAFT work order, applying every rule against LIVE
  master data (parts, materials, process sheets, work-order numbering).

``POST /work-orders/{id}/duplicate`` captures and builds in one call. A work order
template stores the snapshot (``work_order_templates.plan_snapshot``) and builds from it
on every use, so editing the job it was saved from no longer changes what it produces
(owner decision 2026-11-30).

WHAT IS IN HERE, AND WHAT IS NOT
--------------------------------
Exactly what the copy reads off the SOURCE WORK ORDER, and nothing else:

* the rule "instructions carry, the production record does not" decides the fields —
  quantities produced/scrapped, actuals, clocks, lot/serial, release stamps, dispatch
  rank, ``run_order``, ``unit_number``, ``parent_work_order_id``, ``must_ship_by`` and
  the scheduled slots are not captured because the copy never carries them;
* master data is captured as an ID ONLY (``part_id``, ``component_part_id``,
  ``work_center_id``, a tie's ``part_id``, a process sheet's ``source_sheet_id``, a nest's
  ``document_id``, ``sales_order_id``). Build CHECKS each id against live rows before
  it writes anything — the produced part (retired → 409), every work center (gone or
  inactive → 409), component part (gone or deleted → 409) and nest drawing (gone → 409)
  — and re-reads the rest when it uses them: a tie's part (deleted / not tieable → skip,
  unit of measure re-snapshotted) and the process-sheet family (its currently-RELEASED
  revision, or 409). A stored id is never trusted just because it was valid at capture.
  The one exception is ``sales_order_id``, which is carried UNVALIDATED, exactly as the
  duplicate path has always carried it.

A TEMPLATE stores and builds the plan with the last run's order references cleared
(``customer_po``, ``po_line_item``, ``po_date``, ``sales_order_id`` →
``work_order_template_service.plan_for_template``; owner decision 2026-11-30).
``customer_name`` is kept. A plain duplicate captures and copies all of them.

Two source-side facts the copy needs are captured as FLAGS rather than re-derived,
because they describe the source work order's own nests:

* ``PlanOperation.laser_nest_deleted`` — the operation's only laser nest was
  soft-deleted, so build SKIPS it (``laser_nest_deleted``) exactly as the live copy does;
* ``PlanOperation.nest_backed`` — the operation has a nest row (live or dead), so a tie
  on it plans against nest RUNS, never against the work-order quantity.

VERSIONING
----------
``schema_version`` is a ``Literal``: a stored snapshot whose version this code does not
know fails validation LOUDLY instead of being half-read. Add a field with a default and
the version can stay; change a field's meaning and bump it (and teach the loader).
Stored as JSON (``model_dump(mode="json")``); every field round-trips exactly (floats
included), which is what makes a template build byte-identical to a duplicate of the
source as it stood at capture time.
"""

from datetime import date, datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

PLAN_SNAPSHOT_SCHEMA_VERSION = 1


class _SnapshotModel(BaseModel):
    # Extra keys are an error: a stored snapshot carrying a field this code does not know
    # is a snapshot from a newer schema, and silently dropping it is a half-read plan.
    model_config = ConfigDict(extra="forbid", frozen=True)


class PlanOperation(_SnapshotModel):
    """One source operation's instructions. The production record is not captured."""

    source_operation_id: int
    sequence: int
    operation_number: Optional[str] = None
    # The RAW name. A stale BOM component prefix is re-minted at BUILD time against the
    # live part (``_remint_component_prefix``), never at capture.
    name: Optional[str] = None
    description: Optional[str] = None
    operation_group: Optional[str] = None
    setup_instructions: Optional[str] = None
    run_instructions: Optional[str] = None
    work_center_id: int
    component_part_id: Optional[int] = None
    # Stored as the SOURCE had it — stated at the source's quantity; build rescales.
    component_quantity: Optional[float] = None
    setup_time_hours: Optional[float] = None
    run_time_hours: Optional[float] = None
    run_time_per_piece: Optional[float] = None
    requires_inspection: Optional[bool] = None
    inspection_type: Optional[str] = None
    # The sheet row the source's snapshot steps came from (lowest ``(sequence, id)``
    # step). Only used to resolve the FAMILY: build snapshots whatever revision of that
    # family is released when it runs. ``None`` = the operation had no process sheet.
    process_sheet_source_sheet_id: Optional[int] = None
    # Source-side nest facts — see the module docstring.
    nest_backed: bool = False
    laser_nest_deleted: bool = False


class PlanLaserNestPart(_SnapshotModel):
    """One parts-table row of a captured nest (PR 6, migration 143) -- the link as captured.

    ``status`` is what the row was at capture. The build never trusts it blindly: a captured
    ``confirmed`` row stays confirmed only when the nest's PDF is unchanged AND the find number
    still resolves to the same component on the unit's LIVE BOM (owner decision Q3); otherwise
    it lands ``proposed`` and is reported. A captured part that is no longer a live part lands
    ``unmatched`` and is reported.
    """

    row_index: int
    reference_raw: str
    find_number: Optional[str] = None
    find_flags: List[str] = Field(default_factory=list)
    part_id: Optional[int] = None
    unit_part_id: Optional[int] = None
    bom_item_id: Optional[int] = None
    sheet_qty: Optional[int] = None
    total_qty: Optional[int] = None
    missing_qty: Optional[int] = None
    runs_at_parse: Optional[int] = None
    stated_qty_per_unit: Optional[int] = None
    match_source: Optional[str] = None
    status: str
    # The PDF the row was read from (the nest's ``document_id`` at capture).
    document_id: Optional[int] = None
    # Who confirmed the link at capture (NULL on a row that was not confirmed, or on a snapshot
    # captured before this field existed). Never re-applied: a build that carries the confirmation
    # re-stamps it as the builder's and keeps this on its audit row as provenance.
    confirmed_by: Optional[int] = None
    confirmed_at: Optional[datetime] = None


class PlanLaserNest(_SnapshotModel):
    """One LIVE source nest. Soft-deleted nests are never captured (invariant 3)."""

    source_nest_id: int
    source_operation_id: int
    nest_name: Optional[str] = None
    cnc_file_name: Optional[str] = None
    cnc_file_path: Optional[str] = None
    cnc_number: Optional[str] = None
    # A REFERENCE to the source job's drawing ``Document`` row, never a copy of the blob.
    document_id: Optional[int] = None
    planned_runs: Optional[int] = None
    # Raw descriptors; build canonicalizes them (``normalize_nest_descriptors``).
    material: Optional[str] = None
    thickness: Optional[str] = None
    sheet_size: Optional[str] = None
    # The nest's revision label (``LaserNest.revision``, migration 138). It describes the
    # PROGRAM, so capture carries the live nest's label and build writes it onto the new nest.
    # A template nest replace (``POST /work-order-templates/{id}/nests/{key}/replace``)
    # advances it here. ``None`` -- a snapshot stored before 138 -- reads as ``"A"``. Added with
    # a default, so ``schema_version`` stays 1.
    revision: Optional[str] = None
    # The assembly / unit this nest is cutting for (migration 155). Added with a default, so
    # ``schema_version`` stays 1 and every snapshot stored before 155 reads as untagged.
    unit_part_id: Optional[int] = None
    # The nest's parts table (PR 6, migration 143). Added with a default, so ``schema_version``
    # stays 1 and every snapshot stored before 143 reads as a nest with no parts rows.
    parts: List[PlanLaserNestPart] = Field(default_factory=list)


class PlanMaterialTie(_SnapshotModel):
    """One OPEN source material tie. Lot pins and consumption are never captured."""

    source_allocation_id: int
    part_id: int
    # The SOURCE operation id (``None`` = work-order scoped). Named like the ORM column so
    # ``_recomputed_qty_planned`` reads a captured tie and a live one the same way.
    work_order_operation_id: Optional[int] = None
    # ``AllocationSource`` value.
    source: str
    qty_per_run: Optional[float] = None
    qty_planned: Optional[float] = None
    notes: Optional[str] = None


class WorkOrderPlanSnapshot(_SnapshotModel):
    """A work order's plan, captured. See the module docstring."""

    schema_version: Literal[1] = PLAN_SNAPSHOT_SCHEMA_VERSION
    # Naive UTC, like every timestamp column on ``work_orders``.
    captured_at: datetime
    # Provenance: which job this plan was read from, and its number AT CAPTURE.
    source_work_order_id: int
    source_work_order_number: str

    # Header plan fields. ``part_id`` and ``work_order_type`` travel as a PAIR, which is
    # what keeps ``ck_work_orders_part_required_unless_laser`` satisfied by construction.
    part_id: Optional[int] = None
    work_order_type: str
    # The source's ordered quantity: the denominator every quantity-derived plan number
    # is rescaled by, and the last-resort quantity of a template use.
    quantity_ordered: float
    priority: Optional[int] = None
    customer_name: Optional[str] = None
    customer_po: Optional[str] = None
    po_line_item: Optional[str] = None
    po_date: Optional[date] = None
    sales_order_id: Optional[int] = None
    notes: Optional[str] = None
    special_instructions: Optional[str] = None
    sequential_operations: bool
    estimated_hours: Optional[float] = None
    estimated_cost: Optional[float] = None
    # The BOM the source job was built from (``work_orders.bom_id``, migration 144) -- an id
    # like every master-data reference here, checked against live rows at build time. A
    # duplicate / template use keeps building from it (owner decision 2026-12-11). ``None`` (a
    # pre-144 source, or a snapshot stored before 144) pins the part's ACTIVE BOM at build,
    # like any create door. Added with a default, so ``schema_version`` stays 1.
    bom_id: Optional[int] = None

    # In source ``(sequence, id)`` order — the order the copy walks.
    operations: List[PlanOperation] = Field(default_factory=list)
    # In source nest-id order.
    laser_nests: List[PlanLaserNest] = Field(default_factory=list)
    # The name the duplicate's single nest package takes; ``None`` when there are no nests.
    laser_nest_package_name: Optional[str] = None
    # In source allocation-id order.
    material_ties: List[PlanMaterialTie] = Field(default_factory=list)
