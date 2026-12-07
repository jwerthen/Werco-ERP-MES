"""Labor AI's verdict rules (spec 3.3-3.5): pure reads over synthetic histories (invented names only)."""

import math
from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event
from sqlalchemy.orm import joinedload

from app.models.labor_ai import LaborAiDecision
from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import UserRole
from app.models.work_order import OperationStatus, WorkOrderStatus
from app.services import labor_stats as stats
from app.services.audit_service import AuditService
from app.services.labor_ai_assessment_service import assess_entries, effective_verdict
from app.services.labor_ai_settings_service import default_settings
from app.services.labor_ai_types import HARD_ANCHORS, Assessment
from app.services.labor_samples import build_samples, load_learning_rows
from app.services.labor_standards_service import _PriorLookup, learn_company
from app.services.production_calendar import ProductionCalendar, ShiftDef
from tests.services.labor_ai_helpers import History

pytestmark = [pytest.mark.unit]
CENTRAL = ZoneInfo("America/Chicago")
# Tuesday 2026-12-01. Day shift 07:00-15:30 Central = 13:00-21:30 UTC.
DAY = ShiftDef(id=1, code="D", name="Day", pattern_id=1, start_minute=420, end_minute=930, days_mask=0b1111111,
               planned_minutes=510)  # fmt: skip
CAL = ProductionCalendar(company_id=1, tz=CENTRAL, default_shifts=(DAY,), version=1, configured=True)
NO_SHIFTS = ProductionCalendar(company_id=1, tz=CENTRAL)
SHIFT_START = datetime(2026, 12, 1, 13, 0)
SHIFT_END = datetime(2026, 12, 1, 21, 30)
SETTINGS = default_settings()


@pytest.fixture
def h(db_session):
    return History(db_session)


def _assess(db, entries, *, now, settings=SETTINGS, calendar=CAL, **kw):
    return assess_entries(db, 1, entries, now=now, settings=settings, calendar=calendar, **kw)


def _open_job(h, *, wc=None, start=SHIFT_START + timedelta(hours=1), user=None, status=OperationStatus.IN_PROGRESS):
    wc = wc or h.work_center()
    user = user or h.user()
    wo = h.work_order(h.part(), status=WorkOrderStatus.IN_PROGRESS, qty=10)
    op = h.operation(wo, wc, qty=0, end=None, status=status)
    entry = h.entry(user, op, start, None)
    return entry, op, user, wc


class _Frozen(datetime):
    at: datetime = SHIFT_START

    @classmethod
    def utcnow(cls):  # type: ignore[override]
        return cls.at


def _audit_at(db, user, at, **kwargs):
    """Write an audit row THROUGH AuditService (never the table directly), stamped ``at``."""
    _Frozen.at = at
    with patch("app.services.audit_service.datetime", _Frozen):
        AuditService(db, user=user, company_id=1).log(**kwargs)
    db.flush()


def _activity(db, user, op, at):
    _audit_at(
        db,
        user,
        at,
        action="UPDATE",
        resource_type="work_order_operation",
        resource_id=op.id,
        description="production report",
    )


# --------------------------------------------------------------------------------------
# effective_verdict
# --------------------------------------------------------------------------------------
@pytest.mark.parametrize("auto_close", [False, True])
@pytest.mark.parametrize("auto_approve", [False, True])
def test_effective_verdict_matrix(auto_close, auto_approve):
    settings = replace(SETTINGS, auto_close=auto_close, auto_approve=auto_approve)
    closable = Assessment(verdict="auto_closable")
    approvable = Assessment(verdict="auto_approvable")
    assert effective_verdict(closable, settings) == ("auto_closable" if auto_close else "needs_review")
    assert effective_verdict(approvable, settings) == "auto_approvable"
    assert effective_verdict(Assessment(verdict="needs_review"), settings) == "needs_review"
    assert effective_verdict(None, settings) is None


# --------------------------------------------------------------------------------------
# R0-R3
# --------------------------------------------------------------------------------------
def test_r0_break_is_no_opinion_and_r1_approved_is_omitted(db_session, h):
    entry, op, user, _ = _open_job(h)
    entry.clock_out = entry.clock_in + timedelta(hours=1)
    entry.entry_type = TimeEntryType.BREAK
    approved, *_ = _open_job(h)
    approved.clock_out = approved.clock_in + timedelta(hours=1)
    approved.approved = SHIFT_END
    db_session.flush()
    result = _assess(db_session, [entry, approved], now=SHIFT_END)
    assert result[entry.id].verdict == "no_opinion"
    assert approved.id not in result


def test_r2_deleted_work_order_needs_review_but_a_backfill_source_does_not(db_session, h):
    """Owner ruling B (2026-12-07): R3, the forced review of a source=backfill / import entry, is
    gone -- such an entry goes through the normal rules (the learner still never learns from it)."""
    deleted, op, _, _ = _open_job(h)
    deleted.work_order.is_deleted = True
    backfill, *_ = _open_job(h)
    backfill.source = "backfill"
    db_session.flush()
    result = _assess(db_session, [deleted, backfill], now=SHIFT_END)
    assert result[deleted.id].reasons == ("work_order_deleted",)
    assert result[deleted.id].verdict == "needs_review"
    assert "backfill_source" not in result[backfill.id].reasons


def test_other_company_entries_are_ignored(db_session, h):
    other = History(db_session, company_id=2)
    entry, *_ = _open_job(other)
    assert _assess(db_session, [entry], now=SHIFT_END) == {}


# --------------------------------------------------------------------------------------
# Open entries (O0-O5) and the suggestion (3.5)
# --------------------------------------------------------------------------------------
def test_o5_inside_the_shift_with_no_history_is_no_opinion(db_session, h):
    entry, *_ = _open_job(h)
    a = _assess(db_session, [entry], now=SHIFT_START + timedelta(hours=3))[entry.id]
    assert a.verdict == "no_opinion" and a.suggested_clock_out is None


def test_o3_shift_end_with_real_activity_is_closable_at_075(db_session, h):
    entry, op, user, _ = _open_job(h)
    _activity(db_session, user, op, SHIFT_END - timedelta(minutes=20))
    now = SHIFT_END + timedelta(hours=5)
    a = _assess(db_session, [entry], now=now)[entry.id]
    assert a.verdict == "auto_closable"
    assert a.anchor == "shift_end" and a.confidence == pytest.approx(0.75)
    assert a.suggested_clock_out == SHIFT_END
    assert a.action_due_at == SHIFT_END + timedelta(minutes=SETTINGS.auto_close_grace_minutes)
    assert a.prompt_kind == "past_shift_end" and a.stale is True
    assert a.one_click is True
    assert "3:30 PM" in a.explanation


def test_o3_a_bare_clock_in_caps_the_shift_end_at_055(db_session, h):
    entry, *_ = _open_job(h)
    a = _assess(db_session, [entry], now=SHIFT_END + timedelta(hours=5))[entry.id]
    assert a.verdict == "needs_review"
    assert a.anchor == "shift_end" and a.confidence == pytest.approx(0.55)
    assert a.reasons == ("past_shift_end",)
    assert a.suggested_clock_out == SHIFT_END


def test_o3_activity_after_shift_end_suggests_last_activity_and_never_auto_closes(db_session, h):
    entry, op, user, _ = _open_job(h)
    late = SHIFT_END + timedelta(hours=1)
    _activity(db_session, user, op, late)
    a = _assess(db_session, [entry], now=SHIFT_END + timedelta(hours=6))[entry.id]
    assert a.verdict == "needs_review"
    assert "activity_after_shift_end" in a.reasons
    assert a.anchor == "last_activity" and a.suggested_clock_out == late + timedelta(minutes=15)
    assert a.lower_bound == late


def test_o3_open_on_completed_work_is_bounded_by_the_completion(db_session, h):
    entry, op, user, _ = _open_job(h)
    _activity(db_session, user, op, SHIFT_START + timedelta(hours=2))
    op.status = OperationStatus.COMPLETE
    op.actual_end = SHIFT_START + timedelta(hours=3)
    db_session.flush()
    a = _assess(db_session, [entry], now=SHIFT_END + timedelta(hours=5))[entry.id]
    assert a.prompt_kind == "open_on_closed_work"
    assert a.upper_bound == op.actual_end
    assert a.suggested_clock_out == op.actual_end
    assert a.anchor == "operation_completed_bound" and a.confidence == pytest.approx(0.6)


def test_idle_rule_without_shifts(db_session, h):
    entry, *_ = _open_job(h)
    early = _assess(db_session, [entry], now=entry.clock_in + timedelta(hours=3), calendar=NO_SHIFTS)[entry.id]
    assert early.verdict == "no_opinion"
    late = _assess(db_session, [entry], now=entry.clock_in + timedelta(hours=6), calendar=NO_SHIFTS)[entry.id]
    assert late.anchor == "idle_no_shift" and late.confidence == pytest.approx(0.45)
    assert late.suggested_clock_out == entry.clock_in + timedelta(minutes=15)
    assert late.entry_shift_end is None
    assert late.action_due_at == entry.clock_in + timedelta(hours=4, minutes=SETTINGS.auto_close_grace_minutes)


def _single_job(*wcs):
    """An Admin's explicit single-job list (owner ruling 2026-12-07: the default is none)."""
    return replace(SETTINGS, single_job_work_center_ids=tuple(wc.id for wc in wcs))


def test_o2_single_job_handoff_is_a_hard_close(db_session, h):
    laser = h.work_center(kind="laser")
    entry, op, user, _ = _open_job(h, wc=laser)
    nxt, *_ = _open_job(h, wc=laser, user=user, start=entry.clock_in + timedelta(hours=1))
    a = _assess(db_session, [entry], now=nxt.clock_in + timedelta(minutes=45), settings=_single_job(laser))[entry.id]
    assert a.verdict == "auto_closable"
    assert a.anchor == "next_clock_in_same_wc" and a.confidence == pytest.approx(0.95)
    assert a.suggested_clock_out == nxt.clock_in
    assert a.action_due_at == nxt.clock_in + timedelta(minutes=30)
    assert a.prompt_kind == "superseded_same_machine"
    assert a.successor is not None and a.successor.valid_handoff and a.successor.time_entry_id == nxt.id


def test_o2_is_not_a_handoff_on_a_concurrent_work_center(db_session, h):
    weld = h.work_center()
    entry, op, user, _ = _open_job(h, wc=weld)
    nxt, *_ = _open_job(h, wc=weld, user=user, start=entry.clock_in + timedelta(hours=1))
    a = _assess(db_session, [entry], now=nxt.clock_in + timedelta(minutes=45))[entry.id]
    assert a.anchor != "next_clock_in_same_wc"
    assert a.verdict == "no_opinion"


def test_o2_activity_after_the_successor_drops_the_handoff(db_session, h):
    laser = h.work_center(kind="laser")
    entry, op, user, _ = _open_job(h, wc=laser)
    nxt, *_ = _open_job(h, wc=laser, user=user, start=entry.clock_in + timedelta(hours=1))
    _activity(db_session, user, op, nxt.clock_in + timedelta(minutes=10))
    a = _assess(db_session, [entry], now=nxt.clock_in + timedelta(minutes=45), settings=_single_job(laser))[entry.id]
    assert a.anchor != "next_clock_in_same_wc"


def test_default_settings_make_no_work_center_single_job(db_session, h):
    """Owner ruling 2026-12-07: with no list saved, a laser is NOT single-job -- the next clock-in on
    it is an ordinary overlap: no handoff close, no superseded prompt, no bound on the first clock."""
    laser = h.work_center(kind="laser")
    entry, op, user, _ = _open_job(h, wc=laser)
    nxt, *_ = _open_job(h, wc=laser, user=user, start=entry.clock_in + timedelta(hours=1))
    inside = _assess(db_session, [entry], now=nxt.clock_in + timedelta(minutes=45))[entry.id]
    assert inside.verdict == "no_opinion" and inside.prompt_kind is None and inside.successor is None
    _activity(db_session, user, op, SHIFT_END - timedelta(minutes=20))
    after = _assess(db_session, [entry], now=SHIFT_END + timedelta(hours=5))[entry.id]
    assert after.anchor == "shift_end" and after.suggested_clock_out == SHIFT_END  # not the successor's clock-in
    assert after.prompt_kind == "past_shift_end"
    assert after.verdict == "auto_closable" and after.confidence == pytest.approx(0.75)


def test_open_batch_member_past_shift_end_takes_the_normal_path(db_session, h):
    """Owner ruling 2026-12-07: a fitter on several jobs at once is routine. Past the shift end each
    batch member gets the ordinary past-shift-end close, never ``concurrent_batch``, and a sibling's
    clock-in two minutes later never caps the suggestion."""
    weld = h.work_center()
    user = h.user()
    first, op, *_ = _open_job(h, wc=weld, user=user)
    second, *_ = _open_job(h, wc=weld, user=user, start=first.clock_in + timedelta(minutes=2))
    third, *_ = _open_job(h, wc=weld, user=user, start=first.clock_in + timedelta(minutes=4))
    _activity(db_session, user, op, SHIFT_END - timedelta(minutes=20))
    inside = _assess(db_session, [first], now=SHIFT_START + timedelta(hours=3))[first.id]
    assert inside.verdict == "no_opinion"
    after = _assess(db_session, [first, second, third], now=SHIFT_END + timedelta(hours=5))
    for entry in (first, second, third):
        a = after[entry.id]
        assert "concurrent_batch" not in a.reasons and "overlap" not in a.reasons
        assert a.prompt_kind == "past_shift_end"
        assert a.anchor == "shift_end" and a.suggested_clock_out == SHIFT_END
    assert after[first.id].verdict == "auto_closable"  # real activity before the shift end: 0.75
    assert after[second.id].reasons == ("past_shift_end",) and after[second.id].verdict == "needs_review"  # 0.55


def test_o1_operator_stopped_closes_now(db_session, h):
    entry, op, user, _ = _open_job(h)
    _activity(db_session, user, op, SHIFT_END - timedelta(minutes=20))
    now = SHIFT_END + timedelta(minutes=40)
    entry.operator_stopped_confirmed_at = now - timedelta(minutes=5)
    db_session.flush()
    a = _assess(db_session, [entry], now=now)[entry.id]
    assert a.verdict == "auto_closable"
    assert a.anchor == "operator_stopped" and a.confidence >= 0.8
    assert a.action_due_at == now
    assert a.suggested_clock_out == SHIFT_END


def test_o1_stopped_answer_never_overrides_conflicting_evidence(db_session, h):
    """Review fix (PR #402): successor clock-in 16:00, "Still working" 17:00, "I already stopped" 22:00.

    The still-working answer outranks the successor, so the bounds conflict; the stopped answer must
    not lift that to an automatic close at the successor's 16:00 -- a person decides, with a fix that
    is never earlier than the operator's own still-working confirmation.
    """
    laser = h.work_center(kind="laser")
    entry, op, user, _ = _open_job(h, wc=laser, start=datetime(2026, 12, 1, 14, 0))
    _open_job(h, wc=laser, user=user, start=datetime(2026, 12, 1, 16, 0))
    still_working = datetime(2026, 12, 1, 17, 0)
    stopped = datetime(2026, 12, 1, 22, 0)
    entry.still_working_confirmed_at = still_working
    entry.operator_stopped_confirmed_at = stopped
    db_session.flush()
    now = stopped + timedelta(minutes=5)
    # The successor bounds the clock only on an Admin-listed single-job machine (ruling 2026-12-07).
    listed = _single_job(laser)
    for settings in (listed, replace(listed, auto_close=True, auto_close_enabled_at=SHIFT_START)):
        a = _assess(db_session, [entry], now=now, settings=settings)[entry.id]
        assert a.verdict == "needs_review"
        assert effective_verdict(a, settings) == "needs_review"
        assert "conflicting_activity" in a.reasons and "operator_stopped" in a.reasons
        assert a.anchor not in HARD_ANCHORS  # neither the breaker nor the preview counts it as hard
        assert a.confidence <= 0.5
        # The suggested fix stays for a person's one-click Accept, inside what the operator said.
        assert a.one_click and a.suggestion_action == "close"
        assert a.suggested_clock_out is not None
        assert still_working <= a.suggested_clock_out <= stopped
        assert "conflicts" in (a.explanation or "")


def test_o1_clean_stopped_answer_after_still_working_still_auto_closes(db_session, h):
    """Control: a still-working tap then "I already stopped", with nothing contradicting them."""
    laser = h.work_center(kind="laser")
    entry, op, user, _ = _open_job(h, wc=laser, start=datetime(2026, 12, 1, 14, 0))
    still_working = datetime(2026, 12, 1, 17, 0)
    stopped = datetime(2026, 12, 1, 22, 0)
    entry.still_working_confirmed_at = still_working
    entry.operator_stopped_confirmed_at = stopped
    db_session.flush()
    a = _assess(db_session, [entry], now=stopped + timedelta(minutes=5))[entry.id]
    assert a.verdict == "auto_closable"
    assert a.anchor == "operator_stopped" and a.confidence >= 0.8
    assert "conflicting_activity" not in a.reasons
    assert a.suggested_clock_out is not None and still_working <= a.suggested_clock_out <= stopped


def test_still_working_answer_holds_the_close(db_session, h):
    entry, op, user, _ = _open_job(h)
    _activity(db_session, user, op, SHIFT_END - timedelta(minutes=20))
    now = SHIFT_END + timedelta(hours=5)
    entry.still_working_confirmed_at = now - timedelta(minutes=30)
    db_session.flush()
    a = _assess(db_session, [entry], now=now)[entry.id]
    assert a.verdict == "no_opinion" and a.reasons == ("still_working_confirmed",)
    expired = _assess(db_session, [entry], now=now + timedelta(hours=3))[entry.id]
    assert expired.verdict != "no_opinion"


def test_backlog_guard_hands_due_clocks_to_a_person(db_session, h):
    entry, op, user, _ = _open_job(h)
    _activity(db_session, user, op, SHIFT_END - timedelta(minutes=20))
    now = SHIFT_END + timedelta(hours=6)
    on_late = replace(SETTINGS, auto_close=True, auto_close_enabled_at=now)
    a = _assess(db_session, [entry], now=now, settings=on_late)[entry.id]
    assert a.verdict == "needs_review" and a.reasons == ("automation_backlog",)
    on_early = replace(SETTINGS, auto_close=True, auto_close_enabled_at=SHIFT_START)
    assert _assess(db_session, [entry], now=now, settings=on_early)[entry.id].verdict == "auto_closable"


def test_learned_duration_suggests_inside_the_shift(db_session, h):
    weld = h.work_center()
    part = h.part()
    for i in range(6):
        h.job(weld, h.user(), SHIFT_START - timedelta(days=10 + i), 2.0, part=part, number="10", qty=10)
    db_session.commit()
    learn_company(db_session, 1, now=SHIFT_START, trigger="test")
    user = h.user()
    wo = h.work_order(part, status=WorkOrderStatus.IN_PROGRESS, qty=10)
    op = h.operation(wo, weld, number="10", qty=0, end=None, status=OperationStatus.IN_PROGRESS)
    entry = h.entry(user, op, SHIFT_START + timedelta(hours=1), None)
    a = _assess(db_session, [entry], now=SHIFT_END + timedelta(hours=1))[entry.id]
    assert a.anchor == "learned_duration"
    assert a.expected_hours == pytest.approx(2.0, rel=0.05)
    assert a.suggested_clock_out == pytest.approx(entry.clock_in + timedelta(hours=a.expected_hours), abs=1)
    assert a.standard is not None and a.standard.key_kind == "part_op_wc"


def test_o4_longer_than_usual_prompt(db_session, h):
    weld = h.work_center()
    part = h.part()
    for i in range(6):
        h.job(weld, h.user(), SHIFT_START - timedelta(days=10 + i), 1.0, part=part, number="10", qty=10)
    db_session.commit()
    learn_company(db_session, 1, now=SHIFT_START, trigger="test")
    wo = h.work_order(part, status=WorkOrderStatus.IN_PROGRESS, qty=10)
    op = h.operation(wo, weld, number="10", qty=0, end=None, status=OperationStatus.IN_PROGRESS)
    entry = h.entry(h.user(), op, SHIFT_START, None)
    a = _assess(db_session, [entry], now=SHIFT_START + timedelta(hours=4))[entry.id]
    assert a.verdict == "no_opinion" and a.prompt_kind == "longer_than_usual"
    assert a.reasons == ("longer_than_usual",)


# --------------------------------------------------------------------------------------
# Closed entries (C1-C10)
# --------------------------------------------------------------------------------------
def _closed(h, *, hours=2.0, produced=5, wc=None, user=None, start=SHIFT_START + timedelta(hours=1), **kw):
    wc = wc or h.work_center()
    user = user or h.user()
    wo = h.work_order(h.part(), status=WorkOrderStatus.IN_PROGRESS, qty=10)
    op = h.operation(wo, wc, qty=0, end=None, status=OperationStatus.IN_PROGRESS)
    entry = h.entry(user, op, start, hours, produced=produced, clock_out_source=kw.pop("source", "operator"), **kw)
    return entry


def test_c9_plausible_by_rules_and_c10_delay(db_session, h):
    entry = _closed(h)
    a = _assess(db_session, [entry], now=SHIFT_END)[entry.id]
    assert a.verdict == "auto_approvable" and a.reasons == ("plausible_by_rules",)
    assert a.action_due_at == entry.clock_out + timedelta(hours=24)


@pytest.mark.parametrize(
    "kwargs, reason",
    [
        ({"produced": 0}, "no_quantity"),
        ({"source": "supervisor"}, "not_operator_closed"),
        ({"hours": 5.0}, "too_long_for_rules"),
        ({"start": SHIFT_END - timedelta(hours=1), "hours": 3.0}, "crosses_shift_end"),
    ],
)
def test_c9_rules_failures(db_session, h, kwargs, reason):
    entry = _closed(h, **kwargs)
    a = _assess(db_session, [entry], now=SHIFT_END + timedelta(days=1))[entry.id]
    assert a.verdict == "needs_review" and reason in a.reasons


def test_c1_revoked_and_pre137_unapproval(db_session, h):
    revoked = _closed(h)
    revoked.approval_source = "revoked"
    pre137 = _closed(h)
    _audit_at(
        db_session,
        h.user(UserRole.SUPERVISOR),
        SHIFT_END,
        action="TIME_ENTRY_UNAPPROVE",
        resource_type="time_entry",
        resource_id=pre137.id,
        description="old unapprove",
    )
    result = _assess(db_session, [revoked, pre137], now=SHIFT_END + timedelta(days=1))
    assert result[revoked.id].reasons == ("approval_revoked_by_person",)
    assert result[pre137.id].reasons == ("approval_revoked_by_person",)


def test_c2_reviewers_own_labor(db_session, h):
    entry = _closed(h, user=h.user(UserRole.SUPERVISOR))
    a = _assess(db_session, [entry], now=SHIFT_END + timedelta(days=1))[entry.id]
    assert a.verdict == "needs_review" and a.reasons == ("reviewer_own_labor",)


def test_c3_labor_ai_never_approves_its_own_close(db_session, h):
    estimated = _closed(h, source="labor_ai")
    handoff = _closed(h, source="labor_ai")
    db_session.add(
        LaborAiDecision(
            company_id=1,
            time_entry_id=handoff.id,
            action="close",
            mode="automatic",
            status="applied",
            entry_version=1,
            anchor="next_clock_in_same_wc",
            confidence=0.95,
            reasons=[],
            explanation="x",
            trigger="sweep",
        )
    )
    db_session.flush()
    result = _assess(db_session, [estimated, handoff], now=SHIFT_END + timedelta(days=1))
    assert result[estimated.id].reasons == ("closed_by_labor_ai", "estimated_close")
    assert result[handoff.id].reasons == ("closed_by_labor_ai",)


RETIRED_OVERLAP_REASONS = {"overlap", "overlap_same_machine", "concurrent_batch"}


def test_c4_retired_an_overlapping_closed_entry_is_approvable(db_session, h):
    """Owner ruling 2026-12-07: an overlap is routine. An otherwise-normal overlapping entry goes
    through the remaining rules and is ready to approve -- at any work center, lasers included,
    whenever the Admin has not listed the machine as single-job (the default)."""
    weld = h.work_center()
    user = h.user()
    a1 = _closed(h, wc=weld, user=user, hours=3.0)
    a2 = _closed(h, wc=weld, user=user, hours=1.0, start=a1.clock_in + timedelta(hours=1))
    result = _assess(db_session, [a1, a2], now=SHIFT_END + timedelta(days=1))
    for entry in (a1, a2):
        assert result[entry.id].verdict == "auto_approvable"
        assert result[entry.id].reasons == ("plausible_by_rules",)
    laser = h.work_center(kind="laser")
    l1 = _closed(h, wc=laser, user=user, hours=3.0, start=SHIFT_START + timedelta(days=1))
    l2 = _closed(h, wc=laser, user=user, hours=1.0, start=l1.clock_in + timedelta(hours=1))
    # Listing a DIFFERENT machine changes nothing here.
    for settings in (SETTINGS, _single_job(weld)):
        result = _assess(db_session, [l1, l2], now=SHIFT_END + timedelta(days=2), settings=settings)
        for entry in (l1, l2):
            assert result[entry.id].verdict == "auto_approvable", settings
            assert not RETIRED_OVERLAP_REASONS.intersection(result[entry.id].reasons)


def test_listed_single_job_machine_offers_the_handoff_correction_not_approval(db_session, h):
    """On a machine an Admin LISTED as single-job, a later clock-in on that machine ends the job:
    the learner and the judgement both cut the clock there, so the full record is not approved --
    it gets the one-click correction to the next clock-in, as before the ruling. The next job,
    which nothing follows, is approvable."""
    laser = h.work_center(kind="laser")
    user = h.user()
    l1 = _closed(h, wc=laser, user=user, hours=3.0)
    l2 = _closed(h, wc=laser, user=user, hours=1.0, start=l1.clock_in + timedelta(hours=1))
    result = _assess(db_session, [l1, l2], now=SHIFT_END + timedelta(days=1), settings=_single_job(laser))
    a = result[l1.id]
    assert a.verdict == "needs_review" and a.reasons == ("overlap_same_machine",)
    assert a.suggestion_action == "correct" and a.one_click is True
    assert a.suggested_clock_out == l2.clock_in and a.anchor == "next_clock_in_same_wc"
    assert a.successor is not None and a.successor.time_entry_id == l2.id and a.successor.valid_handoff
    assert result[l2.id].verdict == "auto_approvable"


def test_listed_machine_full_clock_is_never_approved_on_its_handoff_cut_hours(db_session, h):
    """Compliance finding: with a 1 h/sheet laser history, a 3 h clock cut to 1 h by the next
    nest's clock-in would read ``within_learned_band`` and approve all 3 h. Listed, it is the
    handoff correction; unlisted (the default) it is judged on its own share and is above band."""
    laser = _nest_history(db_session, h, h.work_center(kind="laser"), ("771", "772"))
    user = h.user()
    start = SHIFT_START + timedelta(hours=1)
    l1 = _overlap_closed(h, laser, None, user, start, 3.0, 1, nest={"cnc": "771"})
    l2 = _overlap_closed(h, laser, None, user, start + timedelta(hours=1), 1.0, 1, nest={"cnc": "772"})
    listed = _assess(db_session, [l1, l2], now=SHIFT_END + timedelta(days=1), settings=_single_job(laser))
    assert listed[l1.id].reasons == ("overlap_same_machine",)
    assert listed[l1.id].suggested_clock_out == l2.clock_in
    default = _assess(db_session, [l1, l2], now=SHIFT_END + timedelta(days=1))
    assert default[l1.id].verdict == "needs_review" and default[l1.id].reasons == ("above_learned_band",)


def test_listed_machine_handoff_review_follows_the_learners_handoff_rule(db_session, h):
    """The review fires exactly when the learner would cut the clock: not when the person tapped
    Still working after the next clock-in, and not for a clock-in within the 5-minute batch gap."""
    laser = h.work_center(kind="laser")
    user = h.user()
    kept = _closed(h, wc=laser, user=user, hours=3.0)
    nxt = _closed(h, wc=laser, user=user, hours=1.0, start=kept.clock_in + timedelta(hours=1))
    kept.still_working_confirmed_at = nxt.clock_in + timedelta(minutes=30)
    db_session.flush()
    result = _assess(db_session, [kept], now=SHIFT_END + timedelta(days=1), settings=_single_job(laser))
    assert "overlap_same_machine" not in result[kept.id].reasons
    other = h.user()
    first = _closed(h, wc=laser, user=other, hours=2.0)
    second = _closed(h, wc=laser, user=other, hours=2.0, start=first.clock_in + timedelta(minutes=2))
    result = _assess(db_session, [first], now=SHIFT_END + timedelta(days=1), settings=_single_job(laser))
    assert "overlap_same_machine" not in result[first.id].reasons
    assert second.id  # the batch partner exists


def test_c4_retired_a_closed_concurrent_batch_is_approvable(db_session, h):
    """A fitter clocked in to four fit-up jobs within minutes, all closed by the operator."""
    weld = h.work_center()
    user = h.user()
    batch = [_closed(h, wc=weld, user=user, hours=2.0, start=SHIFT_START + timedelta(minutes=i)) for i in range(4)]
    result = _assess(db_session, batch, now=SHIFT_END + timedelta(days=1))
    for entry in batch:
        assert result[entry.id].verdict == "auto_approvable"
        assert result[entry.id].reasons == ("plausible_by_rules",)


def _nest_history(db, h, laser, cncs, *, n=3, hours=1.0):
    """``n`` one-sheet jobs of ``hours`` for each nest in ``cncs`` on ``laser``, learned."""
    for cnc in cncs:
        for i in range(n):
            h.job(laser, h.user(), SHIFT_START - timedelta(days=10 + i), hours, nest={"cnc": cnc})
    db.commit()
    learn_company(db, 1, now=SHIFT_START, trigger="test")
    return laser


def _overlap_closed(h, wc, part, user, start, hours, produced, *, nest=None):
    wo = h.work_order(part, status=WorkOrderStatus.IN_PROGRESS, qty=10)
    op = h.operation(wo, wc, number="10", qty=0, end=None, status=OperationStatus.IN_PROGRESS)
    if nest is not None:
        h.nest(op, **nest)
    return h.entry(user, op, start, hours, produced=produced, clock_out_source="operator")


def test_learned_check_judges_an_overlap_on_its_share_not_its_wall_time(db_session, h):
    """The learner stores person time split across concurrent clocks, so two fully concurrent
    2-hour clocks at 10 pieces each are judged at 1 h apiece -- inside a 1 h / 10-piece history,
    never ``above_learned_band`` for the overlap alone."""
    weld, part = _learned_history(db_session, h)
    user = h.user()
    start = SHIFT_START + timedelta(hours=1)
    pair = [_overlap_closed(h, weld, part, user, start, 2.0, 10) for _ in range(2)]
    result = _assess(db_session, pair, now=SHIFT_END + timedelta(days=1))
    for entry in pair:
        a = result[entry.id]
        assert a.verdict == "auto_approvable" and a.reasons == ("within_learned_band",)
        assert a.expected_hours == pytest.approx(1.0, rel=0.05)
    # Control: one 2-hour clock alone at 10 pieces really is twice the history.
    alone = _overlap_closed(h, weld, part, h.user(), start, 2.0, 10)
    a = _assess(db_session, [alone], now=SHIFT_END + timedelta(days=1))[alone.id]
    assert a.verdict == "needs_review" and a.reasons == ("above_learned_band",)


def test_above_band_suggestion_on_an_overlap_is_in_wall_clock_hours(db_session, h):
    weld, part = _learned_history(db_session, h)
    user = h.user()
    start = SHIFT_START + timedelta(hours=1)
    pair = [_overlap_closed(h, weld, part, user, start, 4.0, 10) for _ in range(2)]  # 2 h share each
    a = _assess(db_session, pair, now=SHIFT_END + timedelta(days=1))[pair[0].id]
    assert a.reasons == ("above_learned_band",)
    # The band edge (share hours) doubled back onto the wall clock: later than clock-in + edge.
    assert a.suggested_clock_out is not None
    assert start + timedelta(hours=1) < a.suggested_clock_out < pair[0].clock_out


def _band_high(a: Assessment) -> float:
    assert a.standard is not None and a.standard.pred_sigma is not None and a.expected_hours is not None
    return a.expected_hours * math.exp(stats.Z_BAND * a.standard.pred_sigma)


def _close_to(actual, expected) -> bool:
    return actual is not None and abs((actual - expected).total_seconds()) <= 1


def test_above_band_suggestion_integrates_an_overlap_that_ends_partway(db_session, h):
    """Review fix (PR #403, the Codex example -- the exact 08:00-12:00 / 2 h arithmetic is pinned in
    ``test_labor_stats``): a 3 h clock shared evenly with another job only for its first 1.5 h
    is 2.25 h of attributed time. The band edge is reached where the SHARE reaches it -- 0.75 h
    by the end of the overlap, the rest at full rate -- never at the whole entry's average ratio
    (3 / 2.25 wall per share hour), which would cut legitimate labor."""
    weld, part = _learned_history(db_session, h)
    user = h.user()
    start = SHIFT_START + timedelta(hours=1)
    judged = _overlap_closed(h, weld, part, user, start, 3.0, 10)
    _overlap_closed(h, weld, part, user, start, 1.5, 10)
    a = _assess(db_session, [judged], now=SHIFT_END + timedelta(days=1))[judged.id]
    assert a.reasons == ("above_learned_band",), a
    assert a.evidence["judged_hours"] == pytest.approx(2.25, rel=1e-6)
    high = _band_high(a)
    assert 0.75 < high < 2.25
    edge = start + timedelta(hours=1.5) + timedelta(hours=high - 0.75)
    assert _close_to(a.suggested_clock_out, edge), (a.suggested_clock_out, edge)
    assert not _close_to(a.suggested_clock_out, start + timedelta(hours=high * 3.0 / 2.25))
    assert a.suggestion_action == "correct" and start < a.suggested_clock_out < judged.clock_out


def test_above_band_suggestion_ignores_an_overlap_that_starts_after_the_edge(db_session, h):
    """An overlap only in the clock's last hour does not move an edge reached before it."""
    weld, part = _learned_history(db_session, h)
    user = h.user()
    start = SHIFT_START + timedelta(hours=1)
    judged = _overlap_closed(h, weld, part, user, start, 2.8, 10)
    _overlap_closed(h, weld, part, user, start + timedelta(hours=2.4), 0.4, 10)
    a = _assess(db_session, [judged], now=SHIFT_END + timedelta(days=1))[judged.id]
    assert a.reasons == ("above_learned_band",), a
    assert a.evidence["judged_hours"] == pytest.approx(2.6, rel=1e-6)
    high = _band_high(a)
    assert high < 2.4
    # The average ratio would have pushed the edge later (2.8 / 2.6 wall per share hour).
    assert not _close_to(a.suggested_clock_out, start + timedelta(hours=high * 2.8 / 2.6))
    assert _close_to(a.suggested_clock_out, start + timedelta(hours=high)), (a.suggested_clock_out, high)


def test_above_band_suggestion_integrates_a_weighted_machine_share(db_session, h):
    """Nest 7001 (30 min/sheet, 1 sheet) clocked 1.5 h; nest 7002 (3 min/sheet, 10 sheets) open
    beside it for the first hour. By expected machine time (sheets per hour of its own clock x
    its own nest rate: 2/3 x 0.5 beside 10 x 0.05) 7001 has 0.4 of that hour (the learner's
    weighting, k = 2.5), then the machine alone: 0.9 h judged. The edge is integrated on that
    same weighted basis -- not the even split, not the average ratio -- and is SELF-CONSISTENT
    (review fix): 7001's weight is its own density, so clocked out after E hours it has
    1 / (1 + E) of the shared hour plus E - 1 alone. The suggestion is where THAT equals the band
    edge, E = (high + sqrt(high^2 + 4 high)) / 2, so accepting it re-judges inside the band --
    integrating at the 1.5 h density (0.4 of the hour) left the corrected entry still above it."""
    laser = h.work_center(kind="laser")
    for i in range(3):
        h.job(laser, h.user(), SHIFT_START - timedelta(days=10 + i), 0.5, qty=1, nest={"cnc": "7001"})
        h.job(laser, h.user(), SHIFT_START - timedelta(days=10 + i), 0.5, qty=10, nest={"cnc": "7002"})
    db_session.commit()
    learn_company(db_session, 1, now=SHIFT_START, trigger="test")
    user = h.user()
    start = SHIFT_START + timedelta(hours=1)
    slow = _overlap_closed(h, laser, None, user, start, 1.5, 1, nest={"cnc": "7001"})
    _overlap_closed(h, laser, None, user, start, 1.0, 10, nest={"cnc": "7002"})
    a = _assess(db_session, [slow], now=SHIFT_END + timedelta(days=1))[slow.id]
    assert a.reasons == ("above_learned_band",), a
    assert a.evidence["judged_hours"] == pytest.approx(0.9, rel=1e-3)
    high = _band_high(a)
    assert 0.5 < high < 0.9
    fixed_point = start + timedelta(hours=(high + math.sqrt(high * high + 4 * high)) / 2)
    assert _close_to(a.suggested_clock_out, fixed_point), (a.suggested_clock_out, fixed_point)
    at_current_density = start + timedelta(hours=1) + timedelta(hours=high - 0.4)
    assert not _close_to(a.suggested_clock_out, at_current_density)
    even = start + timedelta(hours=1) + timedelta(hours=high - 0.5)
    assert not _close_to(a.suggested_clock_out, even)
    assert not _close_to(a.suggested_clock_out, start + timedelta(hours=high * 1.5 / 0.9))

    # Accept the suggestion: the corrected record is inside the band, with no new suggestion.
    slow.clock_out = a.suggested_clock_out
    db_session.commit()
    again = _assess(db_session, [slow], now=SHIFT_END + timedelta(days=1))[slow.id]
    assert "above_learned_band" not in again.reasons, again
    assert again.evidence["judged_hours"] <= high + 1e-6
    assert again.suggested_clock_out is None


def test_accepting_a_fully_overlapped_weighted_suggestion_lands_inside_the_band(db_session, h):
    """Review fix: a fully overlapped weighted clock, where integrating at the current density is
    furthest off. 7001 (1 sheet) clocked 3 h with 7002 (10 sheets) open the whole time: its share
    is 3 x (1/6) / (1/6 + 10/3 x 0.05) = 1.5 h. Re-weighted, clocked out after E hours its share is
    E x (0.5/E) / (0.5/E + 1/6) = 3E / (3 + E); the suggestion is where that is the band edge."""
    laser = h.work_center(kind="laser")
    for i in range(3):
        h.job(laser, h.user(), SHIFT_START - timedelta(days=10 + i), 0.5, qty=1, nest={"cnc": "7001"})
        h.job(laser, h.user(), SHIFT_START - timedelta(days=10 + i), 0.5, qty=10, nest={"cnc": "7002"})
    db_session.commit()
    learn_company(db_session, 1, now=SHIFT_START, trigger="test")
    user = h.user()
    start = SHIFT_START + timedelta(hours=1)
    slow = _overlap_closed(h, laser, None, user, start, 3.0, 1, nest={"cnc": "7001"})
    _overlap_closed(h, laser, None, user, start, 3.0, 10, nest={"cnc": "7002"})
    a = _assess(db_session, [slow], now=SHIFT_END + timedelta(days=1))[slow.id]
    assert a.reasons == ("above_learned_band",), a
    assert a.evidence["judged_hours"] == pytest.approx(1.5, rel=1e-3)
    high = _band_high(a)
    # The partner's weight stays 10/3 sheets per hour x 0.05 = 1/6 (its own record is unchanged).
    fixed_point = start + timedelta(hours=3 * high / (3 - high))
    assert _close_to(a.suggested_clock_out, fixed_point), (a.suggested_clock_out, fixed_point)
    slow.clock_out = a.suggested_clock_out
    db_session.commit()
    again = _assess(db_session, [slow], now=SHIFT_END + timedelta(days=1))[slow.id]
    assert "above_learned_band" not in again.reasons, again
    assert again.suggested_clock_out is None


def test_long_weighted_laser_entry_converts_its_learned_share_on_the_judged_basis(db_session, h):
    """Review fix (C5 on a closed entry): 7001 (1 sheet, 30 min/sheet) clocked 13 h beside 7002
    (40 sheets, 3 min/sheet) for the whole 13 h. Judged on the weighted machine basis its share
    is only 13 / 5 = 2.6 h, below its 5.5 h learned expectation, so the learned close lies AFTER
    the clock-out and nothing is cut. The even split (k = 2) would have reached 5.5 h 11 h in and
    suggested cutting 2 h of time the judgement itself attributes to the entry."""
    laser = h.work_center(kind="laser")
    for i in range(3):
        h.job(laser, h.user(), SHIFT_START - timedelta(days=10 + i), 0.5, qty=1, nest={"cnc": "7001"})
        h.job(laser, h.user(), SHIFT_START - timedelta(days=10 + i), 0.5, qty=10, nest={"cnc": "7002"})
    db_session.commit()
    learn_company(db_session, 1, now=SHIFT_START, trigger="test")
    user = h.user()
    start = SHIFT_START + timedelta(hours=1)
    slow = _overlap_closed(h, laser, None, user, start, 13.0, 1, nest={"cnc": "7001"})
    _overlap_closed(h, laser, None, user, start, 13.0, 40, nest={"cnc": "7002"})
    a = _assess(db_session, [slow], now=SHIFT_END + timedelta(days=1), calendar=NO_SHIFTS)[slow.id]
    assert a.reasons == ("long_entry",), a
    assert a.expected_hours is not None and a.expected_hours > 2.6
    assert a.suggested_clock_out is None, a.suggested_clock_out
    assert "Suggest ending" not in a.explanation and "A person should check it." in a.explanation
    even_split_cut = start + timedelta(hours=2 * a.expected_hours)
    assert even_split_cut < slow.clock_out  # what the even split would have offered


def test_above_band_suggestion_without_an_overlap_is_clock_in_plus_the_edge(db_session, h):
    weld, part = _learned_history(db_session, h)
    entry = _overlap_closed(h, weld, part, h.user(), SHIFT_START + timedelta(hours=1), 2.0, 10)
    a = _assess(db_session, [entry], now=SHIFT_END + timedelta(days=1))[entry.id]
    assert a.reasons == ("above_learned_band",), a
    assert _close_to(a.suggested_clock_out, entry.clock_in + timedelta(hours=_band_high(a)))
    assert "Suggest ending it at" in a.explanation


def test_laser_batch_member_with_no_pieces_is_never_approved(db_session, h):
    """A nest that booked nothing in a batch is a ``no_quantity`` review; the others are each
    judged on their own machine share at their OWN 1 sheet against their own nest's history."""
    laser = _nest_history(db_session, h, h.work_center(kind="laser"), ("770", "771", "772"))
    user = h.user()
    start = SHIFT_START + timedelta(hours=1)
    produced = [1, 1, 0]
    batch = [
        _overlap_closed(h, laser, None, user, start + timedelta(minutes=i), 2.0 - i / 60, produced[i],
                        nest={"cnc": f"77{i}"})  # fmt: skip
        for i in range(3)
    ]
    result = _assess(db_session, batch, now=SHIFT_END + timedelta(days=1))
    empty = result[batch[2].id]
    assert empty.verdict == "needs_review" and empty.reasons == ("no_quantity",)
    for entry in batch[:2]:
        a = result[entry.id]
        assert a.evidence is not None and a.evidence["units"] == pytest.approx(1.0), a
        assert a.standard is not None and a.standard.key_kind == "laser_program"


def test_overlapping_nests_are_judged_on_the_share_the_learner_stores(db_session, h):
    """Rulings A and C (2026-12-07): three nests with their own 1 h/sheet history, clocked in
    within minutes and run together for 3 h at 1 sheet each. Each is judged on its own nest key
    at its sheet-proportional share of the machine (about 1 h) -- within band, auto-approvable --
    and the judged hours equal the machine hours the learner stores for that operation."""
    laser = _nest_history(db_session, h, h.work_center(kind="laser"), ("770", "771", "772"))
    user = h.user()
    start = SHIFT_START + timedelta(hours=1)
    batch = [
        _overlap_closed(h, laser, None, user, start + timedelta(minutes=i), 3.0 - i / 60, 1, nest={"cnc": f"77{i}"})
        for i in range(3)
    ]
    result = _assess(db_session, batch, now=SHIFT_END + timedelta(days=1))
    for entry in batch:
        a = result[entry.id]
        assert a.verdict == "auto_approvable" and a.reasons == ("within_learned_band",), a
        assert a.standard is not None and a.standard.key_kind == "laser_program"
        assert a.expected_hours == pytest.approx(1.0, rel=0.01)
    # The learner, once these operations complete, stores the SAME share for each.
    for entry in batch:
        entry.operation.status = OperationStatus.COMPLETE
        entry.operation.actual_end = entry.clock_out
        entry.operation.quantity_complete = 1
        entry.operation.completed_by = user.id
    db_session.flush()
    samples = {
        s.op_ids[0]: s.machine_hours
        for s in build_samples(load_learning_rows(db_session, 1, now=SHIFT_END + timedelta(days=1)),
                               single_job_wc_ids=()).samples  # fmt: skip
    }
    for entry in batch:
        assert samples[entry.operation_id] == pytest.approx(result[entry.id].evidence["judged_hours"], abs=1e-4)


def test_overlapping_nests_with_ten_times_different_rates_keep_their_own_rates(db_session, h):
    """Review fix (rulings A and C): nest 7001 runs 30 min/sheet, nest 7002 runs 3 min/sheet.
    Held open together for 1 h -- 7001 cutting 1 sheet, 7002 cutting 10 -- the hour is shared by
    each nest's EXPECTED machine time (30 min each), never by sheets booked (which would give
    7001 5.5 min and send it to a person as "quicker than usual"). Both are approvable, and the
    learner stores the same shares, so neither nest's own key is contaminated by the other."""
    laser = h.work_center(kind="laser")
    for i in range(3):
        h.job(laser, h.user(), SHIFT_START - timedelta(days=10 + i), 0.5, qty=1, nest={"cnc": "7001"})
        h.job(laser, h.user(), SHIFT_START - timedelta(days=10 + i), 0.5, qty=10, nest={"cnc": "7002"})
    db_session.commit()
    learn_company(db_session, 1, now=SHIFT_START, trigger="test")
    user = h.user()
    start = SHIFT_START + timedelta(hours=1)
    slow = _overlap_closed(h, laser, None, user, start, 1.0, 1, nest={"cnc": "7001"})
    fast = _overlap_closed(h, laser, None, user, start, 1.0, 10, nest={"cnc": "7002"})
    now = SHIFT_END + timedelta(days=1)
    result = _assess(db_session, [slow, fast], now=now)
    for entry in (slow, fast):
        a = result[entry.id]
        assert a.verdict == "auto_approvable" and a.reasons == ("within_learned_band",), a
        assert a.standard is not None and a.standard.key_kind == "laser_program"
        assert a.evidence["judged_hours"] == pytest.approx(0.5, rel=0.01)
    # The learner, with the previous learn's nest rates, stores the SAME shares.
    for entry, sheets in ((slow, 1), (fast, 10)):
        entry.operation.status = OperationStatus.COMPLETE
        entry.operation.actual_end = entry.clock_out
        entry.operation.quantity_complete = sheets
        entry.operation.completed_by = user.id
    db_session.flush()
    rows = load_learning_rows(db_session, 1, now=now)
    prior = _PriorLookup(db_session, 1, rows)
    samples = {
        smp.op_ids[0]: smp.machine_hours
        for smp in build_samples(
            rows, single_job_wc_ids=(), lower_band_per_unit=prior.lower_band, rate_per_unit=prior.nest_rate
        ).samples
    }
    for entry in (slow, fast):
        assert samples[entry.operation_id] == pytest.approx(result[entry.id].evidence["judged_hours"], abs=1e-4)


def test_an_overlap_alone_never_makes_a_nest_look_quick(db_session, h):
    """Ruling C: nest 7001 (30 min/sheet) clocked 40 min beside four never-run nests is shared
    evenly (8 min). The low side is judged on its own unshared 40 min, so it is approvable; the
    same 8 min with no overlap is far outside its history."""
    laser = h.work_center(kind="laser")
    for i in range(3):
        h.job(laser, h.user(), SHIFT_START - timedelta(days=10 + i), 0.5, qty=1, nest={"cnc": "7001"})
    db_session.commit()
    learn_company(db_session, 1, now=SHIFT_START, trigger="test")
    user = h.user()
    start = SHIFT_START + timedelta(hours=1)
    judged = _overlap_closed(h, laser, None, user, start, 40 / 60, 1, nest={"cnc": "7001"})
    for cnc in ("7101", "7102", "7103", "7104"):
        _overlap_closed(h, laser, None, user, start, 40 / 60, 1, nest={"cnc": cnc})
    now = SHIFT_END + timedelta(days=1)
    a = _assess(db_session, [judged], now=now)[judged.id]
    assert a.verdict == "auto_approvable" and a.reasons == ("within_learned_band",), a
    assert a.evidence["judged_hours"] == pytest.approx(8 / 60, rel=0.01)
    assert a.explanation.startswith("40 min for 1 sheet = 40.0 min/sheet;")
    alone = _overlap_closed(h, laser, None, h.user(), start, 8 / 60, 1, nest={"cnc": "7001"})
    a = _assess(db_session, [alone], now=now)[alone.id]
    assert a.verdict == "needs_review" and a.reasons == ("outside_history",), a


def test_open_overlap_learned_duration_is_converted_to_wall_clock(db_session, h):
    """Two clocks opened together on a learned 2 h job: the learned share is reached after 4 h on
    the wall clock, so the suggestion is clock-in + 4 h -- never clock-in + 2 h, which would cut
    concurrent work short."""
    weld, part = _learned_history(db_session, h, hours=2.0)
    user = h.user()
    entries = []
    for _ in range(2):
        wo = h.work_order(part, status=WorkOrderStatus.IN_PROGRESS, qty=10)
        op = h.operation(wo, weld, number="10", qty=0, end=None, status=OperationStatus.IN_PROGRESS)
        entries.append(h.entry(user, op, SHIFT_START + timedelta(hours=1), None))
    a = _assess(db_session, entries, now=SHIFT_END + timedelta(hours=1))[entries[0].id]
    assert a.anchor == "learned_duration"
    assert a.expected_hours == pytest.approx(2.0, rel=0.05)
    wall = entries[0].clock_in + timedelta(hours=2 * a.expected_hours)
    assert abs((a.suggested_clock_out - wall).total_seconds()) <= 1


def test_learned_setup_is_not_added_to_a_run_after_an_older_setup(db_session, h):
    """Review fix: an operation's SETUP clocked two days before the judged RUN lies outside the
    neighbour window, but the RUN is still not the operation's first entry, so the learned setup
    is not added to its expectation (which could raise a false "quicker than usual")."""
    weld = h.work_center()
    part = h.part()
    for i in range(3):
        start = SHIFT_START - timedelta(days=10 + i)
        user = h.user()
        op = h.operation(h.work_order(part, qty=10), weld, number="10", qty=10, end=start + timedelta(hours=1.5),
                         completed_by=user)  # fmt: skip
        h.entry(user, op, start, 0.5, entry_type=TimeEntryType.SETUP, clock_out_source="operator")
        h.entry(user, op, start + timedelta(hours=0.5), 1.0, produced=10, clock_out_source="operator")
    db_session.commit()
    learn_company(db_session, 1, now=SHIFT_START, trigger="test")
    user = h.user()
    wo = h.work_order(part, status=WorkOrderStatus.IN_PROGRESS, qty=10)
    op = h.operation(wo, weld, number="10", qty=0, end=None, status=OperationStatus.IN_PROGRESS)
    h.entry(user, op, SHIFT_START - timedelta(days=2), 0.5, entry_type=TimeEntryType.SETUP, clock_out_source="operator")
    run = h.entry(user, op, SHIFT_START + timedelta(hours=1), 1.0, produced=10, clock_out_source="operator")
    db_session.commit()
    a = _assess(db_session, [run], now=SHIFT_END + timedelta(days=1))[run.id]
    assert a.reasons == ("within_learned_band",), a
    assert a.expected_hours == pytest.approx(1.0, rel=0.05)


def test_c5_long_entry_and_c6_long_zero_pieces(db_session, h):
    long = _closed(h, hours=13.0)
    zero = _closed(h, hours=4.5, produced=0)
    result = _assess(db_session, [long, zero], now=SHIFT_END + timedelta(days=2))
    assert result[long.id].reasons == ("long_entry",)
    assert result[long.id].suggestion_action == "correct"
    assert result[long.id].suggested_clock_out is not None
    assert result[long.id].suggested_clock_out < long.clock_out
    assert "Suggest ending it at" in result[long.id].explanation
    assert result[zero.id].reasons == ("long_zero_pieces",)


def _learned_history(db, h, *, hours=1.0, n=6, qty=10):
    weld = h.work_center()
    part = h.part()
    for i in range(n):
        h.job(weld, h.user(), SHIFT_START - timedelta(days=10 + i), hours, part=part, number="10", qty=qty)
    db.commit()
    learn_company(db, 1, now=SHIFT_START, trigger="test")
    return weld, part


def _closed_on(h, weld, part, *, hours, produced):
    wo = h.work_order(part, status=WorkOrderStatus.IN_PROGRESS, qty=produced)
    op = h.operation(wo, weld, number="10", qty=0, end=None, status=OperationStatus.IN_PROGRESS)
    return h.entry(h.user(), op, SHIFT_START + timedelta(hours=1), hours, produced=produced,
                   clock_out_source="operator")  # fmt: skip


def test_c8_within_learned_band_is_approvable(db_session, h):
    weld, part = _learned_history(db_session, h)
    entry = _closed_on(h, weld, part, hours=1.0, produced=10)
    a = _assess(db_session, [entry], now=SHIFT_END + timedelta(days=1))[entry.id]
    assert a.verdict == "auto_approvable" and a.reasons == ("within_learned_band",)
    assert a.standard is not None and a.standard.n_jobs == 6
    assert "6 jobs" in a.explanation


def test_c7_veto_far_outside_history(db_session, h):
    weld, part = _learned_history(db_session, h)
    entry = _closed_on(h, weld, part, hours=3.5, produced=10)
    a = _assess(db_session, [entry], now=SHIFT_END + timedelta(days=1))[entry.id]
    assert a.verdict == "needs_review" and a.reasons == ("outside_history",)


def test_c8_above_band_suggests_a_correction(db_session, h):
    weld, part = _learned_history(db_session, h)
    entry = _closed_on(h, weld, part, hours=1.9, produced=10)
    a = _assess(db_session, [entry], now=SHIFT_END + timedelta(days=1))[entry.id]
    assert a.reasons in (("above_learned_band",), ("outside_history",))
    if a.reasons == ("above_learned_band",):
        assert a.suggestion_action == "correct" and a.suggested_clock_out < entry.clock_out


def test_loo_a_key_built_only_from_this_operation_does_not_approve_it(db_session, h):
    weld = h.work_center()
    part = h.part()
    user = h.user()
    wo = h.work_order(part, status=WorkOrderStatus.IN_PROGRESS, qty=10)
    op = h.operation(wo, weld, number="10", qty=10, end=SHIFT_START, completed_by=user,
                     status=OperationStatus.COMPLETE)  # fmt: skip
    entry = h.entry(user, op, SHIFT_START - timedelta(hours=2), 2.0, produced=10, clock_out_source="operation_complete")
    db_session.commit()
    learn_company(db_session, 1, now=SHIFT_END, trigger="test")
    a = _assess(db_session, [entry], now=SHIFT_END)[entry.id]
    assert "within_learned_band" not in a.reasons


# --------------------------------------------------------------------------------------
# Purity and prompt mode
# --------------------------------------------------------------------------------------
def _count_statements(db, fn):
    seen = []

    def before(conn, cursor, statement, *args):
        seen.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", before)
    try:
        fn()
    finally:
        event.remove(engine, "before_cursor_execute", before)
    return seen


def test_assessment_writes_nothing(db_session, h):
    entry, op, user, _ = _open_job(h)
    closed = _closed(h)
    db_session.commit()
    statements = _count_statements(
        db_session, lambda: _assess(db_session, [entry, closed], now=SHIFT_END + timedelta(hours=6))
    )
    assert statements
    assert not any(s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for s in statements)
    assert not db_session.new and not db_session.dirty


def test_prompt_mode_reads_open_entries_without_the_audit_queries(db_session, h):
    entry, op, user, _ = _open_job(h)
    closed = _closed(h)
    db_session.commit()
    entry, closed = (
        db_session.query(TimeEntry)
        .options(joinedload(TimeEntry.operation), joinedload(TimeEntry.work_order), joinedload(TimeEntry.work_center))
        .filter(TimeEntry.id.in_((entry.id, closed.id)))
        .order_by(TimeEntry.id)
        .all()
    )
    holder = {}
    statements = _count_statements(
        db_session,
        lambda: holder.update(
            r=_assess(db_session, [entry, closed], now=SHIFT_END + timedelta(hours=6), mode="prompt")
        ),
    )
    assert set(holder["r"]) == {entry.id}
    assert not any("audit_logs" in s or "labor_ai_decisions" in s for s in statements)
    assert len(statements) <= 4


def test_prompt_mode_reads_last_report_for_activity(db_session, h):
    entry, op, user, _ = _open_job(h)
    op.last_reported_at = SHIFT_END - timedelta(minutes=10)
    entry.quantity_produced = 3
    db_session.flush()
    a = _assess(db_session, [entry], now=SHIFT_END + timedelta(hours=5), mode="prompt")[entry.id]
    assert a.anchor == "shift_end" and a.confidence == pytest.approx(0.75)


def test_assessment_covers_every_operation_kind(db_session, h):
    """Not only laser nests: a weld, a saw and an assembly clock all get an assessment."""
    entries = []
    for kind in ("welding", "saw", "assembly"):
        entry, *_ = _open_job(h, wc=h.work_center(kind=kind))
        entries.append(entry)
    result = _assess(db_session, entries, now=SHIFT_END + timedelta(hours=6))
    assert {e.id for e in entries} <= set(result)
    assert all(result[e.id].suggested_clock_out is not None for e in entries)


def test_entries_query_is_tenant_scoped(db_session, h):
    entry, op, user, _ = _open_job(h)
    other = History(db_session, company_id=2)
    foreign, *_ = _open_job(other, start=entry.clock_in + timedelta(minutes=1))
    foreign.user_id = user.id  # even a shared user id never leaks another company's rows
    db_session.flush()
    a = _assess(db_session, [entry], now=SHIFT_START + timedelta(hours=3))[entry.id]
    assert "overlap" not in a.reasons and a.verdict == "no_opinion"
    assert db_session.query(TimeEntry).filter(TimeEntry.company_id == 2).count() == 1


def test_shift_end_does_not_drift_onto_the_next_day(db_session, h):
    """An entry left open for days keeps the shift it started in (the 12 h window cap)."""
    entry, op, user, _ = _open_job(h)
    _activity(db_session, user, op, SHIFT_END - timedelta(minutes=20))
    for now in (SHIFT_END + timedelta(hours=5), SHIFT_END + timedelta(days=2), SHIFT_END + timedelta(days=6)):
        a = _assess(db_session, [entry], now=now)[entry.id]
        assert a.entry_shift_end == SHIFT_END
        assert a.suggested_clock_out == SHIFT_END


# Second shift 15:30-24:00 Central = 21:30-06:00 UTC, adjacent to the Day shift.
SECOND = ShiftDef(id=2, code="S", name="Second", pattern_id=1, start_minute=930, end_minute=1440, days_mask=0b1111111,
                  planned_minutes=510)  # fmt: skip
TWO_SHIFTS = ProductionCalendar(company_id=1, tz=CENTRAL, default_shifts=(DAY, SECOND), version=1, configured=True)


def test_shift_end_does_not_drift_onto_the_adjacent_shift(db_session, h):
    """A 14:00 Central clock-in on the Day shift stays on the Day shift however long it stays open."""
    entry, op, user, _ = _open_job(h, start=SHIFT_END - timedelta(hours=1, minutes=30))  # 14:00 Central
    _activity(db_session, user, op, SHIFT_END - timedelta(minutes=20))
    # 16:55 / 17:00 / 19:30 Central: the "most overlap" rule had moved the entry to Second here.
    for now in (
        SHIFT_END + timedelta(minutes=85),
        SHIFT_END + timedelta(hours=1, minutes=30),
        SHIFT_END + timedelta(hours=4),
    ):
        a = _assess(db_session, [entry], now=now, calendar=TWO_SHIFTS)[entry.id]
        assert a.entry_shift_end == SHIFT_END, now
        assert a.suggested_clock_out == SHIFT_END, now


def test_entry_shift_is_anchored_on_the_clock_in():
    from app.services.labor_shift import entry_shift, entry_shift_end

    clock_in = SHIFT_END - timedelta(hours=1, minutes=30)
    for end in (SHIFT_END, SHIFT_END + timedelta(hours=3), SHIFT_END + timedelta(hours=9)):
        assert entry_shift_end(clock_in, end, TWO_SHIFTS, None) == SHIFT_END
    # A clock-in on the second shift belongs to it.
    assert (
        entry_shift(SHIFT_END + timedelta(minutes=10), SHIFT_END + timedelta(hours=2), TWO_SHIFTS, None).shift.id == 2
    )
    # Early arrival: 30 min before the Day shift starts.
    assert (
        entry_shift_end(SHIFT_START - timedelta(minutes=30), SHIFT_START + timedelta(hours=1), TWO_SHIFTS, None)
        == SHIFT_END
    )
    # A closed 14:00-17:30 entry crosses its shift end (it no longer reads as a Second-shift entry).
    assert entry_shift_end(clock_in, SHIFT_END + timedelta(hours=2), TWO_SHIFTS, None) == SHIFT_END


def _central(hour: int, minute: int = 0) -> datetime:
    """Naive UTC for ``hour:minute`` Central on 2026-12-01 (CST = UTC-6)."""
    return datetime(2026, 12, 1, 6, 0) + timedelta(hours=hour, minutes=minute)


def _shift(sid: int, name: str, start: int, end: int) -> ShiftDef:
    return ShiftDef(id=sid, code=name[0], name=name, pattern_id=1, start_minute=start, end_minute=end,
                    days_mask=0b1111111, planned_minutes=end - start)  # fmt: skip


# A configured 30-minute hand-off: Day 06:00-16:00, Second 15:30-24:00 Central.
HANDOFF = ProductionCalendar(
    company_id=1,
    tz=CENTRAL,
    default_shifts=(_shift(1, "Day", 360, 960), _shift(2, "Second", 930, 1440)),
    version=1,
    configured=True,
)
# Day 06:00-15:30, Swing 15:00-23:30 Central.
SWING = ProductionCalendar(
    company_id=1,
    tz=CENTRAL,
    default_shifts=(_shift(1, "Day", 360, 930), _shift(3, "Swing", 900, 1410)),
    version=1,
    configured=True,
)


def test_an_early_arrival_into_a_hand_off_belongs_to_the_incoming_shift():
    """15:20, inside Day (to 16:00) and ten minutes before Second starts: Second, whatever ``now`` is."""
    from app.services.labor_shift import entry_shift, entry_shift_end

    clock_in = _central(15, 20)
    assert entry_shift(clock_in, None, HANDOFF, None).shift.name == "Second"
    assert entry_shift_end(clock_in, None, HANDOFF, None) == _central(24)
    # Closed: the real interval decides (the calendar's "overlaps most" rule).
    assert entry_shift_end(clock_in, _central(23, 50), HANDOFF, None) == _central(24)
    assert entry_shift_end(clock_in, _central(15, 50), HANDOFF, None) == _central(16)  # 30 min Day, 20 Second


def test_an_open_clock_in_a_hand_off_overlap_never_changes_shift():
    """15:10, after Swing started and before Day ends: Swing from the start (the old rule flipped at 15:31)."""
    from app.services.labor_shift import entry_shift_end

    clock_in = _central(15, 10)
    assert entry_shift_end(clock_in, None, SWING, None) == _central(23, 30)
    # A closed 15:10-15:25 tie goes to the outgoing shift.
    assert entry_shift_end(clock_in, _central(15, 25), SWING, None) == _central(15, 30)


def test_a_clock_in_before_an_adjacent_shift_stays_on_the_running_shift():
    """No hand-off configured (Day ends as Second starts): 15:00 is a Day clock, open or closed late."""
    from app.services.labor_shift import entry_shift_end

    clock_in = SHIFT_END - timedelta(minutes=30)  # 15:00 Central, 30 min before Second starts
    assert entry_shift_end(clock_in, None, TWO_SHIFTS, None) == SHIFT_END
    assert entry_shift_end(clock_in, SHIFT_END + timedelta(hours=3), TWO_SHIFTS, None) == SHIFT_END


def test_an_early_arrival_into_a_hand_off_is_not_prompted_at_the_outgoing_shift_end(db_session, h):
    """A Second-shift worker in at 15:20 is judged against 24:00 at every ``now``, never Day's 16:00."""
    entry, op, user, _ = _open_job(h, start=_central(15, 20))
    for now in (_central(16), _central(16, 30), _central(17, 20), _central(20, 20)):
        a = _assess(db_session, [entry], now=now, calendar=HANDOFF)[entry.id]
        assert a.entry_shift_end == _central(24), now
        assert a.prompt_kind is None and a.verdict == "no_opinion", now


def test_one_old_open_clock_does_not_widen_every_users_read(db_session, h):
    """Neighbours are read per user back to that user's own earliest entry, not to the set's oldest."""
    from app.services.labor_ai_assessment_service import _load_neighbours

    old_open, *_ = _open_job(h, start=SHIFT_START - timedelta(days=90))
    recent, op, recent_user, _ = _open_job(h)
    stale_history = h.entry(recent_user, op, SHIFT_START - timedelta(days=60), 2)
    yesterday = h.entry(recent_user, op, SHIFT_START - timedelta(hours=20), 2)
    db_session.flush()
    ids = {row[0] for row in _load_neighbours(db_session, 1, [old_open, recent])}
    assert {old_open.id, recent.id, yesterday.id} <= ids
    assert stale_history.id not in ids
