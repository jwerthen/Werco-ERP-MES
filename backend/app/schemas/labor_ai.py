"""Labor AI request / response contracts: settings, state, preview, run, summary, learned standards.

Responses inherit ``UTCModel`` (datetimes serialize as UTC ``Z``). Requests are sealed with
``extra="forbid"``: a misspelled setting is a 422, never silently ignored. Approval
thresholds, confidence cut-offs and the circuit breaker are CODE constants and deliberately
absent here, so an Admin cannot widen them.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.base import UTCModel

MAX_BREAK_WINDOWS = 6
MAX_SINGLE_JOB_WORK_CENTERS = 200


class LaborAiBreakWindow(BaseModel):
    """One company-local daily window (lunch, a break) the learner leaves out of learned times."""

    model_config = ConfigDict(extra="forbid")

    start_minute: int = Field(..., ge=0, le=1439)
    minutes: int = Field(..., ge=1, le=120)


class LaborAiSettingsUpdate(BaseModel):
    """``PUT /labor-ai/settings``: every field optional except the CAS ``version`` (0 creates the row).

    ``single_job_work_center_ids``: an explicit ``null`` restores the default (no single-job
    work center -- owner ruling 2026-12-07); a list replaces it (every id must name an active work
    center of the company -- 422 otherwise). ``learning_break_windows``: ``null`` or ``[]``
    clears them.
    """

    model_config = ConfigDict(extra="forbid")

    version: int = Field(..., ge=0)
    enabled: Optional[bool] = None
    operator_prompts: Optional[bool] = None
    supervisor_alerts: Optional[bool] = None
    fill_estimates: Optional[bool] = None
    auto_approve: Optional[bool] = None
    auto_close: Optional[bool] = None
    single_job_work_center_ids: Optional[List[int]] = Field(default=None, max_length=MAX_SINGLE_JOB_WORK_CENTERS)
    auto_close_grace_minutes: Optional[int] = Field(default=None, ge=60, le=720)
    still_working_hold_minutes: Optional[int] = Field(default=None, ge=15, le=480)
    auto_approve_after_hours: Optional[float] = Field(default=None, ge=0, le=168)
    learning_break_windows: Optional[List[LaborAiBreakWindow]] = Field(default=None, max_length=MAX_BREAK_WINDOWS)

    @field_validator("single_job_work_center_ids")
    @classmethod
    def _unique_ids(cls, value: Optional[List[int]]) -> Optional[List[int]]:
        if value is None:
            return value
        if len(set(value)) != len(value):
            raise ValueError("single_job_work_center_ids must not repeat a work center")
        if any(wc_id <= 0 for wc_id in value):
            raise ValueError("single_job_work_center_ids must be positive ids")
        return sorted(value)

    @field_validator("auto_approve_after_hours")
    @classmethod
    def _finite(cls, value: Optional[float]) -> Optional[float]:
        if value is not None and value != value:  # NaN
            raise ValueError("auto_approve_after_hours must be a number")
        return value


class LaborAiWorkCenterRef(UTCModel):
    id: int
    name: str


class LaborAiStateOut(UTCModel):
    last_learned_at: Optional[datetime] = None
    last_learn_summary: Optional[Dict[str, Any]] = None
    last_sweep_at: Optional[datetime] = None
    last_sweep_summary: Optional[Dict[str, Any]] = None
    # True when the background sweep has never run or last ran more than an hour ago.
    sweep_stale: bool = True


class LaborAiSettingsResponse(UTCModel):
    """``GET /labor-ai/settings``. ``version`` is 0 when no row exists (the defaults are shown)."""

    version: int
    enabled: bool
    operator_prompts: bool
    supervisor_alerts: bool
    fill_estimates: bool
    auto_approve: bool
    auto_close: bool
    single_job_work_center_ids: Optional[List[int]] = None
    auto_close_grace_minutes: int
    still_working_hold_minutes: int
    auto_approve_after_hours: float
    learning_break_windows: List[LaborAiBreakWindow] = Field(default_factory=list)
    auto_close_enabled_at: Optional[datetime] = None
    updated_by: Optional[int] = None
    updated_by_name: Optional[str] = None
    updated_at: Optional[datetime] = None
    effective_single_job_work_centers: List[LaborAiWorkCenterRef] = Field(default_factory=list)
    state: LaborAiStateOut = Field(default_factory=LaborAiStateOut)
    cron_job_names: List[str] = Field(default_factory=list)


class LaborAiShadowCounts(UTCModel):
    close: int = 0
    approve: int = 0


class LaborAiCloseAccuracy(UTCModel):
    n_edited_or_independent: int
    median_abs_minutes: float
    p90_abs_minutes: float


class LaborAiPreviewResponse(UTCModel):
    """``GET /labor-ai/preview``: what Labor AI would do right now (pure read)."""

    would_close_now: int = 0
    would_close_hard: int = 0
    would_approve_now: int = 0
    backlog_open_due: int = 0
    needs_review: int = 0
    shadow_last_7_days: LaborAiShadowCounts = Field(default_factory=LaborAiShadowCounts)
    # Null below 20 comparable rows.
    close_accuracy: Optional[LaborAiCloseAccuracy] = None
    acceptance_rate: Optional[float] = None


class LaborAiLearnSummary(UTCModel):
    keys: int = 0
    samples: int = 0
    operations_considered: int = 0
    entries_considered: int = 0
    rejected_by_reason: Dict[str, int] = Field(default_factory=dict)
    keys_by_kind: Dict[str, int] = Field(default_factory=dict)
    window_days: int = 0
    busy: bool = False


class LaborAiFillSummary(UTCModel):
    filled: int = 0
    refreshed: int = 0
    skipped_no_standard: int = 0
    skipped_stale: int = 0
    skipped_audit: int = 0
    skipped_ineligible: int = 0
    disabled: bool = False


class LaborAiRunResponse(UTCModel):
    """``POST /labor-ai/run``: learn -> nightly fill -> sweep (alerts skipped)."""

    learned: Optional[LaborAiLearnSummary] = None
    fill: Optional[LaborAiFillSummary] = None
    sweep: Optional[Dict[str, Any]] = None
    disabled: bool = False


class LaborAiLast7Days(UTCModel):
    auto_closed: int = 0
    auto_approved: int = 0
    reverted: int = 0
    overridden: int = 0
    shadow_would_close: int = 0
    shadow_would_approve: int = 0
    accepted: int = 0
    edited: int = 0


class LaborAiStandardsCounts(UTCModel):
    total: int = 0
    laser_programs: int = 0
    part_operations: int = 0
    newest_sample_at: Optional[datetime] = None


class LaborAiSummaryResponse(UTCModel):
    enabled: bool
    auto_approve: bool
    auto_close: bool
    state: LaborAiStateOut = Field(default_factory=LaborAiStateOut)
    needs_review_open: int = 0
    needs_review_closed: int = 0
    ready_to_approve: int = 0
    last_7_days: LaborAiLast7Days = Field(default_factory=LaborAiLast7Days)
    standards: LaborAiStandardsCounts = Field(default_factory=LaborAiStandardsCounts)


LaborStandardKindLiteral = Literal[
    "laser_program", "laser_file", "laser_sheet_wc", "laser_wc", "part_op_wc", "part_op", "work_center"
]
# The Learned times tab's groups: a laser nest (its own program / file at one laser), a sheet
# size or whole laser, a part's operation, a work center's clock length.
LaborStandardGroupLiteral = Literal["nest", "laser_sheet", "part", "work_center"]
LABOR_STANDARD_GROUP_KINDS: Dict[str, tuple] = {
    "nest": ("laser_program", "laser_file"),
    "laser_sheet": ("laser_sheet_wc", "laser_wc"),
    "part": ("part_op_wc", "part_op"),
    "work_center": ("work_center",),
}


class LaborTimeStandardOut(UTCModel):
    """One learned standard (``GET /labor-ai/standards``). ``samples`` is not exposed."""

    id: int
    key_kind: LaborStandardKindLiteral
    key_text: str
    label: str
    unit: str
    basis: str
    work_center_id: Optional[int] = None
    work_center_name: Optional[str] = None
    part_id: Optional[int] = None
    operation_key: Optional[str] = None
    cnc_number: Optional[str] = None
    material: Optional[str] = None
    thickness: Optional[str] = None
    sheet_size: Optional[str] = None
    n_jobs: int
    n_entries: int
    n_setup_jobs: int
    inconsistent: bool
    hours_per_unit: Optional[float] = None
    band_low_per_unit: Optional[float] = None
    band_high_per_unit: Optional[float] = None
    units_median: Optional[float] = None
    setup_hours_median: Optional[float] = None
    setup_p10: Optional[float] = None
    setup_p90: Optional[float] = None
    entry_hours_median: Optional[float] = None
    entry_hours_p90: Optional[float] = None
    confidence: float
    parent_key_text: Optional[str] = None
    first_sample_at: Optional[datetime] = None
    last_sample_at: Optional[datetime] = Field(None, description="When the newest job this was learned from finished.")
    computed_at: datetime
    learner_version: str
    # Pooled totals over every job the standard keeps (owner ruling A, 2026-12-07): the math
    # behind a laser nest's per-sheet time, shown beside the robust centre ``hours_per_unit``.
    hours_total: Optional[float] = Field(None, description="Total run hours over the jobs learned from.")
    units_total: Optional[float] = Field(None, description="Total units (sheets for a laser key) over those jobs.")
    totals_jobs: Optional[int] = Field(None, description="Jobs the totals cover.")
    pooled_hours_per_unit: Optional[float] = Field(
        None, description="hours_total / units_total -- the pooled per-unit (per-sheet) time."
    )


class LaborTimeStandardListResponse(UTCModel):
    items: List[LaborTimeStandardOut]
    total: int
    page: int
    page_size: int
    has_next: bool
