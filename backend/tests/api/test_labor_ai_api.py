"""The ``/labor-ai`` routes: settings CAS + required audit, the role matrix, Run now under the lease,
and the pure reads (preview / summary / standards). Invented names only (the repo is public)."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_LABOR_AI_SETTINGS
from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.labor_ai import LaborAiDecision, LaborAiSettings, LaborTimeStandard
from app.models.notification import Notification
from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import UserRole
from app.services.audit_service import AuditService, AuditWriteError
from app.services.labor_ai_settings_service import LABOR_AI_SETTINGS_AUDIT_DETAIL, LABOR_AI_SETTINGS_STALE_DETAIL
from app.services.labor_ai_state_service import LABOR_AI_BUSY_DETAIL, acquire_lease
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

BASE = "/api/v1/labor-ai"
API_TOKENS_URL = "/api/v1/api-tokens/"


def _api_token_headers(client: TestClient, db: Session, user) -> dict:
    admin = make_user(db, role=UserRole.ADMIN, company_id=user.company_id)
    issued = client.post(
        API_TOKENS_URL, json={"user_id": user.id, "label": "labor ai probe"}, headers=headers_for(admin)
    )
    assert issued.status_code == 201, issued.text
    return {"Authorization": f"Bearer {issued.json()['token']}", "X-Requested-With": "XMLHttpRequest"}


def _put(client, admin, **body):
    return client.put(f"{BASE}/settings", json=body, headers=headers_for(admin))


def _settings_audit_rows(db, company_id=COMPANY_A):
    return (
        db.query(AuditLog)
        .filter(AuditLog.company_id == company_id, AuditLog.action == "LABOR_AI_SETTINGS_UPDATE")
        .count()
    )


def _world(db, company_id=COMPANY_A):
    operator = make_user(db, role=UserRole.OPERATOR, company_id=company_id)
    wc = make_work_center(db, company_id=company_id)
    wo = make_wo(db, make_part(db, company_id=company_id), company_id=company_id)
    op = make_op(db, wo, wc, company_id=company_id)
    return operator, wc, wo, op


# --------------------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------------------
def test_settings_read_defaults_then_create_and_cas(client: TestClient, db_session: Session):
    admin = make_user(db_session, role=UserRole.ADMIN)
    first = client.get(f"{BASE}/settings", headers=headers_for(admin))
    assert first.status_code == 200, first.text
    assert first.json()["version"] == 0 and first.json()["state"]["last_sweep_at"] is None

    created = _put(client, admin, version=0, auto_approve=True)
    assert created.status_code == 200, created.text
    assert created.json()["version"] == 1 and created.json()["auto_approve"] is True
    assert _settings_audit_rows(db_session) == 1

    again = _put(client, admin, version=0, auto_approve=False)  # a lost create race
    assert again.status_code == 409 and again.json()["detail"] == LABOR_AI_SETTINGS_STALE_DETAIL
    stale = _put(client, admin, version=7, auto_approve=False)
    assert stale.status_code == 409 and stale.json()["detail"] == LABOR_AI_SETTINGS_STALE_DETAIL
    assert _settings_audit_rows(db_session) == 1


def test_turning_auto_close_on_stamps_when(client: TestClient, db_session: Session):
    admin = make_user(db_session, role=UserRole.ADMIN)
    before = datetime.utcnow() - timedelta(seconds=1)
    body = _put(client, admin, version=0, auto_close=True).json()
    assert body["auto_close_enabled_at"] is not None
    db_session.expire_all()
    row = db_session.query(LaborAiSettings).filter(LaborAiSettings.company_id == COMPANY_A).one()
    assert row.auto_close_enabled_at >= before
    off = _put(client, admin, version=1, auto_close=False).json()
    assert off["auto_close_enabled_at"] is None


def test_turning_enabled_back_on_restamps_the_auto_close_guard(client: TestClient, db_session: Session):
    """A master-switch off/on cycle must not let the first sweep close the off period's backlog."""
    admin = make_user(db_session, role=UserRole.ADMIN)
    first = _put(client, admin, version=0, auto_close=True).json()
    stamped = first["auto_close_enabled_at"]
    assert stamped is not None
    paused = _put(client, admin, version=1, enabled=False).json()
    assert paused["auto_close_enabled_at"] == stamped  # auto_close still on; nothing to re-anchor yet
    db_session.expire_all()
    row = db_session.query(LaborAiSettings).filter(LaborAiSettings.company_id == COMPANY_A).one()
    row.auto_close_enabled_at = datetime.utcnow() - timedelta(days=7)  # simulate a week off
    db_session.commit()
    before = datetime.utcnow() - timedelta(seconds=1)
    resumed = _put(client, admin, version=2, enabled=True).json()
    assert resumed["auto_close"] is True
    db_session.expire_all()
    row = db_session.query(LaborAiSettings).filter(LaborAiSettings.company_id == COMPANY_A).one()
    assert row.auto_close_enabled_at >= before


@pytest.mark.parametrize(
    "body",
    [
        {"auto_close_grace_minutes": 30},
        {"still_working_hold_minutes": 1000},
        {"auto_approve_after_hours": -1},
        {"unknown_field": True},
    ],
)
def test_settings_out_of_range_is_422(client: TestClient, db_session: Session, body):
    admin = make_user(db_session, role=UserRole.ADMIN)
    assert _put(client, admin, version=0, **body).status_code == 422
    assert _settings_audit_rows(db_session) == 0


def test_settings_refuse_another_companys_work_center(client: TestClient, db_session: Session):
    admin = make_user(db_session, role=UserRole.ADMIN)
    foreign = make_work_center(db_session, company_id=COMPANY_B)
    resp = _put(client, admin, version=0, single_job_work_center_ids=[foreign.id])
    assert resp.status_code == 422, resp.text
    assert db_session.query(LaborAiSettings).filter(LaborAiSettings.company_id == COMPANY_A).count() == 0


def test_single_job_default_is_none_and_an_explicit_list_is_kept(client: TestClient, db_session: Session):
    """Owner ruling 2026-12-07: no work center is single-job unless an Admin lists it -- not even a laser."""
    admin = make_user(db_session, role=UserRole.ADMIN)
    laser = make_work_center(db_session)
    laser.work_center_type = "laser"
    db_session.commit()
    default = client.get(f"{BASE}/settings", headers=headers_for(admin)).json()
    assert default["single_job_work_center_ids"] is None and default["effective_single_job_work_centers"] == []
    listed = _put(client, admin, version=0, single_job_work_center_ids=[laser.id])
    assert listed.status_code == 200, listed.text
    assert listed.json()["effective_single_job_work_centers"] == [{"id": laser.id, "name": laser.name}]
    cleared = _put(client, admin, version=1, single_job_work_center_ids=None)
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["effective_single_job_work_centers"] == []


def test_settings_audit_failure_is_503_and_saves_nothing(client: TestClient, db_session: Session):
    admin = make_user(db_session, role=UserRole.ADMIN)
    with patch.object(AuditService, "log_update", side_effect=AuditWriteError("chain down")):
        resp = _put(client, admin, version=0, auto_approve=True)
    assert resp.status_code == 503 and resp.json()["detail"] == LABOR_AI_SETTINGS_AUDIT_DETAIL
    db_session.expire_all()
    assert db_session.query(LaborAiSettings).filter(LaborAiSettings.company_id == COMPANY_A).count() == 0


# --------------------------------------------------------------------------------------
# Roles and credentials
# --------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "role, can_read, can_preview, can_write",
    [
        (UserRole.ADMIN, True, True, True),
        (UserRole.MANAGER, True, True, False),
        (UserRole.SUPERVISOR, True, False, False),
        (UserRole.QUALITY, True, False, False),
        (UserRole.OPERATOR, False, False, False),
        (UserRole.VIEWER, False, False, False),
    ],
)
def test_role_matrix(client: TestClient, db_session: Session, role, can_read, can_preview, can_write):
    user = make_user(db_session, role=role)
    headers = headers_for(user)
    for path in ("/settings", "/summary", "/standards"):
        assert (client.get(f"{BASE}{path}", headers=headers).status_code == 200) is can_read, path
    assert (client.get(f"{BASE}/preview", headers=headers).status_code == 200) is can_preview
    put = client.put(f"{BASE}/settings", json={"version": 0}, headers=headers)
    assert (put.status_code == 200) is can_write
    if not can_write:
        assert put.status_code == 403
        assert client.post(f"{BASE}/run", headers=headers).status_code == 403


@pytest.mark.parametrize("verb", ["put", "run"])
def test_api_token_is_refused_on_put_and_run(client: TestClient, db_session: Session, verb):
    admin = make_user(db_session, role=UserRole.ADMIN)
    headers = _api_token_headers(client, db_session, admin)
    if verb == "put":
        resp = client.put(f"{BASE}/settings", json={"version": 0, "auto_close": True}, headers=headers)
    else:
        resp = client.post(f"{BASE}/run", headers=headers)
    assert resp.status_code == 403 and resp.json()["detail"] == API_TOKEN_LABOR_AI_SETTINGS
    assert db_session.query(LaborAiSettings).count() == 0


def test_kiosk_cannot_reach_labor_ai(client: TestClient, db_session: Session):
    admin = make_user(db_session, role=UserRole.ADMIN)
    kiosk = {"Authorization": f"Bearer {create_access_token(subject=admin.id, company_id=COMPANY_A, scope='kiosk')}"}
    assert client.get(f"{BASE}/settings", headers=kiosk).status_code == 403
    assert client.put(f"{BASE}/settings", json={"version": 0}, headers=kiosk).status_code == 403
    assert client.post(f"{BASE}/run", headers=kiosk).status_code == 403


# --------------------------------------------------------------------------------------
# Run now
# --------------------------------------------------------------------------------------
def test_run_now_sweeps_under_the_lease_and_dispatches_nothing(client: TestClient, db_session: Session):
    admin = make_user(db_session, role=UserRole.ADMIN)
    operator, _wc, wo, op = _world(db_session)
    db_session.add(
        TimeEntry(
            user_id=operator.id,
            work_order_id=wo.id,
            operation_id=op.id,
            work_center_id=op.work_center_id,
            entry_type=TimeEntryType.RUN,
            clock_in=datetime.utcnow() - timedelta(hours=30),
            company_id=COMPANY_A,
        )
    )
    db_session.commit()
    notifications = db_session.query(Notification).count()
    resp = client.post(f"{BASE}/run", headers=headers_for(admin))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["disabled"] is False and body["sweep"] is not None and body["learned"] is not None
    assert db_session.query(Notification).count() == notifications
    run_rows = db_session.query(AuditLog).filter(AuditLog.action == "labor_ai_run_now").all()
    assert len(run_rows) == 1 and run_rows[0].user_id == admin.id
    db_session.expire_all()
    # The lease is released after the run.
    assert acquire_lease(db_session, COMPANY_A, "learn", now=datetime.utcnow()) is not None


def test_run_now_is_409_while_the_lease_is_held(client: TestClient, db_session: Session):
    admin = make_user(db_session, role=UserRole.ADMIN)
    assert acquire_lease(db_session, COMPANY_A, "learn", now=datetime.utcnow()) is not None
    resp = client.post(f"{BASE}/run", headers=headers_for(admin))
    assert resp.status_code == 409 and resp.json()["detail"] == LABOR_AI_BUSY_DETAIL


@pytest.mark.parametrize("lost_at, stopped_after", [(1, "learn"), (2, "estimates")])
def test_run_now_that_loses_its_lease_mid_pass_says_what_ran_and_audits_it(
    client: TestClient, db_session: Session, lost_at: int, stopped_after: str
):
    """A lease lost after the learn (or the estimates) is a 409 that says what ran and was saved,
    and the person's Run now audit row is still written; the sweep never runs."""
    from app.api.endpoints.labor_ai import labor_ai_run_stopped_detail

    admin = make_user(db_session, role=UserRole.ADMIN)
    calls = {"n": 0}

    def renew(*_args, **_kwargs):
        calls["n"] += 1
        return calls["n"] < lost_at

    with (
        patch("app.api.endpoints.labor_ai.renew_lease", side_effect=renew),
        patch("app.services.labor_ai_sweep_service.run_sweep") as sweep,
    ):
        resp = client.post(f"{BASE}/run", headers=headers_for(admin))
    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert detail == labor_ai_run_stopped_detail(stopped_after) and detail != LABOR_AI_BUSY_DETAIL
    assert "saved" in detail
    sweep.assert_not_called()
    db_session.expire_all()
    rows = db_session.query(AuditLog).filter(AuditLog.action == "labor_ai_run_now").all()
    assert len(rows) == 1 and rows[0].user_id == admin.id
    assert rows[0].extra_data["stopped_after"] == stopped_after and rows[0].extra_data["learned"] is not None
    # The lease is released.
    assert acquire_lease(db_session, COMPANY_A, "learn", now=datetime.utcnow()) is not None


# --------------------------------------------------------------------------------------
# Pure, tenant-scoped reads
# --------------------------------------------------------------------------------------
def _standard(db, company_id, wc, label):
    db.add(
        LaborTimeStandard(
            company_id=company_id,
            key_kind="work_center",
            key_text=f"wc={wc.id}",
            label=label,
            unit="clock",
            basis="clock",
            work_center_id=wc.id,
            n_jobs=6,
            hours_per_unit=2.0,
        )
    )
    db.commit()


def test_reads_are_tenant_scoped_and_write_nothing(client: TestClient, db_session: Session):
    admin = make_user(db_session, role=UserRole.ADMIN)
    operator, wc, wo, op = _world(db_session)
    other_operator, wc_b, wo_b, op_b = _world(db_session, company_id=COMPANY_B)
    make_closed_entry(db_session, operator, wo, op)
    make_closed_entry(db_session, other_operator, wo_b, op_b, company_id=COMPANY_B)
    _standard(db_session, COMPANY_A, wc, "Welding cell A")
    _standard(db_session, COMPANY_B, wc_b, "Welding cell B")
    counts = (
        db_session.query(AuditLog).count(),
        db_session.query(LaborAiDecision).count(),
        db_session.query(TimeEntry).filter(TimeEntry.approved.isnot(None)).count(),
    )
    headers = headers_for(admin)

    standards = client.get(f"{BASE}/standards", headers=headers)
    assert standards.status_code == 200, standards.text
    assert [row["label"] for row in standards.json()["items"]] == ["Welding cell A"]
    assert client.get(f"{BASE}/standards", params={"work_center_id": wc_b.id}, headers=headers).json()["items"] == []
    assert client.get(f"{BASE}/standards", params={"q": "x" * 101}, headers=headers).status_code == 422

    preview = client.get(f"{BASE}/preview", headers=headers)
    assert preview.status_code == 200, preview.text
    summary = client.get(f"{BASE}/summary", headers=headers)
    assert summary.status_code == 200, summary.text
    assert summary.json()["standards"]["total"] == 1

    db_session.expire_all()
    assert (
        db_session.query(AuditLog).count(),
        db_session.query(LaborAiDecision).count(),
        db_session.query(TimeEntry).filter(TimeEntry.approved.isnot(None)).count(),
    ) == counts


def test_standards_show_pooled_totals_and_filter_by_group(client: TestClient, db_session: Session):
    """Ruling A (2026-12-07): the Learned times tab shows a nest's per-sheet math -- total hours,
    total sheets, the pooled per-sheet time -- beside the robust centre, and can list nests only."""
    admin = make_user(db_session, role=UserRole.ADMIN)
    _operator, wc, _wo, _op = _world(db_session)
    _standard(db_session, COMPANY_A, wc, "Welding cell A")
    db_session.add(
        LaborTimeStandard(
            company_id=COMPANY_A,
            key_kind="laser_program",
            key_text=f"cnc=1234|mat=A36|th=0.188|sheet=120 x 72|wc={wc.id}",
            label="CNC 1234 · A36 · 0.188 · 120 x 72 on Laser North",
            unit="sheet",
            basis="machine",
            work_center_id=wc.id,
            n_jobs=3,
            hours_per_unit=0.1,
            samples=[
                {"op_ids": [1], "units": 8, "hours": 0.8, "at": "2026-12-01T00:00:00"},
                {"totals": {"hours": 2.2, "units": 22.0, "jobs": 3}},
            ],
        )
    )
    db_session.commit()
    headers = headers_for(admin)
    nests = client.get(f"{BASE}/standards", params={"key_group": "nest"}, headers=headers)
    assert nests.status_code == 200, nests.text
    (row,) = nests.json()["items"]
    assert row["key_kind"] == "laser_program" and row["work_center_name"] == wc.name
    assert (row["hours_total"], row["units_total"], row["totals_jobs"]) == (2.2, 22.0, 3)
    assert row["pooled_hours_per_unit"] == pytest.approx(0.1)
    everything = client.get(f"{BASE}/standards", headers=headers).json()["items"]
    clock = next(r for r in everything if r["key_kind"] == "work_center")
    assert clock["hours_total"] is None and clock["pooled_hours_per_unit"] is None
    assert [r["key_kind"] for r in client.get(f"{BASE}/standards", params={"key_group": "work_center"},
                                              headers=headers).json()["items"]] == ["work_center"]  # fmt: skip
    assert client.get(f"{BASE}/standards", params={"key_group": "bogus"}, headers=headers).status_code == 422
