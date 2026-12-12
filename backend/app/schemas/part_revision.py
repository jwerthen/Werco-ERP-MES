"""Request / response contracts for a part's revision history (migration 139).

``POST /parts/{id}/revision`` takes :class:`PartRevisionBumpRequest`; ``GET /parts/{id}/revisions``
returns :class:`PartRevisionResponse` rows, newest first. ``GET /parts/customer-link-candidates``
returns :class:`PartCustomerLinkCandidate` rows. Unit change log PR 11: ``POST /parts/{id}/revision``
answers :class:`PartRevisionBumpResponse` (a strict superset of ``PartResponse``) and
``GET /parts/{id}/revision-carry-preview`` answers :class:`PartRevisionCarryPreviewResponse`.
"""

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field

from app.schemas.base import UTCModel
from app.schemas.part import PartResponse

# The audit / history reason is free text, bounded so one row cannot carry a document.
REASON_MAX_LENGTH = 2000


class PartRevisionBumpRequest(BaseModel):
    """Body of ``POST /parts/{id}/revision``.

    ``new_revision`` is upper-cased and checked against the shared ``Revision`` pattern (1-5
    letters or digits) by the service, so the deprecated query-string fallback gets the SAME
    check -- it is deliberately a plain ``str`` here rather than the annotated type.
    """

    new_revision: str = Field(..., min_length=1, max_length=20, description="The revision label to move the part to")
    reason: str = Field(
        ...,
        min_length=1,
        max_length=REASON_MAX_LENGTH,
        description="Why the revision changes. Required; recorded on the history row and the audit row.",
    )
    source_document_id: Optional[int] = Field(
        None, ge=1, description="The customer drawing (a document in this company) at the new revision"
    )
    eco_id: Optional[int] = Field(None, ge=1, description="The engineering change order behind this revision")


class PartRevisionBumpResponse(PartResponse):
    """``POST /parts/{id}/revision``: the updated part, plus what the bump carried forward (PR 11).

    A strict superset of ``PartResponse`` by subclassing, so a client that reads the part is unaffected.
    """

    carried_forward_entry_ids: List[int] = Field(
        default_factory=list,
        description=(
            "The part's open all-units engineering changes this revision change sent back for re-confirmation "
            "(now needs_reconfirmation), in id order. Empty when there were none."
        ),
    )


class PartRevisionCarryPreviewResponse(UTCModel):
    """``GET /parts/{id}/revision-carry-preview``: what the NEXT revision change of this part would carry.

    The exact query the bump runs (``part_change_service.carry_forward_candidates``), read without locks;
    a snapshot, never authorization -- the bump re-selects under its own locks.
    """

    part_id: int
    part_number: str
    revision: Optional[str] = None
    entry_ids: List[int] = Field(default_factory=list)
    count: int
    labels: List[str] = Field(default_factory=list, description="The entries' display labels, in id order")
    token_would_be_refused: bool = Field(
        ...,
        description=(
            "True when the caller is an API token and there is anything to carry: the bump would answer 403 "
            "(API_TOKEN_REVISION_CARRY). Ask a person to make the change."
        ),
    )


class PartRevisionResponse(UTCModel):
    """One row of a part's append-only revision history."""

    id: int
    part_id: int
    revision: str
    previous_revision: Optional[str] = None
    reason: str
    effective_at: datetime
    source_document_id: Optional[int] = None
    eco_id: Optional[int] = None
    created_by: Optional[int] = None
    created_by_name: Optional[str] = None
    created_at: datetime


class PartCustomerLinkCandidate(UTCModel):
    """A proposed ``parts.customer_id`` link: an unlinked part whose free-text ``customer_name``
    equals a live customer's name or code (case-insensitive). A proposal only -- linking is the
    ordinary audited ``PUT /parts/{id}`` with ``customer_id``."""

    part_id: int
    part_number: str
    part_name: str
    part_customer_name: str
    customer_id: int
    customer_name: str
    customer_code: Optional[str] = None
    matched_on: Literal["name", "code"]
