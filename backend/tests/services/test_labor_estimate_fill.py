"""Labor AI estimate fill / refresh, and the two route hooks (laser package import, manual nest)."""

import io
import zipfile
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.labor_ai import LaborAiSettings
from app.models.laser_nest import LaserNest
from app.models.time_entry import TimeEntryType
from app.models.user import UserRole
from app.models.work_order import OperationStatus, WorkOrderOperation, WorkOrderStatus
from app.services import labor_estimate_fill_service as fill_service
from app.services.audit_service import AuditWriteError
from app.services.labor_ai_audit import LaborAiAudit
from app.services.labor_samples import operation_context_for
from app.services.labor_standards_service import StandardsIndex, expected_hours, learn_company
from app.services.work_order_state_service import operation_target_quantity
from tests.services.labor_ai_helpers import NOW, History

pytestmark = [pytest.mark.unit]
PAST = NOW - timedelta(days=5)
FILL = "LABOR_AI_ESTIMATE_FILL"
REFRESH = "LABOR_AI_ESTIMATE_REFRESH"


@pytest.fixture
def h(db_session):
    return History(db_session)


def _learn_program(h, db, laser, user, cnc="1234", hours=(1.0, 1.2, 0.9), qty=2, setup=None):
    for i, hrs in enumerate(hours):
        op = h.job(laser, user, PAST - timedelta(days=i), hrs, qty=qty, nest={"cnc": cnc})
        if setup is not None:
            h.entry(user, op, PAST - timedelta(days=i, hours=1), setup, entry_type=TimeEntryType.SETUP)
    db.commit()
    learn_company(db, 1, now=NOW, trigger="test")


def _open_nest_op(h, laser, *, cnc="1234", runs=4, status=WorkOrderStatus.RELEASED, nest=None, **op_kwargs):
    wo = h.work_order(status=status, qty=runs)
    op = h.operation(wo, laser, status=OperationStatus.READY, end=None, **op_kwargs)
    h.nest(op, cnc=cnc, planned_runs=runs, **(nest or {}))
    return op


def _fill_rows(db, action=FILL):
    return db.query(AuditLog).filter(AuditLog.action == action).order_by(AuditLog.id).all()


class TestFill:
    def test_fills_a_blank_laser_estimate_with_size_scaling(self, db_session, h):
        laser = h.work_center("laser")
        user = h.user()
        _learn_program(h, db_session, laser, user)
        op = _open_nest_op(h, laser)
        db_session.commit()
        result = fill_service.fill_operations(db_session, 1, [op], trigger="test", now=NOW)
        db_session.commit()
        assert result.filled == 1
        ctx = operation_context_for(db_session, 1, op)
        resolved = StandardsIndex.for_contexts(db_session, 1, [ctx]).resolve(ctx, purpose="fill")
        units = operation_target_quantity(op, op.work_order)
        assert op.run_time_hours == round(expected_hours(resolved, units, include_setup=False), 4)
        assert op.setup_time_hours == 0.0  # no setup history
        assert op.run_time_per_piece == 0.0
        assert op.estimate_source == "learned" and op.estimate_filled_at == NOW
        assert op.estimate_basis == f"{resolved.label} ({resolved.n_jobs} jobs)"
        (row,) = _fill_rows(db_session)
        assert row.user_id is None and row.resource_id == op.id
        assert row.extra_data["actor"] == "labor_ai"
        assert row.extra_data["routing_change_exception"] == "labor_ai_estimate_fill"
        assert row.extra_data["change_reason"] == fill_service.FILL_REASON
        assert row.extra_data["standard_key"] == resolved.key_text

    def test_setup_needs_two_setup_jobs(self, db_session, h):
        laser = h.work_center("laser")
        user = h.user()
        _learn_program(h, db_session, laser, user, setup=0.5)
        op = _open_nest_op(h, laser)
        db_session.commit()
        fill_service.fill_operations(db_session, 1, [op], trigger="test", now=NOW)
        assert op.setup_time_hours == pytest.approx(0.5)

    def test_eligibility(self, db_session, h):
        laser = h.work_center("laser")
        user = h.user()
        _learn_program(h, db_session, laser, user)
        typed = _open_nest_op(h, laser, run_time_hours=3.0)  # a person's value: never touched
        piece = _open_nest_op(h, laser, run_time_per_piece=0.1)
        marked = _open_nest_op(h, laser, estimate_source="manual")
        done_wo = _open_nest_op(h, laser, status=WorkOrderStatus.COMPLETE)
        # A new program on an unseen sheet: no program key, no sheet key, and the laser_wc key
        # (3 jobs) is below its fill gate (5).
        unknown = _open_nest_op(h, laser, cnc="NO-HISTORY", nest={"material": "AL 5052", "thickness": "0.5"})
        db_session.commit()
        result = fill_service.fill_operations(
            db_session, 1, [typed, piece, marked, done_wo, unknown], trigger="test", now=NOW
        )
        assert result.filled == 0 and result.skipped_ineligible == 4 and result.skipped_no_standard == 1
        assert typed.run_time_hours == 3.0 and _fill_rows(db_session) == []

    def test_disabled_settings_write_nothing(self, db_session, h):
        laser = h.work_center("laser")
        _learn_program(h, db_session, laser, h.user())
        op = _open_nest_op(h, laser)
        db_session.add(LaborAiSettings(company_id=1, version=1, fill_estimates=False, updated_at=NOW))
        db_session.commit()
        assert fill_service.fill_operations(db_session, 1, [op], trigger="test").disabled
        assert op.estimate_source is None

    def test_stale_and_audit_failures_are_counted_separately(self, db_session, h, monkeypatch):
        laser = h.work_center("laser")
        _learn_program(h, db_session, laser, h.user())
        stale = _open_nest_op(h, laser)
        audit_fail = _open_nest_op(h, laser)
        db_session.commit()
        # A person saved the first operation concurrently: its version moved underneath us.
        db_session.execute(
            text("UPDATE work_order_operations SET version = version + 1 WHERE id = :id"), {"id": stale.id}
        )
        real = LaborAiAudit.log_update

        def failing(self, *args, **kwargs):
            if kwargs.get("resource_id") == audit_fail.id:
                raise AuditWriteError("boom")
            return real(self, *args, **kwargs)

        monkeypatch.setattr(LaborAiAudit, "log_update", failing)
        result = fill_service.fill_operations(db_session, 1, [stale, audit_fail], trigger="test", now=NOW)
        assert (result.filled, result.skipped_stale, result.skipped_audit) == (0, 1, 1)
        db_session.commit()
        db_session.expire_all()
        for op_id in (stale.id, audit_fail.id):
            row = db_session.get(WorkOrderOperation, op_id)
            assert row.estimate_source is None and not row.run_time_hours
        assert _fill_rows(db_session) == []

    def test_tenant_isolation(self, db_session, h):
        other = History(db_session, company_id=2)
        laser2 = other.work_center("laser")
        _learn_program(other, db_session, laser2, other.user())
        learn_company(db_session, 2, now=NOW, trigger="test")
        laser = h.work_center("laser")
        mine = _open_nest_op(h, laser)
        theirs = _open_nest_op(other, laser2)
        db_session.commit()
        result = fill_service.fill_operations(db_session, 1, [mine, theirs], trigger="test", now=NOW)
        # Company 2's history never fills company 1's operation; company 2's operation is out of scope.
        assert result.filled == 0 and mine.estimate_source is None and theirs.estimate_source is None


class TestRefresh:
    def _filled(self, db_session, h):
        laser = h.work_center("laser")
        user = h.user()
        _learn_program(h, db_session, laser, user)
        op = _open_nest_op(h, laser)
        db_session.commit()
        fill_service.fill_operations(db_session, 1, [op], trigger="test", now=NOW)
        db_session.commit()
        return laser, user, op

    def test_refresh_only_when_moved_more_than_ten_percent(self, db_session, h):
        laser, user, op = self._filled(db_session, h)
        before = op.run_time_hours
        result = fill_service.nightly_pass(db_session, 1, now=NOW)
        assert result.refreshed == 0 and op.run_time_hours == before
        for i in range(6):  # much slower history arrives
            h.job(laser, user, PAST + timedelta(days=1, hours=i * 3), 3.0, qty=2, nest={"cnc": "1234"})
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        result = fill_service.nightly_pass(db_session, 1, now=NOW)
        db_session.refresh(op)
        assert result.refreshed == 1 and op.run_time_hours > before * 1.1
        assert len(_fill_rows(db_session, REFRESH)) == 1

    def test_never_zeroes_and_skips_worked_or_manual(self, db_session, h):
        laser, user, op = self._filled(db_session, h)
        before = op.run_time_hours
        db_session.query(type(op)).filter_by(id=op.id).one()
        from app.models.labor_ai import LaborTimeStandard

        db_session.query(LaborTimeStandard).delete()  # the standard vanished
        db_session.commit()
        result = fill_service.nightly_pass(db_session, 1, now=NOW)
        db_session.refresh(op)
        assert result.refreshed == 0 and op.run_time_hours == before and op.estimate_source == "learned"
        learn_company(db_session, 1, now=NOW, trigger="test")
        h.entry(user, op, NOW - timedelta(hours=1), None)  # work has started: frozen
        db_session.commit()
        assert (
            fill_service.refresh_operations(
                db_session, 1, [op], standards=StandardsIndex.load_all(db_session, 1), now=NOW
            ).skipped_ineligible
            == 1
        )


# ---------------------------------------------------------------------------------------------
# Route hooks
# ---------------------------------------------------------------------------------------------
def _headers(user):
    token = create_access_token(subject=user.id, company_id=user.company_id)
    return {"Authorization": f"Bearer {token}", "X-Requested-With": "XMLHttpRequest"}


def _zip(*names):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name in names:
            zf.writestr(name, "M30")
    return buf.getvalue()


def _import(client, user, wc):
    return client.post(
        "/api/v1/work-orders/laser-nest-packages/standalone/import",
        headers=_headers(user),
        data={"work_center_id": str(wc.id), "release": "true"},
        files={"file": ("nests.zip", io.BytesIO(_zip("NEST-A_QTY3.nc", "NEST-B_QTY2.nc")), "application/zip")},
    )


@pytest.fixture
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))


class TestRouteHooks:
    def _history_like(self, db_session, h, laser, user, nests):
        """Three past runs of each imported nest (same CNC file), hours apart so none is a batch."""
        for n_index, nest in enumerate(nests):
            for i in range(3):
                h.job(
                    laser,
                    user,
                    PAST - timedelta(days=i, hours=3 * n_index),
                    1.0,
                    qty=2,
                    nest={
                        "cnc": nest.cnc_number,
                        "file_name": nest.cnc_file_name,
                        "material": nest.material,
                        "thickness": nest.thickness,
                        "sheet": nest.sheet_size,
                    },
                )
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")

    def test_import_fills_after_the_create_rows_and_is_inert_without_standards(self, client, db_session, h, upload_dir):
        laser = h.work_center("laser")
        admin = h.user(UserRole.ADMIN)
        db_session.commit()
        first = _import(client, admin, laser)
        assert first.status_code == 200, first.text
        nests = db_session.query(LaserNest).filter(LaserNest.company_id == 1).all()
        assert nests and all(n.operation.estimate_source is None for n in nests)
        assert _fill_rows(db_session) == []  # no standards: byte-identical, no audit row

        self._history_like(db_session, h, laser, h.user(), nests)
        second = _import(client, admin, laser)
        assert second.status_code == 200, second.text
        db_session.expire_all()
        new_wo_id = second.json()["child_work_order"]["id"]
        new_nests = (
            db_session.query(LaserNest)
            .join(WorkOrderOperation, WorkOrderOperation.id == LaserNest.work_order_operation_id)
            .filter(WorkOrderOperation.work_order_id == new_wo_id)
            .all()
        )
        new_ops = [db_session.get(WorkOrderOperation, n.work_order_operation_id) for n in new_nests]
        assert new_ops and all(op.estimate_source == "learned" for op in new_ops)
        fills = _fill_rows(db_session)
        creates = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "laser_nest", AuditLog.resource_id.in_([n.id for n in new_nests]))
            .all()
        )
        assert len(creates) == len(new_nests)
        assert len(fills) == len(new_ops)
        assert min(r.id for r in fills) > max(r.id for r in creates)
        assert all(r.extra_data["trigger"] == "laser_import" for r in fills)
        assert all(r.extra_data["triggered_by_user_id"] == admin.id for r in fills)

    def test_a_db_error_in_the_hook_leaves_the_import_committed(self, client, db_session, h, upload_dir, monkeypatch):
        laser = h.work_center("laser")
        admin = h.user(UserRole.ADMIN)
        db_session.commit()

        def broken(*args, **kwargs):
            raise OperationalError("SELECT 1", {}, Exception("standards table unavailable"))

        monkeypatch.setattr(StandardsIndex, "for_contexts", classmethod(broken))
        resp = _import(client, admin, laser)
        assert resp.status_code == 200, resp.text
        db_session.expire_all()
        assert db_session.query(LaserNest).filter(LaserNest.company_id == 1).count() == 2

    def test_manual_nest_is_filled_after_its_audit_rows(self, client, db_session, h, upload_dir):
        laser = h.work_center("laser")
        admin = h.user(UserRole.ADMIN)
        user = h.user()
        for i in range(3):
            h.job(
                laser,
                user,
                PAST - timedelta(days=i),
                1.0,
                qty=2,
                nest={"cnc": "M77", "material": "A36", "thickness": None, "sheet": None},
            )
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        seed = _import(client, admin, laser)
        assert seed.status_code == 200, seed.text
        wo_id = seed.json()["child_work_order"]["id"]
        resp = client.post(
            f"/api/v1/work-orders/{wo_id}/laser-nests/manual",
            headers=_headers(admin),
            json={"cnc_number": "M77", "planned_runs": 2, "material": "A36", "work_center_id": laser.id},
        )
        assert resp.status_code == 201, resp.text
        db_session.expire_all()
        nest = db_session.query(LaserNest).filter(LaserNest.id == resp.json()["id"]).one()
        op = db_session.get(WorkOrderOperation, nest.work_order_operation_id)
        assert op.estimate_source == "learned" and op.run_time_hours > 0
        (fill_row,) = [r for r in _fill_rows(db_session) if r.resource_id == op.id]
        route_rows = (
            db_session.query(AuditLog)
            .filter(AuditLog.id < fill_row.id, AuditLog.resource_type.in_(["laser_nest", "work_order"]))
            .all()
        )
        assert any(r.resource_type == "laser_nest" and r.resource_id == nest.id for r in route_rows)
        assert fill_row.extra_data["trigger"] == "manual_nest"


class TestNeverRunNest:
    """Owner ruling A (2026-12-07): a nest that has never run may be ESTIMATED from its sheet size
    at that laser (scheduling only, never judging), labelled honestly, never from the whole laser."""

    def _sheet_history(self, h, db, laser):
        user = h.user()
        for i, cnc in enumerate(("8101", "8102", "8103")):
            h.job(laser, user, PAST - timedelta(days=i), 1.0, qty=2, nest={"cnc": cnc})
        db.commit()
        learn_company(db, 1, now=NOW, trigger="test")

    def test_fill_uses_the_sheet_row_with_an_honest_label(self, db_session, h):
        laser = h.work_center("laser", name="Laser North")
        self._sheet_history(h, db_session, laser)
        op = _open_nest_op(h, laser, cnc="8199", runs=4)
        db_session.commit()
        result = fill_service.fill_operations(db_session, 1, [op], trigger="test", now=NOW)
        db_session.commit()
        assert result.filled == 1
        assert op.estimate_basis == (
            "Estimated from 304 SS · 0.25 · 144 x 60 on Laser North (3 jobs) — this nest has not run yet"
        )
        assert op.run_time_hours == pytest.approx(0.5 * operation_target_quantity(op, op.work_order), rel=0.01)
        (row,) = _fill_rows(db_session)
        assert row.extra_data["standard_kind"] == "laser_sheet_wc"

    def test_fill_never_uses_the_whole_laser_row(self, db_session, h):
        laser = h.work_center("laser")
        user = h.user()
        for i in range(6):  # six jobs: the laser_wc row clears its old fill gate (5)
            h.job(laser, user, PAST - timedelta(days=i), 1.0, nest={"cnc": f"82{i}"})
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        op = _open_nest_op(h, laser, cnc="8299", nest={"material": "A36", "thickness": "0.5"})
        db_session.commit()
        result = fill_service.fill_operations(db_session, 1, [op], trigger="test", now=NOW)
        assert result.filled == 0 and result.skipped_no_standard == 1
        assert op.estimate_source is None

    def test_refresh_moves_the_estimate_to_the_nest_once_it_has_run(self, db_session, h):
        laser = h.work_center("laser", name="Laser South")
        self._sheet_history(h, db_session, laser)
        op = _open_nest_op(h, laser, cnc="8199", runs=4)
        db_session.commit()
        fill_service.fill_operations(db_session, 1, [op], trigger="test", now=NOW)
        db_session.commit()
        assert op.estimate_basis.startswith("Estimated from")
        # The nest itself now runs twice, at the same pace as its sheet: the numbers barely move,
        # but the basis does -- refresh moves it onto the nest's own history.
        user = h.user()
        for i in range(2):
            h.job(laser, user, PAST - timedelta(days=4 + i), 1.0, qty=2, nest={"cnc": "8199"})
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        index = StandardsIndex.load_all(db_session, 1)
        result = fill_service.refresh_operations(db_session, 1, [op], standards=index, now=NOW)
        db_session.commit()
        assert result.refreshed == 1
        assert op.estimate_basis == "CNC 8199 · 304 SS · 0.25 · 144 x 60 on Laser South (2 jobs)"
        # A second pass with nothing new writes nothing.
        again = fill_service.refresh_operations(db_session, 1, [op], standards=index, now=NOW)
        assert again.refreshed == 0

    def test_a_nest_with_too_little_consistent_history_is_labelled_so(self, db_session, h):
        """Review fix: the sheet-row label "this nest has not run yet" is false for a nest whose own
        key exists but fails the fill gate (inconsistent with n < 4); it says so instead."""
        laser = h.work_center("laser", name="Laser East")
        self._sheet_history(h, db_session, laser)
        h.job(laser, h.user(), PAST - timedelta(days=5), 1.0, qty=2, nest={"cnc": "8199"})
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        op = _open_nest_op(h, laser, cnc="8199", runs=4)
        db_session.commit()
        index = StandardsIndex.load_all(db_session, 1)
        ctx = operation_context_for(db_session, 1, op)
        assert fill_service._nest_has_history(index, ctx)
        sheet = next(r for r in index.chain(ctx) if r.key_kind == "laser_sheet_wc")
        assert fill_service._basis(sheet, ctx, nest_has_history=True).endswith(
            "— too little consistent history on this nest"
        )
        assert fill_service._basis(sheet, ctx).endswith("— this nest has not run yet")
        never = _open_nest_op(h, laser, cnc="8188", runs=4)
        db_session.commit()
        assert not fill_service._nest_has_history(index, operation_context_for(db_session, 1, never))
