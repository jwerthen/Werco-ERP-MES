"""Labor Review's Labor AI fields on ``GET /shop-floor/time-entries`` (computed on read, pure)."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.labor_ai import LaborAiDecision, LaborAiSettings
from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import UserRole
from app.services.labor_ai_state_service import record_sweep
from tests.api.test_time_entry_approval_batch11b import (
    COMPANY_A,
    headers_for,
    make_closed_entry,
    make_op,
    make_part,
    make_user,
    make_wo,
    make_work_center,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

LIST_URL = "/api/v1/shop-floor/time-entries"


def _world(db: Session):
    operator = make_user(db, role=UserRole.OPERATOR)
    supervisor = make_user(db, role=UserRole.SUPERVISOR)
    wc = make_work_center(db)
    wo = make_wo(db, make_part(db))
    return operator, supervisor, wo, make_op(db, wo, wc)


def _open(db: Session, user, wo, op, *, days_ago: float) -> TimeEntry:
    entry = TimeEntry(
        user_id=user.id,
        work_order_id=wo.id,
        operation_id=op.id,
        work_center_id=op.work_center_id,
        entry_type=TimeEntryType.RUN,
        clock_in=datetime.utcnow() - timedelta(days=days_ago),
        company_id=COMPANY_A,
    )
    db.add(entry)
    db.flush()
    return entry


def _rows(client, supervisor, **params):
    resp = client.get(LIST_URL, params=params, headers=headers_for(supervisor))
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_rows_carry_the_assessment_and_views_narrow_by_effective_verdict(client: TestClient, db_session: Session):
    operator, supervisor, wo, op = _world(db_session)
    closed = make_closed_entry(db_session, operator, wo, op)
    approved = make_closed_entry(db_session, operator, wo, op, approved=True)
    forgotten_long_ago = _open(db_session, operator, wo, op, days_ago=30)  # outside every date window
    db_session.commit()

    everything = _rows(client, supervisor)
    by_id = {row["id"]: row for row in everything["items"]}
    assert by_id[approved.id]["labor_ai"] is None, "an approved entry is not assessed"
    assessed = by_id[closed.id]["labor_ai"]
    assert assessed is not None and assessed["verdict"] in ("auto_approvable", "needs_review", "no_opinion")
    assert assessed["effective_verdict"] and isinstance(assessed["explanation"], str)
    assert everything["labor_ai_enabled"] is True
    assert everything["labor_ai_auto_approve"] is False and everything["labor_ai_auto_close"] is False
    assert forgotten_long_ago.id not in by_id

    needs_you = _rows(client, supervisor, view="needs_you")
    ids = [row["id"] for row in needs_you["items"]]
    assert forgotten_long_ago.id in ids, "needs_you reads every open entry, whenever it started"
    assert all(row["labor_ai"]["effective_verdict"] == "needs_review" for row in needs_you["items"])
    old = next(row for row in needs_you["items"] if row["id"] == forgotten_long_ago.id)
    # auto_close is off, so a clock Labor AI could close still needs a person.
    assert old["labor_ai"]["will_act_automatically"] is False

    ready = _rows(client, supervisor, view="ready")
    assert all(row["labor_ai"]["effective_verdict"] == "auto_approvable" for row in ready["items"])
    verdict_rows = _rows(client, supervisor, view="needs_you", ai_verdict="auto_approvable")
    assert verdict_rows["items"] == []

    # ai_counts are counted before the view narrows: every view reports the same counts.
    assert needs_you["ai_counts"].get("needs_review", 0) == len(needs_you["items"])
    assert verdict_rows["ai_counts"] == needs_you["ai_counts"]


def test_labor_ai_filter_keeps_its_own_closes(client: TestClient, db_session: Session):
    operator, supervisor, wo, op = _world(db_session)
    mine = make_closed_entry(db_session, operator, wo, op)
    mine.clock_out_source = "labor_ai"
    other = make_closed_entry(db_session, operator, wo, op)
    other.clock_out_source = "operator"
    db_session.commit()
    closed = _rows(client, supervisor, labor_ai="closed")
    assert [row["id"] for row in closed["items"]] == [mine.id]
    assert closed["items"][0]["labor_ai"]["closed_by_labor_ai"] is True
    assert _rows(client, supervisor, labor_ai="approved")["items"] == []
    assert client.get(LIST_URL, params={"labor_ai": "bogus"}, headers=headers_for(supervisor)).status_code == 422


def test_sweep_stale_flag(client: TestClient, db_session: Session):
    _operator, supervisor, _wo, _op = _world(db_session)
    db_session.commit()
    assert _rows(client, supervisor)["labor_ai_sweep_stale"] is True  # never swept
    record_sweep(db_session, COMPANY_A, now=datetime.utcnow(), summary={"closed": 0})
    db_session.commit()
    assert _rows(client, supervisor)["labor_ai_sweep_stale"] is False
    record_sweep(db_session, COMPANY_A, now=datetime.utcnow() - timedelta(hours=3), summary={"closed": 0})
    db_session.commit()
    assert _rows(client, supervisor)["labor_ai_sweep_stale"] is True


def test_disabled_means_null_and_the_read_is_pure(client: TestClient, db_session: Session):
    operator, supervisor, wo, op = _world(db_session)
    make_closed_entry(db_session, operator, wo, op)
    _open(db_session, operator, wo, op, days_ago=1)
    db_session.commit()
    counts = (db_session.query(AuditLog).count(), db_session.query(LaborAiDecision).count())
    for view in ("all", "needs_you", "ready"):
        _rows(client, supervisor, view=view)
    db_session.expire_all()
    assert (db_session.query(AuditLog).count(), db_session.query(LaborAiDecision).count()) == counts

    db_session.add(LaborAiSettings(company_id=COMPANY_A, enabled=False, version=1))
    db_session.commit()
    body = _rows(client, supervisor)
    assert body["labor_ai_enabled"] is False and body["ai_counts"] == {}
    assert body["items"] and all(row["labor_ai"] is None for row in body["items"])


def _laser_op(db: Session, wo):
    from app.models.laser_nest import LaserNest, LaserNestPackage

    op = make_op(db, wo, make_work_center(db))
    package = LaserNestPackage(package_name=f"pkg-backfill-{op.id}", company_id=COMPANY_A)
    db.add(package)
    db.flush()
    db.add(LaserNest(package_id=package.id, nest_name=f"nest-{op.id}", cnc_number="4400", planned_runs=4,
                     work_order_operation_id=op.id, company_id=COMPANY_A))  # fmt: skip
    db.flush()
    return op


def _quick(db: Session, user, wo, op, *, minutes: float, sheets: float, approved: bool = False) -> TimeEntry:
    clock_in = datetime.utcnow() - timedelta(hours=3)
    entry = TimeEntry(
        user_id=user.id,
        work_order_id=wo.id,
        operation_id=op.id,
        work_center_id=op.work_center_id,
        entry_type=TimeEntryType.RUN,
        clock_in=clock_in,
        clock_out=clock_in + timedelta(minutes=minutes),
        duration_hours=minutes / 60,
        quantity_produced=sheets,
        clock_out_source="operator",
        approved=datetime.utcnow() if approved else None,
        company_id=COMPANY_A,
    )
    db.add(entry)
    db.flush()
    return entry


def test_rows_carry_the_derived_backfill_badge(client: TestClient, db_session: Session):
    """Owner ruling B (2026-12-07): a laser nest closed instantly is flagged on read -- whether or
    not it is approved and whether or not Labor AI is on -- and nothing is stored."""
    operator, supervisor, wo, op = _world(db_session)
    laser_op = _laser_op(db_session, wo)
    instant = _quick(db_session, operator, wo, laser_op, minutes=0.3, sheets=4)
    instant_approved = _quick(db_session, operator, wo, laser_op, minutes=0.0, sheets=1, approved=True)
    real = _quick(db_session, operator, wo, laser_op, minutes=90, sheets=4)
    deburr = _quick(db_session, operator, wo, op, minutes=0.5, sheets=1)  # not a laser: real work
    db_session.commit()

    by_id = {row["id"]: row for row in _rows(client, supervisor)["items"]}
    assert by_id[instant.id]["backfill_detected"] is True
    assert by_id[instant.id]["backfill_signal"] == "laser_instant"
    assert by_id[instant.id]["labor_ai"]["reasons"] == ["backfill_detected"]
    assert by_id[instant.id]["labor_ai"]["verdict"] == "auto_approvable"
    assert by_id[instant_approved.id]["backfill_detected"] is True and by_id[instant_approved.id]["labor_ai"] is None
    for entry in (real, deburr):
        assert by_id[entry.id]["backfill_detected"] is False and by_id[entry.id]["backfill_signal"] is None
    db_session.expire_all()
    assert db_session.query(TimeEntry).filter(TimeEntry.id == instant.id).one().source is None


def test_a_backfill_source_flag_is_informational(client: TestClient, db_session: Session):
    """A paper back-entry (source=backfill) still shows its ``backfill`` flag, but ``flagged_only``
    no longer counts it as a problem on that account alone (ruling B)."""
    operator, supervisor, wo, op = _world(db_session)
    desk = make_closed_entry(db_session, operator, wo, op, duration_hours=1.0)
    desk.source = "backfill"
    db_session.commit()
    row = next(r for r in _rows(client, supervisor)["items"] if r["id"] == desk.id)
    assert "backfill" in row["flags"]
    assert desk.id not in [r["id"] for r in _rows(client, supervisor, flagged_only=True)["items"]]
