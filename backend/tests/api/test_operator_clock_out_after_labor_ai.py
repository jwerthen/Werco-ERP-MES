"""An operator clocking out of a clock Labor AI already closed is told what happened (spec 3.7)."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import UserRole
from app.services import labor_review_service
from app.services.labor_ai_audit import LaborAiAudit
from app.services.labor_review_service import LABOR_AI_CLOSED_CLOCK_DETAIL, LaborActor, apply_clock_out
from tests.api.test_time_entry_approval_batch11b import (
    COMPANY_A,
    headers_for,
    make_op,
    make_part,
    make_user,
    make_wo,
    make_work_center,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


def _open(db: Session, hours_ago: float = 9.0):
    operator = make_user(db, role=UserRole.OPERATOR)
    wc = make_work_center(db)
    wo = make_wo(db, make_part(db))
    op = make_op(db, wo, wc)
    entry = TimeEntry(
        user_id=operator.id,
        work_order_id=wo.id,
        operation_id=op.id,
        work_center_id=op.work_center_id,
        entry_type=TimeEntryType.RUN,
        clock_in=datetime.utcnow() - timedelta(hours=hours_ago),
        company_id=COMPANY_A,
    )
    db.add(entry)
    db.commit()
    return operator, entry


def _labor_ai_close(db: Session, entry_id: int, at: datetime) -> None:
    version = db.get(TimeEntry, entry_id).version
    apply_clock_out(
        db,
        COMPANY_A,
        LaborActor.labor_ai(),
        LaborAiAudit(db, COMPANY_A, trigger="sweep"),
        entry_id,
        clock_out=at,
        reason="Labor AI closed a forgotten clock: test",
        version=version,
        clock_out_source="labor_ai",
        require_open=True,
    )


def _expected(db: Session, entry_id: int) -> str:
    db.expire_all()
    return labor_review_service.labor_ai_closed_detail(db, COMPANY_A, db.get(TimeEntry, entry_id))


def test_clock_out_of_a_labor_ai_closed_clock_is_400_with_the_explanation(client: TestClient, db_session: Session):
    operator, entry = _open(db_session)
    _labor_ai_close(db_session, entry.id, entry.clock_in + timedelta(hours=8))
    db_session.commit()
    resp = client.post(
        f"/api/v1/shop-floor/clock-out/{entry.id}", json={"quantity_produced": 3}, headers=headers_for(operator)
    )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert detail == _expected(db_session, entry.id)
    assert detail.startswith("Labor AI closed this clock at ") and detail != LABOR_AI_CLOSED_CLOCK_DETAIL
    assert db_session.get(TimeEntry, entry.id).quantity_produced in (0, None)


def test_a_plain_double_clock_out_keeps_its_text(client: TestClient, db_session: Session):
    operator, entry = _open(db_session)
    first = client.post(f"/api/v1/shop-floor/clock-out/{entry.id}", json={}, headers=headers_for(operator))
    assert first.status_code == 200, first.text
    db_session.expire_all()
    assert db_session.get(TimeEntry, entry.id).clock_out_source == "operator"
    again = client.post(f"/api/v1/shop-floor/clock-out/{entry.id}", json={}, headers=headers_for(operator))
    assert again.status_code == 400 and again.json()["detail"] == "Already clocked out"


def test_losing_the_race_to_labor_ai_is_409_with_the_explanation(client: TestClient, db_session: Session):
    operator, entry = _open(db_session)
    entry_id = entry.id
    real_commit = db_session.commit
    state = {"raced": False}

    def racing_commit():
        if not state["raced"]:
            # Labor AI's sweep closes the clock between the operator's read and commit.
            state["raced"] = True
            db_session.rollback()
            _labor_ai_close(db_session, entry_id, datetime.utcnow() - timedelta(hours=1))
            real_commit()
            raise StaleDataError("time_entries version mismatch")
        return real_commit()

    db_session.commit = racing_commit  # type: ignore[method-assign]
    try:
        resp = client.post(f"/api/v1/shop-floor/clock-out/{entry_id}", json={}, headers=headers_for(operator))
    finally:
        db_session.commit = real_commit  # type: ignore[method-assign]
    assert state["raced"]
    assert resp.status_code == 409
    assert resp.json()["detail"] == _expected(db_session, entry_id)
    row = db_session.get(TimeEntry, entry_id)
    assert row.clock_out_source == "labor_ai"
