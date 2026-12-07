"""Request / response contracts for Labor Review (``/shop-floor/time-entries``).

The list read (``GET /shop-floor/time-entries``) and the supervisor clock-out verb
(``POST /shop-floor/time-entries/{id}/set-clock-out``). The logic lives in
``app/services/labor_review_service.py``; these are the wire shapes only.
"""

from datetime import date, datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.base import UTCModel

# The review flags the list computes per entry. Kept as one closed vocabulary so the page can
# render a chip per value and a CSV column can carry them verbatim.
LaborReviewFlag = Literal[
    "open_past_shift_end",
    "long_entry",
    "overlap",
    "open_on_closed_work",
    "long_zero_pieces",
    "backfill",
]

LaborReviewStatus = Literal["open", "closed"]

# Labor AI (migration 137). The verdict vocabulary is ``labor_ai_types.Verdict``; a view narrows
# the list by EFFECTIVE verdict (``labor_ai_assessment_service.effective_verdict``).
LaborAiVerdictLiteral = Literal["auto_approvable", "auto_closable", "needs_review", "no_opinion"]
LaborReviewView = Literal["all", "needs_you", "ready"]
LaborAiActivityFilter = Literal["closed", "approved"]
MAX_BULK_APPROVE_ITEMS = 200


class LaborAiStandardRef(UTCModel):
    """The learned standard an assessment compared against (display only)."""

    key_kind: str
    label: str
    unit: str
    n_jobs: int
    hours_per_unit: Optional[float] = None
    band_low_per_unit: Optional[float] = None
    band_high_per_unit: Optional[float] = None


class LaborAiAssessmentOut(UTCModel):
    """Labor AI's read of one unapproved entry (pure; computed on read, never stored)."""

    verdict: LaborAiVerdictLiteral
    effective_verdict: LaborAiVerdictLiteral
    reasons: List[str] = Field(default_factory=list)
    explanation: str = ""
    confidence: float = 0.0
    suggested_clock_out: Optional[datetime] = None
    suggestion_action: Optional[Literal["close", "correct"]] = None
    one_click: bool = False
    anchor: Optional[str] = None
    lower_bound: Optional[datetime] = None
    upper_bound: Optional[datetime] = None
    expected_hours: Optional[float] = None
    standard: Optional[LaborAiStandardRef] = None
    action_due_at: Optional[datetime] = None
    will_act_automatically: bool = False
    closed_by_labor_ai: bool = False
    approved_by_labor_ai: bool = False


class LaborReviewEntry(UTCModel):
    """One time entry as Labor Review shows it."""

    id: int
    version: int
    user_id: int
    employee_name: Optional[str] = None
    employee_id: Optional[str] = None
    work_order_id: Optional[int] = None
    work_order_number: Optional[str] = None
    work_order_status: Optional[str] = None
    operation_id: Optional[int] = None
    operation_number: Optional[str] = None
    operation_name: Optional[str] = None
    operation_status: Optional[str] = None
    work_center_id: Optional[int] = None
    work_center_name: Optional[str] = None
    entry_type: Optional[str] = None
    source: Optional[str] = None
    clock_in: datetime
    clock_out: Optional[datetime] = None
    duration_hours: Optional[float] = Field(None, description="Stored hours; null while the entry is open.")
    elapsed_hours: float = Field(..., description="Closed: the stored duration. Open: clock-in to now.")
    is_open: bool
    quantity_produced: float = 0.0
    quantity_scrapped: float = 0.0
    approved: Optional[datetime] = None
    approved_by: Optional[int] = None
    approved_by_name: Optional[str] = None
    production_day: date
    shift_name: Optional[str] = None
    shift_end: Optional[datetime] = Field(
        None, description="End of the shift the entry started in (the close dialog's default time), if any."
    )
    flags: List[LaborReviewFlag] = Field(default_factory=list)
    can_approve: bool = Field(False, description="The caller may approve this entry now (closed, not their own).")
    can_unapprove: bool = Field(False, description="The caller may clear this entry's approval (not their own).")
    can_set_clock_out: bool = Field(
        False, description="The caller may set this entry's clock-out (approver role, unapproved, not their own)."
    )
    # Labor AI provenance (migration 137; additive, null before 137).
    clock_out_source: Optional[str] = None
    approval_source: Optional[str] = None
    still_working_confirmed_at: Optional[datetime] = None
    operator_stopped_confirmed_at: Optional[datetime] = None
    labor_ai: Optional[LaborAiAssessmentOut] = Field(
        None, description="Labor AI's read of this entry; null when approved, a break, or Labor AI is off."
    )
    # Owner ruling B (2026-12-07): derived on every read, never stored.
    backfill_detected: bool = Field(
        False,
        description=(
            "The entry was recorded after the work (sheets or pieces booked in a near-zero clock), found "
            "automatically. It is approvable by the basic checks and never used for learning."
        ),
    )
    backfill_signal: Optional[Literal["laser_instant", "far_below_learned", "quick_chain"]] = Field(
        None,
        description=(
            "Why it was detected: laser_instant (a laser nest closed in under 2 min and under 1 min per sheet), "
            "far_below_learned (under 10% of the learned low edge per unit), quick_chain (3+ quick entries by the "
            "same person on different operations, clock-ins within 10 min)."
        ),
    )


class LaborReviewListResponse(UTCModel):
    items: List[LaborReviewEntry]
    total: int
    page: int
    page_size: int
    has_next: bool
    start_date: Optional[date] = Field(None, description="First production day read; null = no lower bound.")
    end_date: Optional[date] = Field(None, description="Last production day read; null = no upper bound.")
    flag_counts: Dict[str, int] = Field(
        default_factory=dict, description="Entries carrying each flag across every page of the filtered result."
    )
    long_entry_hours: float
    long_zero_pieces_hours: float
    # Labor AI (migration 137; additive).
    ai_counts: Dict[str, int] = Field(
        default_factory=dict, description="Entries per EFFECTIVE Labor AI verdict, before view / verdict narrowing."
    )
    labor_ai_enabled: bool = False
    labor_ai_auto_approve: bool = False
    labor_ai_auto_close: bool = False
    labor_ai_sweep_stale: bool = False


class TimeEntryApprovalRequest(BaseModel):
    """Optional body of approve / unapprove: the entry's version as the approver last read it."""

    version: Optional[int] = Field(
        None,
        ge=1,
        description="The entry's version as last read; when given, a stale one is refused 409.",
    )

    model_config = ConfigDict(extra="forbid")


class SetClockOutRequest(BaseModel):
    """A supervisor's stated clock-out for another person's unapproved time entry."""

    clock_out: datetime = Field(..., description="The time the person actually stopped (UTC; naive is read as UTC).")
    reason: str = Field(..., min_length=1, max_length=500, description="Why the clock-out is being set.")
    version: int = Field(..., ge=1, description="The entry's version as last read; a stale one is refused 409.")
    accepted_labor_ai_suggestion: bool = Field(
        False,
        description="True when the person used Labor AI's Accept suggestion. It only labels Labor AI's ledger row.",
    )

    model_config = ConfigDict(extra="forbid")

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("A reason is required")
        return stripped


class HoursRederivation(UTCModel):
    """What the verb did to the stored operation and work-order hours."""

    applied: bool
    skipped_reason: Optional[str] = None
    hours_delta: float = Field(..., description="Change in this entry's own hours (new minus old).")
    operation_bucket: Optional[Literal["setup", "run"]] = None
    operation_hours_before: Optional[float] = None
    operation_hours_after: Optional[float] = None
    work_order_hours_before: Optional[float] = None
    work_order_hours_after: Optional[float] = None
    job_cost_recomputed: bool = False
    actual_cost_recomputed: bool = False


class SetClockOutResponse(UTCModel):
    entry: LaborReviewEntry
    changed: bool
    previous_clock_out: Optional[datetime] = None
    previous_duration_hours: Optional[float] = None
    hours: Optional[HoursRederivation] = None


class BulkApproveItem(BaseModel):
    id: int = Field(..., ge=1)
    version: int = Field(..., ge=1, description="The entry's version as last read; a stale one is refused.")

    model_config = ConfigDict(extra="forbid")


class BulkApproveRequest(BaseModel):
    """``POST /shop-floor/time-entries/bulk-approve``: 1..200 distinct entries, each with its version."""

    items: List[BulkApproveItem] = Field(..., min_length=1, max_length=MAX_BULK_APPROVE_ITEMS)

    model_config = ConfigDict(extra="forbid")

    @field_validator("items")
    @classmethod
    def _unique_ids(cls, value: List[BulkApproveItem]) -> List[BulkApproveItem]:
        ids = [item.id for item in value]
        if len(set(ids)) != len(ids):
            raise ValueError("Each time entry may appear only once")
        return value


class BulkApproveResult(UTCModel):
    id: int
    outcome: Literal["approved", "already_approved", "refused"]
    status_code: int
    detail: Optional[str] = None
    entry: Optional[Dict[str, Any]] = None


class BulkApproveResponse(UTCModel):
    results: List[BulkApproveResult]
    approved: int
    refused: int
