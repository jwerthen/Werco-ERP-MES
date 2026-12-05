"""``POST /shop-floor/time-entries/bulk-approve``: one approval writer, one transaction per item."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.mcp.catalog import EXCLUDED_OPERATIONS
from app.models.audit_log import AuditLog
from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import UserRole
from app.schemas.labor_review import MAX_BULK_APPROVE_ITEMS
from app.services.labor_review_service import LABOR_JUDGMENT_API_TOKEN_DETAIL, OPEN_ENTRY_APPROVAL_DETAIL
from tests.api.test_time_entry_approval_batch11b import (
    COMPANY_A,
    COMPANY_B,
    headers_for,
    make_closed_entry,
    make_op,
    make_part,
    make_user,
    make_wo,
    make_work_center,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

URL = "/api/v1/shop-floor/time-entries/bulk-approve"
API_TOKENS_URL = "/api/v1/api-tokens/"


def _world(db: Session, company_id: int = COMPANY_A):
    operator = make_user(db, role=UserRole.OPERATOR, company_id=company_id)
    wc = make_work_center(db, company_id=company_id)
    wo = make_wo(db, make_part(db, company_id=company_id), company_id=company_id)
    return operator, wo, make_op(db, wo, wc, company_id=company_id)


def _approve_rows(db: Session, entry_id: int) -> int:
    return db.query(AuditLog).filter(AuditLog.action == "TIME_ENTRY_APPROVE", AuditLog.resource_id == entry_id).count()


def test_partial_success_and_one_audit_row_per_approval(client: TestClient, db_session: Session):
    supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
    operator, wo, op = _world(db_session)
    good_one = make_closed_entry(db_session, operator, wo, op)
    good_two = make_closed_entry(db_session, operator, wo, op)
    already = make_closed_entry(db_session, operator, wo, op, approved=True)
    own = make_closed_entry(db_session, supervisor, wo, op)
    stale = make_closed_entry(db_session, operator, wo, op)
    still_open = TimeEntry(
        user_id=operator.id,
        work_order_id=wo.id,
        operation_id=op.id,
        work_center_id=op.work_center_id,
        entry_type=TimeEntryType.RUN,
        clock_in=datetime.utcnow() - timedelta(hours=1),
        company_id=COMPANY_A,
    )
    db_session.add(still_open)
    other_operator, wo_b, op_b = _world(db_session, company_id=COMPANY_B)
    foreign = make_closed_entry(db_session, other_operator, wo_b, op_b, company_id=COMPANY_B)
    db_session.commit()

    items = [
        {"id": good_one.id, "version": good_one.version},
        {"id": own.id, "version": own.version},
        {"id": stale.id, "version": stale.version + 3},
        {"id": still_open.id, "version": still_open.version},
        {"id": foreign.id, "version": foreign.version},
        {"id": already.id, "version": already.version},
        {"id": good_two.id, "version": good_two.version},
    ]
    resp = client.post(URL, json={"items": items}, headers=headers_for(supervisor))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    by_id = {row["id"]: row for row in body["results"]}
    assert [row["id"] for row in body["results"]] == [item["id"] for item in items]
    assert by_id[good_one.id]["outcome"] == "approved" and by_id[good_two.id]["outcome"] == "approved"
    assert by_id[good_one.id]["entry"]["approved_by"] == supervisor.id
    assert by_id[already.id]["outcome"] == "already_approved"
    assert (by_id[own.id]["outcome"], by_id[own.id]["status_code"]) == ("refused", 403)
    assert (by_id[stale.id]["outcome"], by_id[stale.id]["status_code"]) == ("refused", 409)
    assert by_id[still_open.id]["status_code"] == 409
    assert by_id[still_open.id]["detail"] == OPEN_ENTRY_APPROVAL_DETAIL
    assert (by_id[foreign.id]["outcome"], by_id[foreign.id]["status_code"]) == ("refused", 404)
    assert (body["approved"], body["refused"]) == (2, 4)

    db_session.expire_all()
    for entry, approved in ((good_one, True), (good_two, True), (own, False), (stale, False), (still_open, False)):
        row = db_session.get(TimeEntry, entry.id)
        assert (row.approved is not None) is approved
        assert _approve_rows(db_session, entry.id) == (1 if approved else 0)
    assert db_session.get(TimeEntry, good_one.id).approval_source == "person"
    assert db_session.get(TimeEntry, foreign.id).approved is None


def test_size_and_duplicates_are_422(client: TestClient, db_session: Session):
    supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
    db_session.commit()
    headers = headers_for(supervisor)
    assert client.post(URL, json={"items": []}, headers=headers).status_code == 422
    too_many = [{"id": n, "version": 1} for n in range(1, MAX_BULK_APPROVE_ITEMS + 2)]
    assert client.post(URL, json={"items": too_many}, headers=headers).status_code == 422
    duplicate = [{"id": 5, "version": 1}, {"id": 5, "version": 1}]
    assert client.post(URL, json={"items": duplicate}, headers=headers).status_code == 422


def test_operator_api_token_and_kiosk_are_refused(client: TestClient, db_session: Session):
    supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
    operator, wo, op = _world(db_session)
    entry = make_closed_entry(db_session, operator, wo, op)
    db_session.commit()
    body = {"items": [{"id": entry.id, "version": entry.version}]}

    assert client.post(URL, json=body, headers=headers_for(operator)).status_code == 403

    admin = make_user(db_session, role=UserRole.ADMIN)
    issued = client.post(API_TOKENS_URL, json={"user_id": supervisor.id, "label": "bulk"}, headers=headers_for(admin))
    assert issued.status_code == 201, issued.text
    token_headers = {"Authorization": f"Bearer {issued.json()['token']}", "X-Requested-With": "XMLHttpRequest"}
    refused = client.post(URL, json=body, headers=token_headers)
    assert refused.status_code == 403 and refused.json()["detail"] == LABOR_JUDGMENT_API_TOKEN_DETAIL

    kiosk = create_access_token(subject=supervisor.id, company_id=COMPANY_A, scope="kiosk")
    assert client.post(URL, json=body, headers={"Authorization": f"Bearer {kiosk}"}).status_code == 403

    db_session.expire_all()
    assert db_session.get(TimeEntry, entry.id).approved is None


def test_bulk_approve_is_not_an_mcp_tool():
    assert ("POST", "/api/v1/shop-floor/time-entries/bulk-approve") in EXCLUDED_OPERATIONS


def test_a_database_error_on_one_item_keeps_the_others_results(client: TestClient, db_session: Session):
    from unittest.mock import patch

    from sqlalchemy.exc import OperationalError

    from app.api.endpoints import shop_floor

    supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
    operator, wo, op = _world(db_session)
    first = make_closed_entry(db_session, operator, wo, op)
    broken = make_closed_entry(db_session, operator, wo, op)
    last = make_closed_entry(db_session, operator, wo, op)
    db_session.commit()
    real = shop_floor._set_time_entry_approval

    def fail_on_broken(entry_id, **kwargs):
        if entry_id == broken.id:
            raise OperationalError("UPDATE time_entries", {}, Exception("connection reset"))
        return real(entry_id, **kwargs)

    items = [{"id": e.id, "version": e.version} for e in (first, broken, last)]
    with patch.object(shop_floor, "_set_time_entry_approval", fail_on_broken):
        resp = client.post(URL, json={"items": items}, headers=headers_for(supervisor))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    outcomes = {row["id"]: (row["outcome"], row["status_code"]) for row in body["results"]}
    assert outcomes == {first.id: ("approved", 200), broken.id: ("refused", 503), last.id: ("approved", 200)}
    assert body["approved"] == 2 and body["refused"] == 1
    db_session.expire_all()
    assert db_session.get(TimeEntry, broken.id).approved is None
    assert db_session.get(TimeEntry, first.id).approved is not None
