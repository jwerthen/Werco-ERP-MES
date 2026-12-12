"""Response contract for ``GET /parts/{part_id}/where-used`` (Part workspace, Related tab).

One level up: every live BOM in the active company that lists the part as a component line.
Each row names the parent assembly and the BOM line itself, so the reader can walk upward by
opening the parent part's own Where Used.
"""

from typing import List, Optional

from app.schemas.base import UTCModel


class PartWhereUsedRow(UTCModel):
    """One BOM line that uses the part, with its parent assembly and that BOM's revision/status."""

    bom_item_id: int
    bom_id: int
    bom_revision: Optional[str] = None
    bom_status: Optional[str] = None
    # True when this row's BOM is the parent's ACTIVE revision (live, ``is_active``): what the parent builds
    # today. A parent whose only BOMs listing the part are older or draft revisions is listed under its newest
    # one with this False (PR 10b: carrying a change to a unit needs the unit's active BOM to list the part).
    bom_is_active: bool = False
    parent_part_id: int
    parent_part_number: str
    parent_part_name: Optional[str] = None
    parent_part_revision: Optional[str] = None
    find_number: Optional[str] = None
    item_number: int
    splice_group: Optional[str] = None
    sourcing: str
    quantity: float
    unit_of_measure: Optional[str] = None
    item_type: Optional[str] = None


class PartWhereUsedResponse(UTCModel):
    """The part asked about, and every BOM line in this company that uses it (single level)."""

    part_id: int
    part_number: str
    used_in: List[PartWhereUsedRow]
