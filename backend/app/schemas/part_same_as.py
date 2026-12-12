"""Request / response contracts for same-as groups (unit change log PR 10a, migration 145).

A same-as group is a set of parts a PERSON asserted are the identical physical item (owner decision
Q1, 2026-12-11). Writes go through ``services/part_same_as_service.py``; see its docstring for the
gates and refusals. Request bodies forbid unknown fields.
"""

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.base import UTCModel

REASON_MAX_LENGTH = 2000
CANDIDATE_DEFAULT_LIMIT = 25
CANDIDATE_MAX_LIMIT = 100

# The closed vocabulary of candidate hints. Hints only: nothing is proposed, scored or pre-selected.
CandidateSignal = Literal["customer", "name", "find_number", "splice_group", "customer_part_number"]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PartSameAsLinkRequest(_Body):
    other_part_id: int = Field(..., ge=1, description="The part to link with this one")
    reason: str = Field(
        ..., min_length=1, max_length=REASON_MAX_LENGTH, description="Why they are the same item, e.g. same DXF"
    )
    expected_group_version: Optional[int] = Field(
        None,
        ge=1,
        description=(
            "The ``version`` of the group either part is already in, as you last read it (409 when it moved). "
            "Leave out when neither part is grouped."
        ),
    )


class PartSameAsUnlinkRequest(_Body):
    reason: str = Field(..., min_length=1, max_length=REASON_MAX_LENGTH)
    expected_version: int = Field(
        ..., ge=1, description="The group's ``version`` as you last read it (409 when it moved)"
    )


class PartSameAsUnit(UTCModel):
    """A live assembly whose live BOM lists the part (what ``GET /parts/{id}/where-used`` shows)."""

    part_id: int
    part_number: str


class PartSameAsMemberResponse(UTCModel):
    member_id: int
    part_id: int
    part_number: str
    revision: Optional[str] = None
    name: str
    part_type: str
    customer_id: Optional[int] = None
    customer_name: Optional[str] = None
    is_active: bool
    is_deleted: bool
    units: List[PartSameAsUnit] = Field(default_factory=list)
    reason: str
    added_by: int
    added_by_name: Optional[str] = None
    added_at: datetime


class PartSameAsGroupResponse(UTCModel):
    id: int
    label: Optional[str] = None
    note: Optional[str] = None
    version: int
    created_by: int
    created_by_name: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    members: List[PartSameAsMemberResponse] = Field(default_factory=list)


class PartSameAsRead(UTCModel):
    """``group`` is null when the part is in no same-as group."""

    part_id: int
    group: Optional[PartSameAsGroupResponse] = None


class PartSameAsCandidate(UTCModel):
    """A part a person MAY link, with the hints that match. Never a proposal: the person picks."""

    part_id: int
    part_number: str
    revision: Optional[str] = None
    name: str
    customer_id: Optional[int] = None
    customer_name: Optional[str] = None
    units: List[PartSameAsUnit] = Field(default_factory=list)
    signals: List[CandidateSignal] = Field(default_factory=list)
    matching_find_numbers: List[str] = Field(default_factory=list)
    # Set when the candidate is already in a group (this part is then ungrouped): linking adds this
    # part to that group, so send ``same_as_group_version`` as ``expected_group_version``.
    same_as_group_id: Optional[int] = None
    same_as_group_version: Optional[int] = None


class PartSameAsCandidateList(UTCModel):
    part_id: int
    items: List[PartSameAsCandidate] = Field(default_factory=list)
    total: int
    truncated: bool
    limit: int
    # Why this part itself cannot be linked (deleted, inactive, not manufactured); ``items`` is then empty.
    blocked_reason: Optional[str] = None
