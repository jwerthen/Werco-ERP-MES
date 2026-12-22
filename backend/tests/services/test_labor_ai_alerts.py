"""Labor AI supervisor notifications (spec 5.4): the open-clock digest, the daily summary, the paused alert.

Invented names only (the repo is public). Every dispatch runs offline: the two Redis touch-points
are stubbed (``_patch_no_redis``), so the in-app ``Notification`` rows are what is asserted.
"""

import asyncio
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from app.models.labor_ai import LaborAiDecision, LaborAiSettings
from app.models.notification import Notification, NotificationLog, NotificationPreference
from app.models.user import UserRole
from app.models.work_order import OperationStatus
from app.schemas.labor_ai import LaborAiSettingsUpdate
from app.services import labor_ai_alerts as alerts
from app.services import labor_ai_sweep_service as sweep_service
from app.services import notification_dispatch as dispatch
from app.services import notification_links as links
from app.services.audit_service import AuditService
from app.services.labor_ai_settings_service import update_settings
from app.services.labor_ai_sweep_service import OpenClockAlertItem
from app.services.notification_catalog import (
    CHANNEL_EMAIL,
    CHANNEL_IN_APP,
    CHANNEL_SMS,
    LABOR_AI_IN_APP_ONLY_EVENTS,
    get_entry,
)
from app.services.notification_email_recipients import EMAIL_EVENTS
from app.services.production_calendar import ProductionCalendar, ShiftDef
from tests.services.labor_ai_helpers import History

pytestmark = [pytest.mark.unit]

CENTRAL = ZoneInfo("America/Chicago")
# Tuesday 2026-12-01; the Day shift is 07:00-15:30 Central = 13:00-21:30 UTC.
DAY = ShiftDef(id=1, code="D", name="Day", pattern_id=1, start_minute=420, end_minute=930, days_mask=0b1111111,
               planned_minutes=510)  # fmt: skip
CAL = ProductionCalendar(company_id=1, tz=CENTRAL, default_shifts=(DAY,), version=1, configured=True)
UNCONFIGURED = ProductionCalendar(company_id=1, tz=CENTRAL, default_shifts=(), version=1, configured=False)
SHIFT_START = datetime(2026, 12, 1, 13, 0)
SHIFT_END = datetime(2026, 12, 1, 21, 30)
PROD_DAY = date(2026, 12, 1)

EVENTS = (alerts.DIGEST_EVENT, alerts.SUMMARY_EVENT, alerts.PAUSED_EVENT)


def _patch_no_redis(monkeypatch):
    email_spy = AsyncMock()
    monkeypatch.setattr(dispatch, "enqueue_job", email_spy)
    monkeypatch.setattr(dispatch, "_dedup_reserve", AsyncMock(return_value=True))
    return email_spy


@pytest.fixture
def h(db_session, monkeypatch):
    _patch_no_redis(monkeypatch)
    history = History(db_session)
    history.admin = history.user(UserRole.ADMIN)
    history.supervisor = history.user(UserRole.SUPERVISOR)
    history.manager = history.user(UserRole.MANAGER)
    history.operator = history.user(UserRole.OPERATOR)
    db_session.commit()
    with (
        patch.object(alerts, "load_production_calendar", lambda db, company_id: CAL),
        patch.object(sweep_service, "load_production_calendar", lambda db, company_id: CAL),
    ):
        yield history


def _settings(db, h, **values):
    current = db.query(LaborAiSettings.version).filter(LaborAiSettings.company_id == h.company_id).scalar() or 0
    update_settings(
        db,
        h.company_id,
        actor=h.admin,
        audit=AuditService(db, user=h.admin, company_id=h.company_id),
        payload=LaborAiSettingsUpdate(version=current, **values),
        now=SHIFT_START - timedelta(days=2),
    )
    db.commit()


def _item(n, *, wc_name="Weld cell 7", clock_in=None, shift_end=SHIFT_END, shift_name="Day", wc_id=None):
    return OpenClockAlertItem(
        time_entry_id=1000 + n,
        user_id=1,
        operation_id=None,
        work_order_id=None,
        work_center_id=wc_id,
        work_center_name=wc_name,
        clock_in=clock_in or SHIFT_START + timedelta(minutes=30 * n),
        entry_shift_end=shift_end,
        shift_name=shift_name,
        reasons=("past_shift_end",),
    )


def _notes(db, event_key, company_id=1):
    return (
        db.query(Notification)
        .filter(Notification.company_id == company_id, Notification.event_key == event_key)
        .order_by(Notification.id)
        .all()
    )


def _decision(db, h, entry, *, action="close", mode="automatic", status="applied", created_at=None, resolved_at=None):
    row = LaborAiDecision(
        company_id=h.company_id,
        time_entry_id=entry.id,
        action=action,
        mode=mode,
        status=status,
        entry_version=1,
        confidence=0.8,
        reasons=[],
        explanation="an invented decision",
        trigger="sweep",
        created_at=created_at or SHIFT_END + timedelta(hours=5),
        resolved_at=resolved_at,
    )
    db.add(row)
    db.flush()
    return row


def _closed_entry(h):
    wc = h.work_center()
    wo = h.work_order(h.part())
    op = h.operation(wo, wc)
    return h.entry(h.operator, op, SHIFT_START, 2)


# --------------------------------------------------------------------------------------
# Catalog + links
# --------------------------------------------------------------------------------------
def test_catalog_entries():
    digest, summary, paused = (get_entry(key) for key in EVENTS)
    for entry in (digest, summary, paused):
        assert entry is not None
        assert entry.sms_eligible is False and CHANNEL_SMS not in entry.default_channels
        assert entry.recurring is True and entry.source_event_types == ()
        assert entry.mandatory_channel is None
    assert digest.default_channels == frozenset({CHANNEL_IN_APP})
    assert summary.default_channels == frozenset({CHANNEL_IN_APP})
    assert paused.default_channels == frozenset({CHANNEL_IN_APP})
    assert CHANNEL_EMAIL not in digest.default_channels
    assert CHANNEL_EMAIL not in summary.default_channels
    assert CHANNEL_EMAIL not in paused.default_channels
    assert set(digest.roles) == {UserRole.SUPERVISOR, UserRole.MANAGER}
    assert set(summary.roles) == {UserRole.SUPERVISOR, UserRole.MANAGER}
    assert set(paused.roles) == {UserRole.ADMIN, UserRole.MANAGER}
    assert (digest.severity, summary.severity, paused.severity) == ("warning", "info", "warning")


def test_links_are_registered_templates():
    assert links.LABOR_REVIEW_OPEN in links.ALL_LINK_TEMPLATES
    assert links.LABOR_REVIEW_NEEDS_YOU in links.ALL_LINK_TEMPLATES
    assert links.LABOR_REVIEW_OPEN.startswith("/labor-review?")
    assert links.LABOR_REVIEW_NEEDS_YOU.startswith("/labor-review?")


# --------------------------------------------------------------------------------------
# Open-clock digest
# --------------------------------------------------------------------------------------
def test_digest_once_per_shift_occurrence(db_session, h):
    items = [_item(1, wc_name="Weld cell 7"), _item(2, wc_name="Press brake 2")]
    sent = asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, items, calendar=CAL))
    assert sent == 1
    rows = _notes(db_session, alerts.DIGEST_EVENT)
    assert {row.user_id for row in rows} == {h.supervisor.id, h.manager.id}
    row = rows[0]
    assert row.related_type == alerts.DIGEST_RELATED_TYPE
    assert row.related_id == alerts.shift_related_id(SHIFT_END)
    assert row.link == links.LABOR_REVIEW_OPEN
    assert row.title == "2 clocks still open after Day ended"
    assert row.body == (
        "Started between 7:30 AM and 8:00 AM at Press brake 2, Weld cell 7. Labor AI will not close these itself."
    )

    # The next sweep sees the same shift's clocks: nothing is sent again.
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, items, calendar=CAL)) == 0
    assert len(_notes(db_session, alerts.DIGEST_EVENT)) == 2

    # A clock that became a candidate after the digest (a still-working hold that expired) is
    # announced in a follow-up of only that clock -- never silently dropped.
    again = asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, items + [_item(3)], calendar=CAL))
    assert again == 1
    follow_ups = [
        row for row in _notes(db_session, alerts.DIGEST_EVENT) if row.related_type != alerts.DIGEST_RELATED_TYPE
    ]
    assert {(row.related_type, row.related_id) for row in follow_ups} == {("LaborOpenClockDigestMore", 1003)}
    assert follow_ups[0].title == "1 more clock still open after Day ended"
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, items + [_item(3)], calendar=CAL)) == 0
    assert len(_notes(db_session, alerts.DIGEST_EVENT)) == 4

    # The next day's shift is a new occurrence.
    tomorrow = [_item(4, clock_in=SHIFT_START + timedelta(days=1, hours=1), shift_end=SHIFT_END + timedelta(days=1))]
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, tomorrow, calendar=CAL)) == 1
    assert len(_notes(db_session, alerts.DIGEST_EVENT)) == 6


def test_a_later_no_shift_clock_gets_its_own_follow_up(db_session, h):
    """Without shifts each clock becomes due at its own time; the second one is not swallowed by the first."""
    first = [_item(1, shift_end=None, shift_name=None)]
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, first, calendar=UNCONFIGURED)) == 1
    later = first + [_item(2, clock_in=SHIFT_START + timedelta(hours=3), shift_end=None, shift_name=None)]
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, later, calendar=UNCONFIGURED)) == 1
    keys = {(row.related_type, row.related_id) for row in _notes(db_session, alerts.DIGEST_EVENT)}
    assert keys == {(alerts.DIGEST_DAY_RELATED_TYPE, 20261201), ("LaborOpenClockDigestDayMore", 1002)}
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, later, calendar=UNCONFIGURED)) == 0


def test_a_clock_that_stops_and_becomes_a_candidate_again_is_announced_again(db_session, h):
    items = [_item(1), _item(2)]
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, items, calendar=CAL)) == 1
    # Clock 2 is answered "still working" (no longer a candidate): the map is pruned.
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, [_item(1)], calendar=CAL)) == 0
    assert set(alerts.alerted_entries(db_session, 1)) == {"1001"}
    # Its hold expires: it is announced again, as a follow-up.
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, items, calendar=CAL)) == 1


def test_the_only_candidate_is_announced_again_after_an_empty_sweep(db_session, h):
    """An empty sweep prunes the announced set too, so a lone clock whose hold expires is re-announced."""
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, [_item(1)], calendar=CAL)) == 1
    # Answered "still working": no candidates at all this sweep. Nothing is sent; the map is cleared.
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, [], calendar=CAL)) == 0
    assert alerts.alerted_entries(db_session, 1) == {}
    # The hold expires: the same clock is announced again (a follow-up of the same shift).
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, [_item(1)], calendar=CAL)) == 1


def test_digest_without_shifts_groups_by_production_day(db_session, h):
    items = [_item(1, shift_end=None, shift_name=None), _item(2, shift_end=None, shift_name=None)]
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, items, calendar=UNCONFIGURED)) == 1
    row = _notes(db_session, alerts.DIGEST_EVENT)[0]
    assert row.related_type == alerts.DIGEST_DAY_RELATED_TYPE
    assert row.related_id == 20261201
    assert row.title == "2 clocks still open from Dec 1"
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, items, calendar=UNCONFIGURED)) == 0


def test_digest_carries_no_person_or_part(db_session, h):
    wc = h.work_center(name="Laser bay 3")
    part = h.part()
    wo = h.work_order(part)
    op = h.operation(wo, wc, name="Deburr flange", status=OperationStatus.IN_PROGRESS)
    entry = h.entry(h.operator, op, SHIFT_START + timedelta(hours=1), None)
    item = OpenClockAlertItem(
        time_entry_id=entry.id,
        user_id=h.operator.id,
        operation_id=op.id,
        work_order_id=wo.id,
        work_center_id=wc.id,
        work_center_name=wc.name,
        clock_in=entry.clock_in,
        entry_shift_end=SHIFT_END,
        shift_name="Day",
    )
    asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, [item], calendar=CAL))
    row = _notes(db_session, alerts.DIGEST_EVENT)[0]
    text = f"{row.title} {row.body}"
    for forbidden in (
        h.operator.first_name,
        h.operator.last_name,
        h.operator.employee_id,
        part.part_number,
        part.name,
        wo.work_order_number,
        "Deburr flange",
    ):
        assert forbidden not in text
    assert row.title == "1 clock still open after Day ended"
    assert "Laser bay 3" in row.body


def test_digest_lists_at_most_five_work_centers(db_session, h):
    items = [_item(n, wc_name=f"Cell {n}") for n in range(1, 8)]
    asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, items, calendar=CAL))
    body = _notes(db_session, alerts.DIGEST_EVENT)[0].body
    assert "and 2 more" in body and "Cell 6" not in body


def test_digest_audience_and_dedupe_are_per_company(db_session, h):
    other = History(db_session, company_id=2)
    other_sup = other.user(UserRole.SUPERVISOR)
    db_session.commit()
    items = [_item(1)]
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, items, calendar=CAL)) == 1
    assert all(row.user_id != other_sup.id for row in _notes(db_session, alerts.DIGEST_EVENT))
    # Company 1's digest for that shift does not suppress company 2's.
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 2, items, calendar=CAL)) == 1
    assert [row.user_id for row in _notes(db_session, alerts.DIGEST_EVENT, company_id=2)] == [other_sup.id]


def test_no_candidates_sends_nothing(db_session, h):
    assert asyncio.run(alerts.dispatch_open_clock_digest(db_session, 1, [], calendar=CAL)) == 0
    assert _notes(db_session, alerts.DIGEST_EVENT) == []


# --------------------------------------------------------------------------------------
# Daily summary
# --------------------------------------------------------------------------------------
def test_summary_skipped_when_everything_is_zero(db_session, h):
    now = SHIFT_END + timedelta(hours=12)
    assert asyncio.run(alerts.dispatch_daily_summary(db_session, 1, PROD_DAY, now=now)) is False
    assert _notes(db_session, alerts.SUMMARY_EVENT) == []


def test_summary_counts_and_dedupes_per_day(db_session, h):
    entries = [_closed_entry(h) for _ in range(5)]
    _decision(db_session, h, entries[0], action="close")
    _decision(db_session, h, entries[1], action="approve")
    _decision(db_session, h, entries[2], action="close", mode="shadow", status="recorded")
    _decision(db_session, h, entries[3], action="close", status="reverted", resolved_at=SHIFT_END + timedelta(hours=6))
    # The previous day: not counted.
    _decision(db_session, h, entries[4], action="approve", created_at=SHIFT_START - timedelta(days=1))
    db_session.commit()
    now = SHIFT_END + timedelta(hours=12)
    counts = alerts.summary_counts(db_session, 1, PROD_DAY, now=now)
    assert counts["auto_closed"] == 2 and counts["auto_approved"] == 1
    assert counts["shadow_would_close"] == 1 and counts["reverted"] == 1 and counts["overridden"] == 0

    assert asyncio.run(alerts.dispatch_daily_summary(db_session, 1, PROD_DAY, now=now)) is True
    rows = _notes(db_session, alerts.SUMMARY_EVENT)
    assert {row.user_id for row in rows} == {h.supervisor.id, h.manager.id}
    assert rows[0].related_type == alerts.SUMMARY_RELATED_TYPE and rows[0].related_id == 20261201
    assert rows[0].link == links.LABOR_REVIEW_NEEDS_YOU
    assert rows[0].title.startswith("Labor AI: closed 2, approved 1, ")
    for forbidden in (h.operator.first_name, h.operator.last_name):
        assert forbidden not in f"{rows[0].title} {rows[0].body}"

    assert asyncio.run(alerts.dispatch_daily_summary(db_session, 1, PROD_DAY, now=now)) is False
    assert len(_notes(db_session, alerts.SUMMARY_EVENT)) == 2
    # The next day is its own key: the live "need you" count alone is worth a summary.
    assert asyncio.run(alerts.dispatch_daily_summary(db_session, 1, PROD_DAY + timedelta(days=1), now=now)) is True
    assert {row.related_id for row in _notes(db_session, alerts.SUMMARY_EVENT)} == {20261201, 20261202}


def test_another_companys_summary_does_not_suppress_this_one(db_session, h):
    other = History(db_session, company_id=2)
    other.user(UserRole.SUPERVISOR)
    other_entry = other.entry(
        other.user(), other.operation(other.work_order(other.part()), other.work_center()), SHIFT_START, 2
    )
    db_session.add(
        LaborAiDecision(
            company_id=2,
            time_entry_id=other_entry.id,
            action="close",
            mode="automatic",
            status="applied",
            entry_version=1,
            confidence=0.8,
            reasons=[],
            explanation="an invented decision",
            trigger="sweep",
            created_at=SHIFT_END + timedelta(hours=5),
        )
    )
    _decision(db_session, h, _closed_entry(h), action="close")
    db_session.commit()
    now = SHIFT_END + timedelta(hours=12)
    assert asyncio.run(alerts.dispatch_daily_summary(db_session, 2, PROD_DAY, now=now)) is True
    assert asyncio.run(alerts.dispatch_daily_summary(db_session, 1, PROD_DAY, now=now)) is True
    # Company 1 counts only its own decision.
    assert _notes(db_session, alerts.SUMMARY_EVENT)[0].title.startswith("Labor AI: closed 1, approved 0, ")


# --------------------------------------------------------------------------------------
# Paused
# --------------------------------------------------------------------------------------
def test_paused_only_while_auto_close_is_on(db_session, h):
    assert asyncio.run(alerts.dispatch_paused(db_session, 1, 9, PROD_DAY)) is False
    assert _notes(db_session, alerts.PAUSED_EVENT) == []

    _settings(db_session, h, auto_close=True)
    assert asyncio.run(alerts.dispatch_paused(db_session, 1, 9, PROD_DAY)) is True
    rows = _notes(db_session, alerts.PAUSED_EVENT)
    assert {row.user_id for row in rows} == {h.admin.id, h.manager.id}
    assert rows[0].related_type == alerts.PAUSED_RELATED_TYPE and rows[0].related_id == 20261201
    assert rows[0].link == links.LABOR_REVIEW_NEEDS_YOU
    assert "9 forgotten clocks were" in rows[0].body


def test_paused_at_most_once_per_production_day(db_session, h):
    _settings(db_session, h, auto_close=True)
    assert asyncio.run(alerts.dispatch_paused(db_session, 1, 9, PROD_DAY)) is True
    assert asyncio.run(alerts.dispatch_paused(db_session, 1, 12, PROD_DAY)) is False
    assert asyncio.run(alerts.dispatch_paused(db_session, 1, 9, PROD_DAY + timedelta(days=1))) is True
    assert len(_notes(db_session, alerts.PAUSED_EVENT)) == 4


def test_related_id_helpers():
    assert alerts.day_related_id(date(2026, 12, 5)) == 20261205
    naive = alerts.shift_related_id(SHIFT_END)
    assert alerts.shift_related_id(SHIFT_END.replace(tzinfo=timezone.utc)) == naive
    assert alerts.shift_related_id(SHIFT_END + timedelta(minutes=1)) == naive + 1


def test_labor_ai_alerts_are_in_app_only_and_not_email_recipient_events():
    assert set(EVENTS) == LABOR_AI_IN_APP_ONLY_EVENTS
    for key in EVENTS:
        assert key not in EMAIL_EVENTS
        assert CHANNEL_EMAIL not in get_entry(key).default_channels


def test_saved_email_preference_does_not_mail_labor_ai_alerts(db_session, h, monkeypatch):
    email_spy = _patch_no_redis(monkeypatch)
    db_session.add(
        NotificationPreference(
            user_id=h.supervisor.id,
            company_id=h.company_id,
            preferences={
                alerts.SUMMARY_EVENT: {"in_app": True, "email": True, "sms": False, "digest": True},
                alerts.PAUSED_EVENT: {"in_app": True, "email": True, "sms": False, "digest": False},
            },
        )
    )
    _decision(db_session, h, _closed_entry(h), action="close")
    db_session.commit()
    now = SHIFT_END + timedelta(hours=12)
    assert asyncio.run(alerts.dispatch_daily_summary(db_session, 1, PROD_DAY, now=now)) is True
    _settings(db_session, h, auto_close=True)
    assert asyncio.run(alerts.dispatch_paused(db_session, 1, 9, PROD_DAY)) is True
    email_spy.assert_not_called()
    assert (
        db_session.query(NotificationLog)
        .filter(NotificationLog.event_type.in_(EVENTS), NotificationLog.channel == "email")
        .count()
        == 0
    )
    assert {row.user_id for row in _notes(db_session, alerts.SUMMARY_EVENT)} == {h.supervisor.id, h.manager.id}
