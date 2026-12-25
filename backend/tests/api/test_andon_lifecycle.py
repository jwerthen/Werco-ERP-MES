"""Andon raise / board / respond / resolve lifecycle."""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import app.services.notification_dispatch as dispatch
from app.core.security import create_access_token
from app.models.laser_nest import LaserNest, LaserNestPackage
from app.models.notification import Notification
from app.models.operational_event import OperationalEvent
from app.models.part import Part
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.models.work_order_blocker import WorkOrderBlocker, WorkOrderBlockerStatus
from app.services.andon_service import AndonService
from app.services.andon_sla import due_escalation_tier
from app.services.notification_dispatch import dispatch_for_event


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


def test_raise_accepts_hold_category_from_unified_kiosk_flow(client, db_session, test_company, operator_headers):
    _wo, op = _shop(db_session, test_company.id)
    response = client.post(
        "/api/v1/shop-floor/andon/raise",
        json={
            "operation_id": op.id,
            "button": "tooling_machine",
            "category": "tooling_missing",
            "note": "Broken insert",
            "raised_via": "kiosk",
            "source": "kiosk",
        },
        headers=operator_headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["category"] == "tooling_missing"
    assert body["title"] == "Broken insert"
    db_session.refresh(op)
    assert op.status == OperationStatus.ON_HOLD


def test_raise_pages_laser_nest_with_500_char_note(client, db_session, test_company, operator_headers):
    """Nest holds skip blocker creation, so raise_call files the Andon row itself.

    Title is String(255); the kiosk note may be 500. Truncate the board title
    and keep the full note, matching the non-nest hold path.
    """
    wo, op = _shop(db_session, test_company.id)
    package = LaserNestPackage(
        company_id=test_company.id,
        child_work_order_id=wo.id,
        package_name="PKG-ANDON-NEST",
    )
    db_session.add(package)
    db_session.flush()
    db_session.add(
        LaserNest(
            company_id=test_company.id,
            package_id=package.id,
            work_order_operation_id=op.id,
            nest_name="NEST-ANDON-1",
            planned_runs=2,
        )
    )
    db_session.commit()

    note = "N" * 500
    response = client.post(
        "/api/v1/shop-floor/andon/raise",
        json={
            "operation_id": op.id,
            "category": "machine_down",
            "note": note,
            "raised_via": "kiosk",
            "source": "kiosk",
        },
        headers=operator_headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["title"] == note[:255]
    db_session.refresh(op)
    assert op.status == OperationStatus.ON_HOLD
    blocker = db_session.query(WorkOrderBlocker).filter(WorkOrderBlocker.operation_id == op.id).one()
    assert blocker.title == note[:255]
    assert blocker.note == note
    assert blocker.raised_via == "kiosk"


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
    assert raised.json()["title"]
    assert shop_board.json()[0]["title"]


def test_kiosk_token_andon_board_omits_office_titles(client, db_session, test_company, operator_user, manager_headers):
    """A crew-station badge token must not read office-authored blocker titles.

    Hold and resume payloads already omit those titles for ``scope="kiosk"``.
    The live Andon list is company-wide and includes ordinary holds, so the
    same gate applies here. The office board keeps the title.
    """
    _wo, op = _shop(db_session, test_company.id)
    office_title = "NCR-1042 cracked welds - ACME rejected lot"
    blocker = WorkOrderBlocker(
        company_id=test_company.id,
        work_order_id=op.work_order_id,
        operation_id=op.id,
        category="quality_hold",
        severity="high",
        status=WorkOrderBlockerStatus.OPEN.value,
        title=office_title,
        reported_by=operator_user.id,
        reported_at=datetime.utcnow(),
    )
    db_session.add(blocker)
    db_session.commit()

    kiosk_token = create_access_token(subject=operator_user.id, company_id=operator_user.company_id, scope="kiosk")
    kiosk_headers = {"Authorization": f"Bearer {kiosk_token}", "X-Requested-With": "XMLHttpRequest"}

    shop_board = client.get("/api/v1/shop-floor/andon", headers=kiosk_headers)
    assert shop_board.status_code == 200, shop_board.text
    rows = shop_board.json()
    match = next(row for row in rows if row["id"] == blocker.id)
    assert "title" not in match
    assert match["free_text_withheld"] is True
    assert office_title not in shop_board.text

    office_board = client.get("/api/v1/work-order-blockers/andon", headers=manager_headers)
    assert office_board.status_code == 200, office_board.text
    office_row = next(row for row in office_board.json() if row["id"] == blocker.id)
    assert office_row["title"] == office_title
    assert office_row["free_text_withheld"] is False

    fenced = client.get("/api/v1/work-order-blockers/andon", headers=kiosk_headers)
    assert fenced.status_code == 403


def test_live_board_keeps_new_andon_when_older_holds_fill_the_cap(
    client, db_session, test_company, operator_headers, manager_headers
):
    """A new Andon call stays on the board after more than 100 older open holds."""
    wo, op = _shop(db_session, test_company.id)
    old = datetime.utcnow() - timedelta(hours=2)
    for index in range(101):
        db_session.add(
            WorkOrderBlocker(
                company_id=test_company.id,
                work_order_id=wo.id,
                operation_id=None,
                category="material_missing",
                severity="medium",
                status=WorkOrderBlockerStatus.OPEN.value,
                title=f"Ordinary hold {index}",
                reported_at=old,
            )
        )
    db_session.commit()

    raised = client.post(
        "/api/v1/shop-floor/andon/raise",
        json={"operation_id": op.id, "button": "supervisor", "raised_via": "kiosk"},
        headers=operator_headers,
    )
    assert raised.status_code == 200, raised.text
    call_id = raised.json()["id"]

    shop_board = client.get("/api/v1/shop-floor/andon", headers=operator_headers)
    office_board = client.get("/api/v1/work-order-blockers/andon", headers=manager_headers)
    assert shop_board.status_code == 200, shop_board.text
    assert office_board.status_code == 200, office_board.text
    shop_ids = [row["id"] for row in shop_board.json()]
    office_ids = [row["id"] for row in office_board.json()]
    assert call_id in shop_ids
    assert call_id in office_ids
    assert shop_ids[0] == call_id
    assert office_ids[0] == call_id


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


def test_ordinary_hold_is_not_an_andon_call(client, db_session, test_company, operator_headers):
    _wo, op = _shop(db_session, test_company.id)
    held = client.put(
        f"/api/v1/shop-floor/operations/{op.id}/hold",
        json={"category": "material_missing", "severity": "high", "note": "Waiting on steel", "source": "kiosk"},
        headers=operator_headers,
    )
    assert held.status_code == 200, held.text
    blocker = db_session.query(WorkOrderBlocker).filter(WorkOrderBlocker.operation_id == op.id).one()
    assert blocker.raised_via is None
    assert blocker.sla_minutes is None
    events = (
        db_session.query(OperationalEvent).filter(OperationalEvent.event_type == "work_order_blocker_created").all()
    )
    assert events
    assert all((event.event_payload or {}).get("andon") is not True for event in events)


def test_ordinary_hold_raised_by_always_notify_user_skips_andon_sla_and_extra_ping(
    client, db_session, test_company, monkeypatch
):
    """Ordinary holds stay off the Andon SLA even when sla_minutes was stamped.

    New ordinary holds leave sla_minutes and raised_via null. A leftover
    sla_minutes value is still not enough to escalate. The always-notify user
    who raised the hold is not extra-pinged, and Manager/Supervisor are not
    paged on wo.blocker_escalated.
    """
    monkeypatch.setattr(dispatch, "enqueue_job", AsyncMock())
    monkeypatch.setattr(dispatch, "_dedup_reserve", AsyncMock(return_value=True))
    junior = User(
        company_id=test_company.id,
        email="jmw@wercomfg.com",
        employee_id="jmw@wercomfg.com",
        first_name="Jon",
        last_name="Notify",
        hashed_password="unused",
        role=UserRole.MANAGER,
        is_active=True,
    )
    supervisor = User(
        company_id=test_company.id,
        email="lead@example.test",
        employee_id="lead@example.test",
        first_name="Lead",
        last_name="Notify",
        hashed_password="unused",
        role=UserRole.SUPERVISOR,
        is_active=True,
    )
    db_session.add_all([junior, supervisor])
    db_session.commit()
    db_session.refresh(junior)
    db_session.refresh(supervisor)
    headers = {
        "Authorization": f"Bearer {create_access_token(subject=junior.id, company_id=junior.company_id)}",
        "X-Requested-With": "XMLHttpRequest",
    }
    _wo, op = _shop(db_session, test_company.id)
    held = client.put(
        f"/api/v1/shop-floor/operations/{op.id}/hold",
        json={"category": "material_missing", "severity": "high", "note": "Waiting on steel", "source": "kiosk"},
        headers=headers,
    )
    assert held.status_code == 200, held.text
    blocker = db_session.query(WorkOrderBlocker).filter(WorkOrderBlocker.operation_id == op.id).one()
    assert blocker.raised_via is None
    assert blocker.sla_minutes is None
    created = (
        db_session.query(OperationalEvent)
        .filter(OperationalEvent.event_type.in_(["work_order_blocker_created", "operation_hold"]))
        .all()
    )
    assert created
    assert all((event.event_payload or {}).get("andon") is not True for event in created)
    for event in created:
        asyncio.run(dispatch_for_event(db_session, event))
    db_session.flush()
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == junior.id, Notification.event_key == "wo.blocker_created")
        .count()
        == 0
    )
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == supervisor.id, Notification.event_key == "wo.blocker_created")
        .count()
        >= 1
    )
    # Simulate a first-commit ordinary hold that already carried sla_minutes.
    blocker.sla_minutes = 2
    blocker.reported_at = datetime.utcnow() - timedelta(minutes=30)
    db_session.commit()
    count = AndonService(db_session).escalate_company(company_id=test_company.id, now=datetime.utcnow())
    db_session.commit()
    db_session.refresh(blocker)
    assert count == 0
    assert blocker.escalation_tier == 0
    assert (
        db_session.query(OperationalEvent).filter(OperationalEvent.event_type == "work_order_blocker_escalated").count()
        == 0
    )
    assert (
        db_session.query(Notification)
        .filter(
            Notification.user_id.in_([junior.id, supervisor.id]),
            Notification.event_key == "wo.blocker_escalated",
        )
        .count()
        == 0
    )


def test_flagging_ordinary_hold_emits_andon_created(client, db_session, test_company, operator_headers):
    _wo, op = _shop(db_session, test_company.id)
    held = client.put(
        f"/api/v1/shop-floor/operations/{op.id}/hold",
        json={"category": "material_missing", "severity": "high", "note": "Waiting on steel", "source": "kiosk"},
        headers=operator_headers,
    )
    assert held.status_code == 200, held.text
    raised = client.post(
        "/api/v1/shop-floor/andon/raise",
        json={"operation_id": op.id, "button": "material", "raised_via": "kiosk"},
        headers=operator_headers,
    )
    assert raised.status_code == 200, raised.text
    blocker = db_session.query(WorkOrderBlocker).filter(WorkOrderBlocker.operation_id == op.id).one()
    assert blocker.raised_via == "kiosk"
    assert blocker.sla_minutes is not None
    assert blocker.andon_raised_at is not None
    from app.models.operational_event import OperationalEvent

    events = (
        db_session.query(OperationalEvent).filter(OperationalEvent.event_type == "work_order_blocker_created").all()
    )
    flagged = [event for event in events if (event.event_payload or {}).get("andon") is True]
    assert flagged
    assert all((event.event_payload or {}).get("upgraded_from_hold") is True for event in flagged)


def test_escalation_skips_ordinary_holds_even_with_sla_minutes(db_session, test_company):
    wo, op = _shop(db_session, test_company.id)
    old = datetime.utcnow() - timedelta(minutes=30)
    ordinary = WorkOrderBlocker(
        company_id=test_company.id,
        work_order_id=wo.id,
        operation_id=op.id,
        category="material_missing",
        severity="high",
        status=WorkOrderBlockerStatus.OPEN.value,
        title="Waiting on steel",
        reported_at=old,
        escalation_tier=0,
        sla_minutes=2,
        raised_via=None,
    )
    pre_migration = WorkOrderBlocker(
        company_id=test_company.id,
        work_order_id=wo.id,
        operation_id=op.id,
        category="other",
        severity="high",
        status=WorkOrderBlockerStatus.OPEN.value,
        title="Legacy hold",
        reported_at=old,
        escalation_tier=0,
        sla_minutes=None,
        raised_via=None,
    )
    db_session.add_all([ordinary, pre_migration])
    db_session.commit()
    count = AndonService(db_session).escalate_company(company_id=test_company.id, now=datetime.utcnow())
    db_session.commit()
    db_session.refresh(ordinary)
    db_session.refresh(pre_migration)
    assert count == 0
    assert ordinary.escalation_tier == 0
    assert pre_migration.escalation_tier == 0
    from app.models.operational_event import OperationalEvent

    assert (
        db_session.query(OperationalEvent).filter(OperationalEvent.event_type == "work_order_blocker_escalated").count()
        == 0
    )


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
        raised_via="kiosk",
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
        raised_via="kiosk",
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


def test_flagging_old_hold_starts_andon_sla_at_flag_time(client, db_session, test_company, operator_headers):
    _wo, op = _shop(db_session, test_company.id)
    held = client.put(
        f"/api/v1/shop-floor/operations/{op.id}/hold",
        json={"category": "material_missing", "severity": "high", "note": "Waiting on steel", "source": "kiosk"},
        headers=operator_headers,
    )
    assert held.status_code == 200, held.text
    blocker = db_session.query(WorkOrderBlocker).filter(WorkOrderBlocker.operation_id == op.id).one()
    original_reported = datetime.utcnow() - timedelta(minutes=40)
    blocker.reported_at = original_reported
    db_session.commit()

    raised = client.post(
        "/api/v1/shop-floor/andon/raise",
        json={"operation_id": op.id, "button": "material", "raised_via": "kiosk"},
        headers=operator_headers,
    )
    assert raised.status_code == 200, raised.text
    db_session.refresh(blocker)
    reported = blocker.reported_at.replace(tzinfo=None) if blocker.reported_at.tzinfo else blocker.reported_at
    flagged_at = (
        blocker.andon_raised_at.replace(tzinfo=None) if blocker.andon_raised_at.tzinfo else blocker.andon_raised_at
    )
    assert abs((reported - original_reported).total_seconds()) < 2
    assert flagged_at > original_reported + timedelta(minutes=30)

    count = AndonService(db_session).escalate_company(company_id=test_company.id, now=datetime.utcnow())
    db_session.commit()
    db_session.refresh(blocker)
    assert count == 0
    assert blocker.escalation_tier == 0

    later = AndonService(db_session).escalate_company(
        company_id=test_company.id, now=blocker.andon_raised_at + timedelta(minutes=3)
    )
    db_session.commit()
    db_session.refresh(blocker)
    assert later == 1
    assert blocker.escalation_tier == 1
