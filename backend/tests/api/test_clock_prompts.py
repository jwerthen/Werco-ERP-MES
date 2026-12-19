"""Clock prompts on the floor (Labor AI spec 5.1 / 5.2). Invented names only (the repo is public).

* ``clock_prompts`` on ``GET /shop-floor/my-active-job`` -- every kind, ``stale``, the
  still-working hold, the stopped acknowledgement, ``operator_prompts`` / ``enabled`` off,
  ``single_job_work_center`` on each job, and the existing keys unchanged;
* the roster ``prompt_kind`` on ``GET /shop-floor/work-center-queue/{id}`` (exact-key pin);
* query-count pins for both polls;
* ``POST /shop-floor/clock-prompts/{id}/answer``.
"""

from datetime import datetime, timedelta
from typing import Callable, List
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_CLOCK_PROMPT
from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.labor_ai import LaborAiSettings
from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import UserRole
from app.models.work_order import OperationStatus, WorkOrderStatus
from app.schemas.labor_ai import LaborAiSettingsUpdate
from app.services import clock_prompt_service
from app.services import labor_ai_sweep_service as sweep_service
from app.services import labor_review_service
from app.services.audit_service import AuditService, AuditWriteError
from app.services.labor_ai_settings_service import update_settings
from app.services.labor_standards_service import learn_company
from app.services.production_calendar import ProductionCalendar, ShiftDef
from tests.services.labor_ai_helpers import History

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

CENTRAL = ZoneInfo("America/Chicago")
# Tuesday 2026-12-01; the Day shift is 07:00-15:30 Central = 13:00-21:30 UTC.
DAY = ShiftDef(id=1, code="D", name="Day", pattern_id=1, start_minute=420, end_minute=930, days_mask=0b1111111,
               planned_minutes=510)  # fmt: skip
CAL = ProductionCalendar(company_id=1, tz=CENTRAL, default_shifts=(DAY,), version=1, configured=True)
SHIFT_START = datetime(2026, 12, 1, 13, 0)
SHIFT_END = datetime(2026, 12, 1, 21, 30)

MY_ACTIVE_JOB = "/api/v1/shop-floor/my-active-job"

# What each running job carried before Labor AI; the job dict gains exactly one key.
PRE_EXISTING_JOB_KEYS = {
    "time_entry_id",
    "clock_in",
    "entry_type",
    "work_order_id",
    "operation_id",
    "work_center_id",
    "work_order_number",
    "unit_number",
    "part_number",
    "part_name",
    "part_revision",
    "operation_name",
    "operation_number",
    "work_center_name",
    "quantity_ordered",
    "work_order_quantity_ordered",
    "component_quantity",
    "quantity_complete",
    "operation_quantity_scrapped",
    "upstream_quantity_short",
    "quantity_good_ceiling",
    "quantity_unaccounted",
    "upstream_short_uncredited",
    "quantity_produced",
    "quantity_scrapped",
    "approved",
    "approved_by",
    "laser_nest",
    "material_ties",
    "last_report",
    "next_operation",
    "downtime_minutes",
    "work_order_notes",
    "work_order_special_instructions",
    "operation_description",
    "operation_setup_instructions",
    "operation_run_instructions",
}
ROSTER_KEYS = {"time_entry_id", "user_id", "operator_name", "employee_id", "entry_type", "clock_in", "prompt_kind"}
PROMPT_KEYS = {
    "kind",
    "severity",
    "time_entry_id",
    "operation_id",
    "clock_in",
    "work_order_number",
    "unit_number",
    "operation_number",
    "operation_name",
    "work_center_id",
    "work_center_name",
    "elapsed_minutes",
    "shift_end",
    "expected_minutes",
    "superseded_by",
    "stale",
    "still_working_confirmed_at",
    "operator_stopped_confirmed_at",
    "auto_close_at",
    "can_answer",
}


class _Frozen(datetime):
    at: datetime = SHIFT_START

    @classmethod
    def utcnow(cls):  # type: ignore[override]
        return cls.at


@pytest.fixture(autouse=True)
def _clean_cache():
    clock_prompt_service.clear_clock_prompt_cache()
    yield
    clock_prompt_service.clear_clock_prompt_cache()


@pytest.fixture
def h(db_session):
    history = History(db_session)
    history.admin = history.user(UserRole.ADMIN)
    db_session.commit()
    with (
        patch.object(clock_prompt_service, "load_production_calendar", lambda db, company_id: CAL),
        patch.object(sweep_service, "load_production_calendar", lambda db, company_id: CAL),
        patch.object(clock_prompt_service, "datetime", _Frozen),
    ):
        yield history


def at(when: datetime) -> None:
    _Frozen.at = when
    clock_prompt_service.clear_clock_prompt_cache()


def headers(user, **kw) -> dict:
    token = create_access_token(subject=user.id, company_id=user.company_id, **kw)
    return {"Authorization": f"Bearer {token}", "X-Requested-With": "XMLHttpRequest"}


def settings(db, h, **values):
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
    clock_prompt_service.clear_clock_prompt_cache()


def open_job(h, *, wc=None, user=None, start=SHIFT_START + timedelta(hours=1), op_status=OperationStatus.IN_PROGRESS,
             wo_status=WorkOrderStatus.IN_PROGRESS, entry_type=TimeEntryType.RUN, part=None, number="10"):  # fmt: skip
    wc = wc or h.work_center()
    user = user or h.user()
    wo = h.work_order(part or h.part(), status=wo_status, qty=10)
    op = h.operation(wo, wc, qty=0, end=None, status=op_status, number=number, name="Weld frame")
    entry = h.entry(user, op, start, None, entry_type=entry_type)
    h.db.commit()
    return entry, op, wo, wc, user


def prompts(client, user, **params) -> List[dict]:
    resp = client.get(MY_ACTIVE_JOB, headers=headers(user), params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()["clock_prompts"]


def count_queries(db: Session, fn: Callable) -> int:
    statements: List[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    bind = db.get_bind()
    event.listen(bind, "after_cursor_execute", _record)
    try:
        fn()
    finally:
        event.remove(bind, "after_cursor_execute", _record)
    return len(statements)


def reload(db, entry_id) -> TimeEntry:
    db.expire_all()
    return db.query(TimeEntry).filter(TimeEntry.id == entry_id).one()


# --------------------------------------------------------------------------------------
# my-active-job: the kinds
# --------------------------------------------------------------------------------------
def test_past_shift_end_prompt_and_payload_shape(client: TestClient, h):
    entry, op, wo, wc, user = open_job(h)
    at(SHIFT_END + timedelta(minutes=20))
    resp = client.get(MY_ACTIVE_JOB, headers=headers(user))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"active_jobs", "active_job", "server_time", "dispatch_notices", "clock_prompts"}
    (job,) = body["active_jobs"]
    # PR 5b added the "changed -- verify" keys (part_id, engineering_changes) to every job.
    # Slice 4 added batch: live sibling status, null when the job is not a batch member.
    assert set(job) == PRE_EXISTING_JOB_KEYS | {
        "single_job_work_center",
        "part_id",
        "engineering_changes",
        "batch",
    }
    assert job["batch"] is None
    assert job["single_job_work_center"] is False
    (prompt,) = body["clock_prompts"]
    assert set(prompt) == PROMPT_KEYS
    assert prompt["kind"] == "past_shift_end" and prompt["severity"] == "warning"
    assert prompt["time_entry_id"] == entry.id and prompt["operation_id"] == op.id
    assert prompt["work_order_number"] == wo.work_order_number and prompt["work_center_name"] == wc.name
    assert prompt["shift_end"] == "2026-12-01T21:30:00Z" and prompt["clock_in"] == "2026-12-01T14:00:00Z"
    assert prompt["elapsed_minutes"] == 470
    assert prompt["stale"] is False and prompt["can_answer"] is True
    assert prompt["expected_minutes"] is None and prompt["superseded_by"] is None
    # auto_close is off by default: no auto-close time is promised.
    assert prompt["auto_close_at"] is None


def test_stale_after_an_hour_past_the_shift(client, h):
    _, _, _, _, user = open_job(h)
    at(SHIFT_END + timedelta(minutes=90))
    (prompt,) = prompts(client, user)
    assert prompt["kind"] == "past_shift_end" and prompt["stale"] is True


def test_auto_close_at_only_when_auto_close_is_on(client, h, db_session):
    entry, op, _, _, user = open_job(h)
    # A report near the shift end (prompt mode reads activity from the operation's last report)
    # makes the close confident (spec 3.5).
    op.last_reported_at = SHIFT_END - timedelta(minutes=20)
    entry.quantity_produced = 3
    db_session.commit()
    at(SHIFT_END + timedelta(minutes=20))
    (off,) = prompts(client, user)
    assert off["kind"] == "past_shift_end" and off["auto_close_at"] is None
    settings(db_session, h, auto_close=True)
    (on,) = prompts(client, user)
    # Due at the shift end + the 240-minute grace.
    assert on["auto_close_at"] == "2026-12-02T01:30:00Z"


def test_open_on_closed_work(client, h):
    entry, *_, user = open_job(h, op_status=OperationStatus.COMPLETE)
    at(SHIFT_END + timedelta(minutes=20))
    (prompt,) = prompts(client, user)
    assert prompt["kind"] == "open_on_closed_work" and prompt["can_answer"] is False
    assert prompt["time_entry_id"] == entry.id


def test_superseded_same_machine_on_a_single_job_work_center(client, h, db_session):
    laser = h.work_center(kind="laser", name="Laser 1")
    settings(db_session, h, single_job_work_center_ids=[laser.id])  # an Admin's explicit list
    first, _, _, _, user = open_job(h, wc=laser)
    second, *_ = open_job(h, wc=laser, user=user, start=first.clock_in + timedelta(hours=1))
    at(second.clock_in + timedelta(minutes=45))
    body = client.get(MY_ACTIVE_JOB, headers=headers(user)).json()
    assert {job["time_entry_id"]: job["single_job_work_center"] for job in body["active_jobs"]} == {
        first.id: True,
        second.id: True,
    }
    (prompt,) = body["clock_prompts"]
    assert prompt["kind"] == "superseded_same_machine" and prompt["time_entry_id"] == first.id
    assert prompt["stale"] is True and prompt["severity"] == "warning"
    assert prompt["superseded_by"]["time_entry_id"] == second.id
    assert prompt["superseded_by"]["clock_in"] == "2026-12-01T15:00:00Z"


def test_no_work_center_is_single_job_by_default(client, h):
    """Owner ruling 2026-12-07: with no list saved, a laser is not single-job -- no flag on the job
    (so no "clock out first?" pre-check on the floor) and no superseded prompt."""
    laser = h.work_center(kind="laser", name="Laser 2")
    first, _, _, _, user = open_job(h, wc=laser)
    second, *_ = open_job(h, wc=laser, user=user, start=first.clock_in + timedelta(hours=1))
    at(second.clock_in + timedelta(minutes=45))
    body = client.get(MY_ACTIVE_JOB, headers=headers(user)).json()
    assert {job["time_entry_id"]: job["single_job_work_center"] for job in body["active_jobs"]} == {
        first.id: False,
        second.id: False,
    }
    assert body["clock_prompts"] == []


def test_longer_than_usual_carries_the_expected_minutes(client, h, db_session):
    weld = h.work_center()
    part = h.part()
    for i in range(6):
        h.job(weld, h.user(), SHIFT_START - timedelta(days=10 + i), 1.0, part=part, number="10", qty=10)
    db_session.commit()
    learn_company(db_session, 1, now=SHIFT_START, trigger="test")
    entry, *_, user = open_job(h, wc=weld, part=part, start=SHIFT_START)
    at(SHIFT_START + timedelta(hours=4))
    (prompt,) = prompts(client, user)
    assert prompt["kind"] == "longer_than_usual" and prompt["severity"] == "info"
    assert prompt["expected_minutes"] is not None and 30 <= prompt["expected_minutes"] <= 120
    assert prompt["stale"] is False and prompt["can_answer"] is True


def test_most_urgent_first(client, h):
    user = h.user()
    later, *_ = open_job(h, user=user, start=SHIFT_START + timedelta(hours=2))
    closed_work, *_ = open_job(h, user=user, op_status=OperationStatus.COMPLETE)
    at(SHIFT_END + timedelta(minutes=20))
    kinds = [(p["kind"], p["time_entry_id"]) for p in prompts(client, user)]
    assert kinds == [("open_on_closed_work", closed_work.id), ("past_shift_end", later.id)]


def test_no_prompt_inside_the_shift(client, h):
    _, _, _, _, user = open_job(h)
    at(SHIFT_START + timedelta(hours=2))
    assert prompts(client, user) == []


def test_another_persons_clock_is_not_my_prompt(client, h):
    open_job(h)
    bystander = h.user()
    h.db.commit()
    at(SHIFT_END + timedelta(minutes=20))
    assert prompts(client, bystander, surface="kiosk") == []


# --------------------------------------------------------------------------------------
# not_clocked_in
# --------------------------------------------------------------------------------------
def _recent_labor(h, user):
    wc = h.work_center()
    wo = h.work_order(h.part(), status=WorkOrderStatus.IN_PROGRESS, qty=10)
    op = h.operation(wo, wc, qty=0, end=None, status=OperationStatus.IN_PROGRESS)
    h.entry(user, op, SHIFT_START - timedelta(days=3), 2.0, produced=1)
    h.db.commit()


def test_not_clocked_in_for_a_desk_operator_with_recent_labor(client, h):
    operator = h.user()
    _recent_labor(h, operator)
    at(SHIFT_START + timedelta(hours=2))
    (prompt,) = prompts(client, operator)
    assert prompt["kind"] == "not_clocked_in" and prompt["severity"] == "info"
    assert prompt["time_entry_id"] is None and prompt["can_answer"] is False
    # Explicitly the desk surface: the same.
    assert [p["kind"] for p in prompts(client, operator, surface="desk")] == ["not_clocked_in"]


def test_not_clocked_in_only_on_the_desk(client, h):
    operator = h.user()
    _recent_labor(h, operator)
    at(SHIFT_START + timedelta(hours=2))
    assert prompts(client, operator, surface="kiosk") == []
    assert prompts(client, operator, surface="crew") == []
    # A badge session reads as the kiosk; a crew-station badge token as the crew station.
    badge = client.get(MY_ACTIVE_JOB, headers=headers(operator, auth_methods=["badge"]))
    assert badge.json()["clock_prompts"] == []
    crew = client.get(MY_ACTIVE_JOB, headers=headers(operator, scope="kiosk"))
    assert crew.json()["clock_prompts"] == []


def test_not_clocked_in_needs_operator_role_recent_labor_and_a_running_shift(client, h):
    supervisor = h.user(UserRole.SUPERVISOR)
    _recent_labor(h, supervisor)
    new_hire = h.user()
    h.db.commit()
    at(SHIFT_START + timedelta(hours=2))
    assert prompts(client, supervisor) == []
    assert prompts(client, new_hire) == []
    operator = h.user()
    _recent_labor(h, operator)
    at(SHIFT_END + timedelta(hours=2))  # no shift running
    assert prompts(client, operator) == []


def test_on_break_is_not_not_clocked_in(client, h):
    operator = h.user()
    _recent_labor(h, operator)
    h.entry(operator, None, SHIFT_START + timedelta(hours=1), None, entry_type=TimeEntryType.BREAK)
    h.db.commit()
    at(SHIFT_START + timedelta(hours=2))
    assert prompts(client, operator) == []


# --------------------------------------------------------------------------------------
# Settings and answers
# --------------------------------------------------------------------------------------
def test_operator_prompts_off_returns_nothing(client, h, db_session):
    entry, op, wo, wc, user = open_job(h)
    settings(db_session, h, operator_prompts=False)
    at(SHIFT_END + timedelta(minutes=20))
    assert prompts(client, user) == []
    queue = client.get(f"/api/v1/shop-floor/work-center-queue/{wc.id}", headers=headers(user)).json()
    (row,) = [r for card in queue["queue"] for r in card["roster"]]
    assert row["prompt_kind"] is None


def test_labor_ai_off_keeps_only_the_calendar_rule(client, h, db_session):
    settings(db_session, h, enabled=False)
    laser = h.work_center(kind="laser")
    first, _, _, _, user = open_job(h, wc=laser)
    open_job(h, wc=laser, user=user, start=first.clock_in + timedelta(hours=1))
    at(first.clock_in + timedelta(hours=2))
    assert prompts(client, user) == []  # no superseded_same_machine without Labor AI
    at(SHIFT_END + timedelta(minutes=90))
    kinds = {(p["kind"], p["stale"]) for p in prompts(client, user)}
    assert kinds == {("past_shift_end", True)}


def test_still_working_hold_hides_prompts_but_not_closed_work(client, h, db_session):
    working, _, _, _, user = open_job(h)
    closed_work, *_ = open_job(h, user=user, op_status=OperationStatus.COMPLETE)
    now = SHIFT_END + timedelta(minutes=20)
    working.still_working_confirmed_at = now - timedelta(minutes=10)
    closed_work.still_working_confirmed_at = now - timedelta(minutes=10)
    db_session.commit()
    at(now)
    assert [p["kind"] for p in prompts(client, user)] == ["open_on_closed_work"]
    at(now + timedelta(minutes=125))  # the 120-minute hold is over
    assert {p["kind"] for p in prompts(client, user)} == {"open_on_closed_work", "past_shift_end"}


def test_stopped_answer_keeps_the_prompt_as_an_acknowledgement(client, h, db_session):
    entry, _, _, _, user = open_job(h)
    now = SHIFT_END + timedelta(minutes=90)
    entry.operator_stopped_confirmed_at = now - timedelta(minutes=5)
    db_session.commit()
    at(now)
    (prompt,) = prompts(client, user)
    assert prompt["operator_stopped_confirmed_at"] == "2026-12-01T22:55:00Z"
    assert prompt["kind"] == "past_shift_end"


# --------------------------------------------------------------------------------------
# The kiosk / crew queue roster
# --------------------------------------------------------------------------------------
def test_roster_prompt_kind_and_exact_keys(client, h):
    entry, op, wo, wc, user = open_job(h)
    at(SHIFT_START + timedelta(hours=2))
    queue = client.get(f"/api/v1/shop-floor/work-center-queue/{wc.id}", headers=headers(user)).json()
    (row,) = [r for card in queue["queue"] for r in card["roster"]]
    assert set(row) == ROSTER_KEYS
    assert row["prompt_kind"] is None
    at(SHIFT_END + timedelta(minutes=20))
    queue = client.get(f"/api/v1/shop-floor/work-center-queue/{wc.id}", headers=headers(user)).json()
    (row,) = [r for card in queue["queue"] for r in card["roster"]]
    assert set(row) == ROSTER_KEYS
    assert row["time_entry_id"] == entry.id and row["prompt_kind"] == "past_shift_end"


def test_roster_prompt_clears_once_the_operator_answers(client, h, db_session):
    entry, op, wo, wc, user = open_job(h)
    now = SHIFT_END + timedelta(minutes=20)
    entry.still_working_confirmed_at = now - timedelta(minutes=1)
    db_session.commit()
    at(now)
    queue = client.get(f"/api/v1/shop-floor/work-center-queue/{wc.id}", headers=headers(user)).json()
    (row,) = [r for card in queue["queue"] for r in card["roster"]]
    assert row["prompt_kind"] is None


# --------------------------------------------------------------------------------------
# Query-count pins (warm 60-second cache)
# --------------------------------------------------------------------------------------
def test_my_active_job_adds_at_most_four_queries(client, h, db_session):
    user = h.user()
    for i in range(3):
        open_job(h, user=user, start=SHIFT_START + timedelta(minutes=10 * i))
    at(SHIFT_END + timedelta(minutes=20))
    hdrs = headers(user)
    assert len(client.get(MY_ACTIVE_JOB, headers=hdrs).json()["clock_prompts"]) == 3  # warms the cache
    with patch.object(clock_prompt_service, "prompts_for_user", lambda *a, **k: []):
        baseline = count_queries(db_session, lambda: client.get(MY_ACTIVE_JOB, headers=hdrs))
    full = count_queries(db_session, lambda: client.get(MY_ACTIVE_JOB, headers=hdrs))
    assert 0 < full - baseline <= 4, (baseline, full)


def test_my_active_job_not_clocked_in_adds_at_most_four_queries(client, h, db_session):
    operator = h.user()
    _recent_labor(h, operator)
    at(SHIFT_START + timedelta(hours=2))
    hdrs = headers(operator)
    assert len(client.get(MY_ACTIVE_JOB, headers=hdrs).json()["clock_prompts"]) == 1
    with patch.object(clock_prompt_service, "prompts_for_user", lambda *a, **k: []):
        baseline = count_queries(db_session, lambda: client.get(MY_ACTIVE_JOB, headers=hdrs))
    full = count_queries(db_session, lambda: client.get(MY_ACTIVE_JOB, headers=hdrs))
    assert 0 < full - baseline <= 4, (baseline, full)


def test_queue_adds_at_most_four_queries_and_none_without_open_entries(client, h, db_session):
    wc = h.work_center()
    reader = h.user(UserRole.SUPERVISOR)
    for _ in range(3):
        open_job(h, wc=wc)
    at(SHIFT_END + timedelta(minutes=20))
    url = f"/api/v1/shop-floor/work-center-queue/{wc.id}"
    hdrs = headers(reader)
    rows = [r for card in client.get(url, headers=hdrs).json()["queue"] for r in card["roster"]]
    assert [r["prompt_kind"] for r in rows] == ["past_shift_end"] * 3  # warms the cache
    with patch.object(clock_prompt_service, "roster_prompt_kinds", lambda *a, **k: {}):
        baseline = count_queries(db_session, lambda: client.get(url, headers=hdrs))
    full = count_queries(db_session, lambda: client.get(url, headers=hdrs))
    assert 0 < full - baseline <= 4, (baseline, full)

    idle = h.work_center()
    h.db.commit()
    idle_url = f"/api/v1/shop-floor/work-center-queue/{idle.id}"
    with patch.object(clock_prompt_service, "roster_prompt_kinds", lambda *a, **k: {}):
        idle_baseline = count_queries(db_session, lambda: client.get(idle_url, headers=hdrs))
    assert count_queries(db_session, lambda: client.get(idle_url, headers=hdrs)) == idle_baseline


def test_a_prompt_failure_never_breaks_the_poll(client, h):
    _, _, _, _, user = open_job(h)
    at(SHIFT_END + timedelta(minutes=20))
    with patch.object(clock_prompt_service, "_kinds", side_effect=RuntimeError("boom")):
        resp = client.get(MY_ACTIVE_JOB, headers=headers(user))
    assert resp.status_code == 200 and resp.json()["clock_prompts"] == []
    assert len(resp.json()["active_jobs"]) == 1


# --------------------------------------------------------------------------------------
# The answer route
# --------------------------------------------------------------------------------------
def answer(client, user, entry_id, value="still_working", **kw):
    return client.post(
        f"/api/v1/shop-floor/clock-prompts/{entry_id}/answer", json={"answer": value}, headers=headers(user, **kw)
    )


def _answer_rows(db, entry_id):
    return (
        db.query(AuditLog)
        .filter(AuditLog.resource_type == "time_entry", AuditLog.resource_id == entry_id)
        .filter(AuditLog.action == "TIME_ENTRY_CLOCK_PROMPT_ANSWER")
        .all()
    )


def test_still_working_answer_writes_audit_and_bumps_version(client, h, db_session):
    entry, _, _, _, user = open_job(h)
    at(SHIFT_END + timedelta(minutes=20))
    resp = answer(client, user, entry.id)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body == {
        "time_entry_id": entry.id,
        "answer": "still_working",
        "answered_at": "2026-12-01T21:50:00Z",
        "prompts_resume_at": "2026-12-01T23:50:00Z",
    }
    row = reload(db_session, entry.id)
    assert row.still_working_confirmed_at == SHIFT_END + timedelta(minutes=20)
    assert row.version == 2 and row.clock_out is None
    (audit,) = _answer_rows(db_session, entry.id)
    assert audit.user_id == user.id
    assert prompts(client, user) == []  # inside the hold


def test_same_answer_within_five_minutes_is_a_no_op(client, h, db_session):
    entry, _, _, _, user = open_job(h)
    at(SHIFT_END + timedelta(minutes=20))
    assert answer(client, user, entry.id).status_code == 200
    at(SHIFT_END + timedelta(minutes=24))
    again = answer(client, user, entry.id)
    assert again.status_code == 200 and again.json()["answered_at"] == "2026-12-01T21:50:00Z"
    assert reload(db_session, entry.id).version == 2 and len(_answer_rows(db_session, entry.id)) == 1
    at(SHIFT_END + timedelta(minutes=27))
    assert answer(client, user, entry.id).status_code == 200
    assert reload(db_session, entry.id).version == 3 and len(_answer_rows(db_session, entry.id)) == 2


def test_stopped_answer_has_no_resume_time_and_never_closes(client, h, db_session):
    entry, _, _, _, user = open_job(h)
    at(SHIFT_END + timedelta(minutes=20))
    resp = answer(client, user, entry.id, "stopped")
    assert resp.status_code == 200 and resp.json()["prompts_resume_at"] is None
    row = reload(db_session, entry.id)
    assert row.operator_stopped_confirmed_at == SHIFT_END + timedelta(minutes=20) and row.clock_out is None


def test_stopped_answer_audit_is_required_evidence(client, h, db_session):
    """A "stopped" answer alone lets Labor AI close the clock, so it never lands without its audit row."""
    entry, _, _, _, user = open_job(h)
    at(SHIFT_END + timedelta(minutes=20))
    with patch.object(AuditService, "log_required", side_effect=AuditWriteError("chain down")):
        resp = answer(client, user, entry.id, "stopped")
    assert resp.status_code == 503, resp.text
    assert resp.json()["detail"] == clock_prompt_service.STOPPED_ANSWER_AUDIT_DETAIL
    row = reload(db_session, entry.id)
    assert row.operator_stopped_confirmed_at is None and row.version == 1
    assert _answer_rows(db_session, entry.id) == []


def test_still_working_answer_audit_stays_best_effort(client, h, db_session):
    entry, _, _, _, user = open_job(h)
    at(SHIFT_END + timedelta(minutes=20))
    with patch.object(AuditService, "log_required", side_effect=AuditWriteError("chain down")):
        resp = answer(client, user, entry.id, "still_working")
    assert resp.status_code == 200, resp.text
    assert reload(db_session, entry.id).still_working_confirmed_at == SHIFT_END + timedelta(minutes=20)


def test_the_body_carries_no_time(client, h):
    entry, _, _, _, user = open_job(h)
    resp = client.post(
        f"/api/v1/shop-floor/clock-prompts/{entry.id}/answer",
        json={"answer": "stopped", "clock_out": "2026-12-01T15:00:00Z"},
        headers=headers(user),
    )
    assert resp.status_code == 422


def test_only_your_own_clock_in_your_company(client, h, db_session):
    entry, _, _, _, owner = open_job(h)
    other = h.user()
    h.db.commit()
    resp = answer(client, other, entry.id)
    assert resp.status_code == 404 and resp.json()["detail"] == "Time entry not found"
    foreign = History(db_session, company_id=2)
    stranger = foreign.user()
    db_session.commit()
    resp = answer(client, stranger, entry.id)
    assert resp.status_code == 404
    assert reload(db_session, entry.id).version == 1


def test_closed_clocks_are_refused(client, h, db_session):
    entry, _, _, _, user = open_job(h)
    entry.clock_out = entry.clock_in + timedelta(hours=2)
    db_session.commit()
    resp = answer(client, user, entry.id)
    assert resp.status_code == 409 and resp.json()["detail"] == "This clock is already closed."

    ai_closed, _, _, _, _ = open_job(h, user=user)
    ai_closed.clock_out = ai_closed.clock_in + timedelta(hours=3)
    ai_closed.clock_out_source = "labor_ai"
    db_session.commit()
    resp = answer(client, user, ai_closed.id)
    assert resp.status_code == 409
    assert resp.json()["detail"] == labor_review_service.labor_ai_closed_detail(db_session, 1, ai_closed)


def test_break_and_downtime_clocks_are_refused(client, h, db_session):
    user = h.user()
    brk = h.entry(user, None, SHIFT_START, None, entry_type=TimeEntryType.BREAK)
    db_session.commit()
    resp = answer(client, user, brk.id)
    assert resp.status_code == 409 and resp.json()["detail"] == "Only a job clock can be answered."


def test_an_api_token_cannot_answer(client, h, db_session):
    entry, _, _, _, user = open_job(h)
    issued = client.post("/api/v1/api-tokens/", json={"user_id": user.id, "label": "prompt probe"},
                         headers=headers(h.admin))  # fmt: skip
    assert issued.status_code == 201, issued.text
    resp = client.post(
        f"/api/v1/shop-floor/clock-prompts/{entry.id}/answer",
        json={"answer": "stopped"},
        headers={"Authorization": f"Bearer {issued.json()['token']}", "X-Requested-With": "XMLHttpRequest"},
    )
    assert resp.status_code == 403 and resp.json()["detail"] == API_TOKEN_CLOCK_PROMPT
    assert reload(db_session, entry.id).operator_stopped_confirmed_at is None


def test_a_kiosk_badge_may_answer(client, h, db_session):
    entry, _, _, _, user = open_job(h)
    at(SHIFT_END + timedelta(minutes=20))
    resp = answer(client, user, entry.id, scope="kiosk")
    assert resp.status_code == 200, resp.text
    assert reload(db_session, entry.id).still_working_confirmed_at is not None


# --------------------------------------------------------------------------------------
# The answer and the sweep
# --------------------------------------------------------------------------------------
def _forgotten_with_activity(h, db_session):
    entry, op, _, _, user = open_job(h)
    db_session.commit()
    return entry, op, user


def test_an_answer_during_a_sweep_blocks_the_pending_close(client, h, db_session):
    settings(db_session, h, auto_close=True)
    entry, op, user = _forgotten_with_activity(h, db_session)
    real = sweep_service.assess_entries
    sweep_at = SHIFT_END + timedelta(hours=5)
    at(sweep_at - timedelta(minutes=1))

    def assess_then_answer(db, *args, **kwargs):
        result = real(db, *args, **kwargs)
        # The operator taps "still working" between the sweep's read and its close.
        row = db.query(TimeEntry).filter(TimeEntry.id == entry.id).one()
        clock_prompt_service.answer_clock_prompt(
            db, 1, user, AuditService(db, user=user, company_id=1), row.id, "still_working"
        )
        return result

    with patch.object(sweep_service, "assess_entries", assess_then_answer):
        result = sweep_service.run_sweep(db_session, 1, now=sweep_at)
    assert result.closed == 0
    row = reload(db_session, entry.id)
    assert row.clock_out is None and row.still_working_confirmed_at is not None


def test_stopped_answer_enables_the_operator_stopped_close(client, h, db_session):
    settings(db_session, h, auto_close=True)
    entry, op, user = _forgotten_with_activity(h, db_session)
    answered = SHIFT_END + timedelta(minutes=30)  # before the 4 h grace would make it due
    at(answered)
    assert answer(client, user, entry.id, "stopped").status_code == 200
    result = sweep_service.run_sweep(db_session, 1, now=answered + timedelta(minutes=5))
    row = reload(db_session, entry.id)
    assert result.closed == 1 and row.clock_out is not None and row.clock_out_source == "labor_ai"
    assert row.clock_out <= answered
