"""PR 5b matrix: the "changed -- verify" badge never promises what verify refuses, and the rows the
first suite left open (pr5map.txt section D, "Flags" and the /kiosk verify rows).

Pinned here:

* **Badge <=> verify agreement.** Over a universe of jobs (the unit, a second unit, the component's
  own job, a sibling component's job, another assembly using the component, the part-less laser job
  cutting the nest, a job finished before the change) and every entry shape (whole unit, this unit
  only, component, nest), a change that flags a released job's work-order chip ALWAYS verifies on
  that job, with the flag's own ``version`` as ``expected_version``. The only jobs verify accepts that
  the badge does not show are named here, so a drift either way is a red test, not a surprise.
* **Draft / cancelled jobs** still show the chip, and the office ``verify_blocked_reason`` is the
  verify verb's 409 text, byte for byte.
* **The single /kiosk verify (owner Q1/Q2)** -- a badge-only Supervisor is refused with the 4a text
  and the flag stays; badge+PIN verifies from the flag payload and the badge clears; a crew-station
  badge token sees the flag on my-active-job but is fenced off both the verify verb and the office read.
* **Budget** -- a 30-card queue (queued + held, nests and components mixed) reads the change log once;
  each pure read leaves nothing pending in the session.
* **Tenancy** -- the documents read and the work-order read of another company's job are 404, and a
  station of company 2 never sees company 1's changes.
* **The pure rule** -- ``flag_target`` on transient rows: a nest entry whose nest a re-import deleted
  flags nothing, a part-less job never flags by part, a nest change never flags by part.

Every name is synthetic (ZZ-*-TEST-*, TU-1000-A / TU-1001-A).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Set, Tuple

import pytest
from sqlalchemy.orm import Session

from app.core.floor_pin import floor_pin_stamp, hash_floor_pin
from app.core.security import create_access_token
from app.models.part_change import KIND_ENGINEERING_CHANGE, KIND_FLOOR_SUGGESTION, PartChangeEntry
from app.models.user import User, UserRole
from app.models.work_order import OperationStatus, WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.services import part_change_floor_view as view
from app.services.part_change_service import BADGE_ONLY_DETAIL
from tests.api.kiosk_test_helpers import (
    bearer,
    kiosk_token_for,
    make_kiosk_station,
    make_user,
    make_work_center,
    mint_badge_token,
    queue_url,
    user_headers,
)
from tests.api.test_part_change_floor_badge import (
    ACTIVE_JOB_URL,
    API,
    SECRET,
    _clock_in,
    _entry,
    _entry_reads,
    _flags,
    _nest_on,
    _operation,
    _part,
    _reload,
    _row,
    _statements,
    _work_order,
    _writes,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

PIN = "482913"


@pytest.fixture
def wc(db_session: Session):
    return make_work_center(db_session)


def _verify(client, headers: dict, entry_id: int, version: int, work_order_id: int):
    return client.post(
        f"{API}/part-change-log/{entry_id}/verify",
        headers=headers,
        json={"expected_version": version, "work_order_id": work_order_id},
    )


def _wo_flags(client, headers: dict, work_order_id: int) -> Dict[int, dict]:
    response = client.get(f"{API}/work-orders/{work_order_id}", headers=headers)
    assert response.status_code == 200, response.text
    return {flag["entry_id"]: flag for flag in response.json()["engineering_changes"]}


def _status(db: Session, entry_id: int) -> str:
    db.expire_all()
    return db.get(PartChangeEntry, entry_id).status


def _badge_pin_headers(db: Session, user: User) -> dict:
    user.floor_pin_hash = hash_floor_pin(PIN)
    user.floor_pin_set_at = datetime.utcnow()
    db.commit()
    db.refresh(user)
    return bearer(
        create_access_token(
            subject=user.id,
            company_id=user.company_id,
            auth_methods=["badge", "pin"],
            pin_set_stamp=floor_pin_stamp(user.floor_pin_set_at),
        )
    )


def _badge_only_headers(user: User) -> dict:
    return bearer(create_access_token(subject=user.id, company_id=user.company_id, auth_methods=["badge"]))


# --------------------------------------------------------------------------- badge <=> verify


SHAPES = ("whole", "this_unit", "other_unit", "component", "nest")
JOBS = ("unit", "second_unit", "component_own", "sibling_own", "other_assembly", "laser", "finished")

# What the badge shows (the work-order chip). Derived by hand from the rules, not from the code.
EXPECTED_FLAGGED: Set[Tuple[str, str]] = {
    ("whole", "unit"),
    ("whole", "second_unit"),
    ("this_unit", "unit"),
    ("other_unit", "second_unit"),
    ("component", "unit"),
    ("component", "second_unit"),
    ("component", "component_own"),
    ("nest", "laser"),
}

# Where verify accepts but the badge deliberately stays off: a nest change is shown only on the
# operation that cuts the nest, yet verify also accepts any job for the entry's part (D4 "a job for
# the entry's part"). Seeing it there is allowed; nagging every assembly job about a nest is not.
VERIFY_ONLY: Set[Tuple[str, str]] = {
    ("nest", "unit"),
    ("nest", "second_unit"),
}


class _World:
    def __init__(self, db: Session):
        self.db = db
        wc = make_work_center(db)
        self.unit_part = _part(db)
        self.component = _part(db)
        self.sibling = _part(db)
        other_assembly = _part(db)
        self.jobs: Dict[str, WorkOrder] = {
            "unit": _work_order(db, self.unit_part, unit="TU-1000-A"),
            "second_unit": _work_order(db, self.unit_part, unit="TU-1001-A"),
            "component_own": _work_order(db, self.component, unit="TU-1000-A"),
            "sibling_own": _work_order(db, self.sibling, unit="TU-1000-A"),
            "other_assembly": _work_order(db, other_assembly, unit="TU-1000-A"),
            "laser": _work_order(db, None, unit=None),
            "finished": _work_order(db, self.unit_part, unit="TU-1000-A", status=WorkOrderStatus.COMPLETE),
        }
        unit = self.jobs["unit"]
        _operation(db, unit, wc)
        _operation(db, unit, wc, component=self.component)
        _operation(db, unit, wc, component=self.sibling)
        _operation(db, self.jobs["second_unit"], wc)
        for name in ("component_own", "sibling_own", "finished"):
            _operation(db, self.jobs[name], wc)
        _operation(db, self.jobs["other_assembly"], wc, component=self.component)
        self.nest = _nest_on(db, _operation(db, self.jobs["laser"], wc))
        # Finished long before any entry here is recorded.
        self.jobs["finished"].actual_end = datetime(2020, 1, 1)
        db.commit()
        self.author = make_user(db, role=UserRole.MANAGER)
        self.verifier = make_user(db, role=UserRole.SUPERVISOR)

    def entry(self, shape: str) -> PartChangeEntry:
        kwargs: dict = {}
        if shape == "this_unit":
            kwargs = {"scope": "this_unit_only", "unit": "TU-1000-A"}
        elif shape == "other_unit":
            kwargs = {"scope": "this_unit_only", "unit": "TU-1001-A"}
        elif shape == "component":
            kwargs = {"component": self.component}
        elif shape == "nest":
            kwargs = {"nest": self.nest}
        return _entry(self.db, self.unit_part, author=self.author, **kwargs)


class TestBadgeMatchesVerify:
    def test_every_badge_verifies_and_every_other_verify_is_named(self, client, db_session):
        world = _World(db_session)
        headers = user_headers(world.verifier)
        flagged: Set[Tuple[str, str]] = set()
        accepted: Set[Tuple[str, str]] = set()
        for shape in SHAPES:
            for job in JOBS:
                entry = world.entry(shape)  # a fresh entry per pair: a verification settles it
                work_order = world.jobs[job]
                flags = _wo_flags(client, headers, work_order.id)
                if entry.id in flags:
                    flagged.add((shape, job))
                    assert SECRET not in str(flags[entry.id])
                version = flags[entry.id]["version"] if entry.id in flags else entry.version
                response = _verify(client, headers, entry.id, version, work_order.id)
                if response.status_code == 200:
                    accepted.add((shape, job))
                else:
                    assert response.status_code in (409, 422), (shape, job, response.text)
                    assert _status(db_session, entry.id) == "recorded"

        assert flagged == EXPECTED_FLAGGED
        assert flagged <= accepted, sorted(flagged - accepted)  # a badge is never one verify refuses
        assert accepted - flagged == VERIFY_ONLY

    def test_the_operation_badge_is_a_subset_of_the_work_order_chip(self, client, db_session):
        """The kiosk card and the office chip read one rule: no operation flags a change its job's chip omits."""
        world = _World(db_session)
        entries = {shape: world.entry(shape) for shape in SHAPES}
        headers = user_headers(world.verifier)
        for job, work_order in world.jobs.items():
            operations = db_session.query(WorkOrderOperation).filter_by(work_order_id=work_order.id).all()
            per_op = _flags(db_session, operations)
            op_entries = {flag.entry_id for flags in per_op.values() for flag in flags}
            chip = set(_wo_flags(client, headers, work_order.id))
            assert op_entries <= chip, job
            # Every operation of a job flagged by a whole-unit change carries it.
            if entries["whole"].id in chip:
                assert all(entries["whole"].id in {f.entry_id for f in per_op.get(op.id, [])} for op in operations)

    def test_the_flag_version_tracks_an_edit_and_is_the_verify_expected_version(self, client, db_session, wc):
        part = _part(db_session)
        operation = _operation(db_session, _work_order(db_session, part), wc)
        author = make_user(db_session, role=UserRole.MANAGER)
        entry = _entry(db_session, part, author=author)
        entry.version = 3  # two edits later
        db_session.commit()
        operator = make_user(db_session, role=UserRole.OPERATOR)
        flag = _row(client.get(queue_url(wc.id), headers=user_headers(operator)).json()["queue"], operation.id)[
            "engineering_changes"
        ][0]
        assert flag["version"] == 3
        supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
        assert _verify(client, user_headers(supervisor), entry.id, 1, operation.work_order_id).status_code == 409
        assert _verify(client, user_headers(supervisor), entry.id, 3, operation.work_order_id).status_code == 200


class TestUnbuiltJobs:
    @pytest.mark.parametrize("status_", [WorkOrderStatus.DRAFT, WorkOrderStatus.CANCELLED])
    def test_the_chip_still_shows_and_its_reason_is_the_verify_refusal_verbatim(self, client, db_session, status_):
        part = _part(db_session)
        job = _work_order(db_session, part, status=status_)
        author = make_user(db_session, role=UserRole.MANAGER)
        entry = _entry(db_session, part, author=author)
        supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
        office = client.get(f"{API}/part-change-log/work-orders/{job.id}/unverified", headers=user_headers(supervisor))
        assert office.status_code == 200, office.text
        body = office.json()
        assert [item["id"] for item in body["items"]] == [entry.id]
        refused = _verify(client, user_headers(supervisor), entry.id, 1, job.id)
        assert refused.status_code == 409
        assert body["verify_blocked_reason"] == refused.json()["detail"]
        assert _status(db_session, entry.id) == "recorded"


# --------------------------------------------------------------------------- the single /kiosk verify


class TestKioskVerify:
    def _running(self, db: Session, wc):
        part = _part(db)
        operation = _operation(db, _work_order(db, part), wc, status=OperationStatus.IN_PROGRESS)
        author = make_user(db, role=UserRole.MANAGER)
        entry = _entry(db, part, author=author)
        supervisor = make_user(db, role=UserRole.SUPERVISOR)
        _clock_in(db, supervisor, operation)
        return operation, entry, supervisor

    def _job_flags(self, client, headers: dict) -> List[dict]:
        response = client.get(ACTIVE_JOB_URL, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()["active_job"]["engineering_changes"]

    def test_a_badge_only_supervisor_sees_the_flag_but_cannot_clear_it(self, client, db_session, wc):
        operation, entry, supervisor = self._running(db_session, wc)
        headers = _badge_only_headers(supervisor)
        flag = self._job_flags(client, headers)[0]
        refused = _verify(client, headers, flag["entry_id"], flag["version"], operation.work_order_id)
        assert refused.status_code == 403
        assert refused.json()["detail"] == BADGE_ONLY_DETAIL
        assert _status(db_session, entry.id) == "recorded"
        assert [f["entry_id"] for f in self._job_flags(client, headers)] == [entry.id]

    def test_badge_and_pin_verifies_from_the_flag_payload_and_the_badge_clears(self, client, db_session, wc):
        operation, entry, supervisor = self._running(db_session, wc)
        headers = _badge_pin_headers(db_session, supervisor)
        flag = self._job_flags(client, headers)[0]
        verified = _verify(client, headers, flag["entry_id"], flag["version"], operation.work_order_id)
        assert verified.status_code == 200, verified.text
        assert verified.json()["verified_unit_number"] == "TU-1000-A"
        assert self._job_flags(client, headers) == []

    def test_a_crew_station_badge_sees_the_flag_and_is_fenced_off_verify_and_the_office_read(
        self, client, db_session, wc
    ):
        """Owner Q2: never on the crew station -- the badge token's path fence holds, whatever the role."""
        operation, entry, supervisor = self._running(db_session, wc)
        station = make_kiosk_station(db_session, work_center=wc)
        minted = mint_badge_token(client, kiosk_token_for(station), supervisor.employee_id)
        assert minted.status_code == 200, minted.text
        crew = bearer(minted.json()["access_token"])

        assert [f["entry_id"] for f in self._job_flags(client, crew)] == [entry.id]
        assert _verify(client, crew, entry.id, 1, operation.work_order_id).status_code == 403
        office = client.get(f"{API}/part-change-log/work-orders/{operation.work_order_id}/unverified", headers=crew)
        assert office.status_code == 403
        assert _status(db_session, entry.id) == "recorded"

    def test_an_api_token_reads_the_office_chip_but_may_not_verify(self, client, db_session):
        part = _part(db_session)
        job = _work_order(db_session, part)
        author = make_user(db_session, role=UserRole.MANAGER)
        entry = _entry(db_session, part, author=author)
        admin = make_user(db_session, role=UserRole.ADMIN)
        holder = make_user(db_session, role=UserRole.SUPERVISOR)
        minted = client.post(
            f"{API}/api-tokens/", json={"user_id": holder.id, "label": "bot"}, headers=user_headers(admin)
        )
        assert minted.status_code == 201, minted.text
        token = bearer(minted.json()["token"])

        office = client.get(f"{API}/part-change-log/work-orders/{job.id}/unverified", headers=token)
        assert office.status_code == 200, office.text
        assert office.json()["can_verify"] is False
        assert [item["id"] for item in office.json()["items"]] == [entry.id]
        assert _verify(client, token, entry.id, 1, job.id).status_code == 403
        assert _status(db_session, entry.id) == "recorded"


# --------------------------------------------------------------------------- budget and purity


class TestBudgetAtScale:
    def test_a_thirty_card_queue_reads_the_change_log_once(self, client, db_session, wc):
        for index in range(30):
            part = _part(db_session)
            status_ = OperationStatus.ON_HOLD if index % 5 == 0 else OperationStatus.READY
            job = _work_order(db_session, part, unit="TU-1000-A" if index % 2 else "TU-1001-A")
            component = _part(db_session) if index % 3 == 0 else None
            operation = _operation(db_session, job, wc, component=component, status=status_)
            if index % 7 == 0:
                _entry(db_session, part, nest=_nest_on(db_session, operation), scope="this_unit_only", unit="TU-1000-A")
            _entry(db_session, part, component=component, scope="this_unit_only", unit="TU-1000-A")
        station = make_kiosk_station(db_session, work_center=wc)
        db_session.expire_all()

        captured: Dict[str, object] = {}

        def _poll() -> None:
            captured["response"] = client.get(queue_url(wc.id), headers=bearer(kiosk_token_for(station)))

        statements = _statements(db_session, _poll)
        response = captured["response"]
        assert response.status_code == 200, response.text
        body = response.json()
        cards = body["queue"] + body["held"]
        assert len(cards) == 30
        assert _entry_reads(statements) == 1
        assert not [s for s in _writes(statements) if "part_change" in s or "audit_log" in s]
        # Only the TU-1000-A jobs carry their this-unit-only change.
        flagged = [card for card in cards if card["engineering_changes"]]
        assert len(flagged) == 15
        assert all(card["unit_number"] == "TU-1000-A" for card in flagged)
        assert SECRET not in response.text

    def test_the_pure_reads_leave_nothing_pending_in_the_session(self, db_session, wc):
        part, component = _part(db_session), _part(db_session)
        job = _work_order(db_session, part)
        operations = [_operation(db_session, job, wc), _operation(db_session, job, wc, component=component)]
        _nest_on(db_session, operations[0])
        _entry(db_session, part)
        _entry(db_session, part, component=component)
        db_session.expire_all()
        loaded = [_reload(db_session, op) for op in operations]
        work_order = db_session.get(WorkOrder, job.id)

        def _reads() -> None:
            view.unverified_changes_for_operations(db_session, company_id=1, operations=loaded)
            view.work_order_change_flags(db_session, company_id=1, work_order=work_order, operations=loaded)
            view.unverified_entries_for_work_order(db_session, company_id=1, work_order=work_order)

        statements = _statements(db_session, _reads)
        assert _writes(statements) == []
        assert not db_session.new and not db_session.deleted
        assert not [obj for obj in db_session.dirty if db_session.is_modified(obj)]


# --------------------------------------------------------------------------- tenancy


class TestTenancy:
    def test_another_companys_documents_and_work_order_reads_are_404(self, client, db_session, wc):
        part = _part(db_session)
        job = _work_order(db_session, part)
        operation = _operation(db_session, job, wc)
        _entry(db_session, part)
        outsider = user_headers(make_user(db_session, role=UserRole.ADMIN, company_id=2))
        documents = client.get(f"{API}/shop-floor/operations/{operation.id}/documents", headers=outsider)
        assert documents.status_code == 404
        assert client.get(f"{API}/work-orders/{job.id}", headers=outsider).status_code == 404
        assert SECRET not in documents.text

    def test_a_station_of_another_company_sees_only_its_own_changes(self, client, db_session):
        mine_wc = make_work_center(db_session)
        theirs_wc = make_work_center(db_session, company_id=2)
        mine_part = _part(db_session)
        theirs_part = _part(db_session, company_id=2)
        mine = _operation(db_session, _work_order(db_session, mine_part), mine_wc)
        theirs = _operation(db_session, _work_order(db_session, theirs_part), theirs_wc)
        mine_entry = _entry(db_session, mine_part)
        theirs_entry = _entry(db_session, theirs_part)

        their_station = make_kiosk_station(db_session, company_id=2, work_center=theirs_wc)
        body = client.get(queue_url(theirs_wc.id), headers=bearer(kiosk_token_for(their_station))).json()
        assert [f["entry_id"] for f in _row(body["queue"], theirs.id)["engineering_changes"]] == [theirs_entry.id]
        assert mine.id not in {row["operation_id"] for row in body["queue"]}
        # Company 2's station cannot read company 1's work-center queue at all.
        assert client.get(queue_url(mine_wc.id), headers=bearer(kiosk_token_for(their_station))).status_code in (
            403,
            404,
        )
        own = client.get(queue_url(mine_wc.id), headers=user_headers(make_user(db_session))).json()
        assert [f["entry_id"] for f in _row(own["queue"], mine.id)["engineering_changes"]] == [mine_entry.id]


# --------------------------------------------------------------------------- the pure rule


def _transient_entry(**overrides) -> PartChangeEntry:
    values = dict(
        part_id=10,
        kind=KIND_ENGINEERING_CHANGE,
        status="recorded",
        scope="all_units",
        unit_number=None,
        component_part_id=None,
        laser_nest_id=None,
        laser_nest_revision_id=None,
        created_at=datetime(2026, 12, 10, 12, 0),
        occurred_on=date(2026, 12, 10),
    )
    values.update(overrides)
    return PartChangeEntry(**values)


def _transient_job(part_id: Optional[int] = 10, unit: Optional[str] = "TU-1000-A", actual_end=None) -> WorkOrder:
    return WorkOrder(part_id=part_id, unit_number=unit, actual_end=actual_end)


@pytest.mark.unit
class TestFlagTargetRule:
    def test_a_nest_entry_whose_nest_a_reimport_deleted_flags_nothing(self):
        entry = _transient_entry(laser_nest_id=None, laser_nest_revision_id=77)
        job = _transient_job()
        assert view.flag_target(entry, job, component_part_id=None, nest_id=None) is None
        assert view.flag_target(entry, job, component_part_id=None, nest_id=5) is None

    def test_a_nest_change_never_flags_by_part(self):
        entry = _transient_entry(laser_nest_id=5)
        assert view.flag_target(entry, _transient_job(), component_part_id=None, nest_id=None) is None
        assert view.flag_target(entry, _transient_job(), component_part_id=None, nest_id=6) is None
        assert view.flag_target(entry, _transient_job(part_id=None), component_part_id=None, nest_id=5) == "nest"

    def test_a_part_less_job_never_flags_by_part(self):
        assert (
            view.flag_target(_transient_entry(), _transient_job(part_id=None), component_part_id=None, nest_id=None)
            is None
        )

    @pytest.mark.parametrize("unit", [None, "", "TU-1001-A"])
    def test_this_unit_only_needs_the_jobs_own_unit(self, unit):
        entry = _transient_entry(scope="this_unit_only", unit_number="TU-1000-A")
        assert view.flag_target(entry, _transient_job(unit=unit), component_part_id=None, nest_id=None) is None
        assert (
            view.flag_target(entry, _transient_job(unit="tu-1000-a "), component_part_id=None, nest_id=None)
            == "drawing"
        )

    def test_a_job_finished_at_the_instant_of_recording_is_still_flagged(self):
        entry = _transient_entry()
        at = entry.created_at
        assert view.flag_target(entry, _transient_job(actual_end=at), component_part_id=None, nest_id=None) == "drawing"

    def test_a_tz_aware_finish_compares_as_utc_and_never_raises(self):
        """Naive UTC columns, but the poll must not 500 if a tz-aware value is in a live session."""
        entry = _transient_entry()  # created 2026-12-10 12:00 naive UTC
        before = datetime(2026, 12, 10, 6, 0, tzinfo=timezone(timedelta(hours=-6)))  # 12:00 UTC: not before
        earlier = datetime(2026, 12, 10, 5, 59, tzinfo=timezone(timedelta(hours=-6)))  # 11:59 UTC
        assert view.flag_target(entry, _transient_job(actual_end=before), component_part_id=None, nest_id=None) == (
            "drawing"
        )
        assert view.flag_target(entry, _transient_job(actual_end=earlier), component_part_id=None, nest_id=None) is None

    @pytest.mark.parametrize(
        "kind, status_",
        [
            (KIND_FLOOR_SUGGESTION, "recorded"),
            (KIND_ENGINEERING_CHANGE, "verified"),
            (KIND_ENGINEERING_CHANGE, "withdrawn"),
            (KIND_ENGINEERING_CHANGE, "superseded"),
        ],
    )
    def test_only_a_recorded_engineering_change_flags(self, kind, status_):
        entry = _transient_entry(kind=kind, status=status_)
        assert view.flag_target(entry, _transient_job(), component_part_id=None, nest_id=None) is None

    # ---- PR 13: needs_reconfirmation flags an OLD-revision job only (part_change_era) -----------------

    CARRY_AT = datetime(2026, 12, 11, 12, 0)

    def _era_job(self, *, released_at=None, created_at=None, status=WorkOrderStatus.RELEASED, **kw) -> WorkOrder:
        job = _transient_job(**kw)
        job.status, job.released_at, job.created_at = status, released_at, created_at
        return job

    def _target(self, entry, job, *, carry_at=CARRY_AT, verified_since=False, component=None, nest=None):
        return view.flag_target(
            entry,
            job,
            component_part_id=component,
            nest_id=nest,
            carry_at=carry_at,
            verified_since=verified_since,
        )

    def test_needs_reconfirmation_flags_a_job_released_before_the_carry_only(self):
        entry = _transient_entry(status="needs_reconfirmation")
        old = self._era_job(released_at=self.CARRY_AT - timedelta(days=1))
        new = self._era_job(released_at=self.CARRY_AT + timedelta(minutes=1))
        at = self._era_job(released_at=self.CARRY_AT)
        assert self._target(entry, old) == "drawing"
        assert self._target(entry, new) is None
        assert self._target(entry, at) is None  # strictly before

    def test_needs_reconfirmation_falls_back_to_created_at_on_a_legacy_non_draft_job(self):
        entry = _transient_entry(status="needs_reconfirmation")
        legacy = self._era_job(created_at=self.CARRY_AT - timedelta(days=3), status=WorkOrderStatus.IN_PROGRESS)
        assert self._target(entry, legacy) == "drawing"
        younger = self._era_job(created_at=self.CARRY_AT + timedelta(days=1), status=WorkOrderStatus.IN_PROGRESS)
        assert self._target(entry, younger) is None

    def test_a_draft_is_never_old_revision_work(self):
        entry = _transient_entry(status="needs_reconfirmation")
        draft = self._era_job(created_at=self.CARRY_AT - timedelta(days=3), status=WorkOrderStatus.DRAFT)
        assert self._target(entry, draft) is None
        # Even a draft that still carries an old release stamp (resumed / PUT back to draft).
        sent_back = self._era_job(released_at=self.CARRY_AT - timedelta(days=3), status=WorkOrderStatus.DRAFT)
        assert self._target(entry, sent_back) is None

    def test_no_carry_instant_or_an_old_job_verification_flags_nothing(self):
        entry = _transient_entry(status="needs_reconfirmation")
        old = self._era_job(released_at=self.CARRY_AT - timedelta(days=1))
        assert self._target(entry, old, carry_at=None) is None
        assert self._target(entry, old, verified_since=True) is None
        # A recorded entry ignores both era facts: still revision-blind.
        recorded = _transient_entry()
        new = self._era_job(released_at=self.CARRY_AT + timedelta(days=1))
        assert self._target(recorded, new, carry_at=None) == "drawing"
        assert self._target(recorded, new, verified_since=True) == "drawing"

    def test_a_tz_aware_release_stamp_compares_as_utc_and_never_raises(self):
        entry = _transient_entry(status="needs_reconfirmation")
        # 11:59 UTC and 12:00 UTC, written at -06:00.
        before = datetime(2026, 12, 11, 5, 59, tzinfo=timezone(timedelta(hours=-6)))
        same = datetime(2026, 12, 11, 6, 0, tzinfo=timezone(timedelta(hours=-6)))
        assert self._target(entry, self._era_job(released_at=before)) == "drawing"
        assert self._target(entry, self._era_job(released_at=same)) is None
        aware_carry = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        assert self._target(entry, self._era_job(released_at=before), carry_at=aware_carry) == "drawing"

    def test_finished_before_and_the_link_rules_still_apply_on_old_jobs(self):
        old_at = self.CARRY_AT - timedelta(days=1)
        whole = _transient_entry(status="needs_reconfirmation")
        finished = self._era_job(released_at=old_at, actual_end=whole.created_at - timedelta(hours=1))
        assert self._target(whole, finished) is None
        component = _transient_entry(status="needs_reconfirmation", component_part_id=20)
        own_job = self._era_job(released_at=old_at, part_id=20)
        assert self._target(component, own_job) == "drawing"
        assert self._target(component, self._era_job(released_at=old_at), component=21) is None
        assert self._target(component, self._era_job(released_at=old_at + timedelta(days=2), part_id=20)) is None
        nest = _transient_entry(status="needs_reconfirmation", laser_nest_id=5)
        laser = self._era_job(released_at=old_at, part_id=None)
        assert self._target(nest, laser, nest=5) == "nest"
        assert self._target(nest, self._era_job(released_at=self.CARRY_AT, part_id=None), nest=5) is None

    def test_split_by_target_puts_each_flag_on_its_tab(self):
        def flag(entry_id: int, target: str) -> view.FloorChangeFlag:
            return view.FloorChangeFlag(
                entry_id=entry_id,
                part_id=7,
                label=f"CL-{entry_id:04d}",
                title="T",
                scope="all_units",
                target=target,
                version=1,
                find_number=None,
                component_part_number=None,
                recorded_on=None,
            )

        split = view.split_by_target([flag(1, "drawing"), flag(2, "nest"), flag(3, "drawing")])
        assert [f["entry_id"] for f in split["drawing"]] == [1, 3]
        assert [f["entry_id"] for f in split["nest"]] == [2]
        assert view.split_by_target(None) == {"drawing": [], "nest": []}
        assert view.flags_payload(None) == []
