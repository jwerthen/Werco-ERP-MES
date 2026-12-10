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
