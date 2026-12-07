"""Labor AI explanations show the math (owner ruling A, 2026-12-07). Pure; invented names only."""

from zoneinfo import ZoneInfo

import pytest

from app.services.labor_ai_explain import ExplainContext, explain

pytestmark = [pytest.mark.unit]
TZ = ZoneInfo("America/Chicago")


def _ctx(**kw):
    base = dict(
        tz=TZ,
        hours=1.7,
        units=4,
        unit="sheet",
        standard_label="CNC 1234 · A36 · 0.188 · 120 x 72 on Laser North",
        n_jobs=3,
        typical_hours_per_unit=6.5 / 60,
        total_units=22,
        band_low_hours=0.2,
        band_high_hours=0.7,
        expected_hours=0.43,
    )
    base.update(kw)
    return ExplainContext(**base)


def test_learned_band_texts_show_the_per_sheet_math():
    usual = "CNC 1234 · A36 · 0.188 · 120 x 72 on Laser North usually runs 6.5 min/sheet (3 jobs, 22 sheets)"
    above = explain(["above_learned_band"], _ctx())
    assert above.startswith(f"1.7 h for 4 sheets = 25.5 min/sheet; {usual}.")
    assert "at most 42 min expected" in above
    within = explain(["within_learned_band"], _ctx(hours=0.43))
    assert within == f"26 min for 4 sheets = 6.5 min/sheet; {usual}. Within the usual range."
    assert "at least 12 min expected" in explain(["below_learned_band"], _ctx(hours=0.1))
    assert "expected about 26 min" in explain(["outside_history"], _ctx(hours=3.0))


def test_one_job_and_one_sheet_are_singular():
    text = explain(["within_learned_band"], _ctx(hours=0.1, units=1, n_jobs=1, total_units=1))
    assert "(1 job, 1 sheet)" in text and "1 jobs" not in text and "1 sheets" not in text
    assert text.startswith("6 min for 1 sheet = 6.0 min/sheet;")


def test_concurrent_batch_counts_this_job_too():
    """The old text read "Clocked in to 1 jobs" for one OTHER clock: off by one and plural."""
    assert explain(["concurrent_batch"], _ctx(overlap_count=1)).startswith("Clocked in to 2 jobs within 5 min")
    assert explain(["concurrent_batch"], _ctx(overlap_count=0)).startswith("Clocked in to 1 job within 5 min")
    assert "1 jobs" not in explain(["concurrent_batch"], _ctx(overlap_count=None))


def test_backfill_detected_text():
    text = explain(["backfill_detected"], _ctx(hours=0.0, units=4))
    assert text == "Recorded after the work (4 sheets in 0 min); approvable by the rules, not used for learning."


def test_the_sheet_total_is_quoted_with_its_own_job_count():
    """Review fix: after leave-one-out ``n_jobs`` counts only the stored newest points while the
    pooled total covers every kept job; the tally quotes the pool's own job count with it."""
    text = explain(["within_learned_band"], _ctx(n_jobs=49, total_units=1200, total_jobs=60))
    assert "(60 jobs, 1200 sheets)" in text and "49 jobs" not in text
    assert "(3 jobs, 22 sheets)" in explain(["within_learned_band"], _ctx())  # no pooled job count: n_jobs


def test_above_band_without_a_suggested_end_names_no_time():
    """Review fix (PR #403): when the band edge falls outside the entry's own clock there is no
    end time to offer, so the text sends it to a person instead of "an unknown time"."""
    text = explain(["above_learned_band"], _ctx(suggested=None))
    assert "Longer than usual" in text and "A person should check it." in text
    assert "Suggest ending it at" not in text and "unknown time" not in text
