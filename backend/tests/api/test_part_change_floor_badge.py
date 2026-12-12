"""The "changed -- verify" badge (D19, PR 5b): unverified engineering changes on the floor and the work order.

Pinned here:

* **What flags** (``services/part_change_floor_view.py``) -- a recorded, unverified engineering
  change on what the operation builds: the work order's part (every operation), a component of it
  (that component's operations and the main chain, never another component's), the component built
  on its own job, or the operation's ACTIVE nest (nest tab only). ``all_units`` flags every unit,
  ``this_unit_only`` only its own. Verified (the first verification clears later units, owner Q8),
  withdrawn, superseded and floor suggestions never flag; neither does a job that finished before the
  change, nor another company's entry. A needs-reconfirmation change flags only an old-revision job
  (unit change log PR 13, ``tests/api/test_part_change_reconfirm_floor.py``) -- and, with no carry
  event, nothing (fail closed, pinned here).
* **Pure and batched** -- one SELECT per poll whatever the card count (it names ``part_change_entries``
  and, through correlated subqueries, ``part_change_events``; never a second statement on either),
  none for an empty page; nothing written (no audit row, no event).
* **Payloads** -- the queue and held rows, my-active-job (plus ``part_id``) and the documents read
  (split by tab) carry label + title and NEVER the description (owner Q4), the crew-station
  principal included.
* **The office chip** -- ``GET /part-change-log/work-orders/{id}/unverified``: the same rules,
  ``can_verify`` by role and session strength, ``verify_blocked_reason`` on a draft, 404 across
  tenants.

Entries are inserted directly: these tests are about the READ, and a direct row is the only way to
put an entry in each status without running four verbs per case. Every name here is synthetic.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Dict, List, Optional

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.laser_nest import LaserNest, LaserNestPackage
from app.models.part import Part
from app.models.part_change import (
    KIND_ENGINEERING_CHANGE,
    KIND_FLOOR_SUGGESTION,
    PartChangeEntry,
    PartChangeEvent,
)
from app.models.time_entry import TimeEntry, TimeEntryType
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.services import part_change_floor_view as view
from tests.api.kiosk_test_helpers import (
    _next,
    bearer,
    ensure_company,
    kiosk_token_for,
    make_kiosk_station,
    make_user,
    make_work_center,
    queue_url,
    user_headers,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"
ACTIVE_JOB_URL = f"{API}/shop-floor/my-active-job"
SECRET = "Secret description text that must never reach the floor"


# --------------------------------------------------------------------------- factories


def _part(db: Session, *, company_id: int = 1) -> Part:
    ensure_company(db, company_id)
    n = _next()
    part = Part(
        part_number=f"ZZ-{n:03d}-TEST-A",
        name=f"Test unit {n}",
        part_type="manufactured",
        unit_of_measure="each",
        revision="A",
        is_active=True,
        company_id=company_id,
    )
    db.add(part)
    db.commit()
    return part


def _work_order(
    db: Session,
    part: Optional[Part],
    *,
    unit: Optional[str] = "TU-1000-A",
    status: WorkOrderStatus = WorkOrderStatus.RELEASED,
    company_id: int = 1,
) -> WorkOrder:
    work_order = WorkOrder(
        work_order_number=f"WO-ZZ-{_next():05d}",
        part_id=part.id if part is not None else None,
        work_order_type="production" if part is not None else "laser_cutting",
        quantity_ordered=1,
        status=status,
        priority=3,
        unit_number=unit,
        company_id=part.company_id if part is not None else company_id,
    )
    db.add(work_order)
    db.commit()
    return work_order


def _operation(
    db: Session,
    work_order: WorkOrder,
    work_center: WorkCenter,
    *,
    component: Optional[Part] = None,
    status: OperationStatus = OperationStatus.READY,
) -> WorkOrderOperation:
    sequence = 10 * (_next() % 90 + 1)
    operation = WorkOrderOperation(
        work_order_id=work_order.id,
        work_center_id=work_center.id,
        sequence=sequence,
        operation_number=str(sequence),
        name="Weld out",
        status=status,
        component_part_id=component.id if component is not None else None,
        company_id=work_order.company_id,
    )
    db.add(operation)
    db.commit()
    return operation


def _nest_on(db: Session, operation: WorkOrderOperation) -> LaserNest:
    package = LaserNestPackage(
        company_id=operation.company_id,
        child_work_order_id=operation.work_order_id,
        package_name="Pkg",
        import_status="imported",
    )
    db.add(package)
    db.flush()
    nest = LaserNest(
        company_id=operation.company_id,
        package_id=package.id,
        work_order_operation_id=operation.id,
        nest_name="Nest 1",
        planned_runs=1,
    )
    db.add(nest)
    db.commit()
    return nest


def _entry(
    db: Session,
    part: Part,
    *,
    status: str = "recorded",
    kind: str = KIND_ENGINEERING_CHANGE,
    scope: str = "all_units",
    unit: Optional[str] = None,
    component: Optional[Part] = None,
    nest: Optional[LaserNest] = None,
    title: Optional[str] = "Trim item 7-2",
    find_number: Optional[str] = None,
    company_id: Optional[int] = None,
    author: Optional[User] = None,
) -> PartChangeEntry:
    entry = PartChangeEntry(
        company_id=company_id if company_id is not None else part.company_id,
        part_id=part.id,
        part_revision="A",
        kind=kind,
        status=status,
        title=title,
        description=SECRET,
        component_part_id=component.id if component is not None else None,
        find_number=find_number if find_number is not None else ("7-2" if component is not None else None),
        laser_nest_id=nest.id if nest is not None else None,
        scope=scope,
        unit_number=unit,
        author_id=author.id if author is not None else None,
        legacy_initials=None if author is not None else "xyz",
        occurred_on=date(2026, 12, 10),
        source="app",
        verified_by=author.id if status == "verified" and author is not None else None,
        verified_unit_number="TU-1000-A" if status == "verified" else None,
    )
    db.add(entry)
    db.commit()
    return entry


def _carried(db: Session, part: Part, *, hours_after: float = 1.0) -> PartChangeEntry:
    """A needs_reconfirmation entry with its carry event, written ``hours_after`` from now -- so every
    released job created before it is old-revision work (PR 13)."""
    entry = _entry(db, part, status="needs_reconfirmation")
    db.add(
        PartChangeEvent(
            company_id=entry.company_id,
            entry_id=entry.id,
            kind="status_changed",
            from_status="recorded",
            to_status="needs_reconfirmation",
            legacy_initials="xyz",
            changes={"new_part_revision": "B", "previous_part_revision": "A"},
            created_at=datetime.utcnow() + timedelta(hours=hours_after),
        )
    )
    db.commit()
    return entry


def _flags(db: Session, operations, *, company_id: int = 1) -> Dict[int, List[view.FloorChangeFlag]]:
    db.expire_all()
    return view.unverified_changes_for_operations(db, company_id=company_id, operations=operations)


def _reload(db: Session, operation: WorkOrderOperation) -> WorkOrderOperation:
    return db.get(WorkOrderOperation, operation.id)


def _statements(db: Session, fn) -> List[str]:
    statements: List[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    bind = db.get_bind()
    event.listen(bind, "after_cursor_execute", _record)
    try:
        fn()
    finally:
        event.remove(bind, "after_cursor_execute", _record)
    return statements


def _entry_reads(statements: List[str]) -> int:
    """SELECTs that read the change log: ``part_change_entries`` OR ``part_change_events`` (PR 13, R6: a
    lazy second SELECT on the events table must count against the one-SELECT budget)."""
    return sum(
        1
        for s in statements
        if s.lstrip().upper().startswith("SELECT") and ("part_change_entries" in s or "part_change_events" in s)
    )


def _events_only_reads(statements: List[str]) -> int:
    """SELECTs on ``part_change_events`` that do not also name the entries -- a lazy era read. Must be 0."""
    return sum(
        1
        for s in statements
        if s.lstrip().upper().startswith("SELECT") and "part_change_events" in s and "part_change_entries" not in s
    )


def _writes(statements: List[str]) -> List[str]:
    return [s for s in statements if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]


@pytest.fixture
def wc(db_session: Session) -> WorkCenter:
    return make_work_center(db_session)


# --------------------------------------------------------------------------- the rules


class TestFlagRules:
    def test_an_all_units_change_flags_every_operation_of_every_unit(self, db_session, wc):
        part = _part(db_session)
        first = _work_order(db_session, part, unit="TU-1000-A")
        second = _work_order(db_session, part, unit="TU-1001-A")
        ops = [_operation(db_session, first, wc), _operation(db_session, second, wc)]
        entry = _entry(db_session, part)

        flags = _flags(db_session, [_reload(db_session, op) for op in ops])
        assert {op.id for op in ops} == set(flags)
        flag = flags[ops[0].id][0]
        assert (flag.entry_id, flag.label, flag.title, flag.target) == (
            entry.id,
            f"CL-{entry.id:04d}",
            "Trim item 7-2",
            "drawing",
        )
        assert "description" not in flag.as_payload()

    def test_a_this_unit_only_change_flags_its_own_unit_only(self, db_session, wc):
        part = _part(db_session)
        mine = _operation(db_session, _work_order(db_session, part, unit="TU-1000-A"), wc)
        other = _operation(db_session, _work_order(db_session, part, unit="TU-1001-A"), wc)
        _entry(db_session, part, scope="this_unit_only", unit=" tu-1000-a ")

        flags = _flags(db_session, [_reload(db_session, mine), _reload(db_session, other)])
        assert set(flags) == {mine.id}

    def test_a_component_change_flags_its_component_and_the_main_chain_not_another_component(self, db_session, wc):
        unit_part, component, sibling = _part(db_session), _part(db_session), _part(db_session)
        work_order = _work_order(db_session, unit_part)
        main = _operation(db_session, work_order, wc)
        builds_it = _operation(db_session, work_order, wc, component=component)
        builds_other = _operation(db_session, work_order, wc, component=sibling)
        own_job = _operation(db_session, _work_order(db_session, component), wc)
        _entry(db_session, unit_part, component=component)

        flags = _flags(db_session, [_reload(db_session, op) for op in (main, builds_it, builds_other, own_job)])
        assert set(flags) == {main.id, builds_it.id, own_job.id}
        flag = flags[builds_it.id][0]
        assert (flag.find_number, flag.component_part_number) == ("7-2", component.part_number)

    def test_a_component_change_does_not_flag_another_assembly_that_uses_the_component(self, db_session, wc):
        """Matches verify: the other assembly's job could never clear the badge."""
        unit_part, other_unit, component = _part(db_session), _part(db_session), _part(db_session)
        elsewhere = _operation(db_session, _work_order(db_session, other_unit), wc, component=component)
        _entry(db_session, unit_part, component=component)
        assert _flags(db_session, [_reload(db_session, elsewhere)]) == {}

    def test_a_nest_change_flags_only_the_nest_operation_on_the_nest_tab(self, db_session, wc):
        part = _part(db_session)
        laser = _work_order(db_session, None, unit=None)
        nest_op = _operation(db_session, laser, wc)
        nest = _nest_on(db_session, nest_op)
        plain_laser_op = _operation(db_session, laser, wc)
        unit_op = _operation(db_session, _work_order(db_session, part), wc)
        _entry(db_session, part, nest=nest)

        flags = _flags(db_session, [_reload(db_session, op) for op in (nest_op, plain_laser_op, unit_op)])
        assert set(flags) == {nest_op.id}
        assert flags[nest_op.id][0].target == "nest"

    def test_a_soft_deleted_nest_flags_nothing(self, db_session, wc):
        part = _part(db_session)
        nest_op = _operation(db_session, _work_order(db_session, None, unit=None), wc)
        nest = _nest_on(db_session, nest_op)
        _entry(db_session, part, nest=nest)
        nest.is_deleted = True
        db_session.commit()
        assert _flags(db_session, [_reload(db_session, nest_op)]) == {}

    @pytest.mark.parametrize(
        "status_, kind",
        [
            ("verified", KIND_ENGINEERING_CHANGE),
            ("withdrawn", KIND_ENGINEERING_CHANGE),
            ("superseded", KIND_ENGINEERING_CHANGE),
            ("open", KIND_FLOOR_SUGGESTION),
        ],
    )
    def test_settled_changes_and_suggestions_never_flag(self, db_session, wc, status_, kind):
        part = _part(db_session)
        operation = _operation(db_session, _work_order(db_session, part), wc)
        author = make_user(db_session, role=UserRole.SUPERVISOR)
        _entry(db_session, part, status=status_, kind=kind, author=author)
        assert _flags(db_session, [_reload(db_session, operation)]) == {}

    def test_a_needs_reconfirmation_change_with_no_carry_event_fails_closed(self, db_session, wc):
        """PR 13: a needs_reconfirmation entry flags only an old-revision job, timed by its carry event.
        Without one (impossible through the verbs; a direct row here) it flags nothing at all."""
        part = _part(db_session)
        operation = _operation(db_session, _work_order(db_session, part), wc)
        author = make_user(db_session, role=UserRole.SUPERVISOR)
        _entry(db_session, part, status="needs_reconfirmation", author=author)
        assert _flags(db_session, [_reload(db_session, operation)]) == {}

    def test_a_job_finished_before_the_change_is_not_flagged(self, db_session, wc):
        part = _part(db_session)
        finished = _work_order(db_session, part)
        operation = _operation(db_session, finished, wc)
        entry = _entry(db_session, part)
        finished.actual_end = entry.created_at - timedelta(hours=1)
        db_session.commit()
        assert _flags(db_session, [_reload(db_session, operation)]) == {}
        finished.actual_end = entry.created_at + timedelta(hours=1)
        db_session.commit()
        assert set(_flags(db_session, [_reload(db_session, operation)])) == {operation.id}

    def test_another_companys_entry_never_flags(self, db_session, wc):
        part = _part(db_session)
        operation = _operation(db_session, _work_order(db_session, part), wc)
        ensure_company(db_session, 2)
        # A forged row: company 2's entry naming company 1's part. The read is tenant-scoped.
        _entry(db_session, part, company_id=2)
        assert _flags(db_session, [_reload(db_session, operation)]) == {}
        assert set(_flags(db_session, [_reload(db_session, operation)], company_id=2)) == {operation.id}


class TestBudget:
    def test_an_empty_page_makes_no_query(self, db_session):
        assert (
            _statements(
                db_session, lambda: view.unverified_changes_for_operations(db_session, company_id=1, operations=[])
            )
            == []
        )
        assert view.unverified_changes_for_operations(db_session, company_id=1, operations=[None]) == {}

    def test_one_select_for_a_page_and_nothing_written(self, db_session, wc):
        ops = []
        for _ in range(6):
            part = _part(db_session)
            component = _part(db_session)
            work_order = _work_order(db_session, part)
            ops.append(_operation(db_session, work_order, wc))
            ops.append(_operation(db_session, work_order, wc, component=component))
            _entry(db_session, part)
            _entry(db_session, part, component=component)
            # PR 13: a carried (needs_reconfirmation) entry on every part rides the SAME SELECT.
            _carried(db_session, part)
        laser_op = _operation(db_session, _work_order(db_session, None, unit=None), wc)
        _entry(db_session, _part(db_session), nest=_nest_on(db_session, laser_op))
        db_session.expire_all()
        loaded = (
            db_session.query(WorkOrderOperation)
            .filter(WorkOrderOperation.id.in_([op.id for op in ops + [laser_op]]))
            .all()
        )
        for operation in loaded:  # what every caller's load options already do
            _ = operation.work_order, operation.laser_nest

        result: Dict[int, list] = {}
        statements = _statements(
            db_session,
            lambda: result.update(view.unverified_changes_for_operations(db_session, company_id=1, operations=loaded)),
        )
        assert len(statements) == 1 and _entry_reads(statements) == 1, statements
        assert _events_only_reads(statements) == 0, statements
        assert len(result) == len(loaded)
        # The old-revision jobs carry the carried entries too, from that one statement.
        statuses = {flag.status for flags in result.values() for flag in flags}
        assert statuses == {"recorded", "needs_reconfirmation"}


# --------------------------------------------------------------------------- floor payloads


def _clock_in(db: Session, user: User, operation: WorkOrderOperation) -> None:
    db.add(
        TimeEntry(
            user_id=user.id,
            work_order_id=operation.work_order_id,
            operation_id=operation.id,
            work_center_id=operation.work_center_id,
            entry_type=TimeEntryType.RUN,
            clock_in=datetime.utcnow() - timedelta(minutes=5),
            company_id=user.company_id,
        )
    )
    db.commit()


def _row(rows: list, operation_id: int) -> dict:
    return next(row for row in rows if row["operation_id"] == operation_id)


class TestFloorPayloads:
    def test_the_station_queue_and_held_rows_carry_label_and_title_never_the_description(self, client, db_session, wc):
        part = _part(db_session)
        queued = _operation(db_session, _work_order(db_session, part), wc)
        held = _operation(
            db_session, _work_order(db_session, part, unit="TU-1001-A"), wc, status=OperationStatus.ON_HOLD
        )
        plain = _operation(db_session, _work_order(db_session, _part(db_session)), wc)
        entry = _entry(db_session, part)
        station = make_kiosk_station(db_session, work_center=wc)
        audits_before = db_session.query(AuditLog).count()
        events_before = db_session.query(PartChangeEvent).count()

        response = client.get(queue_url(wc.id), headers=bearer(kiosk_token_for(station)))
        assert response.status_code == 200, response.text
        body = response.json()
        assert SECRET not in response.text
        expected = [
            {
                "entry_id": entry.id,
                "part_id": entry.part_id,
                "label": f"CL-{entry.id:04d}",
                "title": "Trim item 7-2",
                "scope": "all_units",
                "target": "drawing",
                "version": 1,
                "find_number": None,
                "component_part_number": None,
                "recorded_on": "2026-12-10",
                "status": "recorded",
                "revision": "A",
            }
        ]
        assert _row(body["queue"], queued.id)["engineering_changes"] == expected
        assert _row(body["held"], held.id)["engineering_changes"] == expected
        assert _row(body["queue"], plain.id)["engineering_changes"] == []
        db_session.expire_all()
        assert db_session.query(AuditLog).count() == audits_before
        assert db_session.query(PartChangeEvent).count() == events_before

    def test_the_queue_reads_the_change_log_once_whatever_the_card_count(self, client, db_session, wc):
        headers = user_headers(make_user(db_session, role=UserRole.OPERATOR))
        part = _part(db_session)
        _operation(db_session, _work_order(db_session, part), wc)
        _entry(db_session, part)
        db_session.expire_all()
        one = _statements(db_session, lambda: client.get(queue_url(wc.id), headers=headers))
        for _ in range(8):
            other = _part(db_session)
            _operation(db_session, _work_order(db_session, other), wc)
            _entry(db_session, other)
        db_session.expire_all()
        nine = _statements(db_session, lambda: client.get(queue_url(wc.id), headers=headers))
        assert _entry_reads(one) == 1
        assert _entry_reads(nine) == 1
        assert _events_only_reads(one) == _events_only_reads(nine) == 0

    def test_my_active_job_carries_part_id_and_the_flags(self, client, db_session, wc):
        part = _part(db_session)
        operation = _operation(db_session, _work_order(db_session, part), wc)
        entry = _entry(db_session, part, title=None)
        operator = make_user(db_session, role=UserRole.OPERATOR)
        _clock_in(db_session, operator, operation)

        response = client.get(ACTIVE_JOB_URL, headers=user_headers(operator))
        assert response.status_code == 200, response.text
        job = response.json()["active_job"]
        assert job["part_id"] == part.id
        assert [flag["entry_id"] for flag in job["engineering_changes"]] == [entry.id]
        assert job["engineering_changes"][0]["title"] is None
        assert SECRET not in response.text

    def test_the_documents_read_splits_the_flags_by_tab(self, client, db_session, wc):
        part = _part(db_session)
        operation = _operation(db_session, _work_order(db_session, part), wc)
        nest = _nest_on(db_session, operation)
        unit_change = _entry(db_session, part)
        nest_change = _entry(db_session, part, nest=nest)
        operator = make_user(db_session, role=UserRole.OPERATOR)

        response = client.get(f"{API}/shop-floor/operations/{operation.id}/documents", headers=user_headers(operator))
        assert response.status_code == 200, response.text
        changes = response.json()["changes"]
        assert [flag["entry_id"] for flag in changes["drawing"]] == [unit_change.id]
        assert [flag["entry_id"] for flag in changes["nest"]] == [nest_change.id]
        assert SECRET not in response.text

    def test_the_first_verification_clears_every_later_unit(self, client, db_session, wc):
        part = _part(db_session)
        first = _work_order(db_session, part, unit="TU-1000-A")
        later = _operation(db_session, _work_order(db_session, part, unit="TU-1001-A"), wc)
        author = make_user(db_session, role=UserRole.MANAGER)
        entry = _entry(db_session, part, author=author)
        headers = user_headers(make_user(db_session, role=UserRole.OPERATOR))
        assert _row(client.get(queue_url(wc.id), headers=headers).json()["queue"], later.id)["engineering_changes"]

        supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
        verified = client.post(
            f"{API}/part-change-log/{entry.id}/verify",
            headers=user_headers(supervisor),
            json={"expected_version": 1, "work_order_id": first.id},
        )
        assert verified.status_code == 200, verified.text
        assert (
            _row(client.get(queue_url(wc.id), headers=headers).json()["queue"], later.id)["engineering_changes"] == []
        )


# --------------------------------------------------------------------------- the office chip


def _office(client, user: User, work_order_id: int, headers: Optional[dict] = None):
    return client.get(
        f"{API}/part-change-log/work-orders/{work_order_id}/unverified", headers=headers or user_headers(user)
    )


class TestOfficeChip:
    def test_lists_what_flags_the_job_with_the_full_entry(self, client, db_session, wc):
        part, component = _part(db_session), _part(db_session)
        work_order = _work_order(db_session, part)
        _operation(db_session, work_order, wc, component=component)
        whole = _entry(db_session, part)
        on_component = _entry(db_session, part, component=component)
        _entry(db_session, part, status="withdrawn")
        _entry(db_session, part, scope="this_unit_only", unit="TU-1001-A")
        supervisor = make_user(db_session, role=UserRole.SUPERVISOR)

        response = _office(client, supervisor, work_order.id)
        assert response.status_code == 200, response.text
        body = response.json()
        assert [item["id"] for item in body["items"]] == [whole.id, on_component.id]
        assert body["items"][0]["description"] == SECRET  # the office sees the whole entry
        assert body["can_verify"] is True
        assert body["verify_blocked_reason"] is None
        assert (body["work_order_number"], body["unit_number"]) == (work_order.work_order_number, "TU-1000-A")

    def test_a_job_with_no_operations_still_shows_a_whole_unit_change(self, client, db_session):
        part = _part(db_session)
        work_order = _work_order(db_session, part)
        entry = _entry(db_session, part)
        body = _office(client, make_user(db_session, role=UserRole.OPERATOR), work_order.id).json()
        assert [item["id"] for item in body["items"]] == [entry.id]
        assert body["can_verify"] is False

    def test_a_laser_job_shows_its_nest_changes(self, client, db_session, wc):
        laser = _work_order(db_session, None, unit=None)
        nest = _nest_on(db_session, _operation(db_session, laser, wc))
        entry = _entry(db_session, _part(db_session), nest=nest)
        body = _office(client, make_user(db_session, role=UserRole.QUALITY), laser.id).json()
        assert [item["id"] for item in body["items"]] == [entry.id]

    def test_a_draft_job_says_why_it_cannot_verify(self, client, db_session):
        part = _part(db_session)
        draft = _work_order(db_session, part, status=WorkOrderStatus.DRAFT)
        _entry(db_session, part)
        body = _office(client, make_user(db_session, role=UserRole.SUPERVISOR), draft.id).json()
        assert len(body["items"]) == 1
        assert "draft" in body["verify_blocked_reason"]

    def test_a_badge_only_session_cannot_verify(self, client, db_session):
        part = _part(db_session)
        work_order = _work_order(db_session, part)
        supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
        badge_only = bearer(
            create_access_token(subject=supervisor.id, company_id=supervisor.company_id, auth_methods=["badge"])
        )
        assert _office(client, supervisor, work_order.id, headers=badge_only).json()["can_verify"] is False

    def test_another_companys_or_a_deleted_job_is_404(self, client, db_session):
        part = _part(db_session)
        work_order = _work_order(db_session, part)
        _entry(db_session, part)
        outsider = make_user(db_session, role=UserRole.ADMIN, company_id=2)
        assert _office(client, outsider, work_order.id).status_code == 404
        work_order.is_deleted = True
        db_session.commit()
        assert _office(client, make_user(db_session, role=UserRole.ADMIN), work_order.id).status_code == 404

    def test_the_read_writes_nothing(self, client, db_session):
        part = _part(db_session)
        work_order = _work_order(db_session, part)
        _entry(db_session, part)
        user = make_user(db_session, role=UserRole.SUPERVISOR)
        db_session.expire_all()
        statements = _statements(db_session, lambda: _office(client, user, work_order.id))
        assert _writes(statements) == []


class TestWorkOrderDetail:
    def test_the_work_order_read_carries_each_flagging_change_once(self, client, db_session, wc):
        part, component = _part(db_session), _part(db_session)
        work_order = _work_order(db_session, part)
        for _ in range(3):  # three operations that all match the same whole-unit change
            _operation(db_session, work_order, wc, component=component)
        whole = _entry(db_session, part)
        on_component = _entry(db_session, part, component=component)
        _entry(db_session, part, status="withdrawn")
        user = make_user(db_session, role=UserRole.SUPERVISOR)

        response = client.get(f"{API}/work-orders/{work_order.id}", headers=user_headers(user))
        assert response.status_code == 200, response.text
        flags = response.json()["engineering_changes"]
        assert [flag["entry_id"] for flag in flags] == [whole.id, on_component.id]
        assert flags[1]["component_part_number"] == component.part_number
        assert SECRET not in response.text

        by_number = client.get(
            f"{API}/work-orders/by-number/{work_order.work_order_number}", headers=user_headers(user)
        )
        assert [flag["entry_id"] for flag in by_number.json()["engineering_changes"]] == [whole.id, on_component.id]

    def test_a_clean_job_carries_an_empty_list_and_the_list_route_none(self, client, db_session, wc):
        work_order = _work_order(db_session, _part(db_session))
        _operation(db_session, work_order, wc)
        headers = user_headers(make_user(db_session, role=UserRole.SUPERVISOR))
        assert client.get(f"{API}/work-orders/{work_order.id}", headers=headers).json()["engineering_changes"] == []
        listed = client.get(f"{API}/work-orders/", headers=headers)
        assert listed.status_code == 200, listed.text
        rows = listed.json()
        rows = rows["items"] if isinstance(rows, dict) else rows
        assert all(row.get("engineering_changes") is None for row in rows)
