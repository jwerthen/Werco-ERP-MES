"""Labor AI's sweep (spec 3.6 / 3.10): the system actor through the two labor writers (invented names only)."""

from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.exc import OperationalError

from app.models.audit_log import AuditLog
from app.models.labor_ai import LaborAiDecision, LaborAiSettings
from app.models.notification import Notification
from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import UserRole
from app.models.work_order import OperationStatus, WorkOrderOperation, WorkOrderStatus
from app.schemas.labor_ai import LaborAiSettingsUpdate
from app.schemas.labor_review import SetClockOutRequest
from app.services import labor_ai_sweep_service as sweep_service
from app.services import labor_review_service
from app.services.audit_service import AuditService, AuditWriteError
from app.services.labor_ai_audit import LaborAiAudit
from app.services.labor_ai_settings_service import update_settings
from app.services.labor_ai_state_service import acquire_lease, release_lease, renew_lease
from app.services.production_calendar import ProductionCalendar, ShiftDef
from tests.services.labor_ai_helpers import History

pytestmark = [pytest.mark.unit]
CENTRAL = ZoneInfo("America/Chicago")
# Tuesday 2026-12-01; the Day shift is 07:00-15:30 Central = 13:00-21:30 UTC.
DAY = ShiftDef(id=1, code="D", name="Day", pattern_id=1, start_minute=420, end_minute=930, days_mask=0b1111111,
               planned_minutes=510)  # fmt: skip
CAL = ProductionCalendar(company_id=1, tz=CENTRAL, default_shifts=(DAY,), version=1, configured=True)
SHIFT_START = datetime(2026, 12, 1, 13, 0)
SHIFT_END = datetime(2026, 12, 1, 21, 30)
ENABLED_AT = SHIFT_START - timedelta(days=2)
SWEEP_AT = SHIFT_END + timedelta(hours=5)  # past the 4 h grace


class _Frozen(datetime):
    at: datetime = SHIFT_START

    @classmethod
    def utcnow(cls):  # type: ignore[override]
        return cls.at


@pytest.fixture
def h(db_session):
    history = History(db_session)
    history.admin = history.user(UserRole.ADMIN)
    db_session.commit()
    with patch.object(sweep_service, "load_production_calendar", lambda db, company_id: CAL):
        yield history


def _settings(db, h, **values):
    now = values.pop("_now", ENABLED_AT)
    current = db.query(LaborAiSettings.version).filter(LaborAiSettings.company_id == h.company_id).scalar() or 0
    update_settings(
        db,
        h.company_id,
        actor=h.admin,
        audit=AuditService(db, user=h.admin, company_id=h.company_id),
        payload=LaborAiSettingsUpdate(version=current, **values),
        now=now,
    )
    db.commit()


def _activity(db, user, op, at, company_id=1):
    _Frozen.at = at
    with patch("app.services.audit_service.datetime", _Frozen):
        AuditService(db, user=user, company_id=company_id).log(
            action="UPDATE", resource_type="work_order_operation", resource_id=op.id, description="report"
        )
    db.flush()


def _forgotten(h, *, wc=None, user=None, start=SHIFT_START + timedelta(hours=1), activity=True, entry_type=None):
    """An open clock past the shift with real activity: auto_closable at the shift end (0.75)."""
    wc = wc or h.work_center()
    user = user or h.user()
    wo = h.work_order(h.part(), status=WorkOrderStatus.IN_PROGRESS, qty=10)
    op = h.operation(wo, wc, qty=0, end=None, status=OperationStatus.IN_PROGRESS)
    kwargs = {"entry_type": entry_type} if entry_type is not None else {}
    entry = h.entry(user, op, start, None, **kwargs)
    if activity:
        _activity(h.db, user, op, SHIFT_END - timedelta(minutes=20), h.company_id)
    h.db.commit()
    return entry


def _closed(h, *, user=None, hours=2.0, end_offset=timedelta(hours=1), source="operator"):
    wc = h.work_center()
    user = user or h.user()
    wo = h.work_order(h.part(), status=WorkOrderStatus.IN_PROGRESS, qty=10)
    op = h.operation(wo, wc, qty=0, end=None, status=OperationStatus.IN_PROGRESS)
    entry = h.entry(user, op, SHIFT_START + end_offset, hours, produced=5, clock_out_source=source)
    h.db.commit()
    return entry


def _reload(db, entry_id):
    db.expire_all()
    return db.query(TimeEntry).filter(TimeEntry.id == entry_id).one()


def _decisions(db, entry_id):
    return db.query(LaborAiDecision).filter(LaborAiDecision.time_entry_id == entry_id).all()


# --------------------------------------------------------------------------------------
# Automatic close through THE clock-out writer
# --------------------------------------------------------------------------------------
@pytest.mark.parametrize("entry_type", [TimeEntryType.RUN, TimeEntryType.SETUP])
def test_automatic_close_rederives_hours_like_the_person_path(db_session, h, entry_type):
    _settings(db_session, h, auto_close=True)
    auto = _forgotten(h, entry_type=entry_type)
    person = _forgotten(h, entry_type=entry_type)
    supervisor = h.user(UserRole.SUPERVISOR)
    # The person closes theirs at the same time Labor AI will choose (the shift end).
    labor_review_service.set_clock_out(
        db_session,
        1,
        supervisor,
        AuditService(db_session, user=supervisor, company_id=1),
        person.id,
        SetClockOutRequest(clock_out=SHIFT_END, reason="Closed at the shift end", version=1),
        now=SWEEP_AT,
    )
    result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert result.closed == 1 and result.errors == 0
    auto_row, person_row = _reload(db_session, auto.id), _reload(db_session, person.id)
    assert auto_row.clock_out == SHIFT_END == person_row.clock_out
    assert auto_row.duration_hours == pytest.approx(person_row.duration_hours)
    assert auto_row.clock_out_source == "labor_ai" and person_row.clock_out_source == "supervisor"
    bucket = "actual_setup_hours" if entry_type == TimeEntryType.SETUP else "actual_run_hours"
    auto_op = db_session.get(WorkOrderOperation, auto_row.operation_id)
    person_op = db_session.get(WorkOrderOperation, person_row.operation_id)
    assert getattr(auto_op, bucket) == pytest.approx(getattr(person_op, bucket))
    assert getattr(auto_op, bucket) == pytest.approx(auto_row.duration_hours)


def test_automatic_close_audit_is_the_system_actor(db_session, h):
    _settings(db_session, h, auto_close=True)
    entry = _forgotten(h)
    sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    (decision,) = _decisions(db_session, entry.id)
    assert (decision.mode, decision.status, decision.action) == ("automatic", "applied", "close")
    assert decision.anchor == "shift_end" and decision.proposed_clock_out == SHIFT_END
    row = (
        db_session.query(AuditLog)
        .filter(AuditLog.resource_type == "time_entry", AuditLog.resource_id == entry.id)
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert row.user_id is None and row.company_id == 1
    assert row.extra_data["actor"] == "labor_ai"
    assert row.extra_data["decision_id"] == decision.id
    assert row.extra_data["clock_out_source"] == "labor_ai"
    assert row.extra_data["anchor"] == "shift_end"
    assert row.extra_data["reason"].startswith("Labor AI closed a forgotten clock: ")


def test_required_audit_failure_rolls_back_close_and_decision(db_session, h):
    _settings(db_session, h, auto_close=True)
    entry = _forgotten(h)
    with patch.object(LaborAiAudit, "log_update", side_effect=AuditWriteError("chain down")):
        result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert result.closed == 0 and result.errors == 1
    assert _reload(db_session, entry.id).clock_out is None
    assert _decisions(db_session, entry.id) == []


def test_a_lost_version_race_skips(db_session, h):
    _settings(db_session, h, auto_close=True)
    entry = _forgotten(h)
    real = sweep_service.assess_entries

    def assess_then_race(db, *args, **kwargs):
        result = real(db, *args, **kwargs)
        db.query(TimeEntry).filter(TimeEntry.id == entry.id).update(
            {"notes": "operator edited", "version": TimeEntry.version + 1}, synchronize_session=False
        )
        return result

    with patch.object(sweep_service, "assess_entries", assess_then_race):
        result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert result.closed == 0 and result.skipped_races == 1
    assert _reload(db_session, entry.id).clock_out is None
    assert _decisions(db_session, entry.id) == []


def test_a_work_order_deleted_after_the_read_is_not_closed(db_session, h):
    """R2 re-checked under the lock: a soft delete bumps no TimeEntry version."""
    _settings(db_session, h, auto_close=True)
    entry = _forgotten(h)
    real = sweep_service.assess_entries

    def assess_then_delete(db, *args, **kwargs):
        result = real(db, *args, **kwargs)
        entry.work_order.is_deleted = True
        db.flush()
        return result

    with patch.object(sweep_service, "assess_entries", assess_then_delete):
        result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert result.closed == 0 and result.skipped_races == 1
    row = _reload(db_session, entry.id)
    assert row.clock_out is None and row.version == 1
    assert _decisions(db_session, entry.id) == []


def test_a_row_someone_holds_is_skipped_busy(db_session, h):
    _settings(db_session, h, auto_close=True)
    entry = _forgotten(h)
    with patch.object(
        labor_review_service, "_locked", lambda query, skip_locked: None if skip_locked else query.first()
    ):
        result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert result.skipped_busy == 1 and result.closed == 0
    assert _reload(db_session, entry.id).clock_out is None


def test_still_working_blocks_and_stopped_closes_now(db_session, h):
    _settings(db_session, h, auto_close=True)
    working = _forgotten(h)
    stopped = _forgotten(h)
    early = SHIFT_END + timedelta(minutes=40)  # not yet due by the grace
    working.still_working_confirmed_at = early - timedelta(minutes=10)
    stopped.operator_stopped_confirmed_at = early - timedelta(minutes=10)
    db_session.commit()
    result = sweep_service.run_sweep(db_session, 1, now=early)
    assert result.closed == 1
    assert _reload(db_session, working.id).clock_out is None
    closed = _reload(db_session, stopped.id)
    assert closed.clock_out == SHIFT_END and closed.clock_out_source == "labor_ai"
    close_audit = (
        db_session.query(AuditLog)
        .filter(AuditLog.resource_type == "time_entry", AuditLog.resource_id == stopped.id)
        .order_by(AuditLog.id.desc())
        .first()
    )
    # The operator's answer -- the close's sole authority -- is on the close's own audit row.
    assert close_audit.extra_data["anchor"] == "operator_stopped"
    assert close_audit.extra_data["operator_stopped_confirmed_at"] == "2026-12-01T22:00:00Z"


def test_a_stopped_answer_over_conflicting_evidence_is_never_auto_closed(db_session, h):
    """Review fix (PR #402): successor clock-in 16:00, "Still working" 17:00, "I already stopped" 22:00.

    With auto-close on, the sweep must leave it open for a person (with its suggested fix), not write
    the successor's 16:00 -- an hour before the operator confirmed they were still working.
    """
    laser = h.work_center(kind="laser")
    # The successor bounds the clock only on an Admin-listed single-job machine (ruling 2026-12-07).
    _settings(db_session, h, auto_close=True, single_job_work_center_ids=[laser.id])
    user = h.user()
    entry = _forgotten(h, wc=laser, user=user, start=datetime(2026, 12, 1, 14, 0), activity=False)
    _forgotten(h, wc=laser, user=user, start=datetime(2026, 12, 1, 16, 0), activity=False)
    entry.still_working_confirmed_at = datetime(2026, 12, 1, 17, 0)
    entry.operator_stopped_confirmed_at = datetime(2026, 12, 1, 22, 0)
    db_session.commit()
    result = sweep_service.run_sweep(db_session, 1, now=datetime(2026, 12, 1, 22, 5))
    assert result.closed == 0
    assert _reload(db_session, entry.id).clock_out is None
    assert _decisions(db_session, entry.id) == []


def test_with_default_settings_a_later_clock_in_is_an_overlap_not_an_end(db_session, h):
    """Owner ruling 2026-12-07: no work center is single-job by default, so the same scenario on an
    unlisted laser is just two overlapping clocks. The operator's own "I already stopped" (after the
    still-working answer) carries the close; nothing waits for a person because of the overlap."""
    _settings(db_session, h, auto_close=True)
    laser = h.work_center(kind="laser")
    user = h.user()
    entry = _forgotten(h, wc=laser, user=user, start=datetime(2026, 12, 1, 14, 0), activity=False)
    later = _forgotten(h, wc=laser, user=user, start=datetime(2026, 12, 1, 16, 0), activity=False)
    entry.still_working_confirmed_at = datetime(2026, 12, 1, 17, 0)
    entry.operator_stopped_confirmed_at = datetime(2026, 12, 1, 22, 0)
    db_session.commit()
    result = sweep_service.run_sweep(db_session, 1, now=datetime(2026, 12, 1, 22, 5))
    assert result.closed == 1
    # Closed at the shift end: after "still working" (17:00), before "I already stopped" (22:00),
    # and not capped at the later clock-in (16:00).
    assert _reload(db_session, entry.id).clock_out == datetime(2026, 12, 1, 21, 30)
    assert _reload(db_session, later.id).clock_out is None  # a bare clock-in past the shift: a person's call


def test_a_still_working_answer_after_the_read_blocks_an_earlier_close_under_the_lock(db_session, h):
    """The under-lock re-check: even a stopped-answer close never lands before a still-working answer."""
    _settings(db_session, h, auto_close=True)
    entry = _forgotten(h)
    early = SHIFT_END + timedelta(minutes=40)
    entry.operator_stopped_confirmed_at = early - timedelta(minutes=10)
    db_session.commit()
    real = sweep_service.assess_entries

    def assess_then_answer(db, *args, **kwargs):
        result = real(db, *args, **kwargs)
        assert result[entry.id].verdict == "auto_closable" and result[entry.id].anchor == "operator_stopped"
        # No version bump: the re-check reads the column itself under the lock.
        db.query(TimeEntry).filter(TimeEntry.id == entry.id).update(
            {"still_working_confirmed_at": result[entry.id].suggested_clock_out + timedelta(minutes=5)},
            synchronize_session=False,
        )
        return result

    with patch.object(sweep_service, "assess_entries", assess_then_answer):
        result = sweep_service.run_sweep(db_session, 1, now=early)
    assert result.closed == 0 and result.skipped_races == 1
    assert _reload(db_session, entry.id).clock_out is None
    assert _decisions(db_session, entry.id) == []


def test_a_conflicting_assessment_is_refused_under_the_lock(db_session, h):
    """Belt and braces: an auto_closable verdict carrying conflicting_activity is never applied."""
    _settings(db_session, h, auto_close=True)
    entry = _forgotten(h)
    real = sweep_service.assess_entries

    def assess_with_conflict(db, *args, **kwargs):
        result = real(db, *args, **kwargs)
        a = result[entry.id]
        assert a.verdict == "auto_closable"
        result[entry.id] = replace(a, reasons=tuple(a.reasons) + ("conflicting_activity",))
        return result

    with patch.object(sweep_service, "assess_entries", assess_with_conflict):
        result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert result.closed == 0 and result.skipped_races == 1
    assert _reload(db_session, entry.id).clock_out is None


def test_never_twice(db_session, h):
    _settings(db_session, h, auto_close=True)
    entry = _forgotten(h)
    db_session.add(
        LaborAiDecision(
            company_id=1,
            time_entry_id=entry.id,
            action="close",
            mode="automatic",
            status="applied",
            entry_version=1,
            confidence=0.8,
            reasons=[],
            explanation="an earlier close",
            trigger="sweep",
        )
    )
    db_session.commit()
    result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert result.closed == 0 and result.skipped_races == 1
    assert _reload(db_session, entry.id).clock_out is None
    assert len(_decisions(db_session, entry.id)) == 1


# --------------------------------------------------------------------------------------
# Automatic approval through THE approval writer
# --------------------------------------------------------------------------------------
def test_approval_waits_for_the_delay_then_approves(db_session, h):
    _settings(db_session, h, auto_approve=True)
    entry = _closed(h)
    early = sweep_service.run_sweep(db_session, 1, now=entry.clock_out + timedelta(hours=2))
    assert early.approved == 0
    result = sweep_service.run_sweep(db_session, 1, now=entry.clock_out + timedelta(hours=25))
    assert result.approved == 1
    row = _reload(db_session, entry.id)
    assert row.approved is not None and row.approved_by is None and row.approval_source == "labor_ai"
    audit = (
        db_session.query(AuditLog)
        .filter(AuditLog.resource_type == "time_entry", AuditLog.resource_id == entry.id)
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert audit.user_id is None and audit.extra_data["actor"] == "labor_ai" and audit.extra_data["decision_id"]


def test_never_approves_revoked_own_close_reviewer_or_deleted(db_session, h):
    _settings(db_session, h, auto_approve=True)
    revoked = _closed(h)
    revoked.approval_source = "revoked"
    own_close = _closed(h, source="labor_ai")
    reviewer = _closed(h, user=h.user(UserRole.SUPERVISOR))
    deleted = _closed(h)
    deleted.work_order.is_deleted = True
    approved = _closed(h)
    approved.approved = SHIFT_END
    db_session.commit()
    result = sweep_service.run_sweep(db_session, 1, now=SHIFT_END + timedelta(days=2))
    assert result.approved == 0
    for entry in (revoked, own_close, reviewer, deleted):
        row = _reload(db_session, entry.id)
        assert row.approved is None
    assert _reload(db_session, approved.id).approval_source is None


def test_the_approval_writer_rechecks_under_the_lock(db_session, h):
    entry = _closed(h)
    entry.approval_source = "revoked"
    db_session.commit()
    with pytest.raises(Exception) as excinfo:
        labor_review_service.apply_time_entry_approval(
            db_session,
            1,
            labor_review_service.LaborActor.labor_ai(),
            LaborAiAudit(db_session, 1, trigger="sweep"),
            entry.id,
            approve=True,
            expected_version=entry.version,
            skip_locked=True,
            forbid_labor_ai_refusals=True,
        )
    assert getattr(excinfo.value, "status_code", None) == 409
    with pytest.raises(ValueError):
        labor_review_service.apply_time_entry_approval(
            db_session,
            1,
            labor_review_service.LaborActor.labor_ai(),
            LaborAiAudit(db_session, 1, trigger="sweep"),
            entry.id,
            approve=False,
            expected_version=None,
        )


# --------------------------------------------------------------------------------------
# Shadow, the kill switch, the lease and the breaker
# --------------------------------------------------------------------------------------
def test_shadow_when_automation_is_off(db_session, h):
    _settings(db_session, h)
    entry = _forgotten(h)
    closed = _closed(h)
    result = sweep_service.run_sweep(db_session, 1, now=SHIFT_END + timedelta(days=2))
    assert (result.closed, result.approved) == (0, 0)
    assert (result.shadow_closes, result.shadow_approvals) == (1, 1)
    assert _reload(db_session, entry.id).clock_out is None
    assert _reload(db_session, closed.id).approved is None
    (shadow,) = _decisions(db_session, entry.id)
    assert (shadow.mode, shadow.status) == ("shadow", "recorded")
    again = sweep_service.run_sweep(db_session, 1, now=SHIFT_END + timedelta(days=2, minutes=15))
    assert (again.shadow_closes, again.shadow_approvals) == (0, 0)


def test_no_settings_row_means_shadow_only(db_session, h):
    entry = _forgotten(h)
    result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert result.closed == 0 and result.shadow_closes == 1
    assert _reload(db_session, entry.id).clock_out is None


def test_master_switch_off_writes_nothing(db_session, h):
    _settings(db_session, h, enabled=False, auto_close=True)
    entry = _forgotten(h)
    result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert result.disabled and result.closed == 0 and result.shadow_closes == 0
    assert _decisions(db_session, entry.id) == []


def test_kill_switch_is_reread_between_actions(db_session, h):
    _settings(db_session, h, auto_close=True)
    first = _forgotten(h)
    second = _forgotten(h, start=SHIFT_START + timedelta(hours=2))
    real = sweep_service.read_settings_for_action
    calls = {"n": 0}

    def flip_after_first(db, company_id):
        calls["n"] += 1
        if calls["n"] == 2:
            db.query(LaborAiSettings).filter(LaborAiSettings.company_id == company_id).update(
                {"auto_close": False}, synchronize_session=False
            )
        return real(db, company_id)

    with patch.object(sweep_service, "read_settings_for_action", flip_after_first):
        result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert result.closed == 1 and result.shadow_closes == 1
    assert _reload(db_session, first.id).clock_out_source == "labor_ai"
    assert _reload(db_session, second.id).clock_out is None


def test_renew_lease_matches_only_its_own_token(db_session, h):
    token = acquire_lease(db_session, 1, "sweep", now=SWEEP_AT)
    assert token is not None
    assert renew_lease(db_session, 1, token) is True
    assert renew_lease(db_session, 1, "someone-else") is False
    release_lease(db_session, 1, token)
    assert renew_lease(db_session, 1, token) is False  # released: nothing to extend


def test_a_sweep_that_loses_its_lease_stops_acting(db_session, h):
    _settings(db_session, h, auto_close=True)
    first = _forgotten(h)
    second = _forgotten(h)
    renewals = iter([True])  # the renewal after the lazy first learn holds; the next one is lost

    with (
        patch.object(sweep_service, "LEASE_RENEW_EVERY_ACTIONS", 1),
        patch.object(sweep_service, "renew_lease", lambda db, company_id, token: next(renewals, False)),
    ):
        result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert result.lease_lost is True and result.closed == 1
    closed = [e for e in (first, second) if _reload(db_session, e.id).clock_out is not None]
    assert len(closed) == 1


def test_lease_busy(db_session, h):
    _settings(db_session, h, auto_close=True)
    _forgotten(h)
    assert acquire_lease(db_session, 1, "learn", now=SWEEP_AT) is not None
    result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert result.busy and result.closed == 0


def test_breaker_pauses_soft_closes_and_hard_ones_proceed(db_session, h):
    _settings(db_session, h, auto_close=True)
    soft = [_forgotten(h, start=SHIFT_START + timedelta(minutes=i)) for i in range(26)]
    hard = _forgotten(h)
    hard.operator_stopped_confirmed_at = SWEEP_AT - timedelta(minutes=5)
    db_session.commit()
    result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert result.paused and result.paused_count == 26
    assert result.closed == 1 and result.shadow_closes == 26
    assert _reload(db_session, hard.id).clock_out_source == "labor_ai"
    assert all(_reload(db_session, e.id).clock_out is None for e in soft)
    # Paused clocks wait for a person: a later sweep does not close them either.
    later = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT + timedelta(minutes=15))
    assert later.closed == 0


def test_sparse_vii_one_open_clock_after_shift_end_does_not_trip(db_session, h):
    _settings(db_session, h, auto_close=True)
    entry = _forgotten(h)
    result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert not result.paused and result.closed == 1
    assert sweep_service.breaker_threshold(db_session, 1, now=SWEEP_AT, calendar=CAL) == 25
    assert _reload(db_session, entry.id).clock_out == SHIFT_END


def test_backlog_is_left_to_a_person(db_session, h):
    entry = _forgotten(h)
    _settings(db_session, h, auto_close=True, _now=SWEEP_AT)  # switched on after it was due
    result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT + timedelta(minutes=10))
    assert result.closed == 0
    assert _reload(db_session, entry.id).clock_out is None


# --------------------------------------------------------------------------------------
# Isolation and alerts
# --------------------------------------------------------------------------------------
def test_one_failing_entry_does_not_stop_the_others(db_session, h):
    _settings(db_session, h, auto_close=True)
    bad = _forgotten(h)
    good = _forgotten(h, start=SHIFT_START + timedelta(hours=2))
    real = sweep_service.apply_clock_out

    def flaky(db, company_id, actor, audit, time_entry_id, **kwargs):
        if time_entry_id == bad.id:
            raise OperationalError("UPDATE", {}, Exception("disk full"))
        return real(db, company_id, actor, audit, time_entry_id, **kwargs)

    with patch.object(sweep_service, "apply_clock_out", flaky):
        result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert result.errors == 1 and result.closed == 1
    assert _reload(db_session, good.id).clock_out_source == "labor_ai"


def test_two_company_isolation(db_session, h):
    _settings(db_session, h, auto_close=True)
    other = History(db_session, company_id=2)
    foreign = _forgotten(other)
    mine = _forgotten(h)
    result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert result.closed == 1
    assert _reload(db_session, mine.id).clock_out is not None
    assert _reload(db_session, foreign.id).clock_out is None
    assert db_session.query(LaborAiDecision).filter(LaborAiDecision.company_id == 2).count() == 0


def test_alert_candidates_are_returned_and_nothing_is_dispatched(db_session, h):
    _settings(db_session, h)
    entry = _forgotten(h, activity=False)  # 0.55: needs a person
    before = db_session.query(Notification).count()
    result = sweep_service.run_sweep(db_session, 1, now=SHIFT_END + timedelta(hours=1))
    (item,) = result.alert_candidates
    assert item.time_entry_id == entry.id and item.entry_shift_end == SHIFT_END
    assert item.shift_name == "Day"
    assert db_session.query(Notification).count() == before
    assert sweep_service.run_sweep(db_session, 1, now=SHIFT_END + timedelta(minutes=10)).alert_candidates == []


def test_sweep_records_its_summary(db_session, h):
    from app.services.labor_ai_state_service import get_state

    _settings(db_session, h, auto_close=True)
    _forgotten(h)
    sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    db_session.expire_all()
    state = get_state(db_session, 1)
    assert state.last_sweep_at == SWEEP_AT and state.last_sweep_summary["closed"] == 1
    assert state.lease_token is None


def test_preview_and_summary_are_pure(db_session, h):
    _settings(db_session, h)
    _forgotten(h)
    _closed(h)
    counts = (db_session.query(AuditLog).count(), db_session.query(LaborAiDecision).count())
    preview = sweep_service.preview(db_session, 1, now=SHIFT_END + timedelta(days=2))
    summary = sweep_service.summary(db_session, 1, now=SHIFT_END + timedelta(days=2))
    assert preview["would_close_now"] == 1 and preview["would_approve_now"] == 1
    assert preview["backlog_open_due"] == 1
    assert summary["ready_to_approve"] == 1 and summary["needs_review_open"] == 1
    assert (db_session.query(AuditLog).count(), db_session.query(LaborAiDecision).count()) == counts
