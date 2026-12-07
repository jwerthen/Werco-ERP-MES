"""Owner ruling B (2026-12-07): work recorded after the fact is found automatically.

"These 0-minute runs to completion are backfilling when someone forgot to run the ERP. Make sure
these are marked as backfill so they aren't included in the average run time ... This needs to
be automatic, not manual." The detector is derived on read and never persisted; these tests pin
the one rule (``labor_samples.backfill_signal``) and every place it is honoured: the learner,
the assessment, the Labor Review read, the cycle-time learner and the delivery prediction.
Synthetic data and invented names only (the repo is public).
"""

from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.models.work_order import OperationStatus, WorkOrderStatus
from app.services.labor_ai_assessment_service import assess_entries
from app.services.labor_ai_settings_service import default_settings
from app.services.labor_backfill import backfilled_operation_ids, detect_backfill_entries
from app.services.labor_samples import backfill_signal, backfill_signals, build_samples, load_learning_rows
from app.services.labor_standards_service import learn_company
from app.services.production_calendar import ProductionCalendar, ShiftDef
from tests.services.labor_ai_helpers import History

pytestmark = [pytest.mark.unit]
CENTRAL = ZoneInfo("America/Chicago")
# Tuesday 2026-12-01. Day shift 07:00-15:30 Central = 13:00-21:30 UTC.
SHIFT = ShiftDef(id=1, code="D", name="Day", pattern_id=1, start_minute=420, end_minute=930, days_mask=0b1111111,
                 planned_minutes=510)  # fmt: skip
CAL = ProductionCalendar(company_id=1, tz=CENTRAL, default_shifts=(SHIFT,), version=1, configured=True)
START = datetime(2026, 12, 1, 15, 0)  # 09:00 Central
NOW = START + timedelta(days=1)
SETTINGS = default_settings()


@pytest.fixture
def h(db_session):
    return History(db_session)


def _row(entry_id, *, minutes, units, op=1, user=1, at=START, entry_type="run"):
    return SimpleNamespace(
        id=entry_id,
        user_id=user,
        operation_id=op,
        entry_type=entry_type,
        clock_in=at,
        clock_out=at + timedelta(minutes=minutes),
        quantity_produced=units,
        quantity_scrapped=0,
    )


# --------------------------------------------------------------------------------------
# The one rule (pure)
# --------------------------------------------------------------------------------------
class TestSignal:
    def test_a_laser_nest_closed_instantly_is_backfill(self):
        assert backfill_signal(_row(1, minutes=0.3, units=4), is_laser=True) == "laser_instant"
        assert backfill_signal(_row(1, minutes=0.0, units=1), is_laser=True) == "laser_instant"
        # 1.5 min for one sheet is fast but possible (over 1 min per sheet): not backfill.
        assert backfill_signal(_row(1, minutes=1.5, units=1), is_laser=True) is None
        assert backfill_signal(_row(1, minutes=2.5, units=10), is_laser=True) is None

    def test_a_thirty_second_deburr_is_real_work(self):
        """A non-laser entry is never backfill on its duration alone."""
        assert backfill_signal(_row(1, minutes=0.5, units=1), is_laser=False) is None

    def test_nothing_booked_or_still_open_is_never_backfill(self):
        assert backfill_signal(_row(1, minutes=0.1, units=0), is_laser=True) is None
        open_row = _row(1, minutes=0.1, units=3)
        open_row.clock_out = None
        assert backfill_signal(open_row, is_laser=True) is None
        assert backfill_signal(_row(1, minutes=0.1, units=3, entry_type="break"), is_laser=True) is None

    def test_far_below_the_learned_band(self):
        # 2.5 min for 10 pieces = 0.0042 h/piece, under 10% of a 0.06 h/piece low edge.
        assert backfill_signal(_row(1, minutes=2.5, units=10), is_laser=False, lower_band_per_unit=0.06) == (
            "far_below_learned"
        )
        assert backfill_signal(_row(1, minutes=30, units=10), is_laser=False, lower_band_per_unit=0.06) is None

    def test_a_quick_chain_of_three_operations(self):
        chain = [_row(i, minutes=0.5, units=1, op=10 + i, at=START + timedelta(minutes=4 * i)) for i in range(3)]
        assert backfill_signals(chain, laser_op_ids=()) == {0: "quick_chain", 1: "quick_chain", 2: "quick_chain"}
        # Two operations is not a chain; nor is a gap over 10 minutes between clock-ins.
        two_ops = [_row(i, minutes=0.5, units=1, op=10 + (i % 2), at=START + timedelta(minutes=i)) for i in range(3)]
        assert backfill_signals(two_ops, laser_op_ids=()) == {}
        gapped = [_row(i, minutes=0.5, units=1, op=10 + i, at=START + timedelta(minutes=11 * i)) for i in range(3)]
        assert backfill_signals(gapped, laser_op_ids=()) == {}
        # Another person's quick entries do not join the chain.
        mixed = [
            _row(i, minutes=0.5, units=1, op=10 + i, user=1 + i, at=START + timedelta(minutes=i)) for i in range(3)
        ]
        assert backfill_signals(mixed, laser_op_ids=()) == {}


# --------------------------------------------------------------------------------------
# The learner
# --------------------------------------------------------------------------------------
def _dec3_pattern(h, laser, user, *, cnc="4310", sheets=(1, 2, 1, 3, 1, 2)):
    """The owner's Dec 3 rows: six entries of 0.00-0.01 h, 1-4 sheets each, on one laser nest."""
    op = h.operation(h.work_order(qty=sum(sheets)), laser, qty=sum(sheets), end=START + timedelta(minutes=10),
                     completed_by=user)  # fmt: skip
    h.nest(op, cnc=cnc)
    hours = (0.0, 0.0, 0.005, 0.01, 0.0, 0.01)
    entries = [
        h.entry(user, op, START + timedelta(minutes=i), hours[i], produced=n, clock_out_source="operator")
        for i, n in enumerate(sheets)
    ]
    return op, entries


def test_learner_excludes_the_dec3_pattern(db_session, h):
    laser = h.work_center("laser")
    _dec3_pattern(h, laser, h.user())
    db_session.commit()
    result = learn_company(db_session, 1, now=NOW, trigger="test")
    assert result.samples == 0 and result.rejected_by_reason == {"backfill_detected": 1}


def test_learner_rejects_a_mixed_operation(db_session, h):
    """One real 2 h clock plus two instant entries: the instant sheets sit in op.cycled with no
    time, so the per-sheet rate would be understated -- the whole instance is dropped."""
    laser = h.work_center("laser")
    user = h.user()
    op = h.operation(h.work_order(qty=10), laser, qty=10, end=START + timedelta(hours=3), completed_by=user)
    h.nest(op, cnc="4320")
    h.entry(user, op, START, 2.0, produced=6, clock_out_source="operator")
    for i in range(2):
        h.entry(user, op, START + timedelta(hours=2, minutes=5 + i), 0.005, produced=2, clock_out_source="operator")
    db_session.commit()
    assert learn_company(db_session, 1, now=NOW, trigger="test").rejected_by_reason == {"backfill_detected": 1}


def test_backfilled_entries_take_no_share_of_a_real_clock(db_session, h):
    """A nest left running 2 h while the operator taps two other nests in: the long clock keeps
    its whole 2 h of machine time; the instant entries are not jobs sharing the machine."""
    laser = h.work_center("laser")
    user = h.user()
    real = h.operation(h.work_order(qty=4), laser, qty=4, end=START + timedelta(hours=2), completed_by=user)
    h.nest(real, cnc="4330")
    h.entry(user, real, START, 2.0, produced=4, clock_out_source="operator")
    for i, cnc in enumerate(("4331", "4332")):
        op = h.operation(h.work_order(qty=3), laser, qty=3, end=START + timedelta(hours=1), completed_by=user)
        h.nest(op, cnc=cnc)
        h.entry(user, op, START + timedelta(minutes=30 + i), 0.005, produced=3, clock_out_source="operator")
    db_session.commit()
    build = build_samples(load_learning_rows(db_session, 1, now=NOW), single_job_wc_ids=())
    assert build.rejected_by_reason == {"backfill_detected": 2}
    assert [s.machine_hours for s in build.samples] == [pytest.approx(2.0)]


def test_work_center_entry_lengths_skip_backfill(db_session, h):
    laser = h.work_center("laser")
    _dec3_pattern(h, laser, h.user())
    db_session.commit()
    build = build_samples(load_learning_rows(db_session, 1, now=NOW), single_job_wc_ids=())
    assert build.wc_entry_hours.get(laser.id) is None


def test_the_relative_signal_reads_the_previous_learn(db_session, h):
    """A part with a learned 0.1 h/piece: an entry of 2.5 min for 10 pieces is far below the band
    -- not quick-chain, not laser -- and the next learn leaves it out."""
    weld = h.work_center()
    part = h.part()
    for i in range(6):
        h.job(weld, h.user(), START - timedelta(days=5 + i), 1.0, qty=10, part=part)
    db_session.commit()
    learn_company(db_session, 1, now=NOW, trigger="test")
    user = h.user()
    op = h.operation(h.work_order(part, qty=10), weld, qty=10, end=START + timedelta(minutes=3), completed_by=user)
    h.entry(user, op, START, 2.5 / 60, produced=10, clock_out_source="operator")
    db_session.commit()
    assert learn_company(db_session, 1, now=NOW, trigger="test").rejected_by_reason == {"backfill_detected": 1}


# --------------------------------------------------------------------------------------
# The assessment
# --------------------------------------------------------------------------------------
def _assess(db, entries, *, now=NOW):
    return assess_entries(db, 1, entries, now=now, settings=SETTINGS, calendar=CAL)


def test_the_dec3_pattern_is_approvable_and_says_why(db_session, h):
    laser = h.work_center("laser")
    _op, entries = _dec3_pattern(h, laser, h.user())
    db_session.commit()
    result = _assess(db_session, entries)
    for entry in entries:
        a = result[entry.id]
        assert a.verdict == "auto_approvable" and a.reasons == ("backfill_detected",), a
        assert a.evidence == {"backfill_signal": "laser_instant"}
        assert a.action_due_at == entry.clock_out + timedelta(hours=24)
    first = result[entries[0].id].explanation
    assert first == "Recorded after the work (1 sheet in 0 min); approvable by the rules, not used for learning."
    assert result[entries[3].id].explanation.startswith("Recorded after the work (3 sheets in 1 min)")


def test_backfill_closed_by_someone_else_needs_a_person(db_session, h):
    laser = h.work_center("laser")
    user = h.user()
    op = h.operation(h.work_order(qty=3), laser, qty=3, end=START, completed_by=user)
    h.nest(op, cnc="4340")
    entry = h.entry(user, op, START, 0.005, produced=3, clock_out_source="supervisor")
    db_session.commit()
    a = _assess(db_session, [entry])[entry.id]
    assert a.verdict == "needs_review" and a.reasons == ("not_operator_closed",)


def test_a_real_clock_overlapping_backfill_is_judged_alone(db_session, h):
    """The long nest clock under the instant entries is not shortened by them."""
    laser = h.work_center("laser")
    user = h.user()
    for i in range(3):
        h.job(laser, h.user(), START - timedelta(days=5 + i), 2.0, qty=4, nest={"cnc": "4350"})
    db_session.commit()
    learn_company(db_session, 1, now=START, trigger="test")
    wo = h.work_order(qty=4, status=WorkOrderStatus.IN_PROGRESS)
    real_op = h.operation(wo, laser, qty=0, end=None, status=OperationStatus.IN_PROGRESS)
    h.nest(real_op, cnc="4350")
    real = h.entry(user, real_op, START, 2.0, produced=4, clock_out_source="operator")
    taps = []
    for i, cnc in enumerate(("4351", "4352")):
        op = h.operation(h.work_order(qty=3), laser, qty=3, end=START + timedelta(hours=1), completed_by=user)
        h.nest(op, cnc=cnc)
        taps.append(
            h.entry(user, op, START + timedelta(minutes=30 + i), 0.005, produced=3, clock_out_source="operator")
        )
    db_session.commit()
    result = _assess(db_session, [real, *taps])
    assert result[real.id].reasons == ("within_learned_band",)
    assert result[real.id].evidence["judged_hours"] == pytest.approx(2.0)
    assert all(result[t.id].reasons == ("backfill_detected",) for t in taps)


def test_deburr_and_chain_through_the_assessment(db_session, h):
    deburr_wc = h.work_center(name="Deburr bench")
    user = h.user()
    wo = h.work_order(h.part(), qty=1, status=WorkOrderStatus.IN_PROGRESS)
    one = h.operation(wo, deburr_wc, qty=0, end=None, status=OperationStatus.IN_PROGRESS)
    deburr = h.entry(user, one, START, 0.5 / 60, produced=1, clock_out_source="operator")
    tapper = h.user()
    chain = []
    for i in range(3):
        op = h.operation(h.work_order(h.part(), qty=1, status=WorkOrderStatus.IN_PROGRESS), deburr_wc, qty=0,
                         end=None, status=OperationStatus.IN_PROGRESS)  # fmt: skip
        chain.append(h.entry(tapper, op, START + timedelta(minutes=3 * i), 0.5 / 60, produced=1,
                             clock_out_source="operator"))  # fmt: skip
    db_session.commit()
    result = _assess(db_session, [deburr, *chain])
    assert result[deburr.id].reasons == ("plausible_by_rules",)
    for entry in chain:
        assert result[entry.id].reasons == ("backfill_detected",)
        assert result[entry.id].evidence == {"backfill_signal": "quick_chain"}


def _learned_part(db, h):
    """A part learned at 0.1 h/piece over six operator-closed jobs."""
    weld = h.work_center()
    part = h.part()
    for i in range(6):
        h.job(weld, h.user(), START - timedelta(days=5 + i), 1.0, qty=10, part=part)
    db.commit()
    learn_company(db, 1, now=NOW, trigger="test")
    return weld, part


def _closed_on_part(h, weld, part, start, hours, pieces):
    user = h.user()
    wo = h.work_order(part, qty=pieces, status=WorkOrderStatus.IN_PROGRESS)
    op = h.operation(wo, weld, qty=0, end=None, status=OperationStatus.IN_PROGRESS)
    return h.entry(user, op, start, hours, produced=pieces, clock_out_source="operator")


def test_only_a_quick_far_below_entry_is_approvable_as_backfill(db_session, h):
    """Review fix: the relative signal has no duration cap, so it must not let a long or
    self-contradictory record skip the long-entry rule and the veto. Only a QUICK one (under
    2 min of clock) is approved by the backfill rule; the rest go through the normal rules
    and still stay out of learning."""
    weld, part = _learned_part(db_session, h)
    start = datetime(2026, 12, 2, 13, 0)  # inside the day shift
    overnight = _closed_on_part(h, weld, part, start - timedelta(hours=1), 14.0, 5000)
    miscount = _closed_on_part(h, weld, part, start, 3.0, 500)
    tapped = _closed_on_part(h, weld, part, start, 1 / 60, 10)
    db_session.commit()
    result = _assess(db_session, [overnight, miscount, tapped], now=start + timedelta(days=2))
    assert result[overnight.id].verdict == "needs_review" and result[overnight.id].reasons == ("long_entry",)
    assert result[miscount.id].verdict == "needs_review" and result[miscount.id].reasons == ("outside_history",)
    a = result[tapped.id]
    assert a.verdict == "auto_approvable" and a.reasons == ("backfill_detected",)
    assert a.evidence == {"backfill_signal": "far_below_learned"}
    # The long one is still left out of learning once its operation completes.
    miscount.operation.status = OperationStatus.COMPLETE
    miscount.operation.actual_end = miscount.clock_out
    miscount.operation.quantity_complete = 500
    miscount.operation.completed_by = miscount.user_id
    db_session.commit()
    learned = learn_company(db_session, 1, now=start + timedelta(days=2), trigger="test")
    assert learned.rejected_by_reason.get("backfill_detected") == 1


def test_a_desk_backfill_source_goes_through_the_normal_rules(db_session, h):
    """Ruling B: a paper back-entry (source=backfill) with normal data is not needs_review merely
    for its source; the other rules still apply to it."""
    weld = h.work_center()
    user = h.user()
    wo = h.work_order(h.part(), qty=5, status=WorkOrderStatus.IN_PROGRESS)
    op = h.operation(wo, weld, qty=0, end=None, status=OperationStatus.IN_PROGRESS)
    desk = h.entry(user, op, START, 1.5, produced=5, source="backfill", clock_out_source="operator")
    long_desk = h.entry(h.user(), op, START, 13.0, produced=5, source="backfill", clock_out_source="operator")
    db_session.commit()
    result = _assess(db_session, [desk, long_desk], now=NOW + timedelta(days=1))
    assert result[desk.id].verdict == "auto_approvable" and result[desk.id].reasons == ("plausible_by_rules",)
    assert result[long_desk.id].reasons == ("long_entry",)


# --------------------------------------------------------------------------------------
# Readers outside Labor AI
# --------------------------------------------------------------------------------------
def test_detect_on_read_and_operation_ids_are_tenant_scoped(db_session, h):
    laser = h.work_center("laser")
    op, entries = _dec3_pattern(h, laser, h.user())
    real = h.job(laser, h.user(), START - timedelta(days=1), 2.0, nest={"cnc": "4360"})
    other = History(db_session, company_id=2)
    other_laser = other.work_center("laser")
    other_op, other_entries = _dec3_pattern(other, other_laser, other.user(), cnc="4370")
    db_session.commit()
    found = detect_backfill_entries(db_session, 1, entries + other_entries)
    assert found == {e.id: "laser_instant" for e in entries}
    ids = backfilled_operation_ids(db_session, 1, since=START - timedelta(days=30))
    assert ids == {op.id}
    assert real.id not in ids and other_op.id not in ids
    assert backfilled_operation_ids(db_session, 2, since=START - timedelta(days=30)) == {other_op.id}
