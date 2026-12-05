"""``PUT /work-orders/operations/{id}``: a person changing an estimate makes it ``manual`` (Labor AI, 137)."""

import pytest

from app.models.audit_log import AuditLog
from app.models.work_order import WorkOrderOperation

pytestmark = [pytest.mark.api]


def _op(db_session, work_order) -> WorkOrderOperation:
    return db_session.query(WorkOrderOperation).filter(WorkOrderOperation.work_order_id == work_order.id).one()


def _put(client, headers, op, **fields):
    return client.put(
        f"/api/v1/work-orders/operations/{op.id}", headers=headers, json={"version": op.version, **fields}
    )


def _learned(db_session, op):
    op.run_time_hours = 2.5
    op.setup_time_hours = 0.5
    op.estimate_source = "learned"
    op.estimate_basis = "CNC 1234 (3 jobs)"
    db_session.commit()
    db_session.refresh(op)


@pytest.mark.parametrize(
    "field,value", [("run_time_hours", 3.0), ("setup_time_hours", 1.0), ("run_time_per_piece", 0.2)]
)
def test_a_changed_estimate_flips_to_manual_and_is_audited(
    client, db_session, admin_headers, test_work_order, field, value
):
    op = _op(db_session, test_work_order)
    _learned(db_session, op)
    resp = _put(client, admin_headers, op, **{field: value})
    assert resp.status_code == 200, resp.text
    assert resp.json()["estimate_source"] == "manual"
    db_session.expire_all()
    assert db_session.get(WorkOrderOperation, op.id).estimate_source == "manual"
    row = (
        db_session.query(AuditLog)
        .filter(AuditLog.resource_type == "work_order_operation", AuditLog.resource_id == op.id)
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert row.old_values["estimate_source"] == "learned" and row.new_values["estimate_source"] == "manual"


def test_unchanged_values_do_not_flip(client, db_session, admin_headers, test_work_order):
    op = _op(db_session, test_work_order)
    _learned(db_session, op)
    resp = _put(client, admin_headers, op, run_time_hours=2.5, setup_time_hours=0.5, name="Renamed step")
    assert resp.status_code == 200, resp.text
    assert resp.json()["estimate_source"] == "learned"
    assert resp.json()["estimate_basis"] == "CNC 1234 (3 jobs)"


def test_a_never_learned_estimate_also_becomes_manual(client, db_session, admin_headers, test_work_order):
    op = _op(db_session, test_work_order)
    resp = _put(client, admin_headers, op, run_time_hours=4.0)
    assert resp.status_code == 200, resp.text
    assert resp.json()["estimate_source"] == "manual"


def test_estimate_source_is_not_a_request_field(client, db_session, admin_headers, test_work_order):
    op = _op(db_session, test_work_order)
    resp = _put(client, admin_headers, op, estimate_source="learned", estimate_basis="forged")
    db_session.expire_all()
    stored = db_session.get(WorkOrderOperation, op.id)
    assert resp.status_code in (200, 422)
    assert stored.estimate_source is None and stored.estimate_basis is None
