"""A Labor AI learned estimate is derived from actuals, so actual/estimate ratios must skip it.

``prediction_service._get_historical_cycle_times`` and the cycle-time learner exclude
``estimate_source == 'learned'`` operations (spec 6.6), and ``predict_delivery`` applies no
efficiency multiplier to a learned operation.
"""

from datetime import datetime, timedelta

import pytest

from app.models.work_order import OperationStatus, WorkOrderStatus
from app.services.ai_learners import cycle_time
from app.services.prediction_service import PredictionService
from tests.services.labor_ai_helpers import History

pytestmark = [pytest.mark.unit]


def _completed(h, wc, part, *, source, n=5):
    for i in range(n):
        wo = h.work_order(part)
        h.operation(
            wo,
            wc,
            qty=1,
            end=datetime.utcnow() - timedelta(days=1 + i),
            setup_time_hours=0.0,
            run_time_hours=1.0,
            actual_run_hours=3.0,
            actual_setup_hours=0.0,
            estimate_source=source,
        )


def test_historical_cycle_times_skip_learned_estimates(db_session):
    h = History(db_session)
    learned_wc, manual_wc = h.work_center(), h.work_center()
    part = h.part()
    _completed(h, learned_wc, part, source="learned")
    _completed(h, manual_wc, part, source=None)
    db_session.commit()
    times = PredictionService(db_session, 1)._get_historical_cycle_times()
    assert learned_wc.id not in times
    assert times[manual_wc.id]["avg_ratio"] == pytest.approx(3.0)


def test_cycle_time_learner_skips_learned_estimates(db_session, monkeypatch):
    h = History(db_session)
    learned_wc, manual_wc = h.work_center(), h.work_center()
    part = h.part()
    _completed(h, learned_wc, part, source="learned")
    _completed(h, manual_wc, part, source="manual")
    db_session.commit()
    proposed = []
    monkeypatch.setattr(cycle_time, "mint_recommendation", lambda *a, **k: proposed.append(k) or object())
    monkeypatch.setattr(cycle_time, "recommendation_open", lambda *a, **k: False)
    cycle_time.run_cycle_time_learner(db_session, 1)
    targets = {k.get("target_entity_id") for k in proposed}
    assert manual_wc.id in targets and learned_wc.id not in targets


def test_predict_delivery_applies_no_efficiency_to_a_learned_operation(db_session):
    h = History(db_session)
    wc = h.work_center()
    part = h.part()
    _completed(h, wc, part, source=None)  # history says this work center runs 3x its estimates
    wo = h.work_order(part, status=WorkOrderStatus.RELEASED, qty=1)
    learned = h.operation(wo, wc, status=OperationStatus.READY, end=None, run_time_hours=2.0, estimate_source="learned")
    db_session.commit()
    service = PredictionService(db_session, 1)
    learned_hours = {p.operation_id: p.estimated_hours for p in service.predict_delivery(wo.id).operations}
    assert learned_hours[learned.id] == pytest.approx(2.0)
    learned.estimate_source = None
    db_session.commit()
    plain_hours = {p.operation_id: p.estimated_hours for p in service.predict_delivery(wo.id).operations}
    assert plain_hours[learned.id] == pytest.approx(6.0)


def _backfilled_ops(h, wc, part, *, n=5):
    """Five laser-nest operations whose sheets were tapped in after the work (ruling B): each
    carries a near-zero actual and one instant entry booking 4 sheets."""
    user = h.user()
    ops = []
    for i in range(n):
        end = datetime.utcnow() - timedelta(days=1 + i)
        op = h.operation(h.work_order(part), wc, qty=4, end=end, setup_time_hours=0.0, run_time_hours=1.0,
                         actual_run_hours=0.01, actual_setup_hours=0.0, estimate_source=None)  # fmt: skip
        h.nest(op, cnc=f"55{i}")
        h.entry(user, op, end - timedelta(minutes=1), 0.005, produced=4, clock_out_source="operator")
        ops.append(op)
    return ops


def test_backfilled_operations_are_left_out_of_both_ratios(db_session, monkeypatch):
    """Owner ruling B (2026-12-07): an operation recorded after the fact reads as 1% of its
    estimate -- not an efficiency signal. The prediction and the cycle-time learner skip it."""
    h = History(db_session)
    laser = h.work_center("laser")
    part = h.part()
    _backfilled_ops(h, laser, part)
    db_session.commit()
    assert laser.id not in PredictionService(db_session, 1)._get_historical_cycle_times()
    proposed = []
    monkeypatch.setattr(cycle_time, "mint_recommendation", lambda *a, **k: proposed.append(k) or object())
    monkeypatch.setattr(cycle_time, "recommendation_open", lambda *a, **k: False)
    cycle_time.run_cycle_time_learner(db_session, 1)
    assert laser.id not in {k.get("target_entity_id") for k in proposed}
    # Control: the same operations without the instant entries DO feed both (ratio 0.01).
    from app.models.time_entry import TimeEntry

    db_session.query(TimeEntry).filter(TimeEntry.company_id == 1).delete()
    db_session.commit()
    assert PredictionService(db_session, 1)._get_historical_cycle_times()[laser.id]["avg_ratio"] == pytest.approx(0.01)
