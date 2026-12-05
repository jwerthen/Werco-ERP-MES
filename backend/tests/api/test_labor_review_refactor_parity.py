"""The system-actor seam (spec 3.7) keeps every person path as it was, plus additive Labor AI fields.

Set-clock-out and approve / unapprove now delegate to ``labor_review_service.apply_clock_out`` /
``apply_time_entry_approval``; these pin the person-visible contract and the ledger effects.
"""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.labor_ai import LaborAiDecision
from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import UserRole
from app.services.labor_ai_audit import LaborAiAudit
from app.services.labor_review_service import (
    LABOR_AI_APPROVED_CLOCK_OUT_DETAIL,
    OWN_ENTRY_CLOCK_OUT_DETAIL,
    LaborActor,
    apply_clock_out,
    apply_time_entry_approval,
    labor_ai_approved_detail,
)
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

# The pre-Labor-AI wire shapes (P1 commit): every one of these must still be present.
OLD_ENTRY_FIELDS = set(
    "id version user_id employee_name employee_id work_order_id work_order_number work_order_status operation_id "
    "operation_number operation_name operation_status work_center_id work_center_name entry_type source clock_in "
    "clock_out duration_hours elapsed_hours is_open quantity_produced quantity_scrapped approved approved_by "
    "approved_by_name production_day shift_name shift_end flags can_approve can_unapprove can_set_clock_out".split()
)
OLD_RESPONSE_FIELDS = {"entry", "changed", "previous_clock_out", "previous_duration_hours", "hours"}
OLD_HOURS_FIELDS = set(
    "applied skipped_reason hours_delta operation_bucket operation_hours_before operation_hours_after "
    "work_order_hours_before work_order_hours_after job_cost_recomputed actual_cost_recomputed".split()
)


def _iso(value: datetime) -> str:
    return value.replace(microsecond=0).isoformat() + "Z"


def _world(db: Session):
    operator = make_user(db, role=UserRole.OPERATOR)
    supervisor = make_user(db, role=UserRole.SUPERVISOR)
    wc = make_work_center(db)
    wo = make_wo(db, make_part(db))
    return operator, supervisor, wo, make_op(db, wo, wc)


def _open(db: Session, user, wo, op, hours_ago: float = 15.0) -> TimeEntry:
    entry = TimeEntry(
        user_id=user.id,
        work_order_id=wo.id,
        operation_id=op.id,
        work_center_id=op.work_center_id,
        entry_type=TimeEntryType.RUN,
        clock_in=(datetime.utcnow() - timedelta(hours=hours_ago)).replace(microsecond=0),
        company_id=COMPANY_A,
    )
    db.add(entry)
    db.commit()
    return entry


def _set(client, user, entry, at, **extra):
    db_entry_version = extra.pop("version", entry.version)
    body = {"clock_out": _iso(at), "reason": "Closed at the end of the job", "version": db_entry_version, **extra}
    return client.post(
        f"/api/v1/shop-floor/time-entries/{entry.id}/set-clock-out", json=body, headers=headers_for(user)
    )


def _decision(db, entry_id, **values) -> LaborAiDecision:
    row = LaborAiDecision(
        company_id=COMPANY_A,
        time_entry_id=entry_id,
        entry_version=1,
        confidence=0.8,
        reasons=[],
        explanation="a test decision",
        trigger="sweep",
        **values,
    )
    db.add(row)
    db.commit()
    return row


def _reload_decision(db, decision_id) -> LaborAiDecision:
    db.expire_all()
    return db.get(LaborAiDecision, decision_id)


def test_person_set_clock_out_keeps_its_shape_and_stamps_supervisor(client: TestClient, db_session: Session):
    operator, supervisor, wo, op = _world(db_session)
    entry = _open(db_session, operator, wo, op)
    resp = _set(client, supervisor, entry, entry.clock_in + timedelta(hours=8), accepted_labor_ai_suggestion=True)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert OLD_RESPONSE_FIELDS <= set(body)
    assert OLD_ENTRY_FIELDS <= set(body["entry"])
    assert OLD_HOURS_FIELDS <= set(body["hours"])
    assert body["changed"] is True and body["previous_clock_out"] is None
    assert body["entry"]["duration_hours"] == pytest.approx(8.0)
    assert body["hours"]["applied"] is True and body["hours"]["operation_hours_after"] == pytest.approx(8.0)
    db_session.expire_all()
    row = db_session.get(TimeEntry, entry.id)
    assert row.clock_out_source == "supervisor"
    reviewed = db_session.query(LaborAiDecision).filter(LaborAiDecision.time_entry_id == entry.id).all()
    assert [(d.mode, d.trigger, d.via_accept, d.resolved_by) for d in reviewed] == [
        ("reviewed", "person", True, supervisor.id)
    ]
    assert reviewed[0].final_clock_out == entry.clock_in + timedelta(hours=8)


def test_own_entry_refusal_is_for_people_only(client: TestClient, db_session: Session):
    _operator, supervisor, wo, op = _world(db_session)
    own = _open(db_session, supervisor, wo, op)
    refused = _set(client, supervisor, own, own.clock_in + timedelta(hours=2))
    assert refused.status_code == 403 and refused.json()["detail"] == OWN_ENTRY_CLOCK_OUT_DETAIL
    # Labor AI has no "own" entries: the same writer closes it.
    outcome = apply_clock_out(
        db_session,
        COMPANY_A,
        LaborActor.labor_ai(),
        LaborAiAudit(db_session, COMPANY_A, trigger="sweep"),
        own.id,
        clock_out=own.clock_in + timedelta(hours=2),
        reason="Labor AI closed a forgotten clock: test",
        version=own.version,
        clock_out_source="labor_ai",
        require_open=True,
    )
    db_session.commit()
    assert outcome is not None
    db_session.expire_all()
    assert db_session.get(TimeEntry, own.id).clock_out_source == "labor_ai"


def test_approval_source_person_then_revoked(client: TestClient, db_session: Session):
    operator, supervisor, wo, op = _world(db_session)
    entry = make_closed_entry(db_session, operator, wo, op)
    db_session.commit()
    shadow = _decision(db_session, entry.id, action="approve", mode="shadow", status="recorded")
    approve = client.post(f"/api/v1/shop-floor/time-entries/{entry.id}/approve", headers=headers_for(supervisor))
    assert approve.status_code == 200, approve.text
    db_session.expire_all()
    row = db_session.get(TimeEntry, entry.id)
    assert (row.approval_source, row.approved_by) == ("person", supervisor.id)
    assert _reload_decision(db_session, shadow.id).status == "compared"

    unapprove = client.post(f"/api/v1/shop-floor/time-entries/{entry.id}/unapprove", headers=headers_for(supervisor))
    assert unapprove.status_code == 200, unapprove.text
    db_session.expire_all()
    row = db_session.get(TimeEntry, entry.id)
    assert (row.approval_source, row.approved, row.approved_by) == ("revoked", None, None)


def test_unapproving_a_labor_ai_approval_reverts_its_decision(client: TestClient, db_session: Session):
    operator, supervisor, wo, op = _world(db_session)
    entry = make_closed_entry(db_session, operator, wo, op)
    db_session.commit()
    automatic = _decision(db_session, entry.id, action="approve", mode="automatic", status="applied")
    shadow = _decision(db_session, entry.id, action="approve", mode="shadow", status="recorded")
    apply_time_entry_approval(
        db_session,
        COMPANY_A,
        LaborActor.labor_ai(),
        LaborAiAudit(db_session, COMPANY_A, trigger="sweep"),
        entry.id,
        approve=True,
        expected_version=entry.version,
        forbid_labor_ai_refusals=True,
    )
    db_session.commit()
    db_session.expire_all()
    row = db_session.get(TimeEntry, entry.id)
    assert (row.approval_source, row.approved_by) == ("labor_ai", None) and row.approved is not None

    # A person cannot correct a Labor-AI-approved entry: they clear the approval first.
    refused = _set(client, supervisor, row, row.clock_in + timedelta(minutes=30), version=row.version)
    assert refused.status_code == 409
    assert refused.json()["detail"] == labor_ai_approved_detail(db_session, COMPANY_A, row)
    assert refused.json()["detail"] != LABOR_AI_APPROVED_CLOCK_OUT_DETAIL

    unapprove = client.post(f"/api/v1/shop-floor/time-entries/{entry.id}/unapprove", headers=headers_for(supervisor))
    assert unapprove.status_code == 200, unapprove.text
    assert _reload_decision(db_session, automatic.id).status == "reverted"
    assert _reload_decision(db_session, shadow.id).status == "moot"
    assert _reload_decision(db_session, automatic.id).resolved_by == supervisor.id


def test_a_person_correcting_a_labor_ai_close_overrides_it(client: TestClient, db_session: Session):
    operator, supervisor, wo, op = _world(db_session)
    entry = _open(db_session, operator, wo, op)
    proposed = entry.clock_in + timedelta(hours=6)
    automatic = _decision(
        db_session, entry.id, action="close", mode="automatic", status="applied", proposed_clock_out=proposed
    )
    apply_clock_out(
        db_session,
        COMPANY_A,
        LaborActor.labor_ai(),
        LaborAiAudit(db_session, COMPANY_A, trigger="sweep"),
        entry.id,
        clock_out=proposed,
        reason="Labor AI closed a forgotten clock: test",
        version=entry.version,
        clock_out_source="labor_ai",
        require_open=True,
    )
    db_session.commit()
    db_session.expire_all()
    row = db_session.get(TimeEntry, entry.id)
    final = entry.clock_in + timedelta(hours=7)
    resp = _set(client, supervisor, row, final, version=row.version)
    assert resp.status_code == 200, resp.text
    decision = _reload_decision(db_session, automatic.id)
    assert (decision.status, decision.final_clock_out, decision.resolved_by) == ("overridden", final, supervisor.id)
    assert decision.via_accept is False
    assert db_session.get(TimeEntry, entry.id).clock_out_source == "supervisor"


def test_a_person_closing_after_a_shadow_close_compares_it(client: TestClient, db_session: Session):
    operator, supervisor, wo, op = _world(db_session)
    entry = _open(db_session, operator, wo, op)
    shadow = _decision(
        db_session,
        entry.id,
        action="close",
        mode="shadow",
        status="recorded",
        proposed_clock_out=entry.clock_in + timedelta(hours=6),
    )
    final = entry.clock_in + timedelta(hours=5)
    resp = _set(client, supervisor, entry, final)
    assert resp.status_code == 200, resp.text
    decision = _reload_decision(db_session, shadow.id)
    assert (decision.status, decision.final_clock_out, decision.resolved_by) == ("compared", final, supervisor.id)
