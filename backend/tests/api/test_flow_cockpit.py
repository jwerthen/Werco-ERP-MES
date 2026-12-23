"""Flow Cockpit reads and draft triage writes."""

from datetime import date, datetime, timedelta

from app.models.audit_log import AuditLog
from app.models.company import Company
from app.models.part import Part
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.models.work_order_blocker import WorkOrderBlocker, WorkOrderBlockerStatus
from app.services.flow_cockpit_service import load_flow_cockpit

URL = "/api/v1/work-orders/flow-cockpit"


def _wo(db, part, number, status=WorkOrderStatus.DRAFT, **kw):
    row = WorkOrder(
        company_id=part.company_id,
        part_id=part.id,
        work_order_number=number,
        status=status,
        priority=3,
        quantity_ordered=4,
        **kw,
    )
    db.add(row)
    db.flush()
    return row


def _op(db, wo, sequence, name, work_center, status=OperationStatus.PENDING):
    row = WorkOrderOperation(
        company_id=wo.company_id,
        work_order_id=wo.id,
        sequence=sequence,
        operation_number=f"OP{sequence}",
        name=name,
        status=status,
        work_center_id=work_center.id,
    )
    db.add(row)
    db.flush()
    return row


def test_stale_drafts_default_age_search_and_tenant(
    client, db_session, admin_headers, test_part, test_work_center, operator_headers
):
    now = datetime.utcnow()
    old = _wo(
        db_session,
        test_part,
        "STALE-OLD",
        customer_name="OldCo",
        created_at=now - timedelta(days=20),
        due_date=date(2027, 1, 6),
    )
    _op(db_session, old, 10, "Cut", test_work_center)
    _wo(db_session, test_part, "STALE-FRESH", customer_name="NewCo", created_at=now - timedelta(days=3))
    db_session.add(Company(id=2, name="Other", slug="flow-cockpit-other", is_active=True))
    db_session.flush()
    other = Part(
        company_id=2,
        part_number="OTHER-1",
        name="Other",
        part_type="manufactured",
        unit_of_measure="each",
    )
    db_session.add(other)
    db_session.flush()
    foreign = WorkOrder(
        company_id=2,
        part_id=other.id,
        work_order_number="FOREIGN-DRAFT",
        status=WorkOrderStatus.DRAFT,
        priority=3,
        quantity_ordered=1,
        created_at=now - timedelta(days=40),
    )
    db_session.add(foreign)
    db_session.commit()

    body = client.get(URL, headers=admin_headers).json()
    numbers = {row["work_order_number"] for row in body["stale_drafts"]}
    assert "STALE-OLD" in numbers
    assert "STALE-FRESH" not in numbers
    assert "FOREIGN-DRAFT" not in numbers
    assert body["kpis"]["stale_drafts"] >= 1
    assert body["stale_age"] == "14"
    old_row = next(row for row in body["stale_drafts"] if row["work_order_number"] == "STALE-OLD")
    assert old_row["age_days"] >= 20
    assert old_row["operation_count"] == 1
    assert old_row["customer_name"] == "OldCo"

    all_drafts = client.get(URL, headers=admin_headers, params={"stale_age": "all"}).json()
    all_numbers = {row["work_order_number"] for row in all_drafts["stale_drafts"]}
    assert {"STALE-OLD", "STALE-FRESH"} <= all_numbers

    searched = client.get(URL, headers=admin_headers, params={"stale_age": "all", "search": "STALE-FRESH"}).json()
    assert [row["work_order_number"] for row in searched["stale_drafts"]] == ["STALE-FRESH"]

    by_customer = client.get(URL, headers=admin_headers, params={"stale_age": "all", "customer": "OldCo"}).json()
    assert {row["work_order_number"] for row in by_customer["stale_drafts"]} == {"STALE-OLD"}

    operator = client.get(URL, headers=operator_headers)
    assert operator.status_code == 200


def test_late_risk_sorts_overdue_blocked_and_due_soon(client, db_session, admin_headers, test_part):
    today = date.today()
    center = WorkCenter(
        company_id=test_part.company_id,
        code="BRK-01",
        name="Brake",
        work_center_type="brake",
        is_active=True,
    )
    db_session.add(center)
    db_session.flush()
    overdue = _wo(
        db_session,
        test_part,
        "LATE-1",
        status=WorkOrderStatus.IN_PROGRESS,
        due_date=today - timedelta(days=4),
        customer_name="LateCo",
        released_at=datetime.utcnow(),
    )
    _op(db_session, overdue, 10, "Bend", center, status=OperationStatus.IN_PROGRESS)
    blocked = _wo(
        db_session,
        test_part,
        "HOLD-1",
        status=WorkOrderStatus.ON_HOLD,
        due_date=today + timedelta(days=10),
        customer_name="HoldCo",
        released_at=datetime.utcnow(),
    )
    _op(db_session, blocked, 10, "Wait", center, status=OperationStatus.ON_HOLD)
    db_session.add(
        WorkOrderBlocker(
            company_id=test_part.company_id,
            work_order_id=blocked.id,
            title="Waiting on plate",
            status=WorkOrderBlockerStatus.OPEN.value,
            category="material_missing",
            severity="high",
        )
    )
    soon = _wo(
        db_session,
        test_part,
        "SOON-1",
        status=WorkOrderStatus.RELEASED,
        due_date=today + timedelta(days=2),
        customer_name="SoonCo",
        released_at=datetime.utcnow(),
    )
    _op(db_session, soon, 10, "Form", center)
    db_session.commit()

    body = client.get(URL, headers=admin_headers, params={"stale_age": "all"}).json()
    risks = [row for row in body["late_risk"] if row["work_order_number"] in {"LATE-1", "HOLD-1", "SOON-1"}]
    assert [row["work_order_number"] for row in risks] == ["LATE-1", "HOLD-1", "SOON-1"]
    late = risks[0]
    assert late["risk"] == "overdue"
    assert late["days_late"] >= 3
    assert late["current_operation"] == "Bend"
    assert late["work_center_code"] == "BRK-01"
    hold = risks[1]
    assert hold["risk"] == "blocked"
    assert hold["blocker_title"] == "Waiting on plate"
    assert hold["on_hold"] is True
    assert risks[2]["risk"] == "at_risk"
    assert body["kpis"]["overdue"] >= 1
    assert body["kpis"]["blocked"] >= 1
    assert body["kpis"]["at_risk"] >= 1


def test_bulk_release_reports_per_work_order_failures(client, db_session, admin_headers, test_part, test_work_center):
    ready = _wo(db_session, test_part, "REL-OK", created_at=datetime.utcnow() - timedelta(days=16))
    _op(db_session, ready, 10, "Cut", test_work_center)
    empty = _wo(db_session, test_part, "REL-EMPTY", created_at=datetime.utcnow() - timedelta(days=16))
    released = _wo(
        db_session,
        test_part,
        "REL-ALREADY",
        status=WorkOrderStatus.RELEASED,
        created_at=datetime.utcnow() - timedelta(days=16),
    )
    db_session.commit()

    response = client.post(
        "/api/v1/work-orders/bulk-release",
        headers=admin_headers,
        json={"work_order_ids": [ready.id, empty.id, released.id, 999999]},
    )
    assert response.status_code == 200
    body = response.json()
    by_id = {row["work_order_id"]: row for row in body["results"]}
    assert by_id[ready.id]["status"] == "released"
    assert by_id[empty.id]["status"] == "error"
    assert "operation" in (by_id[empty.id]["detail"] or "").lower()
    assert by_id[released.id]["status"] == "error"
    assert by_id[999999]["status"] == "error"
    assert body["released_count"] == 1
    assert body["error_count"] == 3
    db_session.expire_all()
    saved = db_session.get(WorkOrder, ready.id)
    assert saved.status == WorkOrderStatus.RELEASED


def test_bulk_cancel_and_archive_audit_and_roles(
    client, db_session, admin_headers, supervisor_headers, operator_headers, test_part
):
    cancel_me = _wo(db_session, test_part, "KILL-1", created_at=datetime.utcnow() - timedelta(days=21))
    keep = _wo(
        db_session,
        test_part,
        "KEEP-RELEASED",
        status=WorkOrderStatus.RELEASED,
        created_at=datetime.utcnow() - timedelta(days=21),
    )
    archive_me = _wo(db_session, test_part, "ARCH-1", created_at=datetime.utcnow() - timedelta(days=30))
    db_session.commit()

    refused = client.post(
        "/api/v1/work-orders/bulk-cancel",
        headers=operator_headers,
        json={"work_order_ids": [cancel_me.id]},
    )
    assert refused.status_code == 403

    cancelled = client.post(
        "/api/v1/work-orders/bulk-cancel",
        headers=supervisor_headers,
        json={"work_order_ids": [cancel_me.id, keep.id]},
    )
    assert cancelled.status_code == 200
    by_id = {row["work_order_id"]: row for row in cancelled.json()["results"]}
    assert by_id[cancel_me.id]["status"] == "cancelled"
    assert by_id[keep.id]["status"] == "error"
    db_session.expire_all()
    assert db_session.get(WorkOrder, cancel_me.id).status == WorkOrderStatus.CANCELLED
    assert db_session.get(WorkOrder, keep.id).status == WorkOrderStatus.RELEASED
    audit = (
        db_session.query(AuditLog)
        .filter(AuditLog.resource_type == "work_order", AuditLog.resource_id == cancel_me.id)
        .all()
    )
    assert any(row.action == "STATUS_CHANGE" for row in audit)

    supervisor_archive = client.post(
        "/api/v1/work-orders/bulk-archive",
        headers=supervisor_headers,
        json={"work_order_ids": [archive_me.id]},
    )
    assert supervisor_archive.status_code == 403

    archived = client.post(
        "/api/v1/work-orders/bulk-archive",
        headers=admin_headers,
        json={"work_order_ids": [archive_me.id, keep.id]},
    )
    assert archived.status_code == 200
    archived_by_id = {row["work_order_id"]: row for row in archived.json()["results"]}
    assert archived_by_id[archive_me.id]["status"] == "archived"
    assert archived_by_id[keep.id]["status"] == "error"
    db_session.expire_all()
    archived_row = db_session.get(WorkOrder, archive_me.id)
    assert archived_row.is_deleted is True
    assert archived_row.deleted_at is not None
    delete_audit = (
        db_session.query(AuditLog)
        .filter(AuditLog.resource_type == "work_order", AuditLog.resource_id == archive_me.id)
        .all()
    )
    assert any(row.action == "DELETE" for row in delete_audit)


def test_late_risk_cap_keeps_most_urgent(client, db_session, admin_headers, test_part, monkeypatch):
    monkeypatch.setattr("app.services.flow_cockpit_service.LATE_RISK_CAP", 2)
    today = date.today()
    _wo(
        db_session,
        test_part,
        "CAP-SOON",
        status=WorkOrderStatus.RELEASED,
        due_date=today + timedelta(days=2),
        released_at=datetime.utcnow(),
    )
    _wo(
        db_session,
        test_part,
        "CAP-HOLD",
        status=WorkOrderStatus.ON_HOLD,
        due_date=today + timedelta(days=10),
        released_at=datetime.utcnow(),
    )
    _wo(
        db_session,
        test_part,
        "CAP-LATE",
        status=WorkOrderStatus.IN_PROGRESS,
        due_date=today - timedelta(days=9),
        released_at=datetime.utcnow(),
    )
    db_session.commit()

    body = client.get(URL, headers=admin_headers, params={"stale_age": "all"}).json()
    numbers = [row["work_order_number"] for row in body["late_risk"] if row["work_order_number"].startswith("CAP-")]
    assert numbers == ["CAP-LATE", "CAP-HOLD"]
    assert "CAP-SOON" not in {row["work_order_number"] for row in body["late_risk"]}
    assert body["kpis"]["overdue"] >= 1
    assert body["kpis"]["blocked"] >= 1
    assert body["kpis"]["at_risk"] >= 1


def test_bulk_cancel_reverse_id_order_keeps_request_order_and_audits(client, db_session, supervisor_headers, test_part):
    first = _wo(db_session, test_part, "REV-A", created_at=datetime.utcnow() - timedelta(days=21))
    second = _wo(db_session, test_part, "REV-B", created_at=datetime.utcnow() - timedelta(days=22))
    db_session.commit()
    high, low = (second, first) if second.id > first.id else (first, second)

    response = client.post(
        "/api/v1/work-orders/bulk-cancel",
        headers=supervisor_headers,
        json={"work_order_ids": [high.id, low.id]},
    )
    assert response.status_code == 200
    body = response.json()
    assert [row["work_order_id"] for row in body["results"]] == [high.id, low.id]
    assert body["succeeded_count"] == 2
    db_session.expire_all()
    assert db_session.get(WorkOrder, first.id).status == WorkOrderStatus.CANCELLED
    assert db_session.get(WorkOrder, second.id).status == WorkOrderStatus.CANCELLED
    for work_order_id in (first.id, second.id):
        audit = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "work_order", AuditLog.resource_id == work_order_id)
            .all()
        )
        assert any(row.action == "STATUS_CHANGE" for row in audit)


class _WidenLateRiskIds:
    """Make the id-only late-risk query also return ids that left the live set."""

    def __init__(self, db, extra_ids):
        self._db = db
        self._extra_ids = extra_ids
        self._widened = False

    def query(self, *entities):
        query = self._db.query(*entities)
        if len(entities) == 1 and entities[0] is WorkOrder.id and not self._widened:
            self._widened = True
            original_all = query.all
            extra_ids = self._extra_ids

            def all_with_stale_ids():
                rows = original_all()
                seen = {row[0] for row in rows}
                return rows + [(work_order_id,) for work_order_id in extra_ids if work_order_id not in seen]

            query.all = all_with_stale_ids
        return query

    def __getattr__(self, name):
        return getattr(self._db, name)


def test_late_risk_reload_drops_jobs_that_left_the_live_set(db_session, admin_user, test_part):
    today = date.today()
    live = _wo(
        db_session,
        test_part,
        "RELOAD-LIVE",
        status=WorkOrderStatus.IN_PROGRESS,
        due_date=today - timedelta(days=3),
        released_at=datetime.utcnow(),
    )
    completed = _wo(
        db_session,
        test_part,
        "RELOAD-DONE",
        status=WorkOrderStatus.COMPLETE,
        due_date=today - timedelta(days=3),
        released_at=datetime.utcnow(),
    )
    cancelled = _wo(
        db_session,
        test_part,
        "RELOAD-CXL",
        status=WorkOrderStatus.CANCELLED,
        due_date=today - timedelta(days=3),
        released_at=datetime.utcnow(),
    )
    deleted = _wo(
        db_session,
        test_part,
        "RELOAD-DEL",
        status=WorkOrderStatus.IN_PROGRESS,
        due_date=today - timedelta(days=3),
        released_at=datetime.utcnow(),
    )
    deleted.soft_delete(admin_user.id)
    db_session.commit()

    payload = load_flow_cockpit(
        _WidenLateRiskIds(db_session, [completed.id, cancelled.id, deleted.id]),
        test_part.company_id,
        stale_age="all",
    )
    numbers = {row.work_order_number for row in payload.late_risk}
    assert "RELOAD-LIVE" in numbers
    assert "RELOAD-DONE" not in numbers
    assert "RELOAD-CXL" not in numbers
    assert "RELOAD-DEL" not in numbers
    assert live.id in {row.id for row in payload.late_risk}
