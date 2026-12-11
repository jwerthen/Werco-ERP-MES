"""Request / response contracts for a part's revision history (migration 139).

``POST /parts/{id}/revision`` takes :class:`PartRevisionBumpRequest`; ``GET /parts/{id}/revisions``
returns :class:`PartRevisionResponse` rows, newest first. ``GET /parts/customer-link-candidates``
returns :class:`PartCustomerLinkCandidate` rows.
"""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.schemas.base import UTCModel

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
