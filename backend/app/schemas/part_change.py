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
# A create's idempotency key (mirrors app.models.part_change.REQUEST_KEY_*; the DB CHECK bounds the
# length, this pattern the charset).
REQUEST_KEY_PATTERN = r"^[A-Za-z0-9_-]{8,80}$"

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
    request_key: Optional[str] = Field(
        None,
        min_length=8,
        max_length=80,
        pattern=REQUEST_KEY_PATTERN,
        description=(
            "Optional idempotency key (8-80 of A-Z a-z 0-9 _ -). Re-sending the same key returns the entry it "
            "created (200) instead of a second one; a key another person used is 409."
        ),
    )


class PartChangeFloorSuggestionCreate(_Body):
    """Body of ``POST /shop-floor/operations/{operation_id}/change-suggestions`` (PR 5a).

    Only the person's words: the part, work order, unit, component, BOM line and laser nest are all
    derived on the server from the operation, never sent.
    """

    description: str = Field(..., min_length=1, max_length=TEXT_MAX_LENGTH, description="What should change, and why")
    title: Optional[str] = Field(None, max_length=TITLE_MAX_LENGTH)
    request_key: Optional[str] = Field(
        None,
        min_length=8,
        max_length=80,
        pattern=REQUEST_KEY_PATTERN,
        description=(
            "Optional idempotency key (8-80 of A-Z a-z 0-9 _ -). Re-sending the same key from the same job returns "
            "the suggestion it created (200) instead of a second one; a key another person used is 409."
        ),
    )
    photo_document_id: Optional[int] = Field(
        None,
        gt=0,
        description=(
            "Optional photo, uploaded first by the same person to "
            "POST /shop-floor/operations/{operation_id}/change-suggestions/photo on the same job (404 otherwise). "
            "Kept as separate evidence on the suggestion, never as its drawing link."
        ),
    )


class PartBomChangeBump(_Body):
    """The optional component bump of ``POST /parts/{part_id}/change-log``.

    It moves the BOM line's COMPONENT (never the unit) to ``new_revision``. ``expected_current_revision``
    is the component revision the caller saw (409 when it moved). When other live assemblies also use
    the component, every one of them must be listed in ``confirm_used_on_part_ids`` (409 naming the
    ones missing) -- the where-used confirmation.
    """

    new_revision: str = Field(..., min_length=1, max_length=20, description="The component's new revision label")
    reason: str = Field(
        ...,
        min_length=1,
        max_length=2000,
        description="Why the component's revision changes. Required, and separate from the change description.",
    )
    expected_current_revision: str = Field(
        ..., min_length=1, max_length=20, description="The component's revision as you saw it (409 if it changed)"
    )
    confirm_used_on_part_ids: List[int] = Field(
        default_factory=list,
        max_length=500,
        description="The OTHER assemblies (part ids) using this component that you confirmed the bump for",
    )


class PartBomChangeCreate(_Body):
    """Body of ``POST /parts/{part_id}/change-log``: an engineering change recorded from a line of the part's BOM.

    The line's find number and component are taken from the line (never sent). ``bump`` optionally
    moves that component to a new revision in the same transaction.
    """

    bom_item_id: int = Field(..., ge=1, description="A line of this part's live BOM (released BOMs included)")
    description: str = Field(..., min_length=1, max_length=TEXT_MAX_LENGTH)
    title: Optional[str] = Field(None, max_length=TITLE_MAX_LENGTH)
    laser_nest_id: Optional[int] = Field(None, ge=1)
    laser_nest_revision_id: Optional[int] = Field(None, ge=1, description="A revision of the linked laser nest")
    document_id: Optional[int] = Field(
        None,
        ge=1,
        description="A document you can open, linked to this part, to the line's component, or to no part (422 else)",
    )
    work_order_id: Optional[int] = Field(None, ge=1)
    unit_number: Optional[str] = Field(None, max_length=50)
    eco_id: Optional[int] = Field(None, ge=1)
    scope: Optional[EntryScope] = Field(None, description="all_units (default) or this_unit_only (needs unit_number)")
    occurred_on: Optional[date] = Field(None, description="The day the change happened; defaults to today")
    request_key: Optional[str] = Field(
        None,
        min_length=8,
        max_length=80,
        pattern=REQUEST_KEY_PATTERN,
        description="Optional idempotency key, as on POST /part-change-log (a same-author retry returns 200)",
    )
    bump: Optional[PartBomChangeBump] = Field(None, description="Also move the line's component to a new revision")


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
    work_order_id: int = Field(
        ...,
        ge=1,
        description=(
            "A live, released work order on which the change was seen: one for this part, for the change's "
            "component, or the laser work order that carries the change's nest"
        ),
    )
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


class PartChangeNestLink(UTCModel):
    """Where an entry's laser nest is now (PR 6b).

    ``part_change_entries.laser_nest_id`` is ``ON DELETE SET NULL`` (a nest-package re-import
    physically deletes nests); the append-only ``laser_nest_revision_id`` outlives it, so the link is
    found again through that revision's snapshot (``resolved_via`` ``revision``). ``laser_nest_id``
    is set only while the nest is live on a live work order (``nest_exists``).
    """

    laser_nest_id: Optional[int] = None
    nest_exists: bool
    resolved_via: str = Field(..., description="'nest' (the entry's own nest id) or 'revision' (through the revision)")
    nest_label: str
    cnc_number: Optional[str] = None
    current_revision: Optional[str] = Field(None, description="The nest's revision label now, when the row exists")
    revision_label: Optional[str] = Field(None, description="The linked revision's label")
    work_order_number: Optional[str] = Field(None, description="The revision's work-order snapshot")
    template_id: Optional[int] = None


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
    # The component's revision when the entry was recorded, and (PR 4c) the revision row it produced.
    component_revision: Optional[str] = None
    component_part_revision_id: Optional[int] = None
    bom_item_id: Optional[int] = None
    laser_nest_id: Optional[int] = None
    laser_nest_revision_id: Optional[int] = None
    # PR 6b: the nest resolved live, or through the revision when the nest row is gone.
    laser_nest_link: Optional[PartChangeNestLink] = None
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
    # Same-as reads (PR 10a, ``include_same_as=true`` on ``GET /parts/{part_id}/change-log``): which
    # member of the part's same-as group the row came from -- the component when it is a member, else
    # the part. Null on every other read.
    member_part_id: Optional[int] = None
    member_part_number: Optional[str] = None
    # PR 10b: the entry this row is a carried copy of (a change carried to a same-as part), else null.
    carried_from_entry_id: Optional[int] = None
    carried_from_label: Optional[str] = None
    # Unit change log PR 13, on the change-log LIST read only (``GET /parts/{id}/change-log`` and
    # ``GET /part-change-log/``): how many times this change was verified on a job built at its old
    # revision since the revision change sent it back for re-confirmation (``verified`` events from
    # ``needs_reconfirmation``). 0 when never; null on every other read.
    old_revision_verifications: Optional[int] = None


class PartChangeNestWorkOrder(UTCModel):
    """A live laser work order that carries the entry's nest -- where a nest change can be verified."""

    id: int
    work_order_number: str
    unit_number: Optional[str] = None
    status: Optional[str] = None


class PartChangeCarriedFrom(UTCModel):
    """The source a carried copy was made from (PR 10b): enough to say "source withdrawn"."""

    entry_id: int
    label: str
    part_id: int
    part_number: Optional[str] = None
    component_part_id: Optional[int] = None
    component_part_number: Optional[str] = None
    status: str


class PartChangeCarriedTo(UTCModel):
    """One copy of this entry carried to a same-as part (PR 10b)."""

    entry_id: int
    label: str
    component_part_id: int
    component_part_number: Optional[str] = None
    unit_part_id: int
    unit_part_number: Optional[str] = None
    status: str


class PartChangeEntryDetail(PartChangeEntryResponse):
    events: List[PartChangeEventResponse] = Field(default_factory=list)
    carried_from: Optional[PartChangeCarriedFrom] = None
    carried_to: List[PartChangeCarriedTo] = Field(default_factory=list)
    # PR 10b, owner Q12: on a carried copy, the people who wrote the SOURCE (its author and everyone with a
    # ``recorded`` / ``edited`` event on it). None of them may verify the copy (403); the client reads this
    # list rather than re-deriving the rule. Empty on an entry that is not a copy.
    carried_from_writer_ids: List[int] = Field(default_factory=list)
    # A kiosk suggestion's photo (PR 5c): both only when the caller may open it.
    photo_document_id: Optional[int] = None
    photo_document_title: Optional[str] = None
    nest_work_orders: List[PartChangeNestWorkOrder] = Field(
        default_factory=list,
        description="The live laser work order(s) carrying the entry's nest (verify may name one); empty without a nest.",
    )


class PartBomChangeRecordResponse(PartChangeEntryDetail):
    """``POST /parts/{part_id}/change-log`` only (PR 11): the entry's detail, plus what its component bump carried.

    A strict superset of :class:`PartChangeEntryDetail` by subclassing; the shared detail model (the
    entry-detail GET's) does not grow the field.
    """

    component_carried_forward_entry_ids: List[int] = Field(
        default_factory=list,
        description=(
            "The COMPONENT's open all-units engineering changes the bump sent back for re-confirmation, in id "
            "order; read from the record, so a request_key replay answers the same ids. Empty without a bump."
        ),
    )


class PartChangeEntryList(UTCModel):
    items: List[PartChangeEntryResponse]
    total: int
    status_counts: Dict[str, int]


class PartChangeWorkOrderUnverified(UTCModel):
    """The unverified engineering changes that flag one work order (the office "changed -- verify" chip)."""

    work_order_id: int
    work_order_number: str
    unit_number: Optional[str] = None
    # Static text when the verify verb would refuse THIS job whatever the change (draft or cancelled);
    # None when the job itself can carry a verification.
    verify_blocked_reason: Optional[str] = None
    # True when the caller's role may verify and the session is not badge-only. The per-change
    # independence rule (never the author or an editor) is still the verb's, answered 403 there.
    can_verify: bool = False
    items: List[PartChangeEntryResponse] = Field(default_factory=list)


class PartChangeFloorPhotoResponse(UTCModel):
    """``POST /shop-floor/operations/{operation_id}/change-suggestions/photo``: the stored photo document."""

    document_id: int
    document_number: str
    file_name: Optional[str] = None
    mime_type: Optional[str] = None
    file_size: Optional[int] = None


class PartChangeFloorFlag(UTCModel):
    """One unverified engineering change flagged on a job (``services/part_change_floor_view``). Label and
    title only -- never the description (owner Q4)."""

    entry_id: int
    # The part whose log holds the entry (the parent assembly for a component change).
    part_id: int
    label: str
    title: Optional[str] = None
    scope: str
    # Which viewer tab the change belongs on: "drawing" or "nest".
    target: str
    version: int
    find_number: Optional[str] = None
    component_part_number: Optional[str] = None
    # The date the change happened (the entry's occurred_on), not an instant.
    recorded_on: Optional[date] = None
    # "recorded" (a change to verify on any running job) or "needs_reconfirmation" (unit change log PR 13:
    # the part has moved to a new revision since; flagged only on a job released before that move, to
    # verify that job was built per the change while engineering re-confirms it for the new revision).
    status: Optional[str] = None
    # The part revision the change was recorded at (the entry's part_revision); null on some legacy rows.
    revision: Optional[str] = None


class PartChangeReconfirmRequest(_Body):
    """Body of ``POST /part-change-log/{entry_id}/reconfirm`` (PR 7b): answer a carried-forward change."""

    expected_version: int = Field(..., ge=1)
    decision: Literal["still_needed", "obsolete"] = Field(
        ...,
        description="still_needed: record it again at the part's current revision (this entry is superseded by "
        "the new one); obsolete: withdraw it.",
    )
    reason: str = Field(..., min_length=1, max_length=TEXT_MAX_LENGTH)


class MySuggestionItem(UTCModel):
    """One of the caller's own floor suggestions, as a kiosk shows it (PR 8,
    ``GET /shop-floor/my-change-suggestions``; ``services/part_change_my_suggestions``).

    Never the description, the photo or the author: the reader is the author, and the rows are shown
    on a shared screen. ``response_text`` is the office's latest answer. For a crew-station badge token
    minted without a PIN the whole response snapshot (``response_text``, ``response_by_name``,
    ``response_on``, ``responded_at``) is ``None`` and ``response_text_withheld`` is true.
    """

    id: int
    label: str
    title: Optional[str] = None
    status: str
    part_number: Optional[str] = None
    part_revision: Optional[str] = None
    work_order_number: Optional[str] = None
    unit_number: Optional[str] = None
    created_at: datetime
    # True when the office has answered, whether or not the text rides on this payload.
    has_response: bool = False
    response_text: Optional[str] = None
    response_text_withheld: bool = False
    response_by_name: Optional[str] = None
    # The day of the latest response (company-local date); the exact instant is responded_at.
    response_on: Optional[date] = None
    # The created_at of the latest LIVE responded event; None when the only answer came from the workbook.
    responded_at: Optional[datetime] = None
    # The latest live responded / status_changed event, else created_at: the window's and the sort's clock.
    last_activity_at: datetime
    has_new_response: bool = False


class MySuggestionsResponse(UTCModel):
    """``GET /shop-floor/my-change-suggestions``: the caller's own floor suggestions. The counts cover the
    whole window, not only the ``items`` page."""

    items: List[MySuggestionItem]
    # open + under_review + approved (wider than the office tab's open-suggestion count, which excludes approved).
    open_count: int
    new_response_count: int
    server_time: datetime


CarryOutcome = Literal["created", "already_carried", "skipped_inactive", "skipped_deleted"]


class PartChangeCarryTarget(_Body):
    """One same-as part to carry the change to, and the unit (an assembly) the copy is recorded on."""

    component_part_id: int = Field(..., ge=1, description="Another member of the source part's same-as group")
    unit_part_id: int = Field(
        ..., ge=1, description="The assembly whose ACTIVE BOM lists component_part_id; the copy is recorded on it"
    )


class PartChangeCarryRequest(_Body):
    """Body of ``POST /part-change-log/{entry_id}/carry`` (PR 10b)."""

    expected_version: int = Field(..., ge=1, description="The source entry's version as you saw it (409 if it moved)")
    reason: str = Field(..., min_length=1, max_length=TEXT_MAX_LENGTH)
    targets: List[PartChangeCarryTarget] = Field(..., min_length=1, max_length=50)


class PartChangeCarryOutcome(UTCModel):
    """What the carry did for one target. ``entry_id`` / ``label`` / ``status`` name the copy it created, or
    -- ``already_carried`` -- the copy that already holds the slot (with that copy's unit, which may differ
    from the unit asked for this time)."""

    component_part_id: int
    component_part_number: Optional[str] = None
    unit_part_id: int
    unit_part_number: Optional[str] = None
    outcome: CarryOutcome
    entry_id: Optional[int] = None
    label: Optional[str] = None
    status: Optional[str] = None
    existing_unit_part_id: Optional[int] = None
    existing_unit_part_number: Optional[str] = None
    # Links of the source that were not carried because they no longer pass (``eco_id``, ``document_id``).
    dropped_links: List[str] = Field(default_factory=list)
    # True when the unit's active BOM lists the part on several lines: the copy names no line / find #.
    ambiguous_bom_line: bool = False
    # Created copies only: False when no live, released, unfinished work order for the unit or the part
    # could verify it today (advisory; the verify verb decides).
    verifiable_now: Optional[bool] = None


class PartChangeCarryResult(UTCModel):
    """``POST /part-change-log/{entry_id}/carry``: the source (unchanged) and one outcome per target."""

    source: PartChangeEntryDetail
    outcomes: List[PartChangeCarryOutcome]
