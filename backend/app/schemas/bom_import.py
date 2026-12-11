import math
from typing import Any, List, Optional, Tuple

from pydantic import BaseModel, Field, model_validator


def parse_line_number(value: Any) -> Tuple[Optional[int], Optional[str]]:
    """``(sequence, leftover)`` for an item / line number cell, never raising.

    A whole number (``10``, ``"20"``, ``30.0``) is the sequence. Anything else that is not
    blank (``"18a"``, ``"29-2"``) is NOT a sequence: it comes back as ``leftover`` text so the
    caller can keep it as the line's find number instead of 500ing on ``int()`` (an ITEM NO
    column on a drawing BOM holds exactly these). Blank is ``(None, None)``.
    """
    if value is None or isinstance(value, bool):
        return None, None
    if isinstance(value, int):
        return value, None
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return int(value), None
        return None, str(value)
    text = str(value).strip()
    if not text:
        return None, None
    try:
        number = float(text)
    except ValueError:
        return None, text
    if math.isfinite(number) and number.is_integer():
        return int(number), None
    return None, text


class BOMImportAssembly(BaseModel):
    part_number: Optional[str] = None
    name: Optional[str] = None
    revision: Optional[str] = None
    description: Optional[str] = None
    drawing_number: Optional[str] = None
    part_type: Optional[str] = None
    # Unit Setup only: the customer the unit (and every drawn component part it CREATES) is
    # linked to, validated as a live customer of the active company (404 otherwise). Never
    # written onto a part that already exists.
    customer_id: Optional[int] = None


class BOMImportItem(BaseModel):
    # The line SEQUENCE. A non-integer value ("18a", "29-2") is moved to ``find_number``
    # (when that is blank) instead of failing: see ``parse_line_number``.
    line_number: Optional[int] = None
    part_number: Optional[str] = None
    # Part name (a drawing BOM's PART NAME column). Names a part the import creates; blank
    # falls back to the description, as before.
    name: Optional[str] = None
    description: Optional[str] = None
    # Shown in review only: ``parts`` has no material column, so it is not persisted.
    material: Optional[str] = None
    quantity: Optional[float] = None
    unit_of_measure: Optional[str] = None
    item_type: Optional[str] = None
    line_type: Optional[str] = None
    reference_designator: Optional[str] = None
    # The item / find number as printed ("18a", "29-2").
    find_number: Optional[str] = None
    notes: Optional[str] = None
    # Optional columns (migration 139). Free text on purpose: a spreadsheet spelling
    # ("Customer Supplied") is normalized on commit, and an unknown value is refused 422 by
    # line rather than defaulted. Omitted / blank = the component's default (see
    # ``services/bom_line_sourcing``).
    sourcing: Optional[str] = None
    # Unit Setup: ``null`` on a drawn "n-n" find number defaults to the find number's prefix
    # (a splice piece); send ``""`` for "no splice group" (a cut-list piece).
    splice_group: Optional[str] = None
    # Unit Setup only (owner decision D7, 2026-12-10): a part this import CREATES may be
    # flagged customer-supplied. An existing part is never flagged here; a customer-supplied
    # line naming an existing unflagged part stays the 422 from ``bom_line_sourcing``. In Unit
    # Setup a stated ``sourcing`` of customer_supplied implies it; on a hardware / consumable
    # line (a SHARED stock number every customer uses) it is refused 422.
    customer_supplied: Optional[bool] = None

    @model_validator(mode="before")
    @classmethod
    def _tolerate_non_integer_line_number(cls, data: Any) -> Any:
        if not isinstance(data, dict) or "line_number" not in data:
            return data
        raw = data.get("line_number")
        sequence, leftover = parse_line_number(raw)
        if leftover is None and sequence == raw and not isinstance(raw, bool):
            return data
        data = dict(data)
        data["line_number"] = sequence
        if leftover is not None and not str(data.get("find_number") or "").strip():
            data["find_number"] = leftover
        return data


class ReusedPart(BaseModel):
    """An EXISTING part an import binds instead of creating. Listed so nothing binds silently."""

    find_number: Optional[str] = None
    role: str = Field("component", description="component or assembly")
    requested_number: str
    part_id: int
    part_number: str
    revision: Optional[str] = None
    customer_name: Optional[str] = None
    drawing_number: Optional[str] = None
    customer_supplied: bool = False
    matched_alias: Optional[str] = Field(
        None, description="The retired number the request named, when the bind went through a part-number alias"
    )
    conflict: Optional[str] = Field(None, description="Why a Unit Setup commit refuses this bind (409)")


class BOMImportPreviewResponse(BaseModel):
    document_type: str = Field(..., description="Detected document type: bom or part")
    assembly: BOMImportAssembly
    items: List[BOMImportItem] = Field(default_factory=list)
    extraction_confidence: str = "low"
    warnings: List[str] = Field(default_factory=list)
    raw_columns: List[str] = Field(default_factory=list)
    raw_rows: List[List[str]] = Field(default_factory=list)
    suggested_mapping: Optional[dict] = None
    source_format: Optional[str] = None


class BOMImportCommitRequest(BaseModel):
    document_type: Optional[str] = None
    assembly: BOMImportAssembly
    items: List[BOMImportItem] = Field(default_factory=list)
    create_missing_parts: bool = True
    # ---- Unit Setup. Setting ANY of these (or ``unit_setup``) is unit-setup mode; with none
    # set the commit is the legacy import, unchanged. ----
    unit_setup: bool = False
    # Number every drawn component ``{assembly drawing}-{find #}``, server-side (a client
    # part number on such a line is ignored). Hardware and consumable lines are never numbered
    # this way: they bind an existing part or get a shared Werco number (owner decision Q2).
    number_components_from_drawing: bool = False
    # Revision of the drawn component parts this import CREATES (1-5 letters or digits; "0"
    # is valid). Defaults to the assembly revision.
    component_revision: Optional[str] = None
    # Re-run onto the assembly's existing DRAFT BOM: appends lines whose find # is not on it
    # yet and reports the rest. Never updates or deletes a line; a non-draft BOM is 409.
    reconcile_existing_draft: bool = False
    # Plan only: validate, resolve every part number and list the existing parts that would be
    # reused (with any conflict), writing nothing.
    dry_run: bool = False

    @property
    def is_unit_setup(self) -> bool:
        """Unit Setup mode. ANY one of these fields switches it on -- a lone ``assembly.customer_id``
        or a single item ``customer_supplied: true`` included -- and with it the unit-setup
        semantics (blank item type = make, required audit, the numbering and shared-number rules).
        A stated ``sourcing`` alone does not.
        """
        return bool(
            self.unit_setup
            or self.number_components_from_drawing
            or self.reconcile_existing_draft
            or (self.component_revision or "").strip()
            or self.assembly.customer_id is not None
            or any(item.customer_supplied for item in self.items)
        )


class BOMImportResponse(BaseModel):
    document_type: str = Field(..., description="Detected document type: bom or part")
    # ``None`` only on a ``dry_run`` that would create the assembly part.
    assembly_part_id: Optional[int] = None
    assembly_part_number: str
    bom_id: Optional[int] = None
    created_parts: int = 0
    created_bom_items: int = 0
    extraction_confidence: str = "low"
    warnings: List[str] = Field(default_factory=list)
    dry_run: bool = False
    unit_setup: bool = False
    # Existing parts bound instead of created (Unit Setup and ``dry_run`` only).
    reused_parts: List[ReusedPart] = Field(default_factory=list)
    # Reconcile: find numbers already on the draft BOM, left untouched.
    skipped_find_numbers: List[str] = Field(default_factory=list)
