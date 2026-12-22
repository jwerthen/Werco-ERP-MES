"""Recorded good reaching the required quantity auto-finishes /production.

Scrap never auto-finishes. Replay of the original request_id does not complete
or add quantities twice. A crew-station sign-out never completes the operation.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.time_entry import TimeEntry
from app.models.work_order import OperationStatus, WorkOrderOperation
from tests.api.kiosk_test_helpers import (
    bearer,
    kiosk_token_for,
    make_kiosk_station,
    make_user,
    make_wo_with_operation,
    make_work_center,
    mint_badge_token,
    user_headers,
)
from tests.api.test_kiosk_scrap_ncr import clocked_in_job, production_url

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


def test_full_good_production_auto_completes_and_closes_labor(client: TestClient, db_session: Session):
    operator, headers, _, operation = clocked_in_job(client, db_session, quantity_ordered=10)
    response = client.post(
        production_url(operation.id),
        headers=headers,
        json={"request_id": "auto-finish-full-good", "quantity_complete_delta": 10},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["operation_completed"] is True
    assert body["operation"]["status"] == "complete"
    db_session.expire_all()
    fresh = db_session.get(WorkOrderOperation, operation.id)
    assert fresh.status == OperationStatus.COMPLETE
    entry = (
        db_session.query(TimeEntry)
        .filter(TimeEntry.user_id == operator.id, TimeEntry.operation_id == operation.id)
        .one()
    )
    assert entry.clock_out is not None


def test_scrap_does_not_auto_complete(client: TestClient, db_session: Session):
    _, headers, _, operation = clocked_in_job(client, db_session, quantity_ordered=10)
    response = client.post(
        production_url(operation.id),
        headers=headers,
        json={
            "quantity_complete_delta": 8,
            "quantity_scrapped_delta": 2,
            "scrap_reason": "Weld porosity",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["operation_completed"] is False
    db_session.expire_all()
    fresh = db_session.get(WorkOrderOperation, operation.id)
    assert fresh.status == OperationStatus.IN_PROGRESS
    assert fresh.quantity_complete == 8
    assert fresh.quantity_scrapped == 2


def test_replay_of_full_good_does_not_complete_twice(client: TestClient, db_session: Session):
    _, headers, _, operation = clocked_in_job(client, db_session, quantity_ordered=10)
    payload = {"request_id": "auto-finish-replay", "quantity_complete_delta": 10}
    first = client.post(production_url(operation.id), headers=headers, json=payload)
    assert first.status_code == 200, first.text
    again = client.post(production_url(operation.id), headers=headers, json=payload)
    assert again.status_code == 200, again.text
    assert again.json()["replayed"] is True
    assert again.json()["operation"]["quantity_complete"] == 10
    db_session.expire_all()
    fresh = db_session.get(WorkOrderOperation, operation.id)
    assert fresh.quantity_complete == 10
    assert fresh.status == OperationStatus.COMPLETE


def test_crew_station_sign_out_leaves_remaining_quantity_open(client: TestClient, db_session: Session):
    wc = make_work_center(db_session)
    station = make_kiosk_station(db_session, work_center=wc)
    wo, op = make_wo_with_operation(db_session, work_center=wc, quantity_ordered=10)
    operator = make_user(db_session)
    minted = mint_badge_token(client, kiosk_token_for(station), operator.employee_id)
    assert minted.status_code == 200, minted.text
    headers = bearer(minted.json()["access_token"])
    clock_in = client.post(
        "/api/v1/shop-floor/clock-in",
        headers=headers,
        json={"work_order_id": wo.id, "operation_id": op.id, "work_center_id": wc.id, "source": "kiosk"},
    )
    assert clock_in.status_code == 200, clock_in.text
    entry_id = (
        db_session.query(TimeEntry)
        .filter(TimeEntry.user_id == operator.id, TimeEntry.operation_id == op.id, TimeEntry.clock_out.is_(None))
        .one()
        .id
    )
    report = client.post(
        production_url(op.id),
        headers=headers,
        json={"quantity_complete_delta": 4, "source": "kiosk"},
    )
    assert report.status_code == 200, report.text
    clock_out = client.post(
        f"/api/v1/shop-floor/clock-out/{entry_id}",
        headers=headers,
        json={"quantity_produced": 0, "source": "kiosk"},
    )
    assert clock_out.status_code == 200, clock_out.text
    assert clock_out.json()["operation_status"] == "in_progress"
    db_session.expire_all()
    fresh = db_session.get(WorkOrderOperation, op.id)
    assert fresh.status == OperationStatus.IN_PROGRESS
    assert fresh.quantity_complete == 4


def test_crew_station_sign_out_at_full_count_still_leaves_the_step_open(client: TestClient, db_session: Session):
    wc = make_work_center(db_session)
    station = make_kiosk_station(db_session, work_center=wc)
    wo, op = make_wo_with_operation(db_session, work_center=wc, quantity_ordered=10)
    operator = make_user(db_session)
    minted = mint_badge_token(client, kiosk_token_for(station), operator.employee_id)
    headers = bearer(minted.json()["access_token"])
    clock_in = client.post(
        "/api/v1/shop-floor/clock-in",
        headers=headers,
        json={"work_order_id": wo.id, "operation_id": op.id, "work_center_id": wc.id, "source": "kiosk"},
    )
    assert clock_in.status_code == 200, clock_in.text
    entry_id = (
        db_session.query(TimeEntry)
        .filter(TimeEntry.user_id == operator.id, TimeEntry.operation_id == op.id, TimeEntry.clock_out.is_(None))
        .one()
        .id
    )
    clock_out = client.post(
        f"/api/v1/shop-floor/clock-out/{entry_id}",
        headers=headers,
        json={"quantity_produced": 10, "source": "kiosk"},
    )
    assert clock_out.status_code == 200, clock_out.text
    assert clock_out.json()["operation_status"] == "in_progress"
    db_session.expire_all()
    assert db_session.get(WorkOrderOperation, op.id).status == OperationStatus.IN_PROGRESS


def test_desk_clock_out_still_auto_completes_on_a_full_good_count(client: TestClient, db_session: Session):
    operator, headers, wo, operation = clocked_in_job(client, db_session, quantity_ordered=10)
    entry = db_session.query(TimeEntry).filter(TimeEntry.user_id == operator.id, TimeEntry.clock_out.is_(None)).one()
    clock_out = client.post(
        f"/api/v1/shop-floor/clock-out/{entry.id}",
        headers=user_headers(operator),
        json={"quantity_produced": 10},
    )
    assert clock_out.status_code == 200, clock_out.text
    assert clock_out.json()["operation_status"] == "complete"
