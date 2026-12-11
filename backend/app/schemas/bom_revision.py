"""Request / response contracts for a new customer revision and BOM activation (unit change log PR 7b, D18).

``POST /parts/{part_id}/customer-revision`` takes :class:`CustomerRevisionRequest` and returns
:class:`CustomerRevisionResponse`; ``POST /bom/{bom_id}/activate`` returns :class:`BOMActivateResponse`.
See ``services/bom_revision_service.py`` for the rules.
"""

from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.base import UTCModel
from app.schemas.part import PartResponse
from app.schemas.part_revision import REASON_MAX_LENGTH


class CustomerRevisionRequest(BaseModel):
    """Body of ``POST /parts/{part_id}/customer-revision``. Unknown fields are refused (422)."""

    model_config = ConfigDict(extra="forbid")

    new_revision: str = Field(
        ..., min_length=1, max_length=20, description="The customer's new revision label (1-5 letters or digits)"
    )
    reason: str = Field(
        ...,
        min_length=1,
        max_length=REASON_MAX_LENGTH,
        description="Why the part moves to the new revision. Required; recorded on the history and audit rows.",
    )
    source_document_id: Optional[int] = Field(
        None, ge=1, description="The customer drawing (a document in this company) at the new revision"
    )
    eco_id: Optional[int] = Field(None, ge=1, description="The engineering change order behind this revision")


class CustomerRevisionResponse(UTCModel):
    """What a new customer revision wrote: the bump, the DRAFT inactive BOM copy, the carried-forward entries."""

    part: PartResponse = Field(..., description="The part at its new revision.")
    part_id: int
    part_number: str
    previous_revision: str
    revision: str
    part_revision_id: int
    source_bom_id: int
    source_bom_revision: Optional[str] = None
    new_bom_id: int
    copied_line_count: int
    carried_forward_entry_ids: List[int] = Field(
        default_factory=list,
        description="Open all-units engineering changes at the previous revision, now needs_reconfirmation.",
    )


class BOMActivateResponse(UTCModel):
    """The BOM a part now builds from, and the one it replaced (kept released, now inactive)."""

    bom_id: int
    part_id: int
    revision: Optional[str] = None
    is_active: bool
    previous_bom_id: Optional[int] = None
    previous_bom_revision: Optional[str] = None
    backflush_armed_parts: List[str] = Field(
        default_factory=list,
        description="Parts armed for backflush whose demand this BOM states; each was re-checked and passed.",
    )
    part_revision: Optional[str] = Field(None, description="The part's recorded revision at activation.")
    part_revision_differs: bool = Field(
        False,
        description="True when the activated BOM's revision is not the part's recorded revision (a rollback).",
    )
