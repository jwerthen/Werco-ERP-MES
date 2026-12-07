"""Labor AI never auto-approves its own close, nor any reviewer's own labor (segregation of duties).

``test_labor_ai_sweep.py`` covers a hand-built ``clock_out_source="labor_ai"`` row and a
SUPERVISOR's entry. These pin the full chain -- a close Labor AI itself made in one sweep is
never approved by a later sweep with auto-approve on -- and every reviewer role (ADMIN,
MANAGER, SUPERVISOR, QUALITY, PLATFORM_ADMIN and a superuser), not just one.
"""

from datetime import timedelta

import pytest

from app.models.user import UserRole
from app.services import labor_ai_sweep_service as sweep_service
from app.services.labor_review_service import LABOR_REVIEW_ROLES
from tests.services.test_labor_ai_sweep import h  # noqa: F401  (fixture)
from tests.services.test_labor_ai_sweep import SWEEP_AT, _closed, _decisions, _forgotten, _reload, _settings

pytestmark = [pytest.mark.unit]


def test_a_close_labor_ai_made_is_never_approved_by_a_later_sweep(db_session, h):  # noqa: F811
    _settings(db_session, h, auto_close=True, auto_approve=True)
    entry = _forgotten(h)
    first = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    assert first.closed == 1
    closed = _reload(db_session, entry.id)
    assert closed.clock_out is not None and closed.clock_out_source == "labor_ai" and closed.approved is None
    # Long past any auto-approve delay, with auto-approve on: still waits for a person.
    for days in (2, 5):
        later = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT + timedelta(days=days))
        assert later.approved == 0
    row = _reload(db_session, entry.id)
    assert row.approved is None and row.approved_by is None and row.approval_source is None
    actions = sorted(d.action for d in _decisions(db_session, entry.id) if d.mode == "automatic")
    assert actions == ["close"]


def test_a_plain_operator_entry_alongside_is_still_approved(db_session, h):  # noqa: F811
    """The control: the same sweeps DO approve an ordinary operator-closed entry."""
    _settings(db_session, h, auto_close=True, auto_approve=True)
    own_close = _forgotten(h)
    ordinary = _closed(h)
    sweep_service.run_sweep(db_session, 1, now=SWEEP_AT)
    result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT + timedelta(days=3))
    assert result.approved == 1
    assert _reload(db_session, ordinary.id).approval_source == "labor_ai"
    assert _reload(db_session, own_close.id).approved is None


@pytest.mark.parametrize("role", [*LABOR_REVIEW_ROLES, UserRole.PLATFORM_ADMIN])
def test_no_reviewer_roles_labor_is_auto_approved(db_session, h, role):  # noqa: F811
    _settings(db_session, h, auto_approve=True)
    reviewer = _closed(h, user=h.user(role))
    result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT + timedelta(days=3))
    assert result.approved == 0
    assert _reload(db_session, reviewer.id).approved is None
    assert not [d for d in _decisions(db_session, reviewer.id) if d.action == "approve" and d.status == "applied"], role


def test_a_superuser_operators_labor_is_not_auto_approved(db_session, h):  # noqa: F811
    _settings(db_session, h, auto_approve=True)
    user = h.user(UserRole.OPERATOR)
    user.is_superuser = True
    db_session.commit()
    entry = _closed(h, user=user)
    result = sweep_service.run_sweep(db_session, 1, now=SWEEP_AT + timedelta(days=3))
    assert result.approved == 0 and _reload(db_session, entry.id).approved is None
