"""Templated explanations for Labor AI verdicts and suggestions (pure).

Rules (spec 3.8):
* times are company-local ``h:mm AM``; durations read ``34 min`` / ``1.9 h``;
* a standard is named by its ``label`` and its job count;
* EVERY template includes a number, so an explanation is always checkable;
* NO template contains a person's name -- the row already shows the employee. The context
  object has no field that could carry one.

One template per reason / anchor. :func:`explain` picks the template for the first reason
(or the anchor) it has one for; every result is capped at 500 characters.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Dict, Iterable, Optional
from zoneinfo import ZoneInfo

MAX_EXPLANATION_CHARS = 500
ACCEPT_REASON_PREFIX = "Labor AI suggestion: "
AUTO_CLOSE_REASON_PREFIX = "Labor AI closed a forgotten clock: "


@dataclass(frozen=True)
class ExplainContext:
    """The evidence a template may quote. No field may hold a person's name."""

    tz: ZoneInfo
    hours: Optional[float] = None
    units: Optional[float] = None
    unit: str = "unit"
    pieces: Optional[float] = None
    standard_label: Optional[str] = None
    n_jobs: Optional[int] = None
    typical_hours_per_unit: Optional[float] = None
    # Units pooled over the standard's jobs (the "22 sheets" of "(3 jobs, 22 sheets)") and the
    # number of jobs that pool counts -- quoted together so the two can never disagree.
    total_units: Optional[float] = None
    total_jobs: Optional[int] = None
    expected_hours: Optional[float] = None
    band_low_hours: Optional[float] = None
    band_high_hours: Optional[float] = None
    shift_name: Optional[str] = None
    shift_end: Optional[datetime] = None
    clock_in: Optional[datetime] = None
    clock_out: Optional[datetime] = None
    last_activity: Optional[datetime] = None
    suggested: Optional[datetime] = None
    successor_clock_in: Optional[datetime] = None
    work_center_name: Optional[str] = None
    answered_at: Optional[datetime] = None
    elapsed_hours: Optional[float] = None
    overlap_count: Optional[int] = None
    limit_hours: Optional[float] = None
    since: Optional[datetime] = None


def fmt_time(value: Optional[datetime], tz: ZoneInfo) -> str:
    """Naive-UTC (or aware) instant -> company-local ``h:mm AM``."""
    if value is None:
        return "an unknown time"
    aware = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    local = aware.astimezone(tz)
    hour = local.hour % 12 or 12
    return f"{hour}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"


def fmt_hours(hours: Optional[float]) -> str:
    """``34 min`` under an hour, else ``1.9 h``."""
    if hours is None:
        return "an unknown time"
    if hours < 1.0:
        return f"{max(0, round(hours * 60))} min"
    return f"{hours:.1f} h"


def fmt_rate(hours_per_unit: Optional[float], unit: str) -> str:
    """``2.6 min/sheet`` under an hour per unit, else ``1.2 h/unit``."""
    if hours_per_unit is None:
        return f"an unknown time per {unit}"
    if hours_per_unit < 1.0:
        return f"{hours_per_unit * 60:.1f} min/{unit}"
    return f"{hours_per_unit:.1f} h/{unit}"


def fmt_count(value: Optional[float]) -> str:
    if value is None:
        return "0"
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"


def _plural(unit: str, count: Optional[float]) -> str:
    return unit if count is not None and float(count) == 1.0 else f"{unit}s"


def _standard(ctx: ExplainContext) -> str:
    label = ctx.standard_label or "this work"
    jobs = ctx.n_jobs if ctx.n_jobs is not None else 0
    return f"{label} ({jobs} {'job' if jobs == 1 else 'jobs'}"


def _shift(ctx: ExplainContext) -> str:
    return ctx.shift_name or "the shift"


def _math(ctx: ExplainContext) -> str:
    """``1.7 h for 4 sheets = 25 min/sheet`` -- the entry's own time per unit (owner ruling A)."""
    text = f"{fmt_hours(ctx.hours)} for {fmt_count(ctx.units)} {_plural(ctx.unit, ctx.units)}"
    if ctx.hours is not None and ctx.units:
        text += f" = {fmt_rate(ctx.hours / ctx.units, ctx.unit)}"
    return text


def _usual(ctx: ExplainContext) -> str:
    """``nest CNC 1234 usually runs 6.5 min/sheet (3 jobs, 22 sheets)`` -- the standard's math."""
    jobs = ctx.n_jobs if ctx.n_jobs is not None else 0
    if ctx.total_units and ctx.total_jobs:
        # The pooled totals cover every kept job; ``n_jobs`` after leave-one-out counts only the
        # stored newest points, so the pool's own job count goes with its sheet total.
        jobs = ctx.total_jobs
    tally = f"{jobs} {'job' if jobs == 1 else 'jobs'}"
    if ctx.total_units:
        tally += f", {fmt_count(ctx.total_units)} {_plural(ctx.unit, ctx.total_units)}"
    label = ctx.standard_label or "this work"
    return f"{label} usually runs {fmt_rate(ctx.typical_hours_per_unit, ctx.unit)} ({tally})"


def explain_within_learned_band(ctx: ExplainContext) -> str:
    return f"{_math(ctx)}; {_usual(ctx)}. Within the usual range."


def explain_below_learned_band(ctx: ExplainContext) -> str:
    return (
        f"{_math(ctx)}; {_usual(ctx)}. Quicker than usual (at least {fmt_hours(ctx.band_low_hours)} expected). "
        f"A person should check the count."
    )


def explain_above_learned_band(ctx: ExplainContext) -> str:
    head = f"{_math(ctx)}; {_usual(ctx)}. Longer than usual (at most {fmt_hours(ctx.band_high_hours)} expected)."
    if ctx.suggested is None:
        # The band edge fell outside the entry's own clock: no end time to offer.
        return f"{head} A person should check it."
    return f"{head} Suggest ending it at {fmt_time(ctx.suggested, ctx.tz)}."


def explain_outside_history(ctx: ExplainContext) -> str:
    return (
        f"{_math(ctx)}; {_usual(ctx)}. Far outside that history (expected about "
        f"{fmt_hours(ctx.expected_hours)}); a person should check it."
    )


def explain_backfill_detected(ctx: ExplainContext) -> str:
    return (
        f"Recorded after the work ({fmt_count(ctx.units)} {_plural(ctx.unit, ctx.units)} in "
        f"{fmt_hours(ctx.hours)}); approvable by the rules, not used for learning."
    )


def explain_plausible_by_rules(ctx: ExplainContext) -> str:
    return (
        f"{fmt_hours(ctx.hours)} inside {_shift(ctx)}, closed by the operator with {fmt_count(ctx.pieces)} "
        f"{_plural('piece', ctx.pieces)}. Not enough history yet; plausible by the basic checks."
    )


def explain_next_clock_in_same_wc(ctx: ExplainContext) -> str:
    where = f" on {ctx.work_center_name}" if ctx.work_center_name else ""
    return (
        f"Clocked in to the next job{where} at {fmt_time(ctx.successor_clock_in, ctx.tz)} without clocking out of "
        f"this one; it ended then."
    )


def explain_shift_end(ctx: ExplainContext) -> str:
    last = f" Last report {fmt_time(ctx.last_activity, ctx.tz)}." if ctx.last_activity else ""
    return (
        f"Still open {fmt_hours(ctx.elapsed_hours)} after {_shift(ctx)} ended at {fmt_time(ctx.shift_end, ctx.tz)}."
        f"{last} Suggest {fmt_time(ctx.suggested, ctx.tz)}."
    )


def explain_operator_stopped(ctx: ExplainContext) -> str:
    last = f" Last report {fmt_time(ctx.last_activity, ctx.tz)};" if ctx.last_activity else ""
    return (
        f"The operator said they had already stopped ({fmt_time(ctx.answered_at, ctx.tz)}).{last} suggest "
        f"{fmt_time(ctx.suggested, ctx.tz)}."
    )


def explain_learned_duration(ctx: ExplainContext) -> str:
    return (
        f"This work usually takes about {fmt_hours(ctx.expected_hours)} ({_standard(ctx)})); suggest "
        f"{fmt_time(ctx.suggested, ctx.tz)}."
    )


def explain_next_clock_in_other_wc(ctx: ExplainContext) -> str:
    return (
        f"Clocked in elsewhere at {fmt_time(ctx.successor_clock_in, ctx.tz)} while this clock stayed open; it ended "
        f"by then. Suggest {fmt_time(ctx.suggested, ctx.tz)}."
    )


def explain_operation_completed_bound(ctx: ExplainContext) -> str:
    return (
        f"The operation was finished at {fmt_time(ctx.clock_out or ctx.suggested, ctx.tz)}, so this clock ended by "
        f"then. Suggest {fmt_time(ctx.suggested, ctx.tz)}."
    )


def explain_last_activity(ctx: ExplainContext) -> str:
    return (
        f"Last activity {fmt_time(ctx.last_activity, ctx.tz)}, open {fmt_hours(ctx.elapsed_hours)} since. Suggest "
        f"{fmt_time(ctx.suggested, ctx.tz)}."
    )


def explain_idle_no_shift(ctx: ExplainContext) -> str:
    return (
        f"Open {fmt_hours(ctx.elapsed_hours)} with no shift defined and no activity since "
        f"{fmt_time(ctx.last_activity or ctx.clock_in, ctx.tz)}. Suggest {fmt_time(ctx.suggested, ctx.tz)}."
    )


def explain_overlap(ctx: ExplainContext) -> str:
    count = ctx.overlap_count if ctx.overlap_count is not None else 1
    return (
        f"Overlaps {count} other {'clock' if count == 1 else 'clocks'} of the same operator. A person should decide "
        f"which time is right."
    )


def explain_overlap_same_machine(ctx: ExplainContext) -> str:
    return (
        f"The operator clocked in to the next job on the same machine at {fmt_time(ctx.successor_clock_in, ctx.tz)}; "
        f"suggest ending this one then."
    )


def explain_concurrent_batch(ctx: ExplainContext) -> str:
    # ``overlap_count`` counts the OTHER clocks (as in :func:`explain_overlap`); the jobs are
    # those plus this one, so "1 other" reads "2 jobs" -- never "1 jobs".
    others = ctx.overlap_count if ctx.overlap_count is not None else 1
    jobs = others + 1
    return (
        f"Clocked in to {jobs} {'job' if jobs == 1 else 'jobs'} within 5 min of each other at one work center; "
        f"a person should review it."
    )


def explain_long_entry(ctx: ExplainContext) -> str:
    head = f"{fmt_hours(ctx.hours)} is longer than {fmt_hours(ctx.limit_hours)} in one clock."
    if ctx.suggested is None or (ctx.clock_out is not None and ctx.suggested >= ctx.clock_out):
        # The evidence lands at or after its own clock-out: no earlier end time is offered.
        return f"{head} A person should check it."
    return f"{head} Suggest ending it at {fmt_time(ctx.suggested, ctx.tz)}."


def explain_long_zero_pieces(ctx: ExplainContext) -> str:
    return f"{fmt_hours(ctx.hours)} of run time with 0 pieces reported."


def explain_backfill_source(ctx: ExplainContext) -> str:
    return f"Entered after the fact (paper back-entry or import), {fmt_hours(ctx.hours)}; a person reviews these."


def explain_past_shift_end(ctx: ExplainContext) -> str:
    return explain_shift_end(ctx)


def explain_open_on_closed_work(ctx: ExplainContext) -> str:
    return (
        f"The operation is finished but this clock is still open ({fmt_hours(ctx.elapsed_hours)}). Suggest "
        f"{fmt_time(ctx.suggested, ctx.tz)}."
    )


def explain_superseded_same_machine(ctx: ExplainContext) -> str:
    return explain_next_clock_in_same_wc(ctx)


def explain_still_working_confirmed(ctx: ExplainContext) -> str:
    return f"The operator said they are still working at {fmt_time(ctx.answered_at, ctx.tz)}."


def explain_estimated_close(ctx: ExplainContext) -> str:
    return (
        f"Labor AI closed this clock at {fmt_time(ctx.clock_out, ctx.tz)} from an estimate "
        f"({fmt_hours(ctx.hours)}); a person approves estimated times."
    )


def explain_closed_by_labor_ai(ctx: ExplainContext) -> str:
    return explain_estimated_close(ctx)


def explain_approval_revoked_by_person(ctx: ExplainContext) -> str:
    return f"A person cleared this entry's approval ({fmt_hours(ctx.hours)}); Labor AI will not approve it again."


def explain_reviewer_own_labor(ctx: ExplainContext) -> str:
    return f"{fmt_hours(ctx.hours)} of a reviewer's own labor; another person approves it."


def explain_work_order_deleted(ctx: ExplainContext) -> str:
    return f"The work order was deleted; this {fmt_hours(ctx.hours)} entry needs a person."


def explain_crosses_shift_end(ctx: ExplainContext) -> str:
    return (
        f"Closed at {fmt_time(ctx.clock_out, ctx.tz)}, more than 60 min after {_shift(ctx)} ended at "
        f"{fmt_time(ctx.shift_end, ctx.tz)}."
    )


def explain_no_quantity(ctx: ExplainContext) -> str:
    return f"{fmt_hours(ctx.hours)} with no pieces or scrap reported on this clock."


def explain_not_operator_closed(ctx: ExplainContext) -> str:
    return f"{fmt_hours(ctx.hours)}, but the clock was not closed by the operator, so the end time is not theirs."


def explain_too_long_for_rules(ctx: ExplainContext) -> str:
    return (
        f"{fmt_hours(ctx.hours)} is longer than the {fmt_hours(ctx.limit_hours)} the basic checks allow without "
        f"history."
    )


def explain_insufficient_history(ctx: ExplainContext) -> str:
    jobs = ctx.n_jobs if ctx.n_jobs is not None else 0
    return f"Only {jobs} past {'job' if jobs == 1 else 'jobs'} to compare; not enough history yet."


def explain_low_confidence(ctx: ExplainContext) -> str:
    return (
        f"The best estimate is {fmt_time(ctx.suggested, ctx.tz)}, but the evidence is weak; a person should confirm "
        f"it ({fmt_hours(ctx.elapsed_hours)} open)."
    )


def explain_longer_than_usual(ctx: ExplainContext) -> str:
    return (
        f"Open {fmt_hours(ctx.elapsed_hours)} — it usually takes about {fmt_hours(ctx.expected_hours)} "
        f"({_standard(ctx)}))."
    )


def explain_conflicting_activity(ctx: ExplainContext) -> str:
    return (
        f"Activity at {fmt_time(ctx.last_activity, ctx.tz)} conflicts with the latest possible end; suggest "
        f"{fmt_time(ctx.suggested, ctx.tz)} and check it."
    )


def explain_activity_after_shift_end(ctx: ExplainContext) -> str:
    return (
        f"Activity at {fmt_time(ctx.last_activity, ctx.tz)}, after {_shift(ctx)} ended at "
        f"{fmt_time(ctx.shift_end, ctx.tz)} — a person decides whether this was overtime."
    )


def explain_automation_backlog(ctx: ExplainContext) -> str:
    return (
        f"This clock became due before automatic closing was turned on ({fmt_time(ctx.since, ctx.tz)}); a person "
        f"decides it. Suggest {fmt_time(ctx.suggested, ctx.tz)}."
    )


TEMPLATES: Dict[str, Callable[[ExplainContext], str]] = {
    # reasons
    "within_learned_band": explain_within_learned_band,
    "plausible_by_rules": explain_plausible_by_rules,
    "below_learned_band": explain_below_learned_band,
    "above_learned_band": explain_above_learned_band,
    "outside_history": explain_outside_history,
    "overlap": explain_overlap,
    "overlap_same_machine": explain_overlap_same_machine,
    "concurrent_batch": explain_concurrent_batch,
    "long_entry": explain_long_entry,
    "long_zero_pieces": explain_long_zero_pieces,
    "backfill_source": explain_backfill_source,
    "backfill_detected": explain_backfill_detected,
    "past_shift_end": explain_past_shift_end,
    "idle_no_shift": explain_idle_no_shift,
    "open_on_closed_work": explain_open_on_closed_work,
    "superseded_same_machine": explain_superseded_same_machine,
    "still_working_confirmed": explain_still_working_confirmed,
    "operator_stopped": explain_operator_stopped,
    "estimated_close": explain_estimated_close,
    "closed_by_labor_ai": explain_closed_by_labor_ai,
    "approval_revoked_by_person": explain_approval_revoked_by_person,
    "reviewer_own_labor": explain_reviewer_own_labor,
    "work_order_deleted": explain_work_order_deleted,
    "crosses_shift_end": explain_crosses_shift_end,
    "no_quantity": explain_no_quantity,
    "not_operator_closed": explain_not_operator_closed,
    "too_long_for_rules": explain_too_long_for_rules,
    "insufficient_history": explain_insufficient_history,
    "low_confidence": explain_low_confidence,
    "longer_than_usual": explain_longer_than_usual,
    "conflicting_activity": explain_conflicting_activity,
    "activity_after_shift_end": explain_activity_after_shift_end,
    "automation_backlog": explain_automation_backlog,
    # anchors
    "next_clock_in_same_wc": explain_next_clock_in_same_wc,
    "next_clock_in_other_wc": explain_next_clock_in_other_wc,
    "operation_completed_bound": explain_operation_completed_bound,
    "shift_end": explain_shift_end,
    "learned_duration": explain_learned_duration,
    "last_activity": explain_last_activity,
}


def truncate(text: str, limit: int = MAX_EXPLANATION_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def explain(keys: Iterable[Optional[str]], ctx: ExplainContext) -> str:
    """The template for the first of ``keys`` (reasons and / or an anchor) that has one; capped at 500."""
    for key in keys:
        if key and key in TEMPLATES:
            return truncate(TEMPLATES[key](ctx))
    return truncate(f"No opinion yet ({fmt_hours(ctx.hours or ctx.elapsed_hours)} recorded).")


def accept_reason(explanation: str) -> str:
    """The reason a person's one-click Accept records (front end builds the same text)."""
    return truncate(ACCEPT_REASON_PREFIX + explanation)


def auto_close_reason(explanation: str) -> str:
    """The reason Labor AI's own automatic close records."""
    return truncate(AUTO_CLOSE_REASON_PREFIX + explanation)
