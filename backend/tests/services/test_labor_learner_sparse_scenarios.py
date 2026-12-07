"""Deterministic synthetic shop histories through the Labor AI learner (spec 9.1, P1 half).

The verdict half of these scenarios (and scenario vii, the circuit breaker) belongs to the
assessment that P2 builds on top of this learner; here each scenario asserts what the
learner learns -- or refuses to learn -- from the same history.
"""

import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.models.labor_ai import LaborTimeStandard
from app.models.time_entry import TimeEntry
from app.services.labor_ai_types import OperationContext
from app.services.labor_samples import build_samples, load_learning_rows
from app.services.labor_shift import entry_shift_end
from app.services.labor_standards_service import StandardsIndex, expected_hours, learn_company
from app.services.production_calendar import ProductionCalendar, ShiftDef
from tests.services.labor_ai_helpers import NOW, History

pytestmark = [pytest.mark.unit]
CENTRAL = ZoneInfo("America/Chicago")
# 2026-12-01 (a Tuesday): 12:00 UTC is 06:00 Central.
MORNING = datetime(2026, 12, 1, 12, 0)
DAY_SHIFT = ShiftDef(
    id=1, code="D", name="Day", pattern_id=1, start_minute=420, end_minute=930, days_mask=0b1111111, planned_minutes=510
)
CALENDAR = ProductionCalendar(company_id=1, tz=CENTRAL, default_shifts=(DAY_SHIFT,), version=1, configured=True)


@pytest.fixture
def h(db_session):
    return History(db_session)


def _laser_ctx(wc, cnc):
    return OperationContext(
        work_center_id=wc.id, is_laser=True, cnc_number=cnc, material="304 SS", thickness="0.25", sheet_size="144x60"
    )


def test_i_twelve_concurrent_weld_check_ins(db_session, h):
    """One welder clocks into 12 jobs within minutes: a batch, learned per job on the welder's split
    time (owner ruling 2026-12-07: concurrent clocks are routine, not a reason to learn nothing)."""
    weld = h.work_center()
    welder = h.user()
    part = h.part()
    for i in range(12):
        op = h.operation(
            h.work_order(part), weld, number=str(10 + i), qty=1, end=MORNING + timedelta(hours=8), completed_by=welder
        )
        h.entry(welder, op, MORNING + timedelta(hours=1, minutes=i // 3), 7.0, produced=1)
    # Twelve different welders each on their own job at the same time: each is its own sample.
    for i in range(12):
        person = h.user()
        h.job(weld, person, MORNING + timedelta(hours=1), 2.0, part=part, number="500")
    db_session.commit()
    build = build_samples(load_learning_rows(db_session, 1, now=NOW), single_job_wc_ids=(), calendar=CALENDAR)
    batch = [sample for sample in build.samples if sample.ctx.operation_key != "500"]
    assert len(batch) == 12
    # The welder's 7 h 3 min (union) is split across the twelve jobs, never 7 h to each.
    assert sum(sample.person_hours for sample in batch) == pytest.approx(7.0 + 3 / 60)
    assert all(0.5 < sample.person_hours < 0.7 for sample in batch)
    result = learn_company(db_session, 1, now=NOW, trigger="test")
    assert result.rejected_by_reason == {}
    keys = {r.operation_key: r for r in db_session.query(LaborTimeStandard).filter_by(key_kind="part_op_wc")}
    assert len(keys) == 13
    key = keys["500"]
    assert key.n_jobs == 12 and key.hours_per_unit == pytest.approx(2.0)


def test_ii_forgotten_clock_closed_by_anothers_completion(db_session, h):
    weld = h.work_center()
    part = h.part()
    forgot, finisher = h.user(), h.user()
    # Within the shift, no activity elsewhere: the completion is a plausible end -> kept.
    op = h.operation(h.work_order(part), weld, qty=1, end=MORNING + timedelta(hours=4), completed_by=finisher)
    h.entry(forgot, op, MORNING + timedelta(hours=2), 2.0, clock_out_source="operation_complete", produced=1)
    # Same, but the forgetful operator clocked in to other work before the completion -> refused.
    op2 = h.operation(
        h.work_order(part), weld, number="20", qty=1, end=MORNING + timedelta(days=1, hours=4), completed_by=finisher
    )
    h.entry(forgot, op2, MORNING + timedelta(days=1, hours=2), 2.0, clock_out_source="operation_complete", produced=1)
    other = h.operation(h.work_order(part), h.work_center(), number="90", qty=1, end=None, status="in_progress")
    h.entry(forgot, other, MORNING + timedelta(days=1, hours=3), None)
    db_session.commit()
    result = learn_company(db_session, 1, now=NOW, trigger="test")
    assert result.samples == 1 and result.rejected_by_reason == {"closed_by_other_action": 1}


def test_iii_lunch_spanning_nest_with_and_without_break_windows(db_session, h):
    laser = h.work_center("laser")
    user = h.user()
    # 11:00-13:00 Central = 17:00-19:00 UTC.
    h.job(laser, user, MORNING + timedelta(hours=5), 2.0, nest={"cnc": "4400"})
    db_session.commit()
    rows = load_learning_rows(db_session, 1, now=NOW)
    plain = build_samples(rows, single_job_wc_ids=(), calendar=CALENDAR)
    lunch = build_samples(
        rows, single_job_wc_ids=(), calendar=CALENDAR, break_windows=[{"start_minute": 720, "minutes": 30}]
    )
    assert plain.samples[0].machine_hours == pytest.approx(2.0)
    assert lunch.samples[0].machine_hours == pytest.approx(1.5)


@pytest.mark.parametrize("n", [1, 2, 5, 20])
def test_iv_one_program_against_a_3x_prior(db_session, h, n):
    """Program 4242 really takes 1 h/sheet; its sheet's other programs take 3 h/sheet.

    Owner ruling A (2026-12-07): a nest is its OWN history. Before the ruling its centre was
    shrunk toward the sheet's 3 h/sheet (so one job read about 2 h); now even one job reads
    exactly its own 1 h/sheet, and the sheet's other nests say nothing about it.
    """
    laser = h.work_center("laser")
    user = h.user()
    for i, cnc in enumerate(("9001", "9002", "9003", "9004", "9005")):
        h.job(laser, user, MORNING - timedelta(days=20 + i), 3.0, nest={"cnc": cnc})
    for i in range(n):
        h.job(laser, user, MORNING - timedelta(days=i), 1.0, nest={"cnc": "4242"})
    db_session.commit()
    learn_company(db_session, 1, now=NOW, trigger="test")
    ctx = _laser_ctx(laser, "4242")
    index = StandardsIndex.for_contexts(db_session, 1, [ctx])
    veto = index.resolve(ctx, purpose="veto")
    assert veto.key_kind == "laser_program" and veto.n_jobs == n
    assert veto.parent_mu is None  # never shrunk toward the sheet row
    estimate = expected_hours(veto, 1, include_setup=False)
    assert estimate == pytest.approx(1.0)
    assert math.log(estimate) == pytest.approx(0.0, abs=1e-9)
    fill = index.resolve(ctx, purpose="fill")
    assert fill is not None
    # n >= 2 passes on its own; n = 1 passes because its parent sheet key holds >= 3 jobs.
    assert fill.key_kind == "laser_program"


def test_v_repeated_learns_do_not_drift(db_session, h):
    """Labor AI's own closes never feed back into what it learns, so the standard is stable."""
    weld = h.work_center()
    user = h.user()
    part = h.part()
    for i in range(4):
        h.job(weld, user, MORNING - timedelta(days=i), 2.0, part=part)
    db_session.commit()
    learn_company(db_session, 1, now=NOW, trigger="test")
    first = db_session.query(LaborTimeStandard).filter_by(key_kind="part_op_wc").one().post_log_mean
    for night in range(10):
        op = h.operation(
            h.work_order(part), weld, qty=1, end=MORNING + timedelta(days=night, hours=3), completed_by=user
        )
        # Closed at Labor AI's suggestion (a learned estimate) -- excluded as ``estimated_close``.
        h.entry(user, op, MORNING + timedelta(days=night), 3.0, clock_out_source="labor_ai", produced=1)
        db_session.commit()
        result = learn_company(db_session, 1, now=NOW + timedelta(days=night), trigger="test")
        assert result.rejected_by_reason.get("estimated_close") == night + 1
        current = db_session.query(LaborTimeStandard).filter_by(key_kind="part_op_wc").one().post_log_mean
        assert current == pytest.approx(first)


def test_vi_early_arrival(db_session, h):
    weld = h.work_center()
    user = h.user()
    part = h.part()
    early = MORNING + timedelta(minutes=30)  # 06:30 Central, the shift starts 07:00
    # No overlap yet (06:30-06:40): the shift starting within 60 minutes is the entry's shift.
    assert entry_shift_end(early, early + timedelta(minutes=10), CALENDAR, weld.id) == MORNING + timedelta(
        hours=9, minutes=30
    )
    assert entry_shift_end(MORNING - timedelta(hours=3), MORNING - timedelta(hours=2), CALENDAR, weld.id) is None
    # Worked 06:30-16:00: within 2 h of the 15:30 shift end -> learned.
    h.job(weld, user, early, 9.5, part=part)
    # Worked 06:30-18:00: 2.5 h past the shift end -> suspect.
    op = h.job(weld, user, early + timedelta(days=1), 11.5, part=part, number="20")
    db_session.commit()
    build = build_samples(load_learning_rows(db_session, 1, now=NOW), single_job_wc_ids=(), calendar=CALENDAR)
    assert build.rejected_by_reason == {"suspect_long": 1}
    assert len(build.samples) == 1 and build.samples[0].op_ids != (op.id,)
    assert db_session.query(TimeEntry).count() == 2
