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
