"""Labor AI vocabularies and value objects (pure; no database, no I/O).

Shipped by P1 on day 1 so the assessment / sweep (P2) and the prompts / jobs (P3) build
against one set of names. Every value here is a closed vocabulary: a reason, anchor or
prompt kind is never free text, and an explanation is built from these by
``labor_ai_explain`` (templated, never a person's name).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Literal, Optional, Tuple

Verdict = Literal["auto_approvable", "auto_closable", "needs_review", "no_opinion"]

LaborAiReason = Literal[
    "within_learned_band",
    "plausible_by_rules",
    "below_learned_band",
    "above_learned_band",
    "outside_history",
    # Owner ruling 2026-12-07: overlapping clocks are routine, so "overlap" and
    # "concurrent_batch" are no longer emitted; they stay because stored decision rows and
    # clients carry them. "overlap_same_machine" is emitted only on an Admin-listed single-job
    # work center (none by default), where a later same-machine clock-in is a handoff.
    "overlap",
    "overlap_same_machine",
    "concurrent_batch",
    "long_entry",
    "long_zero_pieces",
    "backfill_source",
    # Ruling B (2026-12-07): an entry recorded after the work (derived, never persisted).
    "backfill_detected",
    "past_shift_end",
    "idle_no_shift",
    "open_on_closed_work",
    "superseded_same_machine",
    "still_working_confirmed",
    "operator_stopped",
    "estimated_close",
    "closed_by_labor_ai",
    "approval_revoked_by_person",
    "reviewer_own_labor",
    "work_order_deleted",
    "crosses_shift_end",
    "no_quantity",
    "not_operator_closed",
    "too_long_for_rules",
    "insufficient_history",
    "low_confidence",
    "longer_than_usual",
    "conflicting_activity",
    "activity_after_shift_end",
    "automation_backlog",
]

Anchor = Literal[
    "next_clock_in_same_wc",
    "operator_stopped",
    # No longer produced (owner ruling 2026-12-07); kept for stored decision rows.
    "next_clock_in_other_wc",
    "operation_completed_bound",
    "shift_end",
    "learned_duration",
    "last_activity",
    "idle_no_shift",
]

# Anchors that are hard evidence of when the work ended (the breaker never pauses these).
HARD_ANCHORS: Tuple[str, ...] = ("next_clock_in_same_wc", "operator_stopped")

PromptKind = Literal[
    "open_on_closed_work",
    "superseded_same_machine",
    "past_shift_end",
    "longer_than_usual",
    "not_clocked_in",
]

TriggerKind = Literal["sweep", "run_now", "nightly", "laser_import", "manual_nest", "person"]

# Why the learner dropped a completed operation instance (``LearnResult.rejected_by_reason``).
RejectionReason = Literal[
    "no_actual_end",
    "backfill_source",
    "open_entry",
    "estimated_close",
    "estimated_close_person",
    "closed_by_other_action",
    "suspect_long",
    # No longer emitted (owner ruling 2026-12-07: batches are learned); kept for stored summaries.
    "concurrent_batch",
    "no_quantity",
    "no_run",
    "too_short",
    "partial_coverage",
    "split_work_centers",
    # Ruling B (2026-12-07): the operation carries an entry recorded after the work.
    "backfill_detected",
    # A laser operation whose timed entries account for under 90% of its cycled sheets.
    "untimed_sheets",
]

# Effective close source of a closed entry (``labor_samples.classify_close_source``):
# the stored ``TimeEntryClockOutSource`` values plus ``own_completion`` (the entry was closed
# by its own user's completion of the operation -- a real close).
EffectiveCloseSource = Literal[
    "operator", "own_completion", "operation_complete", "operation_hold", "supervisor", "labor_ai"
]

StandardKind = Literal[
    "laser_program", "laser_file", "laser_sheet_wc", "laser_wc", "part_op_wc", "part_op", "work_center"
]

Purpose = Literal["fill", "approve", "veto", "duration"]


@dataclass(frozen=True)
class StandardKey:
    """One key a sample (or a context) maps to: its kind, canonical text, display label and parent."""

    kind: str
    key_text: str
    label: str
    parent_key_text: Optional[str] = None
    parent_kind: Optional[str] = None
    work_center_id: Optional[int] = None
    part_id: Optional[int] = None
    operation_key: Optional[str] = None
    cnc_number: Optional[str] = None
    cnc_file_key: Optional[str] = None
    material: Optional[str] = None
    thickness: Optional[str] = None
    sheet_size: Optional[str] = None


@dataclass(frozen=True)
class OperationContext:
    """What a standard is looked up by, for one operation.

    ``work_center_id``: the sample's dominant entry work center (learner), the entry's work
    center (assessment) or the operation's (fill). ``part_id``: ``component_part_id`` or the
    work order's part. ``operation_key``: digits of ``operation_number``, or
    ``seq:<sequence>:<name>`` when there are none or a sibling shares them.
    """

    work_center_id: Optional[int]
    part_id: Optional[int] = None
    operation_key: Optional[str] = None
    is_laser: bool = False
    cnc_number: Optional[str] = None
    cnc_file_key: Optional[str] = None
    material: Optional[str] = None
    thickness: Optional[str] = None
    sheet_size: Optional[str] = None
    operation_id: Optional[int] = None
    work_center_name: Optional[str] = None


@dataclass(frozen=True)
class ResolvedStandard:
    """A learned standard as a gate saw it (after leave-one-out where it applied)."""

    key_kind: str
    key_text: str
    label: str
    unit: str
    basis: str
    n_jobs: int
    n_entries: int = 0
    n_setup_jobs: int = 0
    inconsistent: bool = False
    log_center: Optional[float] = None
    log_spread: Optional[float] = None
    post_log_mean: Optional[float] = None
    pred_sigma: Optional[float] = None
    hours_per_unit: Optional[float] = None
    band_low_per_unit: Optional[float] = None
    band_high_per_unit: Optional[float] = None
    units_median: Optional[float] = None
    setup_hours_median: Optional[float] = None
    setup_p10: Optional[float] = None
    setup_p90: Optional[float] = None
    entry_hours_median: Optional[float] = None
    entry_hours_p90: Optional[float] = None
    confidence: float = 0.0
    parent_key_text: Optional[str] = None
    # The (leave-child-out) parent centre the posterior shrank toward; None without a parent.
    parent_mu: Optional[float] = None
    shrinkage_k: Optional[float] = None
    sigma0: Optional[float] = None
    beta: float = 1.0
    samples: Tuple[Dict[str, Any], ...] = ()
    hops: int = 0
    loo_op_id: Optional[int] = None
    work_center_id: Optional[int] = None
    part_id: Optional[int] = None
    cnc_number: Optional[str] = None
    last_sample_at: Optional[datetime] = None
    # Pooled over the key's kept jobs (minus a left-out one): sum of hours, sum of units, jobs.
    hours_total: Optional[float] = None
    units_total: Optional[float] = None
    totals_jobs: Optional[int] = None


@dataclass(frozen=True)
class SuccessorRef:
    """The same operator's next clock-in that may end an open entry."""

    time_entry_id: int
    operation_id: Optional[int]
    clock_in: datetime
    operation_name: Optional[str] = None
    same_work_center: bool = True
    valid_handoff: bool = False


@dataclass(frozen=True)
class Assessment:
    """Labor AI's read of one entry (built by ``labor_ai_assessment_service``, P2)."""

    verdict: Verdict
    reasons: Tuple[str, ...] = ()
    explanation: str = ""
    confidence: float = 0.0
    suggested_clock_out: Optional[datetime] = None
    suggestion_action: Optional[Literal["close", "correct"]] = None
    one_click: bool = False
    anchor: Optional[str] = None
    lower_bound: Optional[datetime] = None
    upper_bound: Optional[datetime] = None
    expected_hours: Optional[float] = None
    standard: Optional[ResolvedStandard] = None
    action_due_at: Optional[datetime] = None
    entry_shift_end: Optional[datetime] = None
    prompt_kind: Optional[str] = None
    stale: bool = False
    successor: Optional[SuccessorRef] = None
    evidence: Dict[str, Any] = field(default_factory=dict)
