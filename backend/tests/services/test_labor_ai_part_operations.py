"""Labor AI on ordinary (non-laser) part operations: resolution, the work-center fallback, and fill.

Owner ruling: learning must cover EVERY operation type, not just laser nests. The laser chain is
exercised in ``test_labor_standards_learner.py``; these tests pin the part chain
(``part_op_wc`` -> ``part_op``), the rule that part keys never shrink toward work-center numbers
for an estimate, the ``duration`` purpose's work-center entry-length fallback, and that an
estimate fill on a weld / saw / assembly operation never overwrites a person's estimate.
"""

from datetime import timedelta

import pytest

from app.models.audit_log import AuditLog
from app.models.work_order import OperationStatus, WorkOrderStatus
from app.services import labor_estimate_fill_service as fill_service
from app.services.labor_ai_types import OperationContext
from app.services.labor_samples import WORK_CENTER_P90_MIN_ENTRIES, operation_context_for
from app.services.labor_standards_service import StandardsIndex, expected_hours, learn_company
from app.services.work_order_state_service import operation_target_quantity
from tests.services.labor_ai_helpers import NOW, History

pytestmark = [pytest.mark.unit]
PAST = NOW - timedelta(days=5)


@pytest.fixture
def h(db_session):
    return History(db_session)


def _history(h, wc, user, part, hours, *, start=PAST, qty=2, number="10"):
    """One completed job per value in ``hours``, a day apart so no two form a batch."""
    for i, hrs in enumerate(hours):
        h.job(wc, user, start - timedelta(days=i), hrs, qty=qty, part=part, number=number)


def _ctx(wc, part, op_key="10"):
    return OperationContext(work_center_id=wc.id, part_id=part.id, operation_key=op_key)


def _open_op(h, wc, part, *, qty=4, number="10", **op_kwargs):
    wo = h.work_order(part, status=WorkOrderStatus.RELEASED, qty=qty)
    return h.operation(wo, wc, number=number, status=OperationStatus.READY, end=None, **op_kwargs)


class TestPartChainResolution:
    def test_exact_part_op_wc_key_wins_at_its_own_work_center(self, db_session, h):
        weld = h.work_center("welding")
        part = h.part()
        _history(h, weld, h.user(), part, (1.0, 1.1, 0.9))
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        ctx = _ctx(weld, part)
        index = StandardsIndex.for_contexts(db_session, 1, [ctx])
        fill = index.resolve(ctx, purpose="fill")
        assert fill.key_kind == "part_op_wc" and fill.hops == 0 and fill.n_jobs == 3
        approve = index.resolve(ctx, purpose="approve")
        assert approve.key_kind == "part_op_wc" and approve.hops == 0
        hours = expected_hours(fill, 2, include_setup=False)
        assert hours == pytest.approx(fill.hours_per_unit * 2)

    def test_unseen_work_center_falls_back_to_the_part_op_key(self, db_session, h):
        """The same part and step run on another cell: the part-level key answers, one hop up."""
        weld_a, weld_b, weld_new = h.work_center("welding"), h.work_center("welding"), h.work_center("welding")
        part = h.part()
        user = h.user()
        _history(h, weld_a, user, part, (1.0, 1.2))
        _history(h, weld_b, user, part, (1.1, 0.9), start=PAST - timedelta(days=10))
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        ctx = _ctx(weld_new, part)
        index = StandardsIndex.for_contexts(db_session, 1, [ctx])
        fill = index.resolve(ctx, purpose="fill")
        assert fill.key_kind == "part_op" and fill.hops == 1 and fill.n_jobs == 4
        assert fill.key_text == f"part={part.id}|op=10"
        # approve accepts a 1-hop key with n >= 3
        approve = index.resolve(ctx, purpose="approve")
        assert approve.key_kind == "part_op" and approve.hops == 1

    def test_a_different_step_of_the_same_part_is_not_borrowed(self, db_session, h):
        weld = h.work_center("welding")
        part = h.part()
        _history(h, weld, h.user(), part, (1.0, 1.1, 0.9), number="10")
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        ctx = _ctx(weld, part, op_key="20")
        index = StandardsIndex.for_contexts(db_session, 1, [ctx])
        assert index.resolve(ctx, purpose="fill") is None
        assert index.resolve(ctx, purpose="veto") is None

    def test_part_keys_never_shrink_toward_work_center_numbers_for_an_estimate(self, db_session, h):
        """A brand-new part at a busy cell gets no estimate from the cell's other parts."""
        saw = h.work_center("saw")
        user = h.user()
        for i in range(WORK_CENTER_P90_MIN_ENTRIES + 2):
            _history(h, saw, user, h.part(), (1.0 + 0.1 * i,), start=PAST - timedelta(days=i))
        new_part = h.part()
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        ctx = _ctx(saw, new_part)
        index = StandardsIndex.for_contexts(db_session, 1, [ctx])
        for purpose in ("fill", "approve", "veto"):
            assert index.resolve(ctx, purpose=purpose) is None, purpose
        # ...but the close-duration check may use the cell's entry lengths (spec 2.7, ``duration``)
        duration = index.resolve(ctx, purpose="duration")
        assert duration is not None and duration.key_kind == "work_center"
        assert duration.key_text == f"wc={saw.id}"
        assert duration.n_entries >= WORK_CENTER_P90_MIN_ENTRIES and duration.entry_hours_p90 is not None
        # an entry-length row never becomes an hours-per-unit estimate
        assert expected_hours(duration, 4, include_setup=False) is None


class TestWorkCenterDurationFallback:
    def test_below_the_entry_floor_there_is_no_fallback(self, db_session, h):
        assembly = h.work_center("assembly")
        user = h.user()
        for i in range(WORK_CENTER_P90_MIN_ENTRIES - 1):
            _history(h, assembly, user, h.part(), (2.0,), start=PAST - timedelta(days=i))
        new_part = h.part()
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        ctx = _ctx(assembly, new_part)
        index = StandardsIndex.for_contexts(db_session, 1, [ctx])
        assert index.resolve(ctx, purpose="duration") is None

    def test_a_part_key_with_two_jobs_beats_the_work_center_row(self, db_session, h):
        assembly = h.work_center("assembly")
        user = h.user()
        for i in range(WORK_CENTER_P90_MIN_ENTRIES):
            _history(h, assembly, user, h.part(), (3.0,), start=PAST - timedelta(days=i))
        part = h.part()
        _history(h, assembly, user, part, (1.0, 1.1), start=PAST - timedelta(days=20))
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        ctx = _ctx(assembly, part)
        duration = StandardsIndex.for_contexts(db_session, 1, [ctx]).resolve(ctx, purpose="duration")
        assert duration.key_kind == "part_op_wc" and duration.n_jobs == 2

    def test_the_work_center_row_is_tenant_scoped(self, db_session, h):
        other = History(db_session, company_id=2)
        their_saw = other.work_center("saw")
        their_user = other.user()
        for i in range(WORK_CENTER_P90_MIN_ENTRIES + 1):
            _history(other, their_saw, their_user, other.part(), (1.0,), start=PAST - timedelta(days=i))
        db_session.commit()
        learn_company(db_session, 2, now=NOW, trigger="test")
        ctx = OperationContext(work_center_id=their_saw.id, part_id=h.part().id, operation_key="10")
        # Company 1 asking about company 2's work-center id sees nothing.
        assert StandardsIndex.for_contexts(db_session, 1, [ctx]).resolve(ctx, purpose="duration") is None


class TestPartOperationFill:
    def _learned(self, db_session, h):
        weld = h.work_center("welding")
        part = h.part()
        _history(h, weld, h.user(), part, (1.0, 1.2, 0.9))
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        return weld, part

    def test_fills_a_blank_weld_estimate_from_the_part_history(self, db_session, h):
        weld, part = self._learned(db_session, h)
        op = _open_op(h, weld, part)
        db_session.commit()
        result = fill_service.fill_operations(db_session, 1, [op], trigger="test", now=NOW)
        db_session.commit()
        assert result.filled == 1
        ctx = operation_context_for(db_session, 1, op)
        assert ctx is not None and not ctx.is_laser and ctx.part_id == part.id and ctx.operation_key == "10"
        resolved = StandardsIndex.for_contexts(db_session, 1, [ctx]).resolve(ctx, purpose="fill")
        assert resolved.key_kind == "part_op_wc"
        units = operation_target_quantity(op, op.work_order)
        assert op.run_time_hours == round(expected_hours(resolved, units, include_setup=False), 4)
        assert op.estimate_source == "learned"
        (row,) = db_session.query(AuditLog).filter(AuditLog.action == "LABOR_AI_ESTIMATE_FILL").all()
        assert row.resource_id == op.id and row.user_id is None

    @pytest.mark.parametrize(
        "person_value",
        [
            {"run_time_hours": 3.0},
            {"setup_time_hours": 0.75},
            {"run_time_per_piece": 0.2},
            {"estimate_source": "manual"},
        ],
    )
    def test_a_person_estimate_is_never_overwritten(self, db_session, h, person_value):
        weld, part = self._learned(db_session, h)
        op = _open_op(h, weld, part, **person_value)
        db_session.commit()
        before = (op.setup_time_hours, op.run_time_hours, op.run_time_per_piece, op.estimate_source)
        result = fill_service.fill_operations(db_session, 1, [op], trigger="test", now=NOW)
        nightly = fill_service.nightly_pass(db_session, 1, now=NOW)
        db_session.refresh(op)
        assert result.filled == 0 and result.skipped_ineligible == 1
        assert nightly.filled == 0 and nightly.refreshed == 0
        assert (op.setup_time_hours, op.run_time_hours, op.run_time_per_piece, op.estimate_source) == before
        assert db_session.query(AuditLog).filter(AuditLog.action.like("LABOR_AI_ESTIMATE_%")).count() == 0

    def test_a_learned_estimate_a_person_edited_is_never_refreshed(self, db_session, h):
        """After the operation PUT flips the source to ``manual``, new history moves nothing."""
        weld, part = self._learned(db_session, h)
        op = _open_op(h, weld, part)
        db_session.commit()
        fill_service.fill_operations(db_session, 1, [op], trigger="test", now=NOW)
        db_session.commit()
        # The state PUT /work-orders/operations/{id} leaves (test_operation_estimate_manual_flip.py).
        op.run_time_hours = 9.0
        op.estimate_source = "manual"
        db_session.commit()
        user = h.user()
        _history(h, weld, user, part, (4.0, 4.2, 3.9, 4.1), start=PAST + timedelta(days=1))
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        result = fill_service.nightly_pass(db_session, 1, now=NOW)
        db_session.refresh(op)
        assert result.refreshed == 0 and op.run_time_hours == 9.0 and op.estimate_source == "manual"
        assert db_session.query(AuditLog).filter(AuditLog.action == "LABOR_AI_ESTIMATE_REFRESH").count() == 0

    @pytest.mark.parametrize("kind", ["welding", "saw", "assembly", "machining"])
    def test_every_operation_kind_is_filled(self, db_session, h, kind):
        wc = h.work_center(kind)
        part = h.part()
        _history(h, wc, h.user(), part, (0.5, 0.6))
        op = _open_op(h, wc, part)
        db_session.commit()
        learn_company(db_session, 1, now=NOW, trigger="test")
        result = fill_service.fill_operations(db_session, 1, [op], trigger="test", now=NOW)
        assert result.filled == 1 and op.estimate_source == "learned" and op.run_time_hours > 0
