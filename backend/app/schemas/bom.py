from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

from app.core.time_utils import ensure_utc
from app.models.bom import BOMItemType, BOMLineType, BOMSourcing
from app.schemas.base import UTCModel


class BOMItemBase(UTCModel):
    component_part_id: int
    item_number: int = Field(..., gt=0)
    quantity: float = Field(default=1.0, gt=0)
    item_type: BOMItemType
    line_type: BOMLineType = BOMLineType.COMPONENT
    # DELIBERATELY UNSET, NOT "each" (owner decision, 2026-07-27). A BOM line with no
    # stated unit inherits the COMPONENT PART's unit of measure, and that resolution can
    # only happen where the component part is loadable -- which Pydantic is not. Every
    # BOM-line write path therefore runs the caller's value (or the absence of one) through
    # ``api/endpoints/bom.py`` -> ``_resolve_line_uom`` before constructing the ``BOMItem``.
    #
    # The literal "each" this replaced was a default NOBODY CHOSE, and it is read as a
    # STATED CLAIM by the BLOCKING ``unit_of_measure_mismatch`` diagnostic
    # (``completion_inventory_service``): on a sheet-metal shop's data -- components stocked
    # in sheets / lbs / ft -- it refused to arm almost every part for automatic backflush.
    # Do not restore a literal default here; the fix belongs at the write path, not in a
    # schema that cannot see the part it is defaulting for.
    unit_of_measure: Optional[str] = None
    reference_designator: Optional[str] = None
    find_number: Optional[str] = None
    notes: Optional[str] = None
    torque_spec: Optional[str] = None
    installation_notes: Optional[str] = None
    work_center_id: Optional[int] = None
    operation_sequence: int = Field(default=10, gt=0)
    # le=1 matches chk_bom_items_scrap_factor_range, the DB CHECK migration 080
    # restored (0 <= scrap_factor <= 1). This column is a FRACTION -- 0.05 is a
    # 5% allowance -- so entering "5" meaning 5% is the natural user mistake; the
    # ceiling makes it a 422 that names the bound instead of an IntegrityError
    # 500. (The bulk importer never sets scrap_factor; this is the only inbound
    # write path.)
    scrap_factor: float = Field(default=0.0, ge=0, le=1)
    lead_time_offset: int = Field(default=0, ge=0)
    is_optional: bool = False
    is_alternate: bool = False
    alternate_group: Optional[str] = None
    # Migration 139. UNSET on input, like ``unit_of_measure``: an omitted sourcing resolves
    # from the component part on the write path (``services/bom_line_sourcing``:
    # ``customer_supplied`` when the part is flagged so, else ``in_house``); a stated value is
    # validated there, never rewritten. ``BOMItemResponse`` re-tightens it on the way out.
    sourcing: Optional[BOMSourcing] = None
    # Display grouping for splice pieces on a flat BOM: the parent find # (``'27'`` for
    # ``27-1``). When set it must equal ``find_number`` up to its first ``-`` (422).
    splice_group: Optional[str] = Field(default=None, max_length=20)
    # Migration 149. Omitted or blank is unset (NULL), never a mode the server invents.
    # ``batch`` needs ``release_group``; ``skip`` must not carry one. Validated in
    # ``services/bom_line_release``, not inferred from item type or sourcing.
    release_mode: Optional[str] = None
    release_group: Optional[str] = None
    tags: Optional[str] = None

    @field_validator("tags")
    @classmethod
    def _normalize_tags(cls, value: Optional[str]) -> Optional[str]:
        from app.services.bom_line_tags import normalize_tags

        return normalize_tags(value)

    class Config:
        use_enum_values = True


class BOMItemCreate(BOMItemBase):
    class Config:
        use_enum_values = True


class BOMItemUpdate(BaseModel):
    quantity: Optional[float] = Field(None, gt=0)
    item_type: Optional[BOMItemType] = None
    line_type: Optional[BOMLineType] = None
    unit_of_measure: Optional[str] = None
    reference_designator: Optional[str] = None
    find_number: Optional[str] = None
    notes: Optional[str] = None
    torque_spec: Optional[str] = None
    installation_notes: Optional[str] = None
    work_center_id: Optional[int] = None
    operation_sequence: Optional[int] = Field(None, gt=0)
    scrap_factor: Optional[float] = Field(None, ge=0, le=1)
    lead_time_offset: Optional[int] = Field(None, ge=0)
    is_optional: Optional[bool] = None
    is_alternate: Optional[bool] = None
    alternate_group: Optional[str] = None
    # Explicit ``null`` is refused for ``sourcing`` on the write path (the column is NOT NULL);
    # an explicit ``null`` / blank ``splice_group`` clears it.
    sourcing: Optional[BOMSourcing] = None
    splice_group: Optional[str] = Field(default=None, max_length=20)
    # Explicit ``null`` / blank clears. Omitted leaves the stored mark alone.
    release_mode: Optional[str] = None
    release_group: Optional[str] = None
    tags: Optional[str] = None

    @field_validator("tags")
    @classmethod
    def _normalize_tags(cls, value: Optional[str]) -> Optional[str]:
        from app.services.bom_line_tags import normalize_tags

        return normalize_tags(value)


class ComponentPartInfo(BaseModel):
    """Embedded part info for BOM item responses"""

    id: int
    part_number: str
    name: str
    revision: str
    part_type: str
    has_bom: bool = False
    # The component's drawing number (``parts.drawing_number``), when it has one. The bulk
    # "Attach files to BOM" matcher compares it to whole file-name tokens.
    drawing_number: Optional[str] = None
    # PR 12b: the component's state, so every BOM view can flag a dead line. ``is_deleted`` is
    # tested first by readers (a soft-deleted part is also inactive); ``is_active`` is False for a
    # NULL mask too, as the parts pickers read it. A line whose part is not in the active company
    # renders ``component_part: null`` instead (it is never named).
    is_deleted: bool = False
    is_active: bool = True

    class Config:
        from_attributes = True


class BOMItemResponse(BOMItemBase):
    id: int
    bom_id: int
    # Re-tightened to non-optional on the way OUT. The base leaves it unset so the INPUT
    # side can mean "resolve this from the component part"; a stored row always has a
    # value, and every response builder in ``api/endpoints/bom.py`` passes one explicitly
    # (falling back to the column's own "each" default for legacy NULL rows). Clients that
    # render a UOM column should not have to handle a null that the write paths cannot
    # produce.
    unit_of_measure: str = "each"
    # Re-tightened like ``unit_of_measure``: a stored row always has one (NOT NULL, server
    # default ``in_house``), so a response never carries a null.
    sourcing: str = BOMSourcing.IN_HOUSE.value
    component_part: Optional[ComponentPartInfo] = None
    # Set only on the three BOM-LINE WRITE responses (add / update / delete), and only when
    # the edited BOM helps state demand for a part armed via ``Part.backflush_components``.
    # It is a WARNING, never a refusal: the opt-in gate is a one-time check at the instant
    # of the flip and the plan deliberately declined a second gate on the engineering-edit
    # path (docs/MATERIAL_CONSUMPTION_PLAN.md -> "Exposing the flag"), so the write
    # SUCCEEDS and says so. Absent (None) on every read path -- a GET is not an edit and
    # has nothing to warn about.
    backflush_armed_warning: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class BOMItemWithChildren(BOMItemResponse):
    """BOM item with nested children for multi-level explosion"""

    children: List["BOMItemWithChildren"] = Field(default_factory=list)
    level: int = 0
    extended_quantity: float = 0.0  # quantity * parent quantities

    class Config:
        from_attributes = True


class BOMBase(UTCModel):
    part_id: int
    revision: str = "A"
    description: Optional[str] = None
    bom_type: str = "standard"


class BOMCreate(BOMBase):
    items: List[BOMItemCreate] = Field(default_factory=list)


class BOMUpdate(BaseModel):
    # ``status`` IS DELIBERATELY ABSENT. It used to be an unvalidated ``Optional[str]`` that
    # ``PUT /bom/{id}`` blind-``setattr``'d, behind a role gate one tier WIDER than the
    # release verb it shadowed -- so a SUPERVISOR could send {"status": "released"} and
    # bypass both ``release_bom``'s Admin/Manager gate and its "no items" precondition,
    # producing a RELEASED controlled document with ``approved_by``/``approved_at`` NULL:
    # an approved document with no approver. Sending "draft" un-released a BOM without
    # clearing the approver, and any junk string ("RELEASED", "obsolete", garbage) stuck,
    # making the frontend's ``BOMStatus`` union a lie.
    #
    # Removed rather than enum-validated with a transition check: both transitions belong to
    # dedicated verbs (``draft -> released`` = ``release_bom``, ``released -> draft`` =
    # ``unrelease_bom``, each Admin/Manager and each stamping or clearing approval
    # evidence), so a validated field's only surviving legal writes would be
    # ``draft -> draft`` and ``released -> released`` -- a field that can never legally
    # change anything, but that keeps the parse surface and a standing invitation to
    # "just allow one more transition".
    #
    # Consequence, accepted: ``"obsolete"`` is unreachable for BOMs. Nothing writes it today
    # (only ``Routing`` does) and the only reader is ``setup.py``'s generic
    # ``!= "released"`` warning. If BOM obsoletion is wanted it ships as its own audited
    # verb, mirroring ``delete_routing``'s released branch -- not as a generic string
    # setattr.
    revision: Optional[str] = None
    description: Optional[str] = None
    bom_type: Optional[str] = None
    effective_date: Optional[datetime] = None

    @field_validator("effective_date")
    @classmethod
    def _normalize_to_naive_utc(cls, v: Optional[datetime]) -> Optional[datetime]:
        """Normalize to naive UTC to match ``BOM.effective_date``, a naive ``DateTime``
        column. Same pattern (and the same helper) as ``VisitorManualEntryRequest``; see
        ``schemas/visitor_log.py``. ``ensure_utc`` treats a zone-less value as UTC.

        Load-bearing for TWO things, not just storage hygiene:

        1. ``update_bom``'s ``changed_fields`` is ``getattr(bom, f) != v``. ``BOMResponse``
           inherits ``UTCModel``, so ``GET /bom/{id}`` serves this field as
           ``...T12:00:00Z``; a form-shaped client that PUTs the record straight back used
           to parse to an AWARE datetime, and ``naive != aware`` is ``True`` in Python --
           so ``effective_date`` landed in ``changed_fields`` on EVERY such request, and a
           RELEASED BOM answered 400 to a PUT that changed nothing (the freeze reads the
           field as an edit to the AS9100D effectivity). The audit chain was NOT corrupted
           by this -- ``bom.py::_audit_values`` runs both halves of the diff through
           ``to_utc_iso`` and ``AuditService.log_update`` drops an empty diff -- but that is
           a second layer catching the first one's mistake, not a reason to leave it.
        2. A payload carrying a non-UTC offset (``...T07:00:00-05:00``) was ``setattr``'d
           onto the naive column as-is, storing the local wall clock (07:00) instead of the
           UTC instant (12:00) -- silently re-dating an approved effectivity by the offset.
           This one WAS a persisted-data defect, on every status.
        """
        dt = ensure_utc(v)
        return dt.replace(tzinfo=None) if dt is not None else None


class PartInfo(BaseModel):
    """Embedded part info for BOM responses"""

    id: int
    part_number: str
    name: str
    revision: str
    part_type: str

    class Config:
        from_attributes = True


class BOMResponse(BOMBase):
    id: int
    status: str
    is_active: bool
    effective_date: Optional[datetime]
    created_at: datetime
    updated_at: datetime
    part: Optional[PartInfo] = None
    items: List[BOMItemResponse] = Field(default_factory=list)

    class Config:
        from_attributes = True


class BOMExploded(BaseModel):
    """Fully exploded multi-level BOM"""

    bom_id: int
    part_id: int
    part_number: str
    part_name: str
    revision: str
    total_levels: int
    items: List[BOMItemWithChildren]

    class Config:
        from_attributes = True


class BOMFlatItem(BaseModel):
    """Flattened BOM item for reports/MRP"""

    level: int
    item_number: int
    find_number: Optional[str]
    part_id: int
    part_number: str
    part_name: str
    part_type: str
    item_type: BOMItemType
    line_type: BOMLineType = BOMLineType.COMPONENT
    quantity_per: float
    extended_quantity: float
    unit_of_measure: str
    scrap_factor: float
    lead_time_offset: int
    is_optional: bool
    is_alternate: bool
    has_children: bool
    torque_spec: Optional[str] = None
    installation_notes: Optional[str] = None
    sourcing: str = BOMSourcing.IN_HOUSE.value
    splice_group: Optional[str] = None
    # Migration 149. The stored pair, including null/null for a line that is not set.
    release_mode: Optional[str] = None
    release_group: Optional[str] = None


class BOMFlattened(BaseModel):
    """Flattened BOM for tabular display"""

    bom_id: int
    part_number: str
    part_name: str
    revision: str
    total_items: int
    total_unique_parts: int
    items: List[BOMFlatItem]


class BOMLineUomMismatch(UTCModel):
    """One BOM line whose STATED unit of measure contradicts its component part's.

    Every field is here to make the row actionable without a second lookup: the assembly
    it belongs to, the line to open, the component to compare against, and both units side
    by side. ``line_unit_of_measure`` / ``component_unit_of_measure`` are the NORMALISED
    labels the comparison actually used (``models.part.uom_label``), not the raw column
    text, so what the row shows is what the gate compared.

    ``component_is_deleted`` is disclosed rather than filtered: the readiness explosion
    resolves soft-deleted components of this company on purpose (they get their own
    blocking diagnostic and are refused), so dropping them from this list would hide a row
    that still blocks. It answers "why does this line name a part I cannot find".
    """

    bom_id: int
    bom_revision: Optional[str] = None
    bom_status: Optional[str] = None
    bom_is_active: bool = True
    part_id: int
    part_number: str
    bom_item_id: int
    item_number: Optional[int] = None
    component_part_id: int
    component_part_number: str
    component_part_name: Optional[str] = None
    component_is_deleted: bool = False
    line_unit_of_measure: str
    component_unit_of_measure: str
    # False on a line the backflush would never issue anyway (alternate / optional /
    # reference), which therefore raises no diagnostic and refuses no opt-in. Sort these
    # to the bottom of the worklist: they are cosmetic, not blocking.
    blocks_backflush: bool = True


class BOMUomMismatchReport(UTCModel):
    """The pre-arming remediation worklist for ``Part.backflush_components``.

    ``total`` is every disagreeing line the scan found for this tenant under the requested
    filters; ``items`` is the requested page of them. ``truncated`` means the scan hit its
    own candidate ceiling and ``total`` is therefore a FLOOR, not a count -- narrow the
    filters and run it again rather than reading the number as complete.
    """

    total: int
    returned: int
    truncated: bool = False
    items: List[BOMLineUomMismatch] = Field(default_factory=list)


class BOMCompareSide(UTCModel):
    """One of the two BOMs a compare reads (``GET /bom/compare``)."""

    bom_id: int
    revision: Optional[str] = None
    status: Optional[str] = None
    is_active: bool = False
    line_count: int = 0


class BOMCompareLine(UTCModel):
    """One BOM line as the compare shows it. The component is resolved tenant-scoped."""

    bom_item_id: int
    item_number: Optional[int] = None
    find_number: Optional[str] = None
    component_part_id: int
    component_part_number: Optional[str] = None
    component_revision: Optional[str] = None
    component_name: Optional[str] = None
    quantity: float
    unit_of_measure: Optional[str] = None
    item_type: Optional[str] = None
    line_type: Optional[str] = None
    sourcing: Optional[str] = None
    splice_group: Optional[str] = None
    reference_designator: Optional[str] = None
    is_optional: bool = False


class BOMCompareRow(UTCModel):
    """A line paired across the two BOMs, or present on one side only.

    ``status`` is ``added`` (``to`` only), ``removed`` (``from`` only), ``changed`` or
    ``unchanged``. ``match_basis`` says which key paired it: ``find_number``, ``item_number``
    (the find # was blank on both sides), or either of those ``+component`` when the key alone
    repeated and the component told the lines apart. ``changed_fields`` names every compared field
    that differs (``component``, ``quantity``, ``unit_of_measure``, ``sourcing``, ``splice_group``,
    ``item_type``, ``line_type``, ``reference_designator``, ``is_optional``).
    """

    key: str
    match_basis: str
    status: str
    from_line: Optional[BOMCompareLine] = None
    to_line: Optional[BOMCompareLine] = None
    changed_fields: List[str] = Field(default_factory=list)


class BOMCompareUnmatched(UTCModel):
    """Lines the compare would not pair: their key repeats and the component does not settle it.

    Shown side by side for a person to read, never paired, added or removed silently.
    """

    key: str
    reason: str
    from_lines: List[BOMCompareLine] = Field(default_factory=list)
    to_lines: List[BOMCompareLine] = Field(default_factory=list)


class BOMCompareSummary(UTCModel):
    added: int = 0
    removed: int = 0
    changed: int = 0
    unchanged: int = 0
    unmatched_from: int = 0
    unmatched_to: int = 0


class BOMCompareResponse(UTCModel):
    """``GET /bom/compare``: two BOMs of ONE part, line by line. A pure read."""

    part_id: int
    part_number: Optional[str] = None
    from_bom: BOMCompareSide
    to_bom: BOMCompareSide
    summary: BOMCompareSummary
    rows: List[BOMCompareRow] = Field(default_factory=list)
    unmatched: List[BOMCompareUnmatched] = Field(default_factory=list)


# Required for self-referencing model
BOMItemWithChildren.model_rebuild()
