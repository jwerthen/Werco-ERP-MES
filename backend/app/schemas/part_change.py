"""Request / response contracts for the part change log (migration 142).

Writes go through ``services/part_change_service.py``; see its docstring for the gates. Every
request body forbids unknown fields, so an import-only field (``source``, ``import_source_ref``,
``legacy_initials``) can never be sent through the app's routes.
"""

from datetime import date, datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.base import UTCModel

TEXT_MAX_LENGTH = 10000
TITLE_MAX_LENGTH = 200

EntryKind = Literal["engineering_change", "floor_suggestion"]
EntryScope = Literal["all_units", "this_unit_only"]
SuggestionDecision = Literal["under_review", "approved", "rejected"]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Links(_Body):
    """The optional links an entry carries. Every id must be the active company's (404 otherwise)."""

    title: Optional[str] = Field(None, max_length=TITLE_MAX_LENGTH)
    bom_item_id: Optional[int] = Field(
        None, ge=1, description="A line of this part's BOM; its find number and component are snapshotted"
    )
    find_number: Optional[str] = Field(None, max_length=20, description="The BOM find number (item #), e.g. 7-2")
    component_part_id: Optional[int] = Field(None, ge=1)
    laser_nest_id: Optional[int] = Field(None, ge=1)
    laser_nest_revision_id: Optional[int] = Field(None, ge=1, description="A revision of the linked laser nest")
    document_id: Optional[int] = Field(None, ge=1, description="A document you can open (e.g. the CAD / DXF)")
    work_order_id: Optional[int] = Field(None, ge=1)
    unit_number: Optional[str] = Field(None, max_length=50)
    eco_id: Optional[int] = Field(None, ge=1)
    scope: Optional[EntryScope] = Field(None, description="all_units (default) or this_unit_only (needs unit_number)")
    occurred_on: Optional[date] = Field(None, description="The day the change happened; defaults to today")


class PartChangeEntryCreate(_Links):
    """Body of ``POST /part-change-log``."""

    kind: EntryKind
    part_id: int = Field(..., ge=1)
    description: str = Field(..., min_length=1, max_length=TEXT_MAX_LENGTH)


class PartChangeEntryUpdate(_Links):
    """Body of ``PATCH /part-change-log/{id}``: only the fields sent change; ``null`` clears a link."""

    expected_version: int = Field(..., ge=1)
    description: Optional[str] = Field(None, min_length=1, max_length=TEXT_MAX_LENGTH)


class PartChangeRespondRequest(_Body):
    expected_version: int = Field(..., ge=1)
    response_text: str = Field(..., min_length=1, max_length=TEXT_MAX_LENGTH)
    decision: Optional[SuggestionDecision] = Field(None, description="Move the suggestion to this status")


class PartChangeImplementedRequest(_Body):
    expected_version: int = Field(..., ge=1)
    implemented_by_entry_id: int = Field(..., ge=1, description="The engineering change on this part that did it")
    note: Optional[str] = Field(None, max_length=TEXT_MAX_LENGTH)


class PartChangeVerifyRequest(_Body):
    expected_version: int = Field(..., ge=1)
    work_order_id: int = Field(..., ge=1, description="A live work order for this part, on which the change was seen")
    unit_number: Optional[str] = Field(None, max_length=50, description="Must equal the work order's unit number")
    note: Optional[str] = Field(None, max_length=TEXT_MAX_LENGTH)


class PartChangeWithdrawRequest(_Body):
    expected_version: int = Field(..., ge=1)
    reason: str = Field(..., min_length=1, max_length=TEXT_MAX_LENGTH)


class PartChangeSupersedeRequest(_Body):
    expected_version: int = Field(..., ge=1)
    reason: str = Field(..., min_length=1, max_length=TEXT_MAX_LENGTH)
    superseded_by_entry_id: Optional[int] = Field(None, ge=1, description="The engineering change that replaces it")


class PartChangeEventResponse(UTCModel):
    id: int
    entry_id: int
    kind: str
    from_status: Optional[str] = None
    to_status: Optional[str] = None
    body: Optional[str] = None
    decision: Optional[str] = None
    work_order_id: Optional[int] = None
    work_order_number: Optional[str] = None
    unit_number: Optional[str] = None
    actor_id: Optional[int] = None
    actor_name: Optional[str] = None
    legacy_initials: Optional[str] = None
    occurred_on: Optional[date] = None
    changes: Dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class PartChangeEntryResponse(UTCModel):
    id: int
    label: str
    part_id: int
    part_number: Optional[str] = None
    part_revision: str
    kind: str
    status: str
    title: Optional[str] = None
    description: str
    find_number: Optional[str] = None
    component_part_id: Optional[int] = None
    component_part_number: Optional[str] = None
    bom_item_id: Optional[int] = None
    laser_nest_id: Optional[int] = None
    laser_nest_revision_id: Optional[int] = None
    document_id: Optional[int] = None
    # Only when the caller may open the document; a restricted title is never echoed.
    document_title: Optional[str] = None
    work_order_id: Optional[int] = None
    work_order_number: Optional[str] = None
    unit_number: Optional[str] = None
    eco_id: Optional[int] = None
    eco_number: Optional[str] = None
    implemented_by_entry_id: Optional[int] = None
    superseded_by_entry_id: Optional[int] = None
    scope: str
    author_id: Optional[int] = None
    author_name: Optional[str] = None
    legacy_initials: Optional[str] = None
    occurred_on: date
    verified_by: Optional[int] = None
    verified_by_name: Optional[str] = None
    verified_at: Optional[datetime] = None
    verified_work_order_id: Optional[int] = None
    verified_work_order_number: Optional[str] = None
    verified_unit_number: Optional[str] = None
    response_text: Optional[str] = None
    response_by: Optional[int] = None
    response_by_name: Optional[str] = None
    response_on: Optional[date] = None
    source: str
    created_by: Optional[int] = None
    created_at: datetime
    updated_at: datetime
    version: int


class PartChangeEntryDetail(PartChangeEntryResponse):
    events: List[PartChangeEventResponse] = Field(default_factory=list)


class PartChangeEntryList(UTCModel):
    items: List[PartChangeEntryResponse]
    total: int
    status_counts: Dict[str, int]
