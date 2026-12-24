import json
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from app.core.time_utils import to_utc_iso
from app.core.validation import (
    DescriptionLong,
    Money,
    MoneySmall,
    OperationNumber,
    UnitNumber,
)
from app.models.laser_nest import MAX_PLANNED_RUNS
from app.models.work_order import OperationStatus, WorkOrderStatus, WorkOrderType
from app.schemas.base import UTCModel
from app.schemas.laser_nest_part import MAX_UNITS as MAX_NEST_PART_UNITS
from app.schemas.laser_nest_part import LaserNestImportPartDecision, NestPartsTablePreview
from app.schemas.part_change import PartChangeFloorFlag
from app.services.laser_nest_parts_ai_service import TOKEN_MAX_CHARS
from app.services.laser_nest_parts_table import MAX_ROWS as MAX_NEST_PART_ROWS

# Answered (422) to a generic operation update that sends ``inspection_complete``.
INSPECTION_COMPLETE_NOT_UPDATABLE = (
    "inspection_complete cannot be set by an operation update. Sign off the inspection with "
    "POST /api/v1/shop-floor/operations/{operation_id}/inspection, which records who signed and when."
)


def _serialize_decimal_as_number(value: Optional[Decimal]) -> Optional[float]:
    if value is None:
        return None
    return float(value)


class QualityExceptionInfo(BaseModel):
    """One unsatisfied quality gate / data-quality signal on a completion response.

    WARN-AND-RECORD posture: the presence of these in a completion response means the
    operation / work order completed while a quality gate was unsatisfied. Completion
    still SUCCEEDED; the warning is here so the client can show it and the bypass is
    also recorded in the tamper-evident audit trail. Backward-compatible: every
    completion response defaults this to an empty list, so an all-clear completion is
    indistinguishable from the pre-Batch-4 shape.

    ``code`` values: ``inspection_incomplete``, ``open_ncr``, ``fai_not_passed``,
    ``open_blocker`` (Batch 4 / rank 7 quality gates), and ``no_labor_recorded``
    (Batch 7 / rank 10 data-quality signal: an operation completed with zero recorded
    labor, so cost/hour actuals may be understated -- fires regardless of the
    ``LABOR_COST_ROLLUP_ENABLED`` flag).
    """

    code: str
    message: str
    reference_type: str
    reference_id: Optional[int] = None
    severity: Optional[str] = None


class WorkOrderOperationBase(UTCModel):
    work_center_id: int = Field(..., gt=0, description="Work center ID")
    sequence: int = Field(
        ...,
        ge=10,
        le=990,
        multiple_of=10,
        description="Sequence (10-990, multiples of 10)",
    )
    operation_number: Optional[OperationNumber] = None
    name: str = Field(..., min_length=2, max_length=255, description="Operation name")
    description: Optional[DescriptionLong] = None
    setup_instructions: Optional[str] = Field(None, max_length=5000)
    run_instructions: Optional[str] = Field(None, max_length=5000)
    setup_time_hours: MoneySmall = Field(default=Decimal("0.0"), ge=Decimal("0"))
    run_time_hours: Money = Field(default=Decimal("0.0"), ge=Decimal("0"))
    run_time_per_piece: MoneySmall = Field(default=Decimal("0.0"), ge=Decimal("0"))
    requires_inspection: bool = False
    inspection_type: Optional[str] = Field(None, max_length=100)
    component_part_id: Optional[int] = Field(None, gt=0)
    component_quantity: Optional[float] = Field(None, ge=0)
    operation_group: Optional[str] = Field(None, max_length=50)


class NestUnitInfo(BaseModel):
    """One assembly / unit a laser nest (or nest work order) is cutting for.

    Computed on read from ``laser_nests.unit_part_id``, then
    ``laser_nest_parts.unit_part_id``, or from the parent / own part of a laser
    child. Never parsed from a PDF on a GET.
    """

    part_id: int
    part_number: str
    part_name: str
    drawing_number: Optional[str] = None

    class Config:
        from_attributes = True


class LaserNestOperationInfo(BaseModel):
    id: int
    nest_name: str
    # NULLABLE: manual nests have no uploaded CNC file (cnc_file_name IS NULL).
    cnc_file_name: Optional[str] = None
    cnc_file_path: Optional[str] = None
    # Operator-/machine-facing program number (manual + imported).
    cnc_number: Optional[str] = None
    planned_runs: int
    completed_runs: float
    remaining_runs: float = 0.0
    # The nest's revision label (A, B, ... -- advanced by each replacement, migration 138).
    revision: str = "A"
    material: Optional[str] = None
    thickness: Optional[str] = None
    sheet_size: Optional[str] = None
    # Optional reference PDF attached via the Document model. has_document /
    # document_file_name are NOT ORM columns -- they are injected as in-memory
    # attrs on the nest in the work-order enrich step before validation.
    document_id: Optional[int] = None
    has_document: bool = False
    document_file_name: Optional[str] = None
    # Derived assembly / unit(s) this nest is cutting for. [] when nothing is linked.
    nest_units: List[NestUnitInfo] = Field(default_factory=list)

    class Config:
        from_attributes = True

    @field_validator("revision", mode="before")
    @classmethod
    def _revision_default(cls, value: Any) -> Any:
        # A nest not yet flushed has no server default applied; it is revision A.
        return value or "A"


class LaserNestManualCreate(BaseModel):
    """Request body for manually keying one laser nest onto an assembly WO."""

    cnc_number: str = Field(..., min_length=1, max_length=100, description="CNC program number")
    planned_runs: int = Field(..., ge=1, le=MAX_PLANNED_RUNS, description="Planned sheet runs")
    nest_name: Optional[str] = Field(None, max_length=255)
    material: Optional[str] = Field(None, max_length=100)
    thickness: Optional[str] = Field(None, max_length=50)
    sheet_size: Optional[str] = Field(None, max_length=100)
    work_center_id: Optional[int] = Field(
        None,
        gt=0,
        description="Which laser this nest runs on. Omitted, the nest inherits the machine the work "
        "order's existing nests already run on, and only falls back to the shop-wide laser auto-detect "
        "when the work order has no nests yet. An unknown, cross-tenant or inactive work center is 404.",
    )
    material_part_id: Optional[int] = Field(
        None,
        gt=0,
        description="Optional material tie: the stock part (sheet/plate) this nest consumes. Creates an "
        "operation-scoped material allocation on the nest's operation, so the material is deducted when "
        "the nest's operation completes; the work-order completion reconcile is the self-heal. Must "
        "resolve to a non-deleted MATERIAL part in this company: an unknown, cross-tenant or "
        "soft-deleted id is 404, and a part the shop produces (manufactured / assembly) is 422.",
    )
    qty_per_run: Optional[float] = Field(
        None,
        gt=0,
        description="Material consumed per completed run (e.g. sheets per nest run). Defaults to 1.0 when "
        "``material_part_id`` is supplied without it; requires ``material_part_id``.",
    )
    release: bool = Field(
        False,
        description="When false (default), a new or previously DRAFT laser work order stays DRAFT "
        "and the new nest is parked PENDING. Pass true to release it immediately.",
    )

    @model_validator(mode="after")
    def _validate_material_tie(self) -> "LaserNestManualCreate":
        # A per-run quantity with nothing to consume is meaningless -- and silently
        # dropping it would let a planner believe material will deplete when no tie
        # exists at all. Refuse at the data boundary (Pydantic ValueError -> 422).
        if self.qty_per_run is not None and self.material_part_id is None:
            raise ValueError("qty_per_run requires material_part_id")
        return self


class LaserNestUpdate(BaseModel):
    """Partial update for a manual laser nest. All fields optional."""

    cnc_number: Optional[str] = Field(None, min_length=1, max_length=100)
    nest_name: Optional[str] = Field(None, max_length=255)
    planned_runs: Optional[int] = Field(None, ge=1, le=MAX_PLANNED_RUNS)
    material: Optional[str] = Field(None, max_length=100)
    thickness: Optional[str] = Field(None, max_length=50)
    sheet_size: Optional[str] = Field(None, max_length=100)


class LaserNestUnitUpdate(BaseModel):
    """Office tag: the assembly / unit this nest is cutting for. Null clears the tag."""

    unit_part_id: Optional[int] = Field(None, gt=0)


class LaserNestAttachDocument(BaseModel):
    """Attach an already-uploaded PDF Document to a nest by id."""

    document_id: int = Field(..., gt=0)


class LaserNestManualResponse(BaseModel):
    """Compact response for create/patch/attach/detach on a manual nest.

    Carries the created nest id AND its backing operation (id + status) so the
    frontend can immediately render the nest as a clock-in-able operation.
    """

    id: int
    nest_name: str
    cnc_number: Optional[str] = None
    planned_runs: int
    completed_runs: float
    remaining_runs: float = 0.0
    # The nest's revision label (A, B, ... -- advanced by each replacement, migration 138).
    revision: str = "A"
    material: Optional[str] = None
    thickness: Optional[str] = None
    sheet_size: Optional[str] = None
    work_order_operation_id: Optional[int] = None
    operation_status: Optional[OperationStatus] = None
    document_id: Optional[int] = None
    has_document: bool = False
    document_file_name: Optional[str] = None
    unit_part_id: Optional[int] = None
    nest_units: List[NestUnitInfo] = Field(default_factory=list)

    @field_validator("revision", mode="before")
    @classmethod
    def _revision_default(cls, value: Any) -> Any:
        return value or "A"


class NoAssemblyNestProgram(BaseModel):
    """One live CNC program / nest on a no-assembly worklist job."""

    laser_nest_id: int
    nest_name: str
    cnc_number: Optional[str] = None
    unit_part_id: Optional[int] = None
    planned_runs: int
    material: Optional[str] = None
    thickness: Optional[str] = None
    sheet_size: Optional[str] = None


class NoAssemblyNestItem(BaseModel):
    """One laser nest work order on the no-assembly worklist.

    ``laser_nest_id`` is a representative live nest on the job so the existing
    ``POST /laser-nests/{id}/unit`` door can tag the whole work order.
    """

    laser_nest_id: int
    work_order_id: Optional[int] = None
    work_order_number: Optional[str] = None
    parent_work_order_id: Optional[int] = None
    nest_count: int
    untagged_count: int
    total_planned_runs: int
    sheet_summary: Optional[str] = None
    programs: List[NoAssemblyNestProgram]


class NoAssemblyNestListResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: List[NoAssemblyNestItem]


class WorkOrderLinkParentRequest(BaseModel):
    """Link or unlink a standalone laser nest work order to a parent assembly job."""

    parent_work_order_id: Optional[int] = Field(None, gt=0)


class LaserNestPdfExtractionResponse(BaseModel):
    """Result of auto-extracting nest fields from a single laser-nest report PDF.

    Stateless single-PDF extract endpoint contract. ``confidence`` is the overall
    extraction confidence ("high" | "medium" | "low"), mapped from the extraction
    service's ``extraction_confidence`` key. ``source`` is "ai" or "filename"
    (the latter when the model could not pin the CNC number and the filename stem
    was used as the fallback). ``warning`` is None on success.

    ``planned_runs`` is a REAL null whenever the run count was not cleanly read
    (``read_planned_runs``): missing, not a whole number, below 1, or above
    ``MAX_PLANNED_RUNS``. Whenever it is not cleanly read, ``confidence`` is
    "low" too, and a count above the bound adds a ``warning``. It is never the raw
    model value, so the manual form can never be pre-filled with a count the
    manual-create route would refuse.
    """

    cnc_number: Optional[str] = None
    material: Optional[str] = None
    thickness: Optional[str] = None
    sheet_size: Optional[str] = None
    planned_runs: Optional[int] = None
    confidence: Optional[str] = None
    source: str
    warning: Optional[str] = None
    # Number of AI reads behind the result: 2 when the independent verification
    # pass ran and was merged, 1 when it was skipped (or the extraction degraded).
    passes: Optional[int] = None
    # The PDF's parts table, read deterministically from its text layer (never by AI). No unit is
    # known here, so no row carries a match: the Replace nest dialog only compares it with the
    # nest's current rows. Advisory; the replace itself re-reads the stored PDF.
    parts_table: Optional[NestPartsTablePreview] = None


class SheetMatchDiagnostic(UTCModel):
    """One machine-readable reason the matcher wants the planner to see.

    ``severity`` is ``gate`` (something the matcher REFUSED on -- a thickness that
    could not be read, an alloy that disagreed) or ``advisory`` (something true but
    not disqualifying -- short stock, a truncated catalog, a same-family alternate).
    A ``gate`` diagnostic is why a row is not pre-filled; an ``advisory`` one can sit
    on a row that IS pre-filled.

    Carries NO datetime by construction (see ``SheetPartSuggestion``).
    """

    code: str
    severity: str
    detail: str = Field(..., max_length=300)


class SheetPartCandidate(UTCModel):
    """One stock part the matcher believes could be this nest's sheet.

    ``part_number`` is a PLAIN ``str``, deliberately NOT the ``PartNumber``
    annotated type used on the parts contracts: the matcher reads the ORM row
    directly (``_load_catalog``), so it can legitimately surface a part number
    with a space or an inch mark in it -- real stock that ``materials.py``'s
    ``_part_to_response`` would refuse to serialize. Constraining it here would
    500 the preview on exactly the rows the shortlist exists to reveal.

    The matcher's internal ``alloy_score`` is NOT part of this contract and is
    dropped before serialization -- it is the raw agreement weight behind
    ``score``, not something a planner can act on.
    """

    part_id: int
    part_number: str
    part_name: str
    unit_of_measure: Optional[str] = None
    score: float = Field(..., ge=0.0, le=100.0, description="0-100 confidence; 60 is the shortlist floor.")
    on_hand: float = 0.0
    on_hand_known: bool = Field(
        True,
        description="False when the on-hand read failed; the stock annotation is then unknown, not zero.",
    )
    demand: float = Field(0.0, description="Sheets this nest row would draw (qty_per_run x planned_runs).")
    projected_on_hand: float = Field(
        0.0,
        description="On hand minus this package's cumulative demand on the part, so two nests sharing a sheet stack.",
    )
    stock_state: str = Field(
        "unknown",
        description="``covered`` | ``short`` | ``none`` | ``unknown``. Annotates; never ranks.",
    )
    spec_thickness: Optional[str] = None
    spec_sheet_size: Optional[str] = None
    is_sheet_like: bool = True
    prior_tie_count: int = Field(
        0,
        description="How many times planners tied this spec to this part inside the history window. Corroboration only.",
    )
    reason: str = Field(..., min_length=1, max_length=300, description="One sentence a planner can check by eye.")
    basis: str = Field(
        ...,
        description=(
            "How this candidate reached its position: ``deterministic`` (the spec gates alone), "
            "``history`` (promoted because planners have repeatedly tied this exact spec to it), or "
            "``ai_disambiguated`` (promoted by the AI resolver inside an already-gated ambiguous "
            "shortlist). Neither of the latter two can ADMIT a candidate -- they only re-order and "
            "annotate what the deterministic gates already let through -- and neither can set "
            "``auto_fill_part_id``. Left a bare ``str``, not an enum: a client that narrowed it would "
            "stop compiling against a truthful response the day a fourth basis is added."
        ),
    )
    diagnostics: List[SheetMatchDiagnostic] = Field(default_factory=list)


class SheetPartSuggestion(UTCModel):
    """The matcher's advisory answer for one nest row.

    NO DATETIME FIELD MAY BE ADDED TO THIS SCHEMA OR ITS CHILDREN. ``UTCModel``
    carries its ``Z``-suffixing ``json_encoders`` as Pydantic-v2 *model-level*
    config, and these schemas are nested inside ``LaserNestPreviewResponse``, a
    plain ``BaseModel`` -- a datetime here would not reliably serialize with the
    trailing ``Z`` this codebase requires (invariant: store UTC, serve UTC ``Z``,
    display Central). ``SheetPartCandidate.prior_tie_count`` carries the
    "planners have done this before" signal without a timestamp; keep it that way.
    """

    status: str = Field(
        ...,
        description=(
            "``matched`` (one part cleared the deterministic gate and is pre-filled), "
            "``ambiguous`` (a shortlist is offered, nothing pre-filled), or "
            "``unmatched`` (no candidate survived the hard thickness gate)."
        ),
    )
    auto_fill_part_id: Optional[int] = Field(
        None,
        gt=0,
        description=(
            "The one part the wizard pre-fills the sheet picker with, or null. "
            "ASSIGNED ONLY BY THE ``sheet_stock_matcher`` DETERMINISTIC GATE -- score "
            ">= 90, margin over the runner-up >= 8, a stated-and-agreeing alloy, and a "
            "sheet-like part. It is structurally unreachable from the AI resolver, "
            "which runs afterwards, may only re-rank and annotate an ``ambiguous`` "
            "shortlist, and never writes this field. "
            "PRE-FILL IS A PROPOSAL, NOT A DECISION: the tie it seeds drives real "
            "inventory depletion at operation completion into an as-built record that "
            "never auto-reverses, so the planner confirms it on Import. Nothing here "
            "commits a tie."
        ),
    )
    candidates: List[SheetPartCandidate] = Field(
        default_factory=list,
        max_length=5,
        description="Best-first shortlist, capped at MAX_CANDIDATES.",
    )
    diagnostic: Optional[str] = Field(
        None,
        max_length=300,
        description="One sentence explaining a non-``matched`` status, for the row's hint text.",
    )


class LaserNestPreviewRow(BaseModel):
    """One detected nest in a package-preview response.

    Backward-compatible with the existing CNC-program-file preview: every field
    except a sensible name has a default, so a CNC-file row (which carries only
    ``nest_name`` / ``cnc_file_name`` / ``planned_runs`` and the filename-inferred
    ``material`` / ``thickness`` / ``sheet_size``) still validates. The PDF path
    additionally populates ``cnc_number``, ``confidence`` (overall) and
    ``source_file`` (the PDF's relative path within the package, echoed back on
    import as the row key).
    """

    nest_name: str
    cnc_file_name: Optional[str] = None
    cnc_number: Optional[str] = None
    planned_runs: int = Field(
        1,
        description=(
            "Planned sheet runs. NON-OPTIONAL and floored at 1 by "
            "``read_planned_runs``, so a nest whose run count could not be read "
            "and a nest that genuinely runs once are the SAME 1 here. "
            "``field_confidence['planned_runs'] == 'low'`` is the only thing that "
            "separates them -- consumers must read it before treating this as an "
            "extracted value. Every floored value carries that ``low``, "
            "including a count both AI passes agreed on but that was not a number, "
            "and a count above ``MAX_PLANNED_RUNS`` (9,999) is not passed through: "
            "it reads as 1, ``low``, with a row ``warning`` asking for the count by "
            "hand. (The single-PDF ``POST /laser-nests/extract`` response is the one "
            "place that keeps a real null.)"
        ),
    )
    material: Optional[str] = None
    thickness: Optional[str] = None
    sheet_size: Optional[str] = None
    confidence: Optional[str] = None
    # Always populated: every ``ParsedLaserNest.as_dict()`` sets ``source_file``
    # to the nest's relative path (PDF rel path for PDF nests, CNC file rel path
    # for CNC-file nests). It is the frontend's row-matching / React key, so it is
    # a required ``str`` to match the frontend's non-optional typing.
    source_file: str
    # Bare-multi-page-PDF extras; all default None so ZIP/CNC rows validate
    # unchanged. source_pages is the segment's 1-based page list in the original
    # upload (echoed back on import so the server can re-split deterministically);
    # field_confidence is the merged per-field confidence from the two-pass
    # extraction; warning surfaces a degraded/partially-verified extraction;
    # passes is the number of AI reads (1 or 2) behind the row.
    source_pages: Optional[List[int]] = None
    field_confidence: Optional[Dict[str, str]] = None
    warning: Optional[str] = None
    passes: Optional[int] = None
    # The sheet-stock matcher's ADVISORY answer for this row. None on every
    # non-preview construction of this schema (the import response echo builds
    # rows straight from ``ParsedLaserNest.as_dict()``), and None whenever
    # matching was skipped or degraded -- a preview never fails because matching
    # did. Never populated from planner input; it is server-derived, read-only,
    # and ties nothing.
    sheet_suggestion: Optional[SheetPartSuggestion] = None
    # The PDF's parts table, read deterministically from its text layer (never by AI), with the
    # matcher's ADVISORY proposals. None for CNC-file rows, and whenever the read was skipped.
    parts_table: Optional[NestPartsTablePreview] = None


class LaserNestImportRow(BaseModel):
    """One planner-confirmed nest row in the PDF confirm-and-commit import body.

    Validates the raw ``rows`` JSON before anything is persisted, so a negative /
    huge / non-numeric ``planned_runs`` or an over-long string is rejected with a
    clean 400 rather than reaching the DB as a 500 or poisoned data. Field
    constraints mirror ``LaserNestManualCreate`` (the manual single-nest path).

    ``source_file`` is the row key the wizard echoes back from the preview; it is
    resolved (with a path-traversal guard) to the PDF inside the re-sent package.
    """

    source_file: str = Field(..., min_length=1, max_length=1000)
    cnc_number: Optional[str] = Field(None, max_length=100)
    nest_name: Optional[str] = Field(None, max_length=255)
    planned_runs: int = Field(..., ge=1, le=MAX_PLANNED_RUNS, description="Planned sheet runs")
    material: Optional[str] = Field(None, max_length=100)
    thickness: Optional[str] = Field(None, max_length=50)
    sheet_size: Optional[str] = Field(None, max_length=100)
    confidence: Optional[str] = Field(None, max_length=50)
    work_center_id: Optional[int] = Field(
        None,
        gt=0,
        description="Per-nest work-center override: this nest's operation is created on this work center "
        "instead of the package-level laser work center. Must resolve to an active work center.",
    )
    material_part_id: Optional[int] = Field(
        None,
        gt=0,
        description="Per-nest material tie: the stock part (sheet/plate) this nest consumes. Creates an "
        "operation-scoped material allocation on the nest's operation, so the material is deducted when "
        "the nest's operation completes; the work-order completion reconcile is the self-heal. Must "
        "resolve to a non-deleted MATERIAL part in this company: an unknown, cross-tenant or "
        "soft-deleted id is 404, and a part the shop produces (manufactured / assembly) is 422.",
    )
    qty_per_run: Optional[float] = Field(
        None,
        gt=0,
        description="Material consumed per completed run (e.g. sheets per nest run). Defaults to 1.0 when "
        "``material_part_id`` is supplied without it; requires ``material_part_id``.",
    )
    unit_part_id: Optional[int] = Field(
        None,
        gt=0,
        description="The unit (assembly part) whose BOM this nest's parts-table find numbers are read against. "
        "Omitted: the unit whose drawing number prefixes the PDF's Job. Must resolve to a live part in this "
        "company (404).",
    )
    units: Optional[int] = Field(
        None,
        ge=1,
        le=MAX_NEST_PART_UNITS,
        description="The unit count the planner typed for the quantity cross-check. Advisory: recorded on the "
        "audit row only; blank skips the check.",
    )
    parts: Optional[List[LaserNestImportPartDecision]] = Field(
        None,
        max_length=MAX_NEST_PART_ROWS,
        description="The planner's decisions on the PDF's parts table. Omitted: the parts table is not read and "
        "nothing is stored (the pre-PR-6 import). Present (even empty): the server re-reads the table from the "
        "PDF and stores every row -- a decision's part, or else the matcher's proposal. A confirmed row needs a "
        "person signed in to the app (an API token is refused 403).",
    )
    ai_read_token: Optional[str] = Field(
        None,
        min_length=1,
        max_length=TOKEN_MAX_CHARS,
        description="PR 6d: the token from POST /laser-nests/parts/ai-read for this row, when its PDF has no text "
        "layer. Its rows are read from the token (verified against this exact uploaded package and row), go through "
        "the same matcher, and are stored as proposals with match_source 'ai'; a decision may not confirm one "
        "(400). An API token sending one is refused 403.",
    )
    source_pages: Optional[List[int]] = Field(
        None,
        description=(
            "1-based page numbers of this nest's segment in the uploaded bare PDF "
            "(ascending, consecutive). Required for every row of a bare-PDF import; "
            "absent for ZIP-package rows."
        ),
    )

    @field_validator("source_pages")
    @classmethod
    def _validate_source_pages(cls, value: Optional[List[int]]) -> Optional[List[int]]:
        # The server re-splits the re-sent PDF by these page lists with NO AI
        # re-segmentation, so a malformed list must die here as a clean 400: a
        # non-empty, >=1, ascending-consecutive run is the only shape
        # ``split_pdf_segments`` (and its deterministic naming) accepts.
        if value is None:
            return value
        if not value:
            raise ValueError("source_pages must not be empty when provided")
        if any(page < 1 for page in value):
            raise ValueError("source_pages entries must be >= 1")
        if any(later != earlier + 1 for earlier, later in zip(value, value[1:])):
            raise ValueError("source_pages must be ascending and consecutive")
        return value

    @model_validator(mode="after")
    def _validate_material_tie(self) -> "LaserNestImportRow":
        # A per-run quantity with nothing to consume is meaningless -- and silently
        # dropping it would let a planner believe material will deplete when no tie
        # exists at all. Rows are validated before anything is persisted, so this is
        # a clean 400 on the import endpoint.
        if self.qty_per_run is not None and self.material_part_id is None:
            raise ValueError("qty_per_run requires material_part_id")
        return self


class WorkOrderOperationCreate(WorkOrderOperationBase):
    pass


# Routing changes on a released job (owner decision 2026-11-25): every change on a work order
# that is no longer a DRAFT carries the reason a person typed, stored as required audit evidence.
# Same width as ``work_order_operations.skip_reason`` (String(500)).
ROUTING_CHANGE_REASON_MAX_LENGTH = 500


def _clean_reason(value: Optional[str], *, required: bool) -> Optional[str]:
    """Strip a routing-change reason; a blank one is missing (422 when ``required``)."""
    if value is None:
        if required:
            raise ValueError("A reason is required")
        return None
    cleaned = value.strip()
    if not cleaned:
        if required:
            raise ValueError("A reason is required")
        return None
    if len(cleaned) > ROUTING_CHANGE_REASON_MAX_LENGTH:
        raise ValueError(f"The reason must be at most {ROUTING_CHANGE_REASON_MAX_LENGTH} characters")
    return cleaned


class WorkOrderOperationAddRequest(WorkOrderOperationCreate):
    """Body of ``POST /work-orders/{id}/operations`` -- one new routing step.

    ``change_reason`` is REQUIRED once the work order is no longer a DRAFT (the route answers
    422 without it) and is written to the required audit row; on a DRAFT it is optional and
    ignored. Deliberately a subclass rather than a field on ``WorkOrderOperationCreate``: the
    ``POST /work-orders`` create flow builds its operations from that schema and must not grow
    a reason field it never uses.
    """

    change_reason: Optional[str] = Field(
        None,
        max_length=2000,
        description="Why the step is being added. Required (1-500 characters after trimming) when the work "
        "order is not a DRAFT; recorded on the audit row.",
    )

    @field_validator("change_reason")
    @classmethod
    def _strip_change_reason(cls, value: Optional[str]) -> Optional[str]:
        return _clean_reason(value, required=False)


class _RoutingReasonBody(BaseModel):
    reason: str = Field(
        ...,
        max_length=2000,
        description="Why, in the person's own words (1-500 characters after trimming). Recorded on the "
        "required audit row.",
    )

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        cleaned = _clean_reason(value, required=True)
        assert cleaned is not None  # required=True never returns None
        return cleaned


class WorkOrderOperationSkipRequest(_RoutingReasonBody):
    """Body of ``POST /work-orders/operations/{id}/skip``: the operation's current ``version`` + why."""

    version: int = Field(..., ge=0, description="Operation version for optimistic locking")


class WorkOrderOperationUnskipRequest(_RoutingReasonBody):
    """Body of ``POST /work-orders/operations/{id}/unskip``: the operation's current ``version`` + why."""

    version: int = Field(..., ge=0, description="Operation version for optimistic locking")


class WorkOrderOperationSequenceChange(BaseModel):
    id: int = Field(..., gt=0, description="Operation id (must belong to the work order)")
    version: int = Field(..., ge=0, description="Operation version for optimistic locking")
    sequence: int = Field(
        ...,
        ge=10,
        le=990,
        multiple_of=10,
        description="New sequence (10-990, multiples of 10). operation_number is never rewritten.",
    )


class WorkOrderOperationsResequenceRequest(_RoutingReasonBody):
    """Body of ``POST /work-orders/{id}/operations/resequence``: new sequences for not-started steps."""

    operations: List[WorkOrderOperationSequenceChange] = Field(..., min_length=1, max_length=99)

    @model_validator(mode="after")
    def _distinct_operations(self) -> "WorkOrderOperationsResequenceRequest":
        ids = [item.id for item in self.operations]
        if len(ids) != len(set(ids)):
            raise ValueError("Each operation may be listed once")
        return self


class WorkOrderOperationVersionRef(BaseModel):
    id: int = Field(..., gt=0, description="Operation id (must belong to the work order)")
    version: int = Field(..., ge=0, description="Operation version for optimistic locking")


class WorkOrderOperationsMoveWorkCenterRequest(BaseModel):
    """Body of ``POST /work-orders/{id}/operations/move-work-center``: move listed steps to one machine."""

    work_center_id: int = Field(..., gt=0, description="The active work center every listed step moves to")
    operations: List[WorkOrderOperationVersionRef] = Field(..., min_length=1, max_length=99)
    reason: Optional[str] = Field(
        None,
        max_length=2000,
        description="Optional note (up to 500 characters after trimming) recorded on each step's audit row. "
        "A work-center move needs no reason, as on the single-step PUT.",
    )

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: Optional[str]) -> Optional[str]:
        return _clean_reason(value, required=False)

    @model_validator(mode="after")
    def _distinct_operations(self) -> "WorkOrderOperationsMoveWorkCenterRequest":
        ids = [item.id for item in self.operations]
        if len(ids) != len(set(ids)):
            raise ValueError("Each operation may be listed once")
        return self


class WorkOrderCreateOperation(WorkOrderOperationCreate):
    """One operation SUPPLIED on ``POST /work-orders`` (``operations`` non-empty).

    ``routing_operation_id`` links the row to the routing step it was copied from, which
    is what keeps that step's process sheet: the create path snapshots the sheet family's
    released revision onto the new operation exactly as the routed path does. The link is
    matched BY ID, never by sequence or name, and must name an operation on the part's
    released routing (or a BOM component's, with ``component_part_id`` agreeing) -- else
    409 ``ROUTING_OPERATION_UNMATCHED``. Omit it for a step the planner added by hand.
    Not a column: it is read at creation and recorded on the creation audit row only.
    """

    routing_operation_id: Optional[int] = Field(
        None,
        gt=0,
        description="Routing operation this step was copied from (GET /work-orders/preview-operations "
        "routing_operation_id). Keeps the step's process-sheet checks. Omit for a hand-added step.",
    )


class WorkOrderOperationUpdate(BaseModel):
    version: int = Field(..., ge=0, description="Version for optimistic locking")
    work_center_id: Optional[int] = Field(
        None,
        gt=0,
        description="Move the operation to another work center (planner reassignment; e.g. re-dispatching a "
        "laser nest to a different laser). Must be an active work center; refused while the operation is in "
        "progress or has an open time session.",
    )
    name: Optional[str] = Field(None, min_length=2, max_length=255)
    description: Optional[DescriptionLong] = None
    setup_instructions: Optional[str] = Field(None, max_length=5000)
    run_instructions: Optional[str] = Field(None, max_length=5000)
    setup_time_hours: Optional[Decimal] = Field(None, ge=Decimal("0"))
    run_time_hours: Optional[Decimal] = Field(None, ge=Decimal("0"))
    run_time_per_piece: Optional[Decimal] = Field(None, ge=Decimal("0"))
    status: Optional[OperationStatus] = None
    quantity_complete: Optional[Decimal] = Field(None, ge=Decimal("0"))
    quantity_scrapped: Optional[Decimal] = Field(None, ge=Decimal("0"))
    # max_length matches the WorkOrderOperation.scrap_reason String(255) column (migration 055).
    scrap_reason: Optional[str] = Field(
        None,
        max_length=255,
        description="Reason for scrapped parts; required when quantity_scrapped > 0, ignored otherwise.",
    )
    requires_inspection: Optional[bool] = None
    inspection_type: Optional[str] = Field(None, max_length=100)
    change_reason: Optional[str] = Field(
        None,
        max_length=2000,
        description="Why the step's content is changing. Required (1-500 characters after trimming) when the "
        "work order is not a DRAFT and name, description, instructions, time standards or inspection change; "
        "recorded on the required audit row. A work-center move alone needs none.",
    )

    @field_validator("change_reason")
    @classmethod
    def _strip_change_reason(cls, value: Optional[str]) -> Optional[str]:
        return _clean_reason(value, required=False)

    # ``inspection_complete`` is deliberately NOT a field: the audited sign-off
    # ``POST /shop-floor/operations/{id}/inspection`` is its only writer (who signed and when lives
    # in that verb's required audit row). A body that still sends it is refused below rather than
    # silently ignored, so a caller that thinks it signed an inspection is told it did not.

    @model_validator(mode="before")
    @classmethod
    def _refuse_inspection_complete(cls, data: Any) -> Any:
        if isinstance(data, dict) and "inspection_complete" in data:
            raise ValueError(INSPECTION_COMPLETE_NOT_UPDATABLE)
        return data

    @model_validator(mode="after")
    def _require_scrap_reason(self) -> "WorkOrderOperationUpdate":
        # AS9100D defect-traceability invariant (compliance, not cosmetics): any scrapped
        # quantity MUST carry a reason. Enforced at the data boundary -- not just in the
        # office/admin UIs -- so a scripted/API client can't record reasonless scrap.
        # A blank/whitespace-only reason is treated as missing. Raised as a Pydantic
        # ValueError -> FastAPI returns 422. quantity_scrapped is Optional on this partial
        # update, so the ``is not None`` guard means an update that doesn't touch scrap is
        # never forced to supply a reason. scrap == 0 with no reason stays valid; negatives
        # are already rejected by the field's ge=0 constraint.
        if (
            self.quantity_scrapped is not None
            and self.quantity_scrapped > 0
            and not (self.scrap_reason and self.scrap_reason.strip())
        ):
            raise ValueError("scrap_reason is required when quantity_scrapped is greater than 0")
        return self


class OperationHoldBlockerInfo(UTCModel):
    """The still-open blocker explaining a hold, nested inside :class:`OperationHoldInfo`.

    Field-for-field the shape the kiosk queue already sends (``shop_floor._hold_blocker_payload``),
    so the frontend reuses its existing ``OperationHoldBlocker`` type verbatim rather than growing a
    second, office-only hold type that would drift from the floor's.

    Only ever the NEWEST still-OPEN/ACKNOWLEDGED blocker -- resolved and dismissed ones are excluded
    by ``operation_hold_view.OPEN_BLOCKER_STATUSES``, because the resolve/dismiss flow is what
    auto-resumes an operation, so a closed blocker on a still-held operation is stale narrative
    rather than the current reason.

    FREE TEXT RIDES THIS RESPONSE, deliberately. ``shop_floor._hold_blocker_payload`` WITHHOLDS
    ``title``/``note`` (keys absent, not blanked) from a crew-station principal -- an unattended,
    PIN-unlocked tablet with no operator identity and no idle logout, the audience the wallboard
    already withholds NCR titles from. This schema is served only by the work-order endpoints, whose
    every caller is an authenticated, identified office session behind ``get_current_user`` -- the
    same audience the single-operator kiosk and the desktop already get the full block on. So the
    station gate is NOT copied here: withholding the reason on the one screen built to act on it
    would leave the reported bug (an owner who could not find out why a nest was held) unfixed.

    ``has_note`` is therefore deliberately ABSENT rather than always-true: it exists on the kiosk
    payload as a stand-in for text that was withheld, and nothing is withheld here. Read ``note``
    and ``title`` directly; ``free_text_withheld`` is stated as ``False`` so a client sharing render
    code with the kiosk takes the right branch instead of inferring the policy from a missing key.
    """

    id: int
    # WorkOrderBlockerCategory / WorkOrderBlockerSeverity / WorkOrderBlockerStatus values. Typed as
    # plain strings, exactly as the kiosk payload sends them -- these are display facts, and a
    # renderer must not 500 a work-order read because a new category value was added.
    category: Optional[str] = None
    severity: Optional[str] = None
    status: Optional[str] = None
    title: Optional[str] = None
    note: Optional[str] = None
    # Constant on this response (see the class docstring); present so the shared client-side
    # renderer does not have to treat a missing key as "unknown policy".
    free_text_withheld: bool = False
    reported_at: Optional[datetime] = None
    reported_by_user_id: Optional[int] = None
    reported_by_name: Optional[str] = None

    @field_serializer("reported_at", when_used="json")
    def serialize_utc_datetime(self, value: Optional[datetime]) -> Optional[str]:
        return to_utc_iso(value)


class OperationHoldInfo(UTCModel):
    """WHY an operation is on hold, WHO placed it and WHEN. Populated only when ON_HOLD.

    Assembled by ``services/operation_hold_view.hold_contexts_for_operations`` -- the same batched,
    PURE-READ view the kiosk queue uses, so the office page and the floor cannot tell two different
    stories about one hold.

    EVERY FIELD IS NULLABLE, and ``blocker is None`` is the case this exists for. There is no
    ``held_by``/``held_at`` column on ``work_order_operations``; provenance is reconstructed from
    whichever record the hold path wrote. Nest holds retain their optional reason in an
    ``operation_hold`` event without creating a blocker. Explicit blockers remain separate.
    So the reason and the attribution are INDEPENDENT: never gate one on the other, or the mis-tap
    renders as both anonymous and reasonless. All-null ("held by unknown, reason not recorded") is a
    real state a hold placed before either record existed produces, not an error.
    """

    held_at: Optional[datetime] = None
    held_by_user_id: Optional[int] = None
    # Public-screen-safe display form ("Dana R."), from wallboard_service.operator_display_name.
    held_by_name: Optional[str] = None
    blocker: Optional[OperationHoldBlockerInfo] = None
    category: Optional[str] = None
    severity: Optional[str] = None
    note: Optional[str] = None
    has_note: bool = False
    free_text_withheld: bool = False

    @field_serializer("held_at", when_used="json")
    def serialize_utc_datetime(self, value: Optional[datetime]) -> Optional[str]:
        return to_utc_iso(value)


class WorkOrderOperationResponse(WorkOrderOperationBase):
    id: int
    version: Optional[int] = 0
    work_order_id: int
    description: Optional[str] = None  # Override to allow empty strings
    status: OperationStatus
    quantity_complete: MoneySmall
    quantity_scrapped: MoneySmall
    actual_setup_hours: MoneySmall
    actual_run_hours: Money
    estimated_hours: Optional[float] = None
    actual_hours: Optional[float] = None
    work_center_name: Optional[str] = None
    scheduled_start: Optional[datetime]
    scheduled_end: Optional[datetime]
    actual_start: Optional[datetime]
    actual_end: Optional[datetime]
    inspection_complete: bool
    created_at: datetime
    updated_at: datetime

    # Component tracking for assembly WOs
    component_part_id: Optional[int] = None
    component_part_number: Optional[str] = None
    component_part_name: Optional[str] = None
    component_quantity: Optional[float] = None
    operation_group: Optional[str] = None
    started_by: Optional[int] = None
    completed_by: Optional[int] = None
    # Routing change on a released job (migration 135): set together when the step was skipped,
    # null otherwise. ``status`` is then ``skipped``.
    skipped_at: Optional[datetime] = None
    skipped_by: Optional[int] = None
    # Display form of ``skipped_by`` ("Dana R."), resolved on the work-order read
    # (``work_orders._enrich_work_order_operations``); null when not skipped or not resolvable
    # in the active company.
    skipped_by_name: Optional[str] = None
    skip_reason: Optional[str] = None
    laser_nest: Optional[LaserNestOperationInfo] = None
    cancelled_nest_id: Optional[int] = None

    # Owner ruling 1 (short count at completion). ``quantity_short_declared`` is the column
    # an explicit close writes (received - good, when it closed short covered by scrap; null
    # otherwise). The other three are NOT ORM columns: injected in memory by
    # ``work_orders._enrich_work_order_operations`` from ``stage_accounting`` -- target units
    # that never reached this operation (an upstream close declared them short), the most
    # good the server accepts here, and received units still neither good nor scrapped.
    # ``quantity_ordered`` keeps meaning the target; received = target - upstream short.
    quantity_short_declared: Optional[float] = None
    upstream_quantity_short: Optional[float] = None
    quantity_good_ceiling: Optional[float] = None
    quantity_unaccounted: Optional[float] = None
    # Also injected by ``_enrich_work_order_operations``: on a PARALLEL work order, units an
    # earlier whole-order operation declared short (NOT credited -- the client warns not to
    # scrap them again); whether the operation has ANY TimeEntry; and its evidence-floored
    # good. The office modal requires ``quantity_override_reason`` exactly when the server
    # does: good above ``quantity_recorded_good`` on an operation ``has_labor_evidence``.
    upstream_short_uncredited: Optional[float] = None
    has_labor_evidence: Optional[bool] = None
    quantity_recorded_good: Optional[float] = None

    # P1.4 -- where ``actual_setup_hours`` / ``actual_run_hours`` come from, derived at READ
    # time by ``_enrich_work_order_operations`` from the same batched TimeEntry read (never
    # stored; null outside that enrichment). ``time_entries``: closed TimeEntries measured
    # them (server wall clock, clock-out minus clock-in); ``manual``: stored hours with no
    # TimeEntry hours behind them (no API writes them today -- legacy / out-of-band data);
    # ``none``: nothing recorded. ``standard`` is reserved and never emitted: routing
    # standards are never copied into actual hours. ``recorded_*`` are the measured sums of
    # CLOSED entries split as clock-out credits them (SETUP -> setup, every other type ->
    # run); they can EXCEED the stored actuals, because an operation hold and, with
    # LABOR_COST_ROLLUP_ENABLED off, a completion's auto clock-out close entries without
    # crediting the operation. ``hours_include_backfill``: some of those closed entries are
    # paper back-entries or imports, whose duration is the keying session, not the labor.
    hours_source: Optional[Literal["time_entries", "manual", "standard", "none"]] = None
    recorded_setup_hours: Optional[float] = None
    recorded_run_hours: Optional[float] = None
    hours_include_backfill: Optional[bool] = None
    # Labor AI (migration 137): ``learned`` = the estimate was filled from learned history (and
    # may be refreshed nightly); ``manual`` = a person changed it after that. NULL: never
    # touched by Labor AI. ``estimate_basis``: the standard's label and job count. Read-only:
    # in no request schema.
    estimate_source: Optional[Literal["learned", "manual"]] = None
    estimate_basis: Optional[str] = None

    # WHY this operation is held, WHO held it and WHEN -- so the Work Order page can disclose the
    # reason BEFORE anyone clicks Clear Hold. NOT an ORM column: injected as an in-memory attr by
    # ``work_orders._enrich_work_order_operations`` (like ``work_center_name`` above), and only for
    # an ON_HOLD operation -- every other row is None, and a work order with no held operation
    # costs no query at all.
    hold_context: Optional[OperationHoldInfo] = None

    @field_serializer(
        "setup_time_hours",
        "run_time_hours",
        "run_time_per_piece",
        "quantity_complete",
        "quantity_scrapped",
        "actual_setup_hours",
        "actual_run_hours",
        when_used="json",
    )
    def serialize_decimal_number(self, value: Optional[Decimal]) -> Optional[float]:
        return _serialize_decimal_as_number(value)

    @field_serializer(
        "scheduled_start",
        "scheduled_end",
        "actual_start",
        "actual_end",
        "skipped_at",
        "created_at",
        "updated_at",
        when_used="json",
    )
    def serialize_utc_datetime(self, value: Optional[datetime]) -> Optional[str]:
        return to_utc_iso(value)

    class Config:
        from_attributes = True


class WorkOrderRoutingChangeResponse(UTCModel):
    """Result of skip / unskip: the changed operation plus what the route did around it.

    ``promoted_operation_ids`` went PENDING -> READY (successors a skip unblocked, or the restored
    step itself); ``demoted_operation_ids`` went READY -> PENDING (un-worked steps a restored step
    now blocks). ``work_order_status`` is read after the change -- skipping the last open step of
    a job whose other steps are complete completes the work order through the same reconcile a
    read runs.
    """

    operation: WorkOrderOperationResponse
    promoted_operation_ids: List[int] = Field(default_factory=list)
    demoted_operation_ids: List[int] = Field(default_factory=list)
    work_order_status: WorkOrderStatus


class WorkOrderResequenceResponse(UTCModel):
    """Result of ``POST /work-orders/{id}/operations/resequence``: every operation, by sequence."""

    operations: List[WorkOrderOperationResponse]
    changed_operation_ids: List[int] = Field(default_factory=list)
    promoted_operation_ids: List[int] = Field(default_factory=list)
    demoted_operation_ids: List[int] = Field(default_factory=list)


class WorkOrderOperationsMoveWorkCenterResponse(UTCModel):
    """Result of ``POST /work-orders/{id}/operations/move-work-center``: every operation, by sequence."""

    operations: List[WorkOrderOperationResponse]
    moved_operation_ids: List[int] = Field(default_factory=list)
    unchanged_operation_ids: List[int] = Field(
        default_factory=list, description="Listed steps that were already at the target work center"
    )


class WorkOrderBase(UTCModel):
    part_id: int = Field(..., gt=0, description="Part ID")
    parent_work_order_id: Optional[int] = Field(None, gt=0)
    work_order_type: str = Field(default="production", max_length=50)
    quantity_ordered: MoneySmall = Field(..., gt=Decimal("0"), description="Quantity ordered")
    priority: int = Field(default=5, ge=1, le=10, description="Priority (1=highest, 10=lowest)")
    due_date: Optional[date] = Field(None, description="Due date")
    customer_name: Optional[str] = Field(None, max_length=255)
    customer_po: Optional[str] = Field(None, max_length=50, description="Customer PO number")
    # Build identity for a one-unit-per-work-order job (weld assemblies). Optional
    # everywhere and rendered only when set, so a work order without one looks exactly
    # as it did before migration 083. NOT related to ``serial_numbers`` below, which is
    # the per-unit LIST that switches a work order into per-serial step capture.
    #
    # ``UnitNumber`` (core.validation) carries the String(50) cap AND the trim-to-NULL
    # rule, so a blank never reaches the column. ``WorkOrderResponse`` inherits this
    # base, which means a LEGACY row that already holds ``""`` also serialises as null
    # -- the same normalisation the wallboard's ``wo.unit_number or None`` was written
    # to do by hand.
    unit_number: Optional[UnitNumber] = Field(None, description="Unit # this work order builds")
    notes: Optional[str] = Field(None, max_length=2000)
    special_instructions: Optional[str] = Field(None, max_length=2000)
    # 081. Defaults TRUE here, which is the CREATE-side default: a new work order is a
    # sequenced routing unless the caller says otherwise. This deliberately DISAGREES
    # with the column server_default (false) -- that one exists only to backfill rows
    # predating the column with the non-sequenced (now fully parallel) behavior.
    sequential_operations: bool = Field(
        default=True,
        description="True = a sequenced ROUTING: an operation becomes READY only once every lower-sequence "
        "operation is COMPLETE (or skipped). False = FULLY PARALLEL: every operation is startable in any order, "
        "on any work center, and they go READY together; no lower-sequence operation ever blocks, a held one "
        "included (hold the work order to stop the whole job). Ignored on laser_cutting work orders, which are "
        "always pools.",
    )


class WorkOrderCreate(WorkOrderBase):
    operations: List[WorkOrderCreateOperation] = Field(default_factory=list)
    # PR 4 (process sheets): per-unit serial numbers for a serialized work order.
    # Stored to the existing JSON-in-Text ``WorkOrder.serial_numbers`` column; the
    # shop-floor capture endpoints then key step records per serial end-to-end.
    serial_numbers: Optional[List[str]] = Field(
        None,
        description="Serial numbers for a serialized work order — unique, non-empty, exactly one per unit "
        "(count must equal quantity_ordered). Omit for non-serialized work.",
    )

    @field_validator("work_order_type")
    @classmethod
    def validate_work_order_type(cls, value: str) -> str:
        """CREATE-side vocabulary gate (audit follow-up on B3).

        The column is a free string and ``create_work_order`` persists it verbatim, so
        without this an API client could mint a WO of an arbitrary type -- worst of
        all ``laser_cutting``: the FG-receipt and BOM-backflush skips key on exactly
        that value (``is_laser_dispatch_work_order``), so a hand-created
        'laser_cutting' WO with a real part and routed operations would silently lose
        its finished-goods receipt and backflush at completion. Nest-dispatch WOs are
        minted ONLY internally (``_ensure_laser_child_work_order`` and the nest import
        paths construct the ORM model directly, never this schema), so refusing the
        value here closes the API surface without touching the internal flow.
        Deliberately on WorkOrderCreate, not WorkOrderBase: WorkOrderResponse inherits
        the base and must keep serializing existing laser WOs.
        """
        try:
            wo_type = WorkOrderType(value)
        except ValueError:
            allowed = ", ".join(sorted(t.value for t in WorkOrderType))
            raise ValueError(f"work_order_type must be one of: {allowed}") from None
        if wo_type is WorkOrderType.LASER_CUTTING:
            raise ValueError(
                "work_order_type 'laser_cutting' cannot be set on create: laser nest-dispatch work orders "
                "are created only by the nest package import (POST /work-orders/laser-nest-packages/...)"
            )
        if wo_type is WorkOrderType.BATCH_POOL:
            raise ValueError(
                "work_order_type 'batch_pool' cannot be set on create: batch-pool work orders "
                "are created only by POST /work-orders/batch-release"
            )
        return value

    @model_validator(mode="after")
    def validate_dates(self) -> "WorkOrderCreate":
        """Validate date relationships on input"""
        today = date.today()

        if self.due_date and self.due_date < today:
            raise ValueError("Due date cannot be in the past")

        return self

    @model_validator(mode="after")
    def validate_serial_numbers(self) -> "WorkOrderCreate":
        """Serialized WO invariants: trimmed, non-empty, unique, count == quantity_ordered."""
        if self.serial_numbers is None:
            return self
        cleaned = [s.strip() if isinstance(s, str) else s for s in self.serial_numbers]
        if any(not s for s in cleaned):
            raise ValueError("serial_numbers entries must be non-empty strings")
        if any(len(s) > 100 for s in cleaned):
            raise ValueError("serial_numbers entries must be 100 characters or fewer")
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("serial_numbers must be unique")
        if Decimal(len(cleaned)) != self.quantity_ordered:
            raise ValueError(
                f"serial_numbers count ({len(cleaned)}) must equal quantity_ordered ({self.quantity_ordered})"
            )
        self.serial_numbers = cleaned
        return self


class WorkOrderUpdate(BaseModel):
    version: int = Field(
        ...,
        ge=0,
        description=(
            "Optimistic-lock version: must equal the work order's current version "
            "(from any work-order response) or the update is rejected with 409."
        ),
    )
    quantity_ordered: Optional[Decimal] = Field(None, gt=Decimal("0"))
    priority: Optional[int] = Field(None, ge=1, le=10)
    status: Optional[WorkOrderStatus] = None
    # 081. Optional, so an update that never mentions sequencing never changes it.
    # Flipping False -> True also DEMOTES un-started READY operations the parallel rule
    # had promoted (see work_orders.update_work_order), through the one demotion core
    # (work_order_state_service.demote_ready_operations, whose other callers are a
    # work-order resume landing DRAFT, this same update moving a job to DRAFT, and the
    # office reduce-production reopen), and it is audited per operation.
    sequential_operations: Optional[bool] = Field(
        default=None,
        description="True = a sequenced ROUTING: an operation becomes READY only once every lower-sequence "
        "operation is COMPLETE (or skipped). False = FULLY PARALLEL: every operation is startable in any order, "
        "on any work center, and they go READY together; no lower-sequence operation ever blocks, a held one "
        "included (hold the work order to stop the whole job). Ignored on laser_cutting work orders, which are "
        "always pools.",
    )
    due_date: Optional[date] = None
    customer_name: Optional[str] = Field(None, max_length=255)
    customer_po: Optional[str] = Field(None, max_length=50)
    # Trim-to-NULL via ``UnitNumber``, and this is the site the rule was written for:
    # ``update_work_order`` applies the body through a blind ``setattr`` loop over
    # ``model_dump(exclude_unset=True)``, so clearing the field in the UI -- which sends
    # ``""``, not ``null`` -- used to persist an empty string. ``""`` is still an
    # explicitly-set key, so it still reaches the loop and still CLEARS the column; the
    # only difference is that it now writes NULL, which is what every reader expects.
    unit_number: Optional[UnitNumber] = None
    notes: Optional[str] = Field(None, max_length=2000)
    special_instructions: Optional[str] = Field(None, max_length=2000)
    quantity_complete: Optional[Decimal] = Field(None, ge=Decimal("0"))
    quantity_scrapped: Optional[Decimal] = Field(None, ge=Decimal("0"))
    # max_length matches the WorkOrder.scrap_reason String(255) column (migration 055).
    scrap_reason: Optional[str] = Field(
        None,
        max_length=255,
        description="Reason for scrapped parts; required when quantity_scrapped > 0, ignored otherwise.",
    )

    @model_validator(mode="after")
    def _require_scrap_reason(self) -> "WorkOrderUpdate":
        # AS9100D defect-traceability invariant (compliance, not cosmetics): any scrapped
        # quantity MUST carry a reason. Enforced at the data boundary -- not just in the
        # office/admin UIs -- so a scripted/API client can't record reasonless scrap.
        # A blank/whitespace-only reason is treated as missing. Raised as a Pydantic
        # ValueError -> FastAPI returns 422. quantity_scrapped is Optional on this partial
        # update, so the ``is not None`` guard means an update that doesn't touch scrap is
        # never forced to supply a reason. scrap == 0 with no reason stays valid; negatives
        # are already rejected by the field's ge=0 constraint.
        if (
            self.quantity_scrapped is not None
            and self.quantity_scrapped > 0
            and not (self.scrap_reason and self.scrap_reason.strip())
        ):
            raise ValueError("scrap_reason is required when quantity_scrapped is greater than 0")
        return self


class WorkOrderDuplicateRequest(BaseModel):
    """Body for ``POST /work-orders/{id}/duplicate``.

    Only two things about a duplicate are the caller's to decide: how many, and by
    when. Everything else is copied from the source work order (see
    ``services/work_order_duplicate_service``) — which is the whole point, since the
    motivating case is re-running a 40-nest laser package without re-confirming it.

    The response is a ``WorkOrderDuplicateResponse`` ENVELOPE — the new work order under
    ``work_order`` (the same shape ``GET /work-orders/{id}`` returns, so the client can
    navigate straight to it) plus the things the copy had to leave behind. Read that
    schema's docstring before treating the envelope as a formality.

    ``due_date`` deliberately carries NO "not in the past" validator, unlike
    ``WorkOrderCreate``. That rule is planning hygiene for a job being planned; a
    duplicate is most often raised to re-run something that is ALREADY late, and
    refusing yesterday's date there would block the case the endpoint exists for.
    """

    quantity_ordered: MoneySmall = Field(
        ...,
        gt=Decimal("0"),
        description="Quantity ordered on the NEW work order. Not copied from the source — a duplicate is "
        "usually a re-run at a different quantity. Note that for a laser nest work order this does NOT "
        "rescale the copied nests: each nest keeps its own planned_runs, and the stored quantity is "
        "DERIVED from the sum of those runs, so it may differ from the value sent here. Read it back "
        "from the response rather than assuming this value was stored.",
    )
    due_date: Optional[date] = Field(
        None,
        description="Due date for the new work order. Null leaves it unset. The source's due date is never "
        "carried, and neither is its must_ship_by promise date.",
    )


class WorkOrderJobCostActuals(UTCModel):
    """A work order's ``JobCost`` actuals by element (P1.3), on the single-work-order read.

    Read tenant-scoped from ``job_costs`` -- never through ``WorkOrder.job_cost``, which is
    an unscoped backref LIST, and which is why this block is not called ``job_cost``. The
    figures are the JobCost's own denormalized totals of its cost entries: labor is rebuilt
    from closed TimeEntries at the work-center rate (``/job-costs/{id}/calculate``, or the
    completion sync when LABOR_COST_ROLLUP_ENABLED is on); material, burden and subcontract
    come only from manually added entries. Nothing posts inventory issues into a JobCost --
    see ``WorkOrderResponse.issued_material_cost`` for the ledger figure. Plain floats, not
    ``Money``: a manual entry may be negative.
    """

    job_cost_id: int
    status: str = Field(description="in_progress | completed | reviewed")
    actual_material_cost: float
    actual_labor_cost: float
    actual_burden_cost: float = Field(description="JobCost.actual_overhead_cost: OVERHEAD plus OTHER entries.")
    actual_subcontract_cost: float = Field(description="SUBCONTRACT (outside processing) entries.")
    actual_total_cost: float
    updated_at: Optional[datetime] = None


class WorkOrderBatchMemberStatus(UTCModel):
    """One other member of this work order's batch group, as the floor reads it."""

    work_order_id: int
    work_order_number: str
    member_role: Literal["batch_child", "unit"]
    release_group: Optional[str] = None
    status: str
    unit_number: Optional[str] = None
    operation_count: int = 0
    operations_complete: int = 0
    operation_progress_percent: float = 0.0


class WorkOrderBatchStatus(UTCModel):
    """Live sibling status for a batch-release member. ``members`` excludes this job."""

    batch_id: int
    member_role: Literal["batch_child", "unit"]
    release_group: Optional[str] = None
    members: List[WorkOrderBatchMemberStatus] = Field(default_factory=list)


class WorkOrderResponse(WorkOrderBase):
    id: int
    # READ-side relaxation: standalone laser-cutting nest WOs carry no part, so
    # part_id may be NULL on responses. WorkOrderCreate keeps the base's required
    # part_id -- part-less WOs are born only via the standalone nest import.
    part_id: Optional[int] = Field(None, description="Part ID (None for standalone laser-cutting work orders)")
    part_number: Optional[str] = None
    part_name: Optional[str] = None
    # Distinct assemblies / units this job's live nests are cutting for. [] when none linked.
    nest_units: List[NestUnitInfo] = Field(default_factory=list)
    version: Optional[int] = Field(
        0,
        description="Optimistic-lock version counter; echo this value back in PUT /work-orders/{id}.",
    )
    work_order_number: str
    status: WorkOrderStatus
    quantity_complete: MoneySmall
    quantity_scrapped: MoneySmall
    scheduled_start: Optional[datetime]
    scheduled_end: Optional[datetime]
    actual_start: Optional[datetime]
    actual_end: Optional[datetime]
    estimated_hours: Money
    actual_hours: Money
    estimated_cost: Money
    actual_cost: Money
    operation_count: int = 0
    operations_complete: int = 0
    operation_progress_percent: float = 0.0
    # Owner ruling 1, computed (not columns) by ``work_orders._enrich_work_order_operations``
    # from the SAME bounds ``POST /work-orders/{id}/complete`` enforces: the most the floor's
    # recorded good supports (above it a force-complete needs quantity_override_reason) and
    # the units the floor already accounted as lost (a shortfall must be covered by
    # max(this, work-order scrap)).
    quantity_deliverable: Optional[float] = None
    quantity_accounted_loss: Optional[float] = None
    # P1.3, set ONLY by the single-work-order reads (``GET /work-orders/{id}`` and
    # ``/by-number/{n}``); null on every other route. ``job_cost_actuals`` is null when the
    # work order has no JobCost -- nothing creates one automatically. ``issued_material_cost``
    # is a DIFFERENT basis: net ISSUE minus RETURN cost from the inventory ledger (the
    # material leg of ``actual_cost``), present whether or not a JobCost exists.
    job_cost_actuals: Optional[WorkOrderJobCostActuals] = None
    issued_material_cost: Optional[float] = None
    # Unit Change Log PR 5b, set ONLY by the single-work-order reads (by id, by number): the
    # unverified engineering changes that flag this job, once each (label + title, never the
    # description). Null on every other route -- null means "not computed", [] means "none".
    engineering_changes: Optional[List[PartChangeFloorFlag]] = None
    # Slice 4: set ONLY by the single-work-order reads (by id, by number). Null on
    # every other route and when this job is not a ``work_order_batch_members`` row.
    # ``members`` are the OTHER jobs in the group, with progress from
    # ``work_order_operation_progress``. ``parent_work_order_id`` is not consulted.
    batch: Optional[WorkOrderBatchStatus] = None
    created_at: datetime
    updated_at: datetime
    operations: List[WorkOrderOperationResponse] = Field(default_factory=list)
    # PR 4: serials on a serialized WO (parsed from the JSON-in-Text column; None
    # for non-serialized work). Read-only — set at creation via WorkOrderCreate.
    serial_numbers: Optional[List[str]] = None

    @field_validator("serial_numbers", mode="before")
    @classmethod
    def _parse_serial_numbers_json(cls, value):
        """ORM hands the raw JSON Text column through; parse it defensively."""
        if value is None or isinstance(value, list):
            return value
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            return None
        return parsed if isinstance(parsed, list) else None

    @field_serializer(
        "quantity_ordered",
        "quantity_complete",
        "quantity_scrapped",
        "estimated_hours",
        "actual_hours",
        "estimated_cost",
        "actual_cost",
        when_used="json",
    )
    def serialize_decimal_number(self, value: Optional[Decimal]) -> Optional[float]:
        return _serialize_decimal_as_number(value)

    @field_serializer(
        "scheduled_start",
        "scheduled_end",
        "actual_start",
        "actual_end",
        "created_at",
        "updated_at",
        when_used="json",
    )
    def serialize_utc_datetime(self, value: Optional[datetime]) -> Optional[str]:
        return to_utc_iso(value)

    class Config:
        from_attributes = True


class WorkOrderDuplicateSkippedOperation(UTCModel):
    """One source operation the duplicate deliberately did not copy.

    Built by ``services/work_order_duplicate_service`` AS THIS MODEL, inside the copy's
    transaction — not as a hand-rolled dict validated after the commit. A mistyped key is
    then a ``ValidationError`` that rolls the whole duplicate back, rather than a 500 on a
    work order that already exists, which is precisely the "the planner never sees the
    skip" outcome this envelope exists to prevent.

    ``extra="forbid"`` is what extends that guarantee to the OPTIONAL fields. A misspelled
    required field already fails as "field required"; without ``forbid``, a misspelled
    ``operation_number`` would be silently dropped and the entry would reach the planner
    naming nothing. Safe on a response model — this is only ever constructed server-side
    from keywords, never validated from client input.
    """

    model_config = ConfigDict(extra="forbid")

    source_operation_id: int = Field(..., description="Id of the operation on the SOURCE work order.")
    operation_number: Optional[str] = Field(None, description="The source operation's number, for display.")
    sequence: Optional[int] = Field(None, description="The source operation's sequence, for display.")
    reason: str = Field(
        ...,
        description="Machine-readable reason. Currently only 'laser_nest_deleted' — the operation's laser "
        "nest was soft-deleted, so copying it would put a nest task with no nest on the kiosk queue.",
    )


class WorkOrderDuplicateSkippedAllocation(UTCModel):
    """One source material tie the duplicate deliberately did not copy.

    Built by ``services/work_order_duplicate_service`` as this model, and sealed with
    ``extra="forbid"``, for the same reasons ``WorkOrderDuplicateSkippedOperation`` is.
    """

    model_config = ConfigDict(extra="forbid")

    source_allocation_id: int = Field(..., description="Id of the allocation row on the SOURCE work order.")
    part_id: int = Field(
        ...,
        description="The tied part, so the client can name it. Never null — "
        "``work_order_material_allocations.part_id`` is NOT NULL.",
    )
    source_work_order_operation_id: Optional[int] = Field(
        None,
        description="The source operation the tie was scoped to, or null for a work-order-scoped tie. Joins "
        "to skipped_operations when an operation skip is what caused this one.",
    )
    reason: str = Field(
        ...,
        description="Machine-readable reason. Three values are producible: 'part_not_available' (the tied part "
        "has been deleted), 'part_not_tieable' (the tied part is one the shop PRODUCES — a manufactured part "
        "or an assembly — which both live tie-write doors refuse 422; reachable only from a LEGACY tie created "
        "before that gate) and 'operation_not_copied' (its operation was skipped). A fourth, "
        "'nest_runs_unavailable', is kept server-side as DEFENCE and is not currently reachable — a "
        "nest-backed operation with no live nest is skipped first, so its tie reports 'operation_not_copied'. "
        "Treat the set as open and tolerate an unknown reason rather than switching on it exhaustively.",
    )


class WorkOrderDuplicateNestPartChange(UTCModel):
    """One captured nest parts-table link that did not carry as it was (PR 6, migration 143).

    Owner decision Q3: a confirmed link carries confirmed only when the nest's PDF is unchanged
    and its find number still resolves to the same component on the unit's live BOM. Anything
    else lands for a person to look at again, and is listed here and on the audit row.
    """

    model_config = ConfigDict(extra="forbid")

    source_nest_id: int = Field(..., description="The captured nest (its id on the source work order).")
    nest_label: str = Field(..., description="The nest's CNC number, or its name.")
    row_index: int = Field(..., description="The row in the nest PDF's parts table (1-based).")
    find_number: Optional[str] = None
    part_id: Optional[int] = Field(None, description="The part the captured link named.")
    status: str = Field(..., description="What the row landed as on the new nest: 'proposed' or 'unmatched'.")
    reason: str = Field(
        ...,
        description="Machine-readable reason: 'pdf_changed', 'bom_changed', 'unit_not_available', "
        "'part_not_available', 'api_token' (a standing API token built the work order; only a person "
        "confirms) or 'pdf_not_visible' (the builder may not open the nest's PDF, so cannot be its "
        "recorded confirmer). Treat the set as open.",
    )


class WorkOrderDuplicateResponse(UTCModel):
    """Response for ``POST /work-orders/{id}/duplicate``: the new work order AND what it lost.

    The envelope exists because the two skip lists are SAFETY information, not telemetry,
    and ``WorkOrderResponse`` has nowhere to put them. The failing scenario is specific:
    the source's sheet part was soft-deleted since the source ran, so the material tie is
    skipped; the planner sees only "created as a draft", releases the laser work order
    believing it carries its material demand, no shortage shows, the nests run, and stock
    is never deducted. A skip that reaches only the audit chain is a skip nobody reads
    until the inventory count disagrees.

    Both lists are normally EMPTY, which is the "clean copy" signal — clients should say
    something when either is non-empty and stay quiet when both are. Neither list is an
    error: the work order was created and is a valid draft. Conditions the duplicate
    refuses outright (a retired produced part, a process-sheet family with no released
    revision) fail the whole call with a 409 instead and produce no response body.
    """

    work_order: WorkOrderResponse = Field(
        ...,
        description="The new DRAFT work order, in the same shape GET /work-orders/{id} returns.",
    )
    skipped_operations: List[WorkOrderDuplicateSkippedOperation] = Field(
        default_factory=list,
        description="Source operations not copied. Empty on a clean duplicate.",
    )
    skipped_material_allocations: List[WorkOrderDuplicateSkippedAllocation] = Field(
        default_factory=list,
        description="Source material ties not copied — the planner must re-tie these by hand or the job "
        "will run without the material demand the source had. Empty on a clean duplicate.",
    )
    bom_revision_warning: Optional[str] = Field(
        None,
        description="Set when the new work order kept a BOM revision that is no longer the part's active BOM "
        "(it builds what the source built). Null when it builds from the active BOM.",
    )
    nest_part_changes: List[WorkOrderDuplicateNestPartChange] = Field(
        default_factory=list,
        description="Confirmed nest <-> part links that landed proposed or unmatched, and proposals whose part "
        "is gone. Empty on a clean duplicate.",
    )


class WorkOrderProcessSheetGapStep(UTCModel):
    """A sheet-bearing routing step the work order would carry if created from its routing today."""

    routing_operation_id: int
    operation_number: str
    operation_sequence: int
    name: str
    component_part_id: Optional[int] = None
    component_part_number: Optional[str] = None
    process_sheet_id: Optional[int] = None
    sheet_number: Optional[str] = None


class WorkOrderProcessSheetGap(UTCModel):
    """One live work order whose part's released routing carries process sheets, holding none."""

    work_order_id: int
    work_order_number: str
    status: str
    part_id: int
    part_number: str
    part_name: Optional[str] = None
    quantity_ordered: float
    due_date: Optional[date] = None
    customer_name: Optional[str] = None
    created_at: Optional[datetime] = None
    operation_count: int
    expected_process_sheet_steps: List[WorkOrderProcessSheetGapStep] = Field(default_factory=list)


class WorkOrderProcessSheetGapResponse(UTCModel):
    """``GET /work-orders/process-sheet-gaps`` -- a pure read for Quality's job-by-job review."""

    total: int = Field(..., description="Every matching work order, before ``limit``.")
    items: List[WorkOrderProcessSheetGap] = Field(default_factory=list)


class WorkOrderRestoreSkippedAllocation(UTCModel):
    """One material tie ``POST /work-orders/{id}/restore`` deliberately left CANCELLED.

    The soft delete auto-CANCELs every OPEN tie and the restore is its inverse, so a tie
    that does NOT come back is an omission the planner has to know about — the same
    failure mode ``WorkOrderDuplicateSkippedAllocation`` exists for, reached from the other
    direction. Silence would mean the restored job runs, no shortage shows, and its
    material is never deducted until the inventory count disagrees.

    Built by ``material_consumption_service.reopen_allocations_cancelled_by_delete`` AS
    THIS MODEL, inside the restore's transaction, and sealed with ``extra="forbid"`` for
    the same reasons its duplicate-side sibling is: a mistyped key is then a
    ``ValidationError`` that rolls the restore back, rather than a 500 on a work order that
    is already restored — which is exactly the "the planner never sees the skip" outcome
    this envelope exists to prevent.

    Field names are the RESTORE's, not the duplicate's: nothing here is a "source" row.
    """

    model_config = ConfigDict(extra="forbid")

    allocation_id: int = Field(..., description="Id of the tie row that stayed `cancelled`.")
    part_id: int = Field(
        ...,
        description="The tied part, so the client can name it. Never null — "
        "``work_order_material_allocations.part_id`` is NOT NULL.",
    )
    work_order_operation_id: Optional[int] = Field(
        None,
        description="The operation the tie is scoped to, or null for a work-order-scoped tie.",
    )
    reason: str = Field(
        ...,
        description="Machine-readable reason. Currently only 'part_not_tieable' — the tied part is now one "
        "the shop PRODUCES (a manufactured part or an assembly), so re-opening the tie would re-arm standing "
        "demand that depletes finished goods; both live tie-write doors refuse such a part 422. "
        "Treat the set as open and tolerate an unknown reason rather than switching on it exhaustively.",
    )


class WorkOrderRestoreResponse(UTCModel):
    """Response for ``POST /work-orders/{id}/restore``: the message AND what did not come back.

    The endpoint used to return a bare ``{"message": ...}``. It grew an envelope for one
    reason: a restore is allowed to leave a tie CANCELLED (its part was reclassified into
    something the shop produces while the work order was deleted), and a dropped tie with
    no channel is the failure this system's whole tie-skip convention exists to prevent.
    ``message`` is unchanged and still first, so every existing caller keeps working.

    ``skipped_material_allocations`` is normally EMPTY, which is the "clean restore"
    signal — clients should say something when it is non-empty and stay quiet when it is
    not. It is not an error: the work order WAS restored.

    **It is not a complete inventory of every tie that stayed cancelled**, and saying so
    is more useful than implying otherwise. A tie the delete cancelled and a later nest
    re-import then DETACHED is also left alone (its operation no longer exists, so
    re-opening would silently convert it into a work-order-scoped tie nobody created) —
    that pre-existing case has no entry here. Read the list as "these ties were REFUSED,
    and why", not as "these are the only ties that did not come back".
    """

    message: str = Field(..., description="Human-readable confirmation, unchanged from the pre-envelope shape.")
    skipped_material_allocations: List[WorkOrderRestoreSkippedAllocation] = Field(
        default_factory=list,
        description="Ties the delete had cancelled that were deliberately NOT re-opened — the planner must "
        "correct the part class or re-tie by hand, or the job will run without that material demand. Empty "
        "on a clean restore.",
    )


class WorkOrderResumeResponse(UTCModel):
    """Response for ``POST /work-orders/{id}/resume`` ("Resume Work Order").

    ``status`` is where the held job went back to, and ``restore_basis`` is why: a resume
    never releases a job, so a non-DRAFT target needs a release record on the work order.
    ``message`` is display-ready (the DRAFT case tells the user to release it).
    """

    work_order_id: int
    message: str = Field(..., description="Display-ready confirmation; for a DRAFT result it says to release it.")
    status: WorkOrderStatus = Field(
        ..., description="The restored status: in_progress, released, or draft (no release on record)."
    )
    restore_basis: Literal["release_record_with_work", "release_record", "no_release_record"] = Field(
        ...,
        description="release_record_with_work -> in_progress; release_record -> released; "
        "no_release_record -> draft.",
    )
    operations_returned_to_pending: int = Field(
        ..., ge=0, description="Un-worked READY operations returned to PENDING (non-zero only for a draft result)."
    )


class WorkOrderBulkReleaseRequest(BaseModel):
    """Body of ``POST /work-orders/bulk-release``: the DRAFT work orders to release.

    1-50 positive ids. Repeats are allowed and de-duplicated server-side (first occurrence
    wins), but count toward the 50. ``extra="forbid"``: a misspelled key is a 422, never a
    silently empty request.
    """

    model_config = ConfigDict(extra="forbid")

    work_order_ids: List[Annotated[int, Field(gt=0)]] = Field(
        ...,
        min_length=1,
        max_length=50,
        description="Work order ids to release, 1-50. Duplicates are ignored after the first.",
    )


class WorkOrderBulkReleaseResult(UTCModel):
    """One requested id's outcome on ``POST /work-orders/bulk-release``."""

    work_order_id: int
    work_order_number: Optional[str] = Field(
        None,
        description="The work order's number; null when it was not found (another company's, deleted, or absent "
        "-- deliberately indistinguishable).",
    )
    status: Literal["released", "error"]
    detail: Optional[str] = Field(
        None,
        description="Why it was not released; null when released. A refusal carries the single release route's "
        "own text ('Only draft work orders can be released', 'Work order must have at least one operation', "
        "'Work order not found'). Two texts are bulk-only RETRY texts instead, for a failure the single route "
        "answers as a whole-request error: 'This record was modified by someone else. Refresh and try again.' "
        "when the item lost a race with a concurrent writer (the single route's 409), and 'Work order could not "
        "be released. Refresh and try again.' for any other database failure. Either way nothing of that item "
        "was saved, the other items are unaffected, and retrying it is safe.",
    )


class WorkOrderBulkReleaseResponse(UTCModel):
    """Response for ``POST /work-orders/bulk-release``: one result per distinct requested id.

    HTTP 200 once the request validates, even when every item errored -- read
    ``error_count`` / each result's ``status`` -- unless the whole request fails after the
    per-item phase (the deferred audit rows or the commit), which saves nothing. ``results`` follow the request order
    (after de-duplication).
    """

    results: List[WorkOrderBulkReleaseResult]
    released_count: int = Field(..., ge=0)
    error_count: int = Field(..., ge=0)


class WorkOrderSummary(UTCModel):
    """Lightweight work order for lists/dashboards"""

    id: int
    version: int = Field(
        ...,
        description="Optimistic-lock version counter; echo this value back in PUT /work-orders/{id}. "
        "Carried on the LIST shape (not just the detail one) so the work-order list's inline due-date "
        "edit can take the lock without a detail round-trip first. Note that a fetched version is a "
        "WEAK guard on a list that auto-refreshes -- it stops a concurrent write landing between this "
        "read and the PUT, but a poll silently refreshes it, so a client editing from a list must ALSO "
        "carry its own before/after baseline of the field it edits. REQUIRED, with no default, on "
        "purpose: this summary is built kwarg-by-kwarg, and a default of 0 would let an omitted "
        "`version=` ship a value no real row can hold (`work_orders.version` is NOT NULL "
        "server_default 1), 409-ing every edit from a list forever. Required, the same slip is a loud "
        "response-validation error instead.",
    )
    work_order_number: str
    # None for standalone laser-cutting nest WOs (no part).
    part_id: Optional[int] = None
    parent_work_order_id: Optional[int] = None
    work_order_type: str = "production"
    # 081. Defaults False on this list shape (unlike WorkOrderBase, which is also the
    # CREATE contract): a summary is READ from an existing row, so the safe reading of a
    # missing value is the non-sequenced (parallel) setting every pre-081 row backfilled to.
    sequential_operations: bool = False
    # 083. The list card renders a UNIT badge from this; None on every work order
    # that does not track one, which is most of them.
    unit_number: Optional[str] = None
    part_number: Optional[str] = None
    part_name: Optional[str] = None
    part_type: Optional[str] = None
    # Distinct assemblies / units this job's live nests are cutting for. [] when none linked.
    nest_units: List[NestUnitInfo] = Field(default_factory=list)
    status: WorkOrderStatus
    priority: int
    quantity_ordered: MoneySmall
    quantity_complete: MoneySmall
    operation_count: int = 0
    operations_complete: int = 0
    operation_progress_percent: float = 0.0
    due_date: Optional[date]
    customer_name: Optional[str]
    customer_po: Optional[str] = None
    po_line_item: Optional[str] = None
    current_operation: Optional[str] = None

    # Soft-delete provenance -- populated ONLY by the ``deleted_only=true`` view of
    # GET /work-orders/ (the restore view). All three stay None on every other path,
    # deliberately: the default list filters ``is_deleted == False`` and so never
    # *asserts* deletion state, and a tri-state ``is_deleted`` lets one shared row
    # renderer tell "this came from the restore view" from "this is a live work order"
    # without threading the query param through the UI. Collapse the tri-state and a
    # live row answers ``is_deleted: false``, which that renderer reads as provenance
    # and offers a Restore control on a job nobody deleted.
    #
    # ``from_attributes = True`` is set below and ``is_deleted`` / ``deleted_at`` are
    # REAL COLUMNS on WorkOrder (SoftDeleteMixin), so the tri-state survives only
    # because the one construction site in the backend hand-builds kwargs. Never
    # ``WorkOrderSummary.model_validate(work_order_row)`` -- see the comment on that
    # construction site in api/endpoints/work_orders.py::list_work_orders.
    #
    # ``deleted_by_name`` is resolved from ``users`` (SoftDeleteMixin.deleted_by is a
    # bare Integer column with no FK relationship to load) and stays None when that
    # user row no longer exists or carries no name.
    is_deleted: Optional[bool] = None
    deleted_at: Optional[datetime] = None
    deleted_by_name: Optional[str] = None

    @field_serializer(
        "quantity_ordered",
        "quantity_complete",
        when_used="json",
    )
    def serialize_decimal_number(self, value: Optional[Decimal]) -> Optional[float]:
        return _serialize_decimal_as_number(value)

    class Config:
        from_attributes = True


class WorkOrderBrowseStats(BaseModel):
    overdue: int
    in_progress: int
    due_today: int
    # How many rows under the same filters are ON_HOLD -- with ``scope=held_or_blocked``, the
    # held share of ``total`` (the rest are blocked but not held).
    on_hold: int = 0


class WorkOrderBrowseResponse(BaseModel):
    items: List[WorkOrderSummary]
    total: int
    skip: int
    limit: int
    has_next: bool
    stats: WorkOrderBrowseStats
    customers: List[str]
    customers_truncated: bool = False
    group_totals: Dict[str, int]
    # Active rows per ``work_order_type`` under every OTHER filter (the type filter
    # itself is excluded so each quick-filter chip can show its own count). Both
    # WorkOrderType values are always present, zero-filled.
    type_counts: Dict[str, int] = Field(default_factory=dict)
