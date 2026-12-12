"""Request / response contracts for a new customer revision and BOM activation (unit change log PR 7b, D18).

``POST /parts/{part_id}/customer-revision`` takes :class:`CustomerRevisionRequest` and returns
:class:`CustomerRevisionResponse`; ``POST /parts/{part_id}/bom-revision-copy`` (PR 9) takes
:class:`BOMRevisionCopyRequest` and returns :class:`BOMRevisionCopyResponse`;
``POST /bom/{bom_id}/activate`` returns :class:`BOMActivateResponse`.
See ``services/bom_revision_service.py`` for the rules.
"""

from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.base import UTCModel
from app.schemas.part import PartResponse
from app.schemas.part_revision import REASON_MAX_LENGTH


class DeadComponentLine(UTCModel):
    """A BOM line whose component part is deleted, inactive, or not a part of the active company (PR 12b).

    ``not_in_company`` never names the other row: ``component_part_id`` and ``component_part_number``
    are None for it (the backflush foreign-component diagnostic is the precedent).
    """

    bom_item_id: int
    item_number: Optional[int] = None
    find_number: Optional[str] = None
    component_part_id: Optional[int] = None
    component_part_number: Optional[str] = None
    reason: Literal["deleted", "inactive", "not_in_company"]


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
    dead_component_lines: List[DeadComponentLine] = Field(
        default_factory=list,
        description=(
            "Copied lines whose component part is deleted, inactive or not in this company. The copy is made; "
            "the new BOM cannot be released until they are replaced or removed."
        ),
    )


class BOMRevisionCopyRequest(BaseModel):
    """Body of ``POST /parts/{part_id}/bom-revision-copy``. Unknown fields are refused (422)."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(
        ...,
        min_length=1,
        max_length=REASON_MAX_LENGTH,
        description="Why the BOM is copied. Required; recorded on the audit row.",
    )
    expected_revision: str = Field(
        ...,
        min_length=1,
        max_length=20,
        description=(
            "The part revision the person saw (the copy's target label). Compared trimmed and case-folded with "
            "the part's recorded revision; a mismatch is 409."
        ),
    )
    source_bom_id: Optional[int] = Field(
        None,
        ge=1,
        description="The active BOM the person saw. When sent and no longer the part's active BOM, 409.",
    )


class BOMRevisionCopyResponse(UTCModel):
    """The DRAFT inactive BOM a copy created at the part's current revision, and where it came from."""

    part_id: int
    part_number: str
    revision: str = Field(..., description="The part's recorded revision: the new BOM's label.")
    source_bom_id: int
    source_bom_revision: Optional[str] = None
    new_bom_id: int
    copied_line_count: int
    status: str = "draft"
    is_active: bool = False
    dead_component_lines: List[DeadComponentLine] = Field(
        default_factory=list,
        description=(
            "Copied lines whose component part is deleted, inactive or not in this company. The copy is made; "
            "the new BOM cannot be released until they are replaced or removed."
        ),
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
