"""Andon always-notify: Jon Werthen Jr. by email, Admin Settings override, dedupe."""

import asyncio
import json
from unittest.mock import AsyncMock

import app.services.notification_dispatch as dispatch
from app.core.security import create_access_token
from app.models.notification import Notification
from app.models.operational_event import OperationalEvent
from app.models.quote_config import QuoteSettings
from app.models.user import User, UserRole
from app.services.andon_always_notify import (
    SETTING_KEY,
    WERCO_ANDON_ALWAYS_NOTIFY_EMAILS,
    always_notify_user_ids,
    always_notify_users,
)
from app.services.notification_dispatch import dispatch_for_event


def _headers(user):
    token = create_access_token(subject=user.id, company_id=user.company_id)
    return {"Authorization": f"Bearer {token}", "X-Requested-With": "XMLHttpRequest"}


def _user(db, email, *, role=UserRole.OPERATOR, company_id=1, active=True):
    user = User(
        company_id=company_id,
        email=email,
        employee_id=email,
        first_name=email.split("@")[0],
        last_name="Notify",
        hashed_password="unused",
        role=role,
        is_active=active,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_default_lookup_is_jon_werthen_jr_by_email_not_id(db_session, test_company):
    junior = _user(db_session, "JMW@wercomfg.com")
    _user(db_session, "jwerthen@wercomfg.com", role=UserRole.MANAGER)
    assert WERCO_ANDON_ALWAYS_NOTIFY_EMAILS == ("jmw@wercomfg.com",)
    assert always_notify_user_ids(db_session, test_company.id) == {junior.id}


def test_missing_default_account_adds_nobody(db_session, test_company):
    assert always_notify_users(db_session, test_company.id) == []


def test_saved_list_overrides_the_email_default(db_session, test_company):
    junior = _user(db_session, "jmw@wercomfg.com")
    other = _user(db_session, "lead@example.test", role=UserRole.SUPERVISOR)
    db_session.add(
        QuoteSettings(
            company_id=test_company.id,
            setting_key=SETTING_KEY,
            setting_value=json.dumps([other.id]),
            setting_type="json",
        )
    )
    db_session.commit()
    assert always_notify_user_ids(db_session, test_company.id) == {other.id}
    assert junior.id not in always_notify_user_ids(db_session, test_company.id)


def test_admin_can_edit_and_restore_the_always_notify_list(client, db_session, admin_user):
    junior = _user(db_session, "jmw@wercomfg.com")
    other = _user(db_session, "lead@example.test", role=UserRole.SUPERVISOR)
    listed = client.get("/api/v1/admin/settings/email-recipients", headers=_headers(admin_user))
    assert listed.status_code == 200, listed.text
    assert listed.json()["andon_always_notify"]["user_ids"] == [junior.id]
    saved = client.put(
        "/api/v1/admin/settings/andon-always-notify",
        json={"user_ids": [other.id]},
        headers=_headers(admin_user),
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["andon_always_notify"]["user_ids"] == [other.id]
    assert saved.json()["andon_always_notify"]["is_custom"] is True
    restored = client.put(
        "/api/v1/admin/settings/andon-always-notify",
        json={"user_ids": None},
        headers=_headers(admin_user),
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["andon_always_notify"]["user_ids"] == [junior.id]
    assert restored.json()["andon_always_notify"]["is_custom"] is False


def test_operator_cannot_edit_always_notify(client, operator_headers, db_session):
    other = _user(db_session, "lead@example.test")
    denied = client.put(
        "/api/v1/admin/settings/andon-always-notify",
        json={"user_ids": [other.id]},
        headers=operator_headers,
    )
    assert denied.status_code == 403


def _patch_dispatch(monkeypatch):
    monkeypatch.setattr(dispatch, "enqueue_job", AsyncMock())
    monkeypatch.setattr(dispatch, "_dedup_reserve", AsyncMock(return_value=True))


def test_andon_raise_pings_junior_once_even_when_already_a_supervisor(db_session, test_company, monkeypatch):
    _patch_dispatch(monkeypatch)
    junior = _user(db_session, "jmw@wercomfg.com", role=UserRole.SUPERVISOR)
    manager = _user(db_session, "mgr@example.test", role=UserRole.MANAGER)
    actor = _user(db_session, "op@example.test", role=UserRole.OPERATOR)
    event = OperationalEvent(
        company_id=test_company.id,
        event_type="work_order_blocker_created",
        source_module="shop_floor",
        entity_type="work_order_blocker",
        entity_id=11,
        user_id=actor.id,
        severity="high",
        event_payload={"andon": True, "title": "Andon: Material", "category": "material_missing"},
    )
    created = asyncio.run(dispatch_for_event(db_session, event))
    db_session.flush()
    junior_rows = (
        db_session.query(Notification)
        .filter(Notification.user_id == junior.id, Notification.event_key == "wo.blocker_created")
        .all()
    )
    manager_rows = (
        db_session.query(Notification)
        .filter(Notification.user_id == manager.id, Notification.event_key == "wo.blocker_created")
        .all()
    )
    assert created >= 2
    assert len(junior_rows) == 1
    assert len(manager_rows) == 1


def test_ordinary_hold_raised_by_junior_does_not_extra_ping_him(db_session, test_company, monkeypatch):
    _patch_dispatch(monkeypatch)
    junior = _user(db_session, "jmw@wercomfg.com", role=UserRole.MANAGER)
    event = OperationalEvent(
        company_id=test_company.id,
        event_type="work_order_blocker_created",
        source_module="shop_floor",
        entity_type="work_order_blocker",
        entity_id=14,
        user_id=junior.id,
        severity="high",
        event_payload={"title": "Material missing", "category": "material_missing"},
    )
    asyncio.run(dispatch_for_event(db_session, event))
    db_session.flush()
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == junior.id, Notification.event_key == "wo.blocker_created")
        .count()
        == 0
    )
    escalated = OperationalEvent(
        company_id=test_company.id,
        event_type="work_order_blocker_escalated",
        source_module="shop_floor",
        entity_type="work_order_blocker",
        entity_id=14,
        user_id=junior.id,
        severity="critical",
        event_payload={"title": "Material missing", "from_tier": 0, "to_tier": 1},
    )
    asyncio.run(dispatch_for_event(db_session, escalated))
    db_session.flush()
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == junior.id, Notification.event_key == "wo.blocker_escalated")
        .count()
        == 0
    )


def test_ordinary_hold_does_not_extra_ping_junior(db_session, test_company, monkeypatch):
    _patch_dispatch(monkeypatch)
    junior = _user(db_session, "jmw@wercomfg.com", role=UserRole.OPERATOR)
    _user(db_session, "mgr@example.test", role=UserRole.MANAGER)
    actor = _user(db_session, "op@example.test", role=UserRole.OPERATOR)
    event = OperationalEvent(
        company_id=test_company.id,
        event_type="work_order_blocker_created",
        source_module="shop_floor",
        entity_type="work_order_blocker",
        entity_id=12,
        user_id=actor.id,
        severity="high",
        event_payload={"title": "Material missing", "category": "material_missing"},
    )
    asyncio.run(dispatch_for_event(db_session, event))
    db_session.flush()
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == junior.id, Notification.event_key == "wo.blocker_created")
        .count()
        == 0
    )


def test_andon_escalation_pings_junior(db_session, test_company, monkeypatch):
    _patch_dispatch(monkeypatch)
    junior = _user(db_session, "jmw@wercomfg.com", role=UserRole.OPERATOR)
    manager = _user(db_session, "mgr@example.test", role=UserRole.MANAGER)
    event = OperationalEvent(
        company_id=test_company.id,
        event_type="work_order_blocker_escalated",
        source_module="shop_floor",
        entity_type="work_order_blocker",
        entity_id=13,
        severity="critical",
        event_payload={"andon": True, "from_tier": 0, "to_tier": 1, "title": "Andon: Material"},
    )
    asyncio.run(dispatch_for_event(db_session, event))
    db_session.flush()
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == junior.id, Notification.event_key == "wo.blocker_escalated")
        .count()
        == 1
    )
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == manager.id, Notification.event_key == "wo.blocker_escalated")
        .count()
        == 1
    )


def _reserve_once(monkeypatch):
    seen = set()

    async def reserve(event_key, related_type, related_id, user_id, channel, scope=""):
        key = (event_key, scope, related_type, related_id, user_id, channel)
        if key in seen:
            return False
        seen.add(key)
        return True

    monkeypatch.setattr(dispatch, "enqueue_job", AsyncMock())
    monkeypatch.setattr(dispatch, "_dedup_reserve", reserve)


def test_second_andon_dispatch_does_not_reping_junior(db_session, test_company, monkeypatch):
    _reserve_once(monkeypatch)
    junior = _user(db_session, "jmw@wercomfg.com", role=UserRole.OPERATOR)
    actor = _user(db_session, "op@example.test", role=UserRole.OPERATOR)
    event = OperationalEvent(
        company_id=test_company.id,
        event_type="work_order_blocker_created",
        source_module="shop_floor",
        entity_type="work_order_blocker",
        entity_id=21,
        user_id=actor.id,
        severity="high",
        event_payload={"andon": True, "title": "Andon: Material", "category": "material_missing"},
    )
    asyncio.run(dispatch_for_event(db_session, event))
    asyncio.run(dispatch_for_event(db_session, event))
    db_session.flush()
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == junior.id, Notification.event_key == "wo.blocker_created")
        .count()
        == 1
    )


def test_flag_dispatch_before_hold_does_not_double_notify_original_audience(db_session, test_company, monkeypatch):
    _reserve_once(monkeypatch)
    junior = _user(db_session, "jmw@wercomfg.com", role=UserRole.MANAGER)
    supervisor = _user(db_session, "lead@example.test", role=UserRole.SUPERVISOR)
    actor = _user(db_session, "op@example.test", role=UserRole.OPERATOR)
    flagged = OperationalEvent(
        company_id=test_company.id,
        event_type="work_order_blocker_created",
        source_module="shop_floor",
        entity_type="work_order_blocker",
        entity_id=23,
        user_id=actor.id,
        severity="high",
        event_payload={
            "andon": True,
            "upgraded_from_hold": True,
            "title": "Material missing",
            "category": "material_missing",
        },
    )
    hold = OperationalEvent(
        company_id=test_company.id,
        event_type="work_order_blocker_created",
        source_module="shop_floor",
        entity_type="work_order_blocker",
        entity_id=23,
        user_id=actor.id,
        severity="high",
        event_payload={"title": "Material missing", "category": "material_missing"},
    )
    asyncio.run(dispatch_for_event(db_session, flagged))
    db_session.flush()
    asyncio.run(dispatch_for_event(db_session, hold))
    db_session.flush()
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == supervisor.id, Notification.event_key == "wo.blocker_created")
        .count()
        == 1
    )
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == junior.id, Notification.event_key == "wo.blocker_created")
        .count()
        == 1
    )


def test_flagging_hold_notifies_always_notify_without_second_hold_alert(db_session, test_company, monkeypatch):
    _patch_dispatch(monkeypatch)
    junior = _user(db_session, "jmw@wercomfg.com", role=UserRole.OPERATOR)
    supervisor = _user(db_session, "lead@example.test", role=UserRole.SUPERVISOR)
    actor = _user(db_session, "op@example.test", role=UserRole.OPERATOR)
    hold = OperationalEvent(
        company_id=test_company.id,
        event_type="work_order_blocker_created",
        source_module="shop_floor",
        entity_type="work_order_blocker",
        entity_id=22,
        user_id=actor.id,
        severity="high",
        event_payload={"title": "Material missing", "category": "material_missing"},
    )
    asyncio.run(dispatch_for_event(db_session, hold))
    db_session.flush()
    flagged = OperationalEvent(
        company_id=test_company.id,
        event_type="work_order_blocker_created",
        source_module="shop_floor",
        entity_type="work_order_blocker",
        entity_id=22,
        user_id=actor.id,
        severity="high",
        event_payload={
            "andon": True,
            "upgraded_from_hold": True,
            "title": "Material missing",
            "category": "material_missing",
        },
    )
    asyncio.run(dispatch_for_event(db_session, flagged))
    db_session.flush()
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == supervisor.id, Notification.event_key == "wo.blocker_created")
        .count()
        == 1
    )
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == junior.id, Notification.event_key == "wo.blocker_created")
        .count()
        == 1
    )


def test_later_operation_hold_still_notifies_same_operation(db_session, test_company, monkeypatch):
    _patch_dispatch(monkeypatch)
    supervisor = _user(db_session, "lead@example.test", role=UserRole.SUPERVISOR)
    actor = _user(db_session, "op@example.test", role=UserRole.OPERATOR)

    def hold_event():
        return OperationalEvent(
            company_id=test_company.id,
            event_type="operation_hold",
            source_module="shop_floor",
            entity_type="work_order_operation",
            entity_id=77,
            user_id=actor.id,
            severity="medium",
            event_payload={"operation_name": "Nest cut"},
        )

    asyncio.run(dispatch_for_event(db_session, hold_event()))
    db_session.flush()
    asyncio.run(dispatch_for_event(db_session, hold_event()))
    db_session.flush()
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == supervisor.id, Notification.event_key == "wo.blocker_created")
        .count()
        == 2
    )


def _tracking_reserve(monkeypatch):
    seen = set()

    async def reserve(event_key, related_type, related_id, user_id, channel, scope=""):
        key = (event_key, scope, related_type, related_id, user_id, channel)
        if key in seen:
            dispatch._DEDUP_LOST.set(True)
            return False
        seen.add(key)
        held = dispatch._DEDUP_KEYS_HELD.get()
        if held is not None:
            held.append(key)
        return True

    async def release():
        held = dispatch._DEDUP_KEYS_HELD.get() or []
        for key in list(held):
            seen.discard(key)
        held.clear()

    monkeypatch.setattr(dispatch, "enqueue_job", AsyncMock())
    monkeypatch.setattr(dispatch, "_dedup_reserve", reserve)
    monkeypatch.setattr(dispatch, "release_held_dedup_keys", release)
    import app.jobs.notification_jobs as njobs

    monkeypatch.setattr(njobs, "release_held_dedup_keys", release)
    return seen


def test_rolled_back_flag_does_not_silence_hold_alert(db_session, test_company, monkeypatch):
    import app.jobs.notification_jobs as njobs

    _tracking_reserve(monkeypatch)
    monkeypatch.setattr(njobs, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)
    supervisor = _user(db_session, "lead@example.test", role=UserRole.SUPERVISOR)
    junior = _user(db_session, "jmw@wercomfg.com", role=UserRole.OPERATOR)
    actor = _user(db_session, "op@example.test", role=UserRole.OPERATOR)
    flagged = OperationalEvent(
        company_id=test_company.id,
        event_type="work_order_blocker_created",
        source_module="shop_floor",
        entity_type="work_order_blocker",
        entity_id=24,
        user_id=actor.id,
        severity="high",
        event_payload={
            "andon": True,
            "upgraded_from_hold": True,
            "title": "Material missing",
            "category": "material_missing",
        },
    )
    hold = OperationalEvent(
        company_id=test_company.id,
        event_type="work_order_blocker_created",
        source_module="shop_floor",
        entity_type="work_order_blocker",
        entity_id=24,
        user_id=actor.id,
        severity="high",
        event_payload={"title": "Material missing", "category": "material_missing"},
    )
    db_session.add_all([flagged, hold])
    db_session.commit()

    real_commit = db_session.commit
    fail_once = {"armed": True}

    def flaky_commit():
        if fail_once["armed"]:
            fail_once["armed"] = False
            raise RuntimeError("flag dispatch rolled back")
        return real_commit()

    monkeypatch.setattr(db_session, "commit", flaky_commit)
    try:
        asyncio.run(njobs.dispatch_notification_task(flagged.id))
        raise AssertionError("flag dispatch should have rolled back")
    except RuntimeError:
        pass
    db_session.refresh(flagged)
    assert flagged.notified_at is None

    hold_result = asyncio.run(njobs.dispatch_notification_task(hold.id))
    assert hold_result["dispatched"] is True
    db_session.refresh(hold)
    assert hold.notified_at is not None
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == supervisor.id, Notification.event_key == "wo.blocker_created")
        .count()
        == 1
    )

    flag_result = asyncio.run(njobs.dispatch_notification_task(flagged.id))
    assert flag_result["dispatched"] is True
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == supervisor.id, Notification.event_key == "wo.blocker_created")
        .count()
        == 1
    )
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == junior.id, Notification.event_key == "wo.blocker_created")
        .count()
        == 1
    )


def test_uncommitted_email_row_does_not_suppress_blocker_retry(db_session, test_company, monkeypatch):
    import app.jobs.notification_jobs as njobs
    from app.models.notification import NotificationLog

    seen = _tracking_reserve(monkeypatch)
    monkeypatch.setattr(njobs, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)
    supervisor = _user(db_session, "lead@example.test", role=UserRole.SUPERVISOR)
    actor = _user(db_session, "op@example.test", role=UserRole.OPERATOR)
    hold = OperationalEvent(
        company_id=test_company.id,
        event_type="work_order_blocker_created",
        source_module="shop_floor",
        entity_type="work_order_blocker",
        entity_id=25,
        user_id=actor.id,
        severity="high",
        event_payload={"title": "Material missing", "category": "material_missing"},
    )
    db_session.add(hold)
    db_session.commit()

    # Another dispatch holds every recipient's mandatory in-app slot and has not committed.
    held_in_app = []
    for user in (
        db_session.query(User)
        .filter(
            User.company_id == test_company.id,
            User.is_active.is_(True),
            User.role.in_([UserRole.MANAGER, UserRole.SUPERVISOR]),
        )
        .all()
    ):
        key = ("wo.blocker_created", "", "work_order_blocker", 25, user.id, "in_app")
        seen.add(key)
        held_in_app.append(key)

    first = asyncio.run(njobs.dispatch_notification_task(hold.id))
    assert first == {"dispatched": False, "reason": "blocker_dedup_retry", "event_id": hold.id}
    db_session.refresh(hold)
    assert hold.notified_at is None
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == supervisor.id, Notification.event_key == "wo.blocker_created")
        .count()
        == 0
    )
    assert (
        db_session.query(NotificationLog)
        .filter(NotificationLog.user_id == supervisor.id, NotificationLog.event_type == "wo.blocker_created")
        .count()
        == 0
    )

    # The in-app winner rolled back and released its slots.
    for key in held_in_app:
        seen.discard(key)
    second = asyncio.run(njobs.dispatch_notification_task(hold.id))
    assert second["dispatched"] is True
    db_session.refresh(hold)
    assert hold.notified_at is not None
    assert (
        db_session.query(Notification)
        .filter(Notification.user_id == supervisor.id, Notification.event_key == "wo.blocker_created")
        .count()
        == 1
    )


def test_labor_ai_events_stay_off_the_email_recipient_list():
    from app.services.notification_catalog import LABOR_AI_IN_APP_ONLY_EVENTS
    from app.services.notification_email_recipients import EMAIL_EVENTS

    for key in LABOR_AI_IN_APP_ONLY_EVENTS:
        assert key not in EMAIL_EVENTS
