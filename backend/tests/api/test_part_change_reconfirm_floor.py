"""Unit change log PR 13: a change waiting for re-confirmation still flags -- and verifies on -- OLD-revision jobs.

A revision bump (PR 11) moves every open all-units engineering change on the part to
``needs_reconfirmation``. Jobs already released onto the old drawing are still being built, so the
change still applies to them. Pinned here (``services/part_change_era.py`` is the one rule; the floor
view and the verify verb both read it):

* **The era rule** -- a needs-reconfirmation change flags a job released before the carry event
  (``released_at``; a non-draft job with no release record falls back to ``created_at``); never a
  job released after it, never a draft; the finished-before and link rules (component, nest) still
  apply; a recorded change is unchanged (every live job). A job sent back to draft and re-released
  after the bump is new work (release re-stamps ``released_at``); a job moved to RELEASED through the
  generic ``PUT`` (no stamp) is timed by ``created_at``. A tz-aware stamp never 500s. The old
  customer-revision carry event shape (``new_part_revision`` only) is a valid era marker. No carry
  event -> nothing flags and verify refuses (fail closed). Another company's events never feed it.
* **Payloads** -- every floor read and the work-order detail carry ``status`` and ``revision`` on
  each flag (the response model does not drop them); never the description.
* **Verify (owner Q3, 2026-12-12)** -- on an old job: 200, the entry row is NOT written (status,
  ``verified_*`` and ``version`` unchanged, no UPDATE statement), one ``verified`` event from and to
  ``needs_reconfirmation`` with its ``changes`` keys, one required audit row (``awaiting_reconfirmation``),
  ``part_change_verified`` with ``status=needs_reconfirmation``. One verification clears the badge on
  every old job (owner Q4); a second verify is 409; a new job is 409 naming the job and revision; a
  failed audit is 503 with nothing written.
* **Separation of duties** -- unchanged: author, editor, and a carried copy's source writer 403; the
  bump actor may verify; API token, badge-only session and crew badge token are refused.
* **Races** -- reconfirm first -> verify 409; verify first -> reconfirm still succeeds at the same
  version (the floor verify never makes engineering's dialog stale).
* **Reconfirm (C)** -- ``still_needed`` puts the badge back on the old job (a recorded replacement);
  ``obsolete`` takes it off everywhere; the list read counts old-revision verifications.
* **Carry selector** -- still recorded-only; the module imports cleanly in a fresh interpreter (no
  import cycle between ``part_change_service`` and ``part_change_floor_view``).

Fictitious data only: ZZ-700-TEST-A (unit), ZZ-710-TEST-B (component), WO-TEST-* work orders, TU-1000-A.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

import pytest
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_PART_CHANGE
from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.operational_event import OperationalEvent
from app.models.part import Part
from app.models.part_change import PartChangeEntry, PartChangeEvent
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.services import part_change_floor_view as view
from app.services.audit_service import AuditService, AuditWriteError
from app.services.part_change_era import is_old_revision_work_order
from app.services.part_change_service import (
    BADGE_ONLY_DETAIL,
    CARRIED_SOURCE_WRITER_DETAIL,
    carry_forward_candidates,
)
from app.services.part_history_service import _change_event_title
from tests.api.kiosk_test_helpers import (
    _next,
    bearer,
    ensure_company,
    kiosk_token_for,
    make_kiosk_station,
    make_user,
    make_work_center,
    mint_badge_token,
    queue_url,
    user_headers,
)
from tests.api.test_part_change_floor_badge import _clock_in, _nest_on, _row, _statements

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"
LOG = f"{API}/part-change-log"
ACTIVE_JOB_URL = f"{API}/shop-floor/my-active-job"
SECRET = "ZZ description that never reaches the floor"
BACKEND_DIR = Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------- fixtures


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    ensure_company(db_session, 1)
    ensure_company(db_session, 2)
    users = {
        "admin": make_user(db_session, role=UserRole.ADMIN),
        "manager": make_user(db_session, role=UserRole.MANAGER),
        "manager2": make_user(db_session, role=UserRole.MANAGER),
        "supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "quality": make_user(db_session, role=UserRole.QUALITY),
        "operator": make_user(db_session, role=UserRole.OPERATOR),
        "other_admin": make_user(db_session, role=UserRole.ADMIN, company_id=2),
    }
    db_session.commit()
    return users


@pytest.fixture
def wc(db_session: Session) -> WorkCenter:
    return make_work_center(db_session)


def _h(people, key: str) -> dict:
    return user_headers(people[key])


def _part(db: Session, *, prefix: str = "ZZ-700", revision: str = "A", company_id: int = 1) -> Part:
    ensure_company(db, company_id)
    part = Part(
        part_number=f"{prefix}-TEST-{_next():04d}",
        name="ZZ test part",
        part_type="manufactured",
        unit_of_measure="each",
        revision=revision,
        is_active=True,
        company_id=company_id,
    )
    db.add(part)
    db.commit()
    return part


def _job(
    db: Session,
    part: Optional[Part],
    *,
    status: WorkOrderStatus = WorkOrderStatus.RELEASED,
    released_at: Optional[datetime] = None,
    created_at: Optional[datetime] = None,
    unit: Optional[str] = "TU-1000-A",
    company_id: int = 1,
) -> WorkOrder:
    work_order = WorkOrder(
        work_order_number=f"WO-TEST-{_next():04d}",
        part_id=part.id if part is not None else None,
        work_order_type="production" if part is not None else "laser_cutting",
        quantity_ordered=1,
        status=status,
        priority=3,
        unit_number=unit,
        released_at=released_at,
        company_id=part.company_id if part is not None else company_id,
    )
    if created_at is not None:
        work_order.created_at = created_at
    db.add(work_order)
    db.commit()
    return work_order


def _op(db: Session, work_order: WorkOrder, wc: WorkCenter, *, component: Optional[Part] = None) -> WorkOrderOperation:
    sequence = 10 * (_next() % 90 + 1)
    operation = WorkOrderOperation(
        work_order_id=work_order.id,
        work_center_id=wc.id,
        sequence=sequence,
        operation_number=str(sequence),
        name="Weld out",
        status=OperationStatus.READY,
        component_part_id=component.id if component is not None else None,
        company_id=work_order.company_id,
    )
    db.add(operation)
    db.commit()
    return operation


def _ago(days: float = 1) -> datetime:
    return datetime.utcnow() - timedelta(days=days)


def _record(client, people, part: Part, who: str = "manager", **extra) -> dict:
    body = {"kind": "engineering_change", "part_id": part.id, "title": "Trim item 7-2", "description": SECRET}
    response = client.post(LOG, headers=_h(people, who), json={**body, **extra})
    assert response.status_code == 201, response.text
    return response.json()


def _bump(client, people, part: Part, label: str = "B", who: str = "admin") -> List[int]:
    response = client.post(
        f"{API}/parts/{part.id}/revision",
        headers=_h(people, who),
        json={"new_revision": label, "reason": "Customer drawing moved"},
    )
    assert response.status_code == 200, response.text
    return response.json()["carried_forward_entry_ids"]


def _entry(db: Session, entry_id: int) -> PartChangeEntry:
    db.expire_all()
    return db.get(PartChangeEntry, entry_id)


def _verify(client, headers: dict, entry_id: int, version: int, work_order_id: int, **extra):
    return client.post(
        f"{LOG}/{entry_id}/verify",
        headers=headers,
        json={"expected_version": version, "work_order_id": work_order_id, **extra},
    )


def _office(client, people, work_order_id: int, who: str = "supervisor") -> List[int]:
    response = client.get(f"{LOG}/work-orders/{work_order_id}/unverified", headers=_h(people, who))
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


def _wo_flags(client, people, work_order_id: int) -> List[dict]:
    response = client.get(f"{API}/work-orders/{work_order_id}", headers=_h(people, "supervisor"))
    assert response.status_code == 200, response.text
    return response.json()["engineering_changes"]


def _events(db: Session, entry_id: int, kind: Optional[str] = None) -> List[PartChangeEvent]:
    db.expire_all()
    query = db.query(PartChangeEvent).filter(PartChangeEvent.entry_id == entry_id)
    if kind is not None:
        query = query.filter(PartChangeEvent.kind == kind)
    return query.order_by(PartChangeEvent.id).all()


def _audits(db: Session, entry_id: int) -> List[AuditLog]:
    db.expire_all()
    return (
        db.query(AuditLog)
        .filter(AuditLog.resource_type == "part_change_entry", AuditLog.resource_id == entry_id)
        .order_by(AuditLog.id)
        .all()
    )


def _carried_row(
    db: Session,
    part: Part,
    *,
    at: Optional[datetime] = None,
    changes: Optional[dict] = None,
    company_id: Optional[int] = None,
    event_company_id: Optional[int] = None,
    with_event: bool = True,
    **fields,
) -> PartChangeEntry:
    """A needs_reconfirmation row with its carry event (direct rows: the READ is under test)."""
    entry = PartChangeEntry(
        company_id=company_id if company_id is not None else part.company_id,
        part_id=part.id,
        part_revision=fields.pop("part_revision", "A"),
        kind="engineering_change",
        status="needs_reconfirmation",
        title="Trim item 7-2",
        description=SECRET,
        scope="all_units",
        legacy_initials="xyz",
        occurred_on=date(2026, 12, 10),
        source="app",
        **fields,
    )
    db.add(entry)
    db.flush()
    if with_event:
        db.add(
            PartChangeEvent(
                company_id=event_company_id if event_company_id is not None else entry.company_id,
                entry_id=entry.id,
                kind="status_changed",
                from_status="recorded",
                to_status="needs_reconfirmation",
                legacy_initials="xyz",
                changes=changes if changes is not None else {"new_part_revision": "B", "previous_part_revision": "A"},
                created_at=at if at is not None else datetime.utcnow(),
            )
        )
    db.commit()
    return entry


def _flagged(db: Session, operations, company_id: int = 1) -> Dict[int, list]:
    db.expire_all()
    loaded = [db.get(WorkOrderOperation, op.id) for op in operations]
    return view.unverified_changes_for_operations(db, company_id=company_id, operations=loaded)


# --------------------------------------------------------------------------- the era rule


class TestEraRule:
    def test_old_jobs_flag_and_new_work_and_drafts_do_not(self, client, db_session, people, wc):
        part = _part(db_session)
        old = _job(db_session, part, released_at=_ago(2))  # WO-TEST-0001: released at rev A
        legacy = _job(db_session, part, status=WorkOrderStatus.IN_PROGRESS, created_at=_ago(3))  # no stamp
        draft = _job(db_session, part, status=WorkOrderStatus.DRAFT, created_at=_ago(3))  # released after
        jobs = [old, legacy, draft]
        for job in jobs:
            _op(db_session, job, wc)
        change = _record(client, people, part)
        assert _bump(client, people, part) == [change["id"]]
        new = _job(db_session, part, released_at=datetime.utcnow() + timedelta(minutes=1))  # WO-TEST-0002
        _op(db_session, new, wc)

        assert _office(client, people, old.id) == [change["id"]]
        assert _office(client, people, legacy.id) == [change["id"]]
        assert _office(client, people, draft.id) == []
        assert _office(client, people, new.id) == []
        flags = _wo_flags(client, people, old.id)
        assert [(flag["entry_id"], flag["status"], flag["revision"]) for flag in flags] == [
            (change["id"], "needs_reconfirmation", "A")
        ]
        assert "description" not in flags[0]
        assert _wo_flags(client, people, new.id) == []

    def test_a_recorded_change_still_flags_every_live_job(self, client, db_session, people, wc):
        part = _part(db_session)
        old = _job(db_session, part, released_at=_ago(2))
        new = _job(db_session, part, released_at=datetime.utcnow() + timedelta(days=1))
        change = _record(client, people, part)
        assert _office(client, people, old.id) == _office(client, people, new.id) == [change["id"]]
        flags = _wo_flags(client, people, new.id)
        assert [(flag["status"], flag["revision"]) for flag in flags] == [("recorded", "A")]

    def test_finished_before_the_change_still_suppresses(self, db_session, wc):
        part = _part(db_session)
        entry = _carried_row(db_session, part, at=datetime.utcnow() + timedelta(hours=1))
        finished = _job(db_session, part, released_at=_ago(2))
        operation = _op(db_session, finished, wc)
        finished.actual_end = entry.created_at - timedelta(hours=1)
        db_session.commit()
        assert _flagged(db_session, [operation]) == {}
        finished.actual_end = entry.created_at + timedelta(minutes=5)
        db_session.commit()
        assert set(_flagged(db_session, [operation])) == {operation.id}

    def test_component_and_nest_jobs_follow_the_same_era_rule(self, db_session, wc):
        unit = _part(db_session)
        component = _part(db_session, prefix="ZZ-710")
        carry_at = datetime.utcnow() + timedelta(hours=1)
        _carried_row(db_session, unit, at=carry_at, component_part_id=component.id, find_number="7-2")
        old_own = _op(db_session, _job(db_session, component, released_at=_ago(1)), wc)
        new_own = _op(db_session, _job(db_session, component, released_at=carry_at + timedelta(minutes=1)), wc)
        old_unit = _job(db_session, unit, released_at=_ago(1))
        builds_it = _op(db_session, old_unit, wc, component=component)
        flags = _flagged(db_session, [old_own, new_own, builds_it])
        assert set(flags) == {old_own.id, builds_it.id}

        old_laser = _op(db_session, _job(db_session, None, released_at=_ago(1), unit=None), wc)
        new_laser = _op(db_session, _job(db_session, None, released_at=carry_at + timedelta(days=1), unit=None), wc)
        old_nest, new_nest = _nest_on(db_session, old_laser), _nest_on(db_session, new_laser)
        nest_part = _part(db_session)
        _carried_row(db_session, nest_part, at=carry_at, laser_nest_id=old_nest.id)
        _carried_row(db_session, nest_part, at=carry_at, laser_nest_id=new_nest.id)
        flags = _flagged(db_session, [old_laser, new_laser])
        assert set(flags) == {old_laser.id}
        assert flags[old_laser.id][0].target == "nest"
        assert flags[old_laser.id][0].status == "needs_reconfirmation"

    def test_a_job_sent_back_to_draft_and_released_after_the_bump_is_new_work(self, client, db_session, people, wc):
        part = _part(db_session)
        # Released at rev A, then sent back to draft (resume / PUT keep the old stamp).
        job = _job(db_session, part, status=WorkOrderStatus.DRAFT, released_at=_ago(2))
        _op(db_session, job, wc)
        change = _record(client, people, part)
        _bump(client, people, part)
        assert _office(client, people, job.id) == []  # a draft is never old-revision work

        released = client.post(f"{API}/work-orders/{job.id}/release", headers=_h(people, "admin"))
        assert released.status_code == 200, released.text
        db_session.expire_all()
        carry_at = _events(db_session, change["id"], "status_changed")[0].created_at
        assert db_session.get(WorkOrder, job.id).released_at > carry_at  # release re-stamps
        assert _office(client, people, job.id) == []

    def test_a_put_release_with_no_stamp_is_timed_by_created_at(self, client, db_session, people, wc):
        part = _part(db_session)
        job = _job(db_session, part, status=WorkOrderStatus.DRAFT, created_at=_ago(3))
        _op(db_session, job, wc)
        change = _record(client, people, part)
        _bump(client, people, part)
        db_session.expire_all()
        current = db_session.get(WorkOrder, job.id)
        put = client.put(
            f"{API}/work-orders/{job.id}",
            headers=_h(people, "admin"),
            json={"version": current.version, "status": "released"},
        )
        assert put.status_code == 200, put.text
        db_session.expire_all()
        assert db_session.get(WorkOrder, job.id).released_at is None  # the generic PUT stamps nothing
        assert _office(client, people, job.id) == [change["id"]]

    def test_a_tz_aware_release_stamp_in_a_live_session_never_500s(self, db_session, wc):
        part = _part(db_session)
        carry_at = datetime.utcnow() + timedelta(hours=1)
        _carried_row(db_session, part, at=carry_at)
        job = _job(db_session, part, released_at=_ago(1))
        operation = _op(db_session, job, wc)
        db_session.expire_all()
        loaded = db_session.get(WorkOrderOperation, operation.id)
        loaded.work_order.released_at = (carry_at - timedelta(minutes=1)).replace(tzinfo=timezone.utc)
        flags = view.unverified_changes_for_operations(db_session, company_id=1, operations=[loaded])
        assert set(flags) == {operation.id}
        loaded.work_order.released_at = (carry_at + timedelta(minutes=1)).replace(tzinfo=timezone.utc)
        assert view.unverified_changes_for_operations(db_session, company_id=1, operations=[loaded]) == {}
        assert is_old_revision_work_order(loaded.work_order, carry_at.replace(tzinfo=timezone.utc)) is False
        db_session.rollback()

    def test_the_customer_revision_event_shape_is_a_valid_era_marker(self, db_session, wc):
        part = _part(db_session)
        _carried_row(db_session, part, at=datetime.utcnow() + timedelta(hours=1), changes={"new_part_revision": "B"})
        operation = _op(db_session, _job(db_session, part, released_at=_ago(1)), wc)
        assert set(_flagged(db_session, [operation])) == {operation.id}

    def test_another_companys_events_never_feed_the_era(self, db_session, wc):
        part = _part(db_session)
        operation = _op(db_session, _job(db_session, part, released_at=_ago(1)), wc)
        ensure_company(db_session, 2)
        # A company-2 carry event naming company 1's entry: company 1 has no carry event -> fail closed.
        forged = _carried_row(db_session, part, at=datetime.utcnow() + timedelta(hours=1), event_company_id=2)
        assert _flagged(db_session, [operation]) == {}
        # A real carry event, plus a company-2 "verified on an old job" event: must not clear it.
        real = _carried_row(db_session, part, at=datetime.utcnow() + timedelta(hours=1))
        db_session.add(
            PartChangeEvent(
                company_id=2,
                entry_id=real.id,
                kind="verified",
                from_status="needs_reconfirmation",
                to_status="needs_reconfirmation",
                legacy_initials="xyz",
                changes={},
            )
        )
        db_session.commit()
        flags = _flagged(db_session, [operation])
        assert [flag.entry_id for flag in flags[operation.id]] == [real.id]
        assert forged.id not in [flag.entry_id for flag in flags[operation.id]]

    def test_a_verified_event_of_another_shape_does_not_clear_the_badge(self, db_session, wc):
        part = _part(db_session)
        entry = _carried_row(db_session, part, at=datetime.utcnow() + timedelta(hours=1))
        operation = _op(db_session, _job(db_session, part, released_at=_ago(1)), wc)
        # An imported / pre-carry verification (from recorded) is not an old-job verification.
        db_session.add(
            PartChangeEvent(
                company_id=1,
                entry_id=entry.id,
                kind="verified",
                from_status="recorded",
                to_status="verified",
                legacy_initials="xyz",
                changes={},
            )
        )
        db_session.commit()
        assert set(_flagged(db_session, [operation])) == {operation.id}


# --------------------------------------------------------------------------- payloads


class TestPayloads:
    def test_every_floor_read_carries_status_and_revision_never_the_description(self, client, db_session, wc):
        part = _part(db_session)
        entry = _carried_row(db_session, part, at=datetime.utcnow() + timedelta(hours=1))
        job = _job(db_session, part, released_at=_ago(1))
        operation = _op(db_session, job, wc)
        expected = {"entry_id": entry.id, "status": "needs_reconfirmation", "revision": "A"}

        def picked(flags):
            return [{key: flag[key] for key in expected} for flag in flags]

        station = make_kiosk_station(db_session, work_center=wc)
        queue = client.get(queue_url(wc.id), headers=bearer(kiosk_token_for(station)))
        assert queue.status_code == 200, queue.text
        assert picked(_row(queue.json()["queue"], operation.id)["engineering_changes"]) == [expected]
        assert SECRET not in queue.text

        operator = make_user(db_session, role=UserRole.OPERATOR)
        _clock_in(db_session, operator, operation)
        active = client.get(ACTIVE_JOB_URL, headers=user_headers(operator))
        assert active.status_code == 200, active.text
        assert picked(active.json()["active_job"]["engineering_changes"]) == [expected]
        assert SECRET not in active.text

        docs = client.get(f"{API}/shop-floor/operations/{operation.id}/documents", headers=user_headers(operator))
        assert docs.status_code == 200, docs.text
        assert picked(docs.json()["changes"]["drawing"]) == [expected]
        assert SECRET not in docs.text

        supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
        detail = client.get(f"{API}/work-orders/{job.id}", headers=user_headers(supervisor))
        assert detail.status_code == 200, detail.text
        assert picked(detail.json()["engineering_changes"]) == [expected]
        assert SECRET not in detail.text

    def test_a_crew_station_badge_sees_the_old_job_flag_and_cannot_verify(self, client, db_session, wc):
        part = _part(db_session)
        entry = _carried_row(db_session, part, at=datetime.utcnow() + timedelta(hours=1))
        job = _job(db_session, part, released_at=_ago(1))
        operation = _op(db_session, job, wc)
        supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
        _clock_in(db_session, supervisor, operation)
        station = make_kiosk_station(db_session, work_center=wc)
        minted = mint_badge_token(client, kiosk_token_for(station), supervisor.employee_id)
        assert minted.status_code == 200, minted.text
        crew = bearer(minted.json()["access_token"])
        active = client.get(ACTIVE_JOB_URL, headers=crew)
        assert [flag["status"] for flag in active.json()["active_job"]["engineering_changes"]] == [
            "needs_reconfirmation"
        ]
        assert _verify(client, crew, entry.id, 1, job.id).status_code == 403
        assert _events(db_session, entry.id, "verified") == []


# --------------------------------------------------------------------------- verify


def _carried_change(client, db_session, people, wc=None, *, author: str = "manager"):
    """A real flow: an old job, a change recorded by ``author``, the bump (by admin)."""
    part = _part(db_session)
    old = _job(db_session, part, released_at=_ago(2))
    if wc is not None:
        _op(db_session, old, wc)
    change = _record(client, people, part, who=author)
    assert _bump(client, people, part) == [change["id"]]
    entry = _entry(db_session, change["id"])
    return part, old, entry


class TestVerify:
    def test_an_old_job_verify_appends_evidence_and_never_writes_the_entry(self, client, db_session, people, wc):
        part, old, entry = _carried_change(client, db_session, people, wc)
        version = entry.version
        audits_before = len(_audits(db_session, entry.id))
        db_session.expire_all()

        response: dict = {}
        statements = _statements(
            db_session,
            lambda: response.update(
                result=_verify(client, _h(people, "supervisor"), entry.id, version, old.id, note="Seen on unit")
            ),
        )
        result = response["result"]
        assert result.status_code == 200, result.text
        body = result.json()
        assert (body["status"], body["version"]) == ("needs_reconfirmation", version)
        assert body["verified_by"] is None and body["verified_work_order_id"] is None
        assert not [s for s in statements if s.lstrip().upper().startswith("UPDATE") and "part_change_entries" in s]

        stored = _entry(db_session, entry.id)
        assert (stored.status, stored.version, stored.verified_at, stored.verified_unit_number) == (
            "needs_reconfirmation",
            version,
            None,
            None,
        )
        (verified,) = _events(db_session, entry.id, "verified")
        (carry,) = _events(db_session, entry.id, "status_changed")
        assert (verified.from_status, verified.to_status) == ("needs_reconfirmation", "needs_reconfirmation")
        assert (verified.work_order_id, verified.unit_number, verified.body) == (old.id, "TU-1000-A", "Seen on unit")
        assert verified.changes == {"part_revision": "A", "carry_event_id": carry.id, "old_revision_job": True}
        assert verified.actor_id == people["supervisor"].id

        audits = _audits(db_session, entry.id)
        assert len(audits) == audits_before + 1
        row = audits[-1]
        assert row.action == "UPDATE"
        assert row.old_values == row.new_values == {"status": "needs_reconfirmation"}
        assert row.extra_data["awaiting_reconfirmation"] is True
        assert row.extra_data["verified_work_order_id"] == old.id
        assert row.extra_data["verified_unit_number"] == "TU-1000-A"
        assert row.extra_data["event_id"] == verified.id
        assert "re-confirmation pending" in row.description

        emitted = [
            e
            for e in db_session.query(OperationalEvent).filter(OperationalEvent.event_type == "part_change_verified")
            if (e.event_payload or {}).get("entry_id") == entry.id
        ]
        assert len(emitted) == 1
        assert emitted[0].event_payload["status"] == "needs_reconfirmation"
        assert emitted[0].work_order_id == old.id

        # The detail's history title says what happened.
        assert _change_event_title(verified, "engineering_change") == (
            "Engineering change verified on a rev A job (re-confirmation pending)"
        )

    def test_one_old_job_verify_clears_every_old_job_and_a_second_verify_is_409(self, client, db_session, people, wc):
        part = _part(db_session)
        first = _job(db_session, part, released_at=_ago(2))
        second = _job(db_session, part, released_at=_ago(2), unit="TU-1001-A")
        ops = [_op(db_session, first, wc), _op(db_session, second, wc)]
        change = _record(client, people, part)
        _bump(client, people, part)
        assert set(_flagged(db_session, ops)) == {op.id for op in ops}

        assert _verify(client, _h(people, "supervisor"), change["id"], 2, first.id).status_code == 200
        assert _flagged(db_session, ops) == {}
        assert _office(client, people, second.id) == []

        again = _verify(client, _h(people, "quality"), change["id"], 2, second.id)
        assert again.status_code == 409, again.text
        assert again.json()["detail"] == (
            f"CL-{change['id']:04d} has already been verified on a job built at rev A since the revision change."
        )
        assert len(_events(db_session, change["id"], "verified")) == 1

    def test_a_new_revision_job_is_409_naming_the_job_and_revision(self, client, db_session, people):
        part, _old, entry = _carried_change(client, db_session, people)
        new = _job(db_session, part, released_at=datetime.utcnow() + timedelta(minutes=1))
        refused = _verify(client, _h(people, "supervisor"), entry.id, entry.version, new.id)
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"] == (
            f"Work order {new.work_order_number} was released after this part moved past rev A; engineering must "
            f"re-confirm CL-{entry.id:04d} before it can be verified on new work."
        )
        assert _events(db_session, entry.id, "verified") == []

    def test_no_carry_event_fails_closed(self, client, db_session, people):
        part = _part(db_session)
        entry = _carried_row(db_session, part, with_event=False, author_id=people["manager"].id)
        old = _job(db_session, part, released_at=_ago(2))
        version = entry.version
        refused = _verify(client, _h(people, "supervisor"), entry.id, version, old.id)
        assert refused.status_code == 409, refused.text
        # The era branch's own refusal (no carry instant = nothing is old work), not the pre-PR-13
        # recorded-only status filter, which would also have answered 409.
        assert refused.json()["detail"] == (
            f"Work order {old.work_order_number} was released after this part moved past rev A; engineering must "
            f"re-confirm CL-{entry.id:04d} before it can be verified on new work."
        )
        assert _events(db_session, entry.id, "verified") == []
        stored = _entry(db_session, entry.id)
        assert (stored.status, stored.version, stored.verified_at) == ("needs_reconfirmation", version, None)

    def test_draft_cancelled_and_other_part_jobs_are_refused_as_today(self, client, db_session, people):
        part, _old, entry = _carried_change(client, db_session, people)
        for status in (WorkOrderStatus.DRAFT, WorkOrderStatus.CANCELLED):
            job = _job(db_session, part, status=status, released_at=_ago(3))
            refused = _verify(client, _h(people, "supervisor"), entry.id, entry.version, job.id)
            assert refused.status_code == 409, refused.text
            assert status.value in refused.json()["detail"]
        other = _job(db_session, _part(db_session), released_at=_ago(3))
        refused = _verify(client, _h(people, "supervisor"), entry.id, entry.version, other.id)
        assert refused.status_code == 422, refused.text
        assert _events(db_session, entry.id, "verified") == []

    def test_a_failed_audit_is_503_and_writes_nothing(self, client, db_session, people, monkeypatch):
        _part_, old, entry = _carried_change(client, db_session, people)
        real = AuditService.log_required

        def failing(self, action, resource_type, *args, **kwargs):
            if resource_type == "part_change_entry":
                raise AuditWriteError("boom")
            return real(self, action, resource_type, *args, **kwargs)

        monkeypatch.setattr(AuditService, "log_required", failing)
        audits_before = len(_audits(db_session, entry.id))
        response = _verify(client, _h(people, "supervisor"), entry.id, entry.version, old.id)
        assert response.status_code == 503, response.text
        assert _events(db_session, entry.id, "verified") == []
        assert len(_audits(db_session, entry.id)) == audits_before
        assert _entry(db_session, entry.id).version == entry.version


# --------------------------------------------------------------------------- separation of duties


class TestSeparationOfDuties:
    def test_the_author_and_an_editor_are_refused_and_the_bump_actor_may_verify(self, client, db_session, people):
        part = _part(db_session)
        old = _job(db_session, part, released_at=_ago(2))
        change = _record(client, people, part, who="manager")
        edited = client.patch(
            f"{LOG}/{change['id']}", headers=_h(people, "manager2"), json={"expected_version": 1, "title": "Trim 7-3"}
        )
        assert edited.status_code == 200, edited.text
        _bump(client, people, part, who="admin")
        entry = _entry(db_session, change["id"])
        assert entry.status == "needs_reconfirmation"

        author = _verify(client, _h(people, "manager"), entry.id, entry.version, old.id)
        assert author.status_code == 403, author.text
        editor = _verify(client, _h(people, "manager2"), entry.id, entry.version, old.id)
        assert editor.status_code == 403, editor.text
        assert _events(db_session, entry.id, "verified") == []
        bumper = _verify(client, _h(people, "admin"), entry.id, entry.version, old.id)
        assert bumper.status_code == 200, bumper.text

    def test_a_carried_copys_source_writer_is_refused(self, client, db_session, people):
        source_part, unit, component = _part(db_session), _part(db_session), _part(db_session, prefix="ZZ-710")
        source = PartChangeEntry(
            company_id=1,
            part_id=source_part.id,
            part_revision="A",
            kind="engineering_change",
            status="recorded",
            title="Trim item 7-2",
            description=SECRET,
            scope="all_units",
            author_id=people["quality"].id,
            author_name="ZZ Quality",
            occurred_on=date(2026, 12, 10),
            source="app",
        )
        db_session.add(source)
        db_session.commit()
        copy = _carried_row(
            db_session,
            unit,
            at=datetime.utcnow() + timedelta(hours=1),
            component_part_id=component.id,
            find_number="7-2",
            carried_from_entry_id=source.id,
            author_id=people["manager"].id,
        )
        old = _job(db_session, unit, released_at=_ago(2))
        refused = _verify(client, _h(people, "quality"), copy.id, copy.version, old.id)
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"] == CARRIED_SOURCE_WRITER_DETAIL
        # ... and the copy is verifiable on an old job of ITS part by someone independent.
        assert _verify(client, _h(people, "supervisor"), copy.id, copy.version, old.id).status_code == 200

    def test_an_api_token_and_a_badge_only_session_are_refused(self, client, db_session, people):
        _part_, old, entry = _carried_change(client, db_session, people)
        minted = client.post(
            f"{API}/api-tokens/",
            json={"user_id": people["supervisor"].id, "label": "zz-bot"},
            headers=_h(people, "admin"),
        )
        assert minted.status_code == 201, minted.text
        token = _verify(client, bearer(minted.json()["token"]), entry.id, entry.version, old.id)
        assert token.status_code == 403, token.text
        assert token.json()["detail"] == API_TOKEN_PART_CHANGE
        supervisor = people["supervisor"]
        badge_only = bearer(
            create_access_token(subject=supervisor.id, company_id=supervisor.company_id, auth_methods=["badge"])
        )
        refused = _verify(client, badge_only, entry.id, entry.version, old.id)
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"] == BADGE_ONLY_DETAIL
        assert _events(db_session, entry.id, "verified") == []

    def test_another_company_cannot_reach_the_entry(self, client, db_session, people):
        _part_, old, entry = _carried_change(client, db_session, people)
        outsider = _verify(client, _h(people, "other_admin"), entry.id, entry.version, old.id)
        assert outsider.status_code == 404, outsider.text


# --------------------------------------------------------------------------- races and reconfirm


def _reconfirm(client, people, entry_id: int, version: int, decision: str):
    return client.post(
        f"{LOG}/{entry_id}/reconfirm",
        headers=_h(people, "admin"),
        json={"expected_version": version, "decision": decision, "reason": "Checked against rev B"},
    )


class TestRacesAndReconfirm:
    def test_reconfirm_first_then_verify_is_409(self, client, db_session, people):
        _part_, old, entry = _carried_change(client, db_session, people)
        assert _reconfirm(client, people, entry.id, entry.version, "still_needed").status_code == 200
        after = _entry(db_session, entry.id)
        assert after.status == "superseded"
        refused = _verify(client, _h(people, "supervisor"), entry.id, after.version, old.id)
        assert refused.status_code == 409, refused.text
        assert "superseded" in refused.json()["detail"]
        stale = _verify(client, _h(people, "supervisor"), entry.id, entry.version, old.id)
        assert stale.status_code == 409

    def test_verify_first_leaves_reconfirm_at_the_same_version(self, client, db_session, people):
        _part_, old, entry = _carried_change(client, db_session, people)
        assert _verify(client, _h(people, "supervisor"), entry.id, entry.version, old.id).status_code == 200
        answered = _reconfirm(client, people, entry.id, entry.version, "obsolete")
        assert answered.status_code == 200, answered.text
        assert _entry(db_session, entry.id).status == "withdrawn"

    def test_still_needed_flags_the_old_job_again_and_obsolete_flags_nothing(self, client, db_session, people, wc):
        part = _part(db_session)
        old = _job(db_session, part, released_at=_ago(2))
        _op(db_session, old, wc)
        kept = _record(client, people, part)
        dropped = _record(client, people, part)
        _bump(client, people, part)
        assert _office(client, people, old.id) == [kept["id"], dropped["id"]]
        assert _verify(client, _h(people, "supervisor"), kept["id"], 2, old.id).status_code == 200
        assert _office(client, people, old.id) == [dropped["id"]]

        listed = client.get(f"{API}/parts/{part.id}/change-log", headers=_h(people, "supervisor"))
        assert listed.status_code == 200, listed.text
        counts = {item["id"]: item["old_revision_verifications"] for item in listed.json()["items"]}
        assert counts == {kept["id"]: 1, dropped["id"]: 0}
        queued = client.get(LOG, headers=_h(people, "supervisor"), params={"status": "needs_reconfirmation"})
        assert {item["id"]: item["old_revision_verifications"] for item in queued.json()["items"]} == counts

        answered = _reconfirm(client, people, kept["id"], 2, "still_needed")
        assert answered.status_code == 200, answered.text
        replacement = answered.json()["superseded_by_entry_id"]
        assert _reconfirm(client, people, dropped["id"], 2, "obsolete").status_code == 200
        # The replacement is recorded at rev B: revision-blind, so the old job is flagged again.
        assert _office(client, people, old.id) == [replacement]
        flags = _wo_flags(client, people, old.id)
        assert [(flag["entry_id"], flag["status"], flag["revision"]) for flag in flags] == [
            (replacement, "recorded", "B")
        ]

    def test_the_detail_read_does_not_carry_the_count(self, client, db_session, people):
        _part_, _old, entry = _carried_change(client, db_session, people)
        detail = client.get(f"{LOG}/{entry.id}", headers=_h(people, "supervisor"))
        assert detail.status_code == 200 and detail.json()["old_revision_verifications"] is None


# --------------------------------------------------------------------------- carry selector, history, imports


class TestCarryAndImports:
    def test_the_carry_selector_still_selects_recorded_only(self, db_session, people):
        part = _part(db_session)
        recorded = PartChangeEntry(
            company_id=1,
            part_id=part.id,
            part_revision="A",
            kind="engineering_change",
            status="recorded",
            description=SECRET,
            scope="all_units",
            legacy_initials="xyz",
            occurred_on=date(2026, 12, 10),
            source="app",
        )
        db_session.add(recorded)
        db_session.commit()
        _carried_row(db_session, part)
        selected = carry_forward_candidates(db_session, part, company_id=1, lock=False)
        assert [entry.id for entry in selected] == [recorded.id]

    def test_a_recorded_verify_history_title_is_unchanged(self):
        event = PartChangeEvent(kind="verified", from_status="recorded", to_status="verified", changes={})
        assert _change_event_title(event, "engineering_change") == "Engineering change verified on a unit"

    def test_the_service_and_the_floor_view_import_cleanly_in_a_fresh_interpreter(self):
        """R1: fv imports pcs at module load, pcs reaches fv only lazily; the era module serves both."""
        for first, second in (
            ("app.services.part_change_service", "app.services.part_change_floor_view"),
            ("app.services.part_change_floor_view", "app.services.part_change_service"),
            ("app.services.part_change_era", "app.services.part_change_service"),
        ):
            code = f"import {first}\nimport {second}\nprint('IMPORT-OK')\n"
            python_path = os.pathsep.join(filter(None, [str(BACKEND_DIR), os.environ.get("PYTHONPATH", "")]))
            completed = subprocess.run(
                [sys.executable, "-c", code],
                cwd=BACKEND_DIR,
                env={**os.environ, "PYTHONPATH": python_path},
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            assert completed.returncode == 0, completed.stderr[-4000:]
            assert "IMPORT-OK" in completed.stdout
