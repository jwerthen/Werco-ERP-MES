"""Andon raise / board / respond / resolve lifecycle."""

from datetime import datetime, timedelta

from app.models.part import Part
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.models.work_order_blocker import WorkOrderBlocker, WorkOrderBlockerStatus
from app.services.andon_service import AndonService
from app.services.andon_sla import due_escalation_tier


def _shop(db, company_id):
    part = Part(
        company_id=company_id,
        part_number="ANDON-1",
        name="Andon bracket",
        part_type="manufactured",
        unit_of_measure="EA",
    )
    cell = WorkCenter(company_id=company_id, code="AND-01", name="Mill", work_center_type="mill")
    db.add_all([part, cell])
    db.flush()
    wo = WorkOrder(
        company_id=company_id,
        work_order_number="WO-ANDON-1",
        part_id=part.id,
        quantity_ordered=2,
        status=WorkOrderStatus.RELEASED,
        sequential_operations=True,
    )
    db.add(wo)
    db.flush()
    op = WorkOrderOperation(
        company_id=company_id,
        work_order_id=wo.id,
        work_center_id=cell.id,
        sequence=10,
        name="Mill",
        status=OperationStatus.IN_PROGRESS,
    )
    db.add(op)
    db.commit()
    return wo, op


def test_raise_creates_open_andon_call(client, db_session, test_company, operator_headers, operator_user):
    _wo, op = _shop(db_session, test_company.id)
    response = client.post(
        "/api/v1/shop-floor/andon/raise",
        json={"operation_id": op.id, "button": "material", "raised_via": "kiosk", "source": "kiosk"},
        headers=operator_headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["category"] == "material_missing"
    assert body["status"] == "open"
    assert body["escalation_tier"] == 0
    assert body["raised_via"] == "kiosk"
    db_session.refresh(op)
    assert op.status == OperationStatus.ON_HOLD
    from app.models.operational_event import OperationalEvent

    events = (
        db_session.query(OperationalEvent).filter(OperationalEvent.event_type == "work_order_blocker_created").all()
    )
    assert events
    assert any((event.event_payload or {}).get("andon") is True for event in events)


def test_second_raise_flags_existing_call(client, db_session, test_company, operator_headers):
    _wo, op = _shop(db_session, test_company.id)
    first = client.post(
        "/api/v1/shop-floor/andon/raise",
        json={"operation_id": op.id, "button": "supervisor", "raised_via": "desktop"},
        headers=operator_headers,
    )
    assert first.status_code == 200, first.text
    second = client.post(
        "/api/v1/shop-floor/andon/raise",
        json={"operation_id": op.id, "button": "material", "raised_via": "kiosk"},
        headers=operator_headers,
    )
    assert second.status_code == 200, second.text
    assert second.json()["id"] == first.json()["id"]
    assert db_session.query(WorkOrderBlocker).filter(WorkOrderBlocker.operation_id == op.id).count() == 1


def test_board_lists_active_calls(client, db_session, test_company, operator_headers, manager_headers):
    _wo, op = _shop(db_session, test_company.id)
    raised = client.post(
        "/api/v1/shop-floor/andon/raise",
        json={"operation_id": op.id, "button": "tooling_machine", "raised_via": "crew", "source": "kiosk"},
        headers=operator_headers,
    )
    assert raised.status_code == 200, raised.text
    board = client.get("/api/v1/work-order-blockers/andon", headers=manager_headers)
    assert board.status_code == 200, board.text
    ids = [row["id"] for row in board.json()]
    assert raised.json()["id"] in ids
    shop_board = client.get("/api/v1/shop-floor/andon", headers=operator_headers)
    assert shop_board.status_code == 200
    assert raised.json()["id"] in [row["id"] for row in shop_board.json()]


def test_respond_stamps_on_my_way(client, db_session, test_company, operator_headers, manager_headers, test_user):
    _wo, op = _shop(db_session, test_company.id)
    raised = client.post(
        "/api/v1/shop-floor/andon/raise",
        json={"operation_id": op.id, "button": "quality_drawing", "raised_via": "kiosk"},
        headers=operator_headers,
    )
    blocker_id = raised.json()["id"]
    denied = client.post(f"/api/v1/work-order-blockers/{blocker_id}/respond", headers=operator_headers)
    assert denied.status_code == 403
    responded = client.post(f"/api/v1/work-order-blockers/{blocker_id}/respond", headers=manager_headers)
    assert responded.status_code == 200, responded.text
    body = responded.json()
    assert body["status"] == "acknowledged"
    assert body["responded_at"] is not None
    assert body["responded_by"] == test_user.id


def test_operator_cannot_resolve(client, db_session, test_company, operator_headers):
    _wo, op = _shop(db_session, test_company.id)
    raised = client.post(
        "/api/v1/shop-floor/andon/raise",
        json={"operation_id": op.id, "button": "material", "raised_via": "kiosk"},
        headers=operator_headers,
    )
    denied = client.post(
        f"/api/v1/work-order-blockers/{raised.json()['id']}/resolve",
        json={},
        headers=operator_headers,
    )
    assert denied.status_code == 403


def test_escalation_skips_acknowledged_and_advances_open(db_session, test_company, operator_user):
    wo, op = _shop(db_session, test_company.id)
    old = datetime.utcnow() - timedelta(minutes=30)
    open_blocker = WorkOrderBlocker(
        company_id=test_company.id,
        work_order_id=wo.id,
        operation_id=op.id,
        category="material_missing",
        severity="high",
        status=WorkOrderBlockerStatus.OPEN.value,
        title="Andon: Material",
        reported_at=old,
        escalation_tier=0,
        sla_minutes=2,
    )
    acked = WorkOrderBlocker(
        company_id=test_company.id,
        work_order_id=wo.id,
        operation_id=op.id,
        category="other",
        severity="high",
        status=WorkOrderBlockerStatus.ACKNOWLEDGED.value,
        title="Already acknowledged",
        reported_at=old,
        escalation_tier=0,
        sla_minutes=2,
    )
    db_session.add_all([open_blocker, acked])
    db_session.commit()
    count = AndonService(db_session).escalate_company(company_id=test_company.id, now=datetime.utcnow())
    db_session.commit()
    db_session.refresh(open_blocker)
    db_session.refresh(acked)
    assert count == 1
    assert open_blocker.escalation_tier == 3
    assert acked.escalation_tier == 0


def test_due_tier_windows_accept_aware_timestamps():
    from datetime import timezone

    reported = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    assert (
        due_escalation_tier(
            reported_at=reported,
            current_tier=0,
            severity="high",
            now=datetime(2026, 12, 22, 12, 2, 0),
            sla_minutes=2,
        )
        == 1
    )


def test_due_tier_windows():
    reported = datetime(2026, 12, 22, 12, 0, 0)
    assert due_escalation_tier(reported_at=reported, current_tier=0, severity="high", now=reported, sla_minutes=2) == 0
    assert (
        due_escalation_tier(
            reported_at=reported,
            current_tier=0,
            severity="high",
            now=reported + timedelta(minutes=2),
            sla_minutes=2,
        )
        == 1
    )
    assert (
        due_escalation_tier(
            reported_at=reported,
            current_tier=0,
            severity="high",
            now=reported + timedelta(minutes=8),
            sla_minutes=2,
        )
        == 2
    )
