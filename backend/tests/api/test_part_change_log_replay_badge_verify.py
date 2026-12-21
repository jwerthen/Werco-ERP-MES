"""The part change log (migration 142): idempotent create, the badge-only fence, verify reach, component revision.

Folded into PR 4a before migration 142 was first applied:

* **request_key** -- the same author re-sending a create's key gets the entry it created back with
  200 and nothing is written again (no row, event or audit row); another person's key, or the same
  person's key for another part, is 409 and writes nothing; keys match nothing across companies;
  the race past the lookup is caught by the partial unique index and answered the same way.
* **Badge-only sessions** (owner ruling 2026-12-10) -- a Employee ID sign-in with no PIN may raise a
  floor suggestion (201) and nothing else: record an engineering change, edit, respond, implemented,
  verify, withdraw and supersede are 403 and write nothing. A badge + PIN session passes.
* **Verify reach** -- a nest entry verifies on the part-less laser work order that carries its
  nest; a component entry verifies on the component's own work order; a work order that finished
  before the change was recorded is 422.
* **component_revision** -- snapshotted whenever a component is resolved, and it follows an edit
  of the component.

Every name and value here is synthetic (ZZ-100-TEST-A, TU-1000-A).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Dict

import pytest
from sqlalchemy.orm import Session

from app.core.floor_pin import floor_pin_stamp, hash_floor_pin
from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.part_change import PartChangeEntry
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.services import part_change_service as service
from tests.api.kiosk_test_helpers import _next, bearer, make_user, user_headers
from tests.api.test_part_change_log import LOG, _bom_line, _counts, _nest, _part, _work_order

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

KEY = "zz-request-key-0001"
PIN = "482913"


@pytest.fixture
def cast(db_session: Session) -> Dict[str, User]:
    users = {
        "admin": make_user(db_session, role=UserRole.ADMIN),
        "manager": make_user(db_session, role=UserRole.MANAGER),
        "supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "operator": make_user(db_session, role=UserRole.OPERATOR),
        "other_admin": make_user(db_session, role=UserRole.ADMIN, company_id=2),
    }
    db_session.commit()
    return users


def _h(user: User) -> dict:
    return user_headers(user)


def _badge_only(user: User) -> dict:
    return bearer(create_access_token(subject=user.id, company_id=user.company_id, auth_methods=["badge"]))


def _badge_pin(db: Session, user: User) -> dict:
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


def _create(client, headers, part, *, kind="engineering_change", **extra):
    body = {"kind": kind, "part_id": part.id, "description": "Trim 1 in off item 7-2 on the DXF.", **extra}
    return client.post(LOG, headers=headers, json=body)


def _created(client, headers, part, **extra) -> dict:
    response = _create(client, headers, part, **extra)
    assert response.status_code == 201, response.text
    return response.json()


def _audit_count(db: Session, entry_id: int) -> int:
    db.expire_all()
    return (
        db.query(AuditLog)
        .filter(AuditLog.resource_type == "part_change_entry", AuditLog.resource_id == entry_id)
        .count()
    )


# --------------------------------------------------------------------------- request_key


class TestRequestKey:
    @pytest.mark.parametrize("kind,who", [("engineering_change", "admin"), ("floor_suggestion", "operator")])
    def test_a_replay_by_the_same_author_is_200_with_the_same_entry_and_writes_nothing(
        self, client, db_session, cast, kind, who
    ):
        part = _part(db_session)
        first = _created(client, _h(cast[who]), part, kind=kind, request_key=KEY)
        before = _counts(db_session)
        assert _audit_count(db_session, first["id"]) == 1

        again = _create(client, _h(cast[who]), part, kind=kind, request_key=KEY)
        assert again.status_code == 200, again.text
        assert again.json()["id"] == first["id"] and again.json()["version"] == 1
        assert _counts(db_session) == before
        assert _audit_count(db_session, first["id"]) == 1
        row = db_session.get(PartChangeEntry, first["id"])
        assert row.request_key == KEY
        audit = db_session.query(AuditLog).filter(AuditLog.resource_id == first["id"]).one()
        assert audit.extra_data["request_key"] == KEY

    @pytest.mark.parametrize(
        "changed",
        [
            {"description": "Trim 2 in off item 7-2 on the DXF."},
            {"title": "A re-tap with a new title"},
            {"find_number": "7-3"},
            {"scope": "this_unit_only", "unit_number": "TU-1000-A"},
        ],
    )
    def test_a_retry_with_changed_content_is_409_and_writes_nothing(self, client, db_session, cast, changed):
        # The first submit committed but its response was lost; the person edits the dialog and resends
        # with the same key. Answering 200 with the first entry would silently drop the edit.
        part = _part(db_session)
        first = _created(client, _h(cast["admin"]), part, request_key=KEY)
        before = _counts(db_session)
        response = _create(client, _h(cast["admin"]), part, request_key=KEY, **changed)
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == service.REQUEST_KEY_CONFLICT_DETAIL
        assert _counts(db_session) == before
        assert _audit_count(db_session, first["id"]) == 1

    def test_a_retry_matches_after_cleaning_and_without_server_filled_links(self, client, db_session, cast):
        part = _part(db_session)
        first = _created(client, _h(cast["admin"]), part, request_key=KEY, title="Trim note", occurred_on=None)
        # Whitespace is cleaned the way the create cleaned it; occurred_on the server defaulted stays unsent.
        again = _create(client, _h(cast["admin"]), part, request_key=KEY, title="  Trim note  ")
        assert again.status_code == 200, again.text
        assert again.json()["id"] == first["id"]

    def test_another_persons_key_is_409_and_writes_nothing(self, client, db_session, cast):
        part = _part(db_session)
        _created(client, _h(cast["admin"]), part, request_key=KEY)
        before = _counts(db_session)
        response = _create(client, _h(cast["manager"]), part, request_key=KEY)
        assert response.status_code == 409
        assert response.json()["detail"] == service.REQUEST_KEY_CONFLICT_DETAIL
        assert _counts(db_session) == before

    def test_the_same_persons_key_for_another_part_or_kind_is_409(self, client, db_session, cast):
        part = _part(db_session)
        _created(client, _h(cast["admin"]), part, request_key=KEY)
        before = _counts(db_session)
        assert _create(client, _h(cast["admin"]), _part(db_session), request_key=KEY).status_code == 409
        assert _create(client, _h(cast["admin"]), part, kind="floor_suggestion", request_key=KEY).status_code == 409
        assert _counts(db_session) == before

    def test_keys_match_nothing_across_companies(self, client, db_session, cast):
        mine = _created(client, _h(cast["admin"]), _part(db_session), request_key=KEY)
        theirs = _create(client, _h(cast["other_admin"]), _part(db_session, company_id=2), request_key=KEY)
        assert theirs.status_code == 201, theirs.text
        assert theirs.json()["id"] != mine["id"]

    def test_without_a_key_every_create_is_new(self, client, db_session, cast):
        part = _part(db_session)
        first = _created(client, _h(cast["admin"]), part)
        second = _created(client, _h(cast["admin"]), part)
        assert first["id"] != second["id"]

    @pytest.mark.parametrize("bad", ["short7c", "z" * 81, "zz key 0001", "zz-key-0001!", "zz/key/0001"])
    def test_a_malformed_key_is_422(self, client, db_session, cast, bad):
        before = _counts(db_session)
        response = _create(client, _h(cast["admin"]), _part(db_session), request_key=bad)
        assert response.status_code == 422
        assert _counts(db_session) == before

    @pytest.mark.parametrize("second,status", [("admin", 200), ("manager", 409)])
    def test_a_race_past_the_lookup_is_caught_by_the_unique_index(
        self, client, db_session, cast, monkeypatch, second, status
    ):
        part = _part(db_session)
        first = _created(client, _h(cast["admin"]), part, request_key=KEY)
        before = _counts(db_session)
        real = service._by_request_key
        calls = {"n": 0}

        def miss_once(db, company_id, request_key):
            calls["n"] += 1
            return None if calls["n"] == 1 else real(db, company_id, request_key)

        monkeypatch.setattr(service, "_by_request_key", miss_once)
        response = _create(client, _h(cast[second]), part, request_key=KEY)
        assert response.status_code == status, response.text
        assert calls["n"] == 2  # the lookup missed, the insert collided, the route re-read
        if status == 200:
            assert response.json()["id"] == first["id"]
        else:
            assert response.json()["detail"] == service.REQUEST_KEY_CONFLICT_DETAIL
        assert _counts(db_session) == before
        assert _audit_count(db_session, first["id"]) == 1


# --------------------------------------------------------------------------- badge-only sessions


class TestBadgeOnlySessions:
    def test_a_badge_only_session_may_raise_a_floor_suggestion(self, client, db_session, cast):
        response = _create(client, _badge_only(cast["operator"]), _part(db_session), kind="floor_suggestion")
        assert response.status_code == 201, response.text
        assert response.json()["status"] == "open"

    def test_a_badge_only_session_cannot_record_an_engineering_change(self, client, db_session, cast):
        before = _counts(db_session)
        response = _create(client, _badge_only(cast["admin"]), _part(db_session))
        assert response.status_code == 403
        assert response.json()["detail"] == service.BADGE_ONLY_DETAIL
        assert _counts(db_session) == before

    def _cases(self, client, db_session, cast):
        part = _part(db_session)
        change = _created(client, _h(cast["manager"]), part)
        other = _created(client, _h(cast["manager"]), part)
        suggestion = _created(client, _h(cast["operator"]), part, kind="floor_suggestion")
        work_order = _work_order(db_session, part)
        return {
            ("patch", ""): (change["id"], {"expected_version": 1, "title": "Changed"}, "admin"),
            ("post", "respond"): (suggestion["id"], {"expected_version": 1, "response_text": "Looking"}, "admin"),
            ("post", "implemented"): (
                suggestion["id"],
                {"expected_version": 1, "implemented_by_entry_id": change["id"]},
                "admin",
            ),
            ("post", "verify"): (change["id"], {"expected_version": 1, "work_order_id": work_order.id}, "supervisor"),
            ("post", "withdraw"): (change["id"], {"expected_version": 1, "reason": "Wrong item"}, "admin"),
            ("post", "supersede"): (
                change["id"],
                {"expected_version": 1, "reason": "Replaced", "superseded_by_entry_id": other["id"]},
                "admin",
            ),
        }

    @pytest.mark.parametrize("verb", ["", "respond", "implemented", "verify", "withdraw", "supersede"])
    def test_every_other_verb_refuses_a_badge_only_session(self, client, db_session, cast, verb):
        cases = self._cases(client, db_session, cast)
        method = "patch" if verb == "" else "post"
        entry_id, body, who = cases[(method, verb)]
        before = _counts(db_session)
        url = f"{LOG}/{entry_id}" + (f"/{verb}" if verb else "")
        response = getattr(client, method)(url, headers=_badge_only(cast[who]), json=body)
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == service.BADGE_ONLY_DETAIL
        assert _counts(db_session) == before
        assert db_session.get(PartChangeEntry, entry_id).version == 1

        # The same person signed in with a password does it (the refusal is the session, not the role).
        allowed = getattr(client, method)(url, headers=_h(cast[who]), json=body)
        assert allowed.status_code == 200, allowed.text

    def test_a_badge_and_pin_session_passes(self, client, db_session, cast):
        part = _part(db_session)
        recorded = _create(client, _badge_pin(db_session, cast["admin"]), part)
        assert recorded.status_code == 201, recorded.text
        work_order = _work_order(db_session, part)
        verified = client.post(
            f"{LOG}/{recorded.json()['id']}/verify",
            headers=_badge_pin(db_session, cast["supervisor"]),
            json={"expected_version": 1, "work_order_id": work_order.id},
        )
        assert verified.status_code == 200, verified.text
        assert verified.json()["status"] == "verified"

    def test_the_helper_reads_the_session_not_the_role(self):
        class Stub:
            _auth_methods = None

        stub = Stub()
        assert not service.is_badge_only_session(stub)
        for methods, refused in ((["badge"], True), (["badge", "pin"], False), (None, False), ([], False)):
            stub._auth_methods = methods
            assert service.is_badge_only_session(stub) is refused, methods


# --------------------------------------------------------------------------- verify reach


def _laser_work_order(db: Session, *, company_id: int = 1) -> WorkOrder:
    work_order = WorkOrder(
        work_order_number=f"WO-ZZ-L{_next():05d}",
        part_id=None,
        work_order_type="laser_cutting",
        quantity_ordered=1,
        status=WorkOrderStatus.RELEASED,
        priority=3,
        company_id=company_id,
    )
    db.add(work_order)
    db.commit()
    return work_order


def _verify(client, cast, entry_id, work_order_id, who="supervisor"):
    return client.post(
        f"{LOG}/{entry_id}/verify",
        headers=_h(cast[who]),
        json={"expected_version": 1, "work_order_id": work_order_id},
    )


class TestVerifyReach:
    def test_a_nest_entry_verifies_on_the_part_less_laser_work_order_that_carries_the_nest(
        self, client, db_session, cast
    ):
        part = _part(db_session)
        laser = _laser_work_order(db_session)
        nest = _nest(db_session, laser)
        entry = _created(client, _h(cast["manager"]), part, laser_nest_id=nest.id)
        other_laser = _laser_work_order(db_session)
        _nest(db_session, other_laser)

        refused = _verify(client, cast, entry["id"], other_laser.id)
        assert refused.status_code == 422, refused.text
        verified = _verify(client, cast, entry["id"], laser.id)
        assert verified.status_code == 200, verified.text
        assert verified.json()["verified_work_order_id"] == laser.id

    def test_a_laser_work_order_does_not_verify_an_entry_without_its_nest(self, client, db_session, cast):
        part = _part(db_session)
        laser = _laser_work_order(db_session)
        _nest(db_session, laser)
        entry = _created(client, _h(cast["manager"]), part)
        assert _verify(client, cast, entry["id"], laser.id).status_code == 422

    def test_a_component_entry_verifies_on_the_components_work_order(self, client, db_session, cast):
        part = _part(db_session)
        line = _bom_line(db_session, part)
        component = db_session.get(type(part), line.component_part_id)
        entry = _created(client, _h(cast["manager"]), part, bom_item_id=line.id)
        stranger = _work_order(db_session, _part(db_session))
        assert _verify(client, cast, entry["id"], stranger.id).status_code == 422
        verified = _verify(client, cast, entry["id"], _work_order(db_session, component).id)
        assert verified.status_code == 200, verified.text
        # ...and on the unit's own work order, as before.
        other = _created(client, _h(cast["manager"]), part, bom_item_id=line.id)
        assert _verify(client, cast, other["id"], _work_order(db_session, part).id).status_code == 200

    def test_a_work_order_that_finished_before_the_change_was_recorded_is_422(self, client, db_session, cast):
        part = _part(db_session)
        entry = _created(client, _h(cast["manager"]), part)
        created_at = db_session.get(PartChangeEntry, entry["id"]).created_at
        before = _counts(db_session)

        finished = _work_order(db_session, part)
        finished.actual_end = created_at - timedelta(hours=1)
        db_session.commit()
        response = _verify(client, cast, entry["id"], finished.id)
        assert response.status_code == 422
        assert response.json()["detail"] == service.FINISHED_BEFORE_DETAIL
        assert _counts(db_session) == before

        later = _work_order(db_session, part)
        later.actual_end = created_at + timedelta(hours=1)
        db_session.commit()
        assert _verify(client, cast, entry["id"], later.id).status_code == 200


# --------------------------------------------------------------------------- component revision


class TestComponentRevision:
    def test_the_components_revision_is_snapshotted_when_a_component_is_resolved(self, client, db_session, cast):
        part = _part(db_session)
        line = _bom_line(db_session, part)
        component = db_session.get(type(part), line.component_part_id)
        component.revision = "C"
        db_session.commit()

        body = _created(client, _h(cast["manager"]), part, bom_item_id=line.id)
        assert (body["component_part_id"], body["component_revision"], body["component_part_revision_id"]) == (
            component.id,
            "C",
            None,
        )
        assert body["events"][0]["changes"]["component_revision"] == "C"

        # A later bump of the component does not move the snapshot.
        component.revision = "D"
        db_session.commit()
        detail = client.get(f"{LOG}/{body['id']}", headers=_h(cast["manager"])).json()
        assert detail["component_revision"] == "C"

        direct = _created(client, _h(cast["manager"]), part, component_part_id=component.id)
        assert direct["component_revision"] == "D"
        bare = _created(client, _h(cast["manager"]), part)
        assert bare["component_revision"] is None

    def test_the_snapshot_follows_an_edit_of_the_component(self, client, db_session, cast):
        part = _part(db_session)
        first = _part(db_session, revision="B")
        second = _part(db_session, revision="E")
        body = _created(client, _h(cast["manager"]), part, component_part_id=first.id)
        assert body["component_revision"] == "B"
        edited = client.patch(
            f"{LOG}/{body['id']}",
            headers=_h(cast["manager"]),
            json={"expected_version": 1, "component_part_id": second.id},
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["component_revision"] == "E"
        assert edited.json()["events"][-1]["changes"]["component_revision"] == ["B", "E"]
        cleared = client.patch(
            f"{LOG}/{body['id']}",
            headers=_h(cast["manager"]),
            json={"expected_version": 2, "component_part_id": None},
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["component_revision"] is None


# --------------------------------------------------------------------------- test-engineer gate additions


class TestReplayOrdering:
    """The order inside ``build_entry`` is load-bearing: the gates first (a refused caller learns
    nothing about a key, and a replay never skips a gate), then the (company, key) lock, then the
    lookup -- a lookup outside the lock is exactly the race the lock exists to close."""

    def test_gates_then_the_lock_then_the_lookup(self, client, db_session, cast, monkeypatch):
        calls = []
        real_lookup = service._by_request_key

        def lock(db, namespace, company_id=None):
            calls.append(("lock", namespace, company_id))

        def lookup(db, company_id, request_key):
            calls.append(("lookup", request_key, company_id))
            return real_lookup(db, company_id, request_key)

        def gate(user, payload):
            calls.append(("gate",))

        monkeypatch.setattr(service, "acquire_generator_lock", lock)
        monkeypatch.setattr(service, "_by_request_key", lookup)
        real_gate = service._gate_record
        monkeypatch.setattr(
            service, "_gate_record", lambda user, payload: (gate(user, payload), real_gate(user, payload))
        )

        _created(client, _h(cast["admin"]), _part(db_session), request_key=KEY)
        assert calls == [
            ("gate",),
            ("lock", f"{service.REQUEST_KEY_LOCK_NAMESPACE}:{KEY}", 1),
            ("lookup", KEY, 1),
        ]

    def test_no_key_takes_no_lock_and_no_lookup(self, client, db_session, cast, monkeypatch):
        seen = []
        monkeypatch.setattr(service, "acquire_generator_lock", lambda *a, **k: seen.append("lock"))
        monkeypatch.setattr(service, "_by_request_key", lambda *a, **k: seen.append("lookup"))
        _created(client, _h(cast["admin"]), _part(db_session))
        assert seen == []

    def test_a_gate_refusal_is_answered_before_the_key_is_looked_at(self, client, db_session, cast, monkeypatch):
        part = _part(db_session)
        first = _created(client, _h(cast["admin"]), part, request_key=KEY)
        seen = []
        monkeypatch.setattr(service, "acquire_generator_lock", lambda *a, **k: seen.append("lock"))
        # The same author, now on a badge-only session, re-sends the key: 403, never the replay's 200.
        response = _create(client, _badge_only(cast["admin"]), part, request_key=KEY)
        assert response.status_code == 403
        assert response.json()["detail"] == service.BADGE_ONLY_DETAIL
        assert seen == []
        # An operator (no Engineering grant) re-using it for an engineering change: 403, not 409.
        assert _create(client, _h(cast["operator"]), part, request_key=KEY).status_code == 403
        assert _audit_count(db_session, first["id"]) == 1

    def test_a_replay_returns_the_entry_as_it_stands_now(self, client, db_session, cast):
        part = _part(db_session)
        first = _created(client, _h(cast["admin"]), part, request_key=KEY)
        edited = client.patch(
            f"{LOG}/{first['id']}", headers=_h(cast["admin"]), json={"expected_version": 1, "title": "Later"}
        )
        assert edited.status_code == 200, edited.text
        again = _create(client, _h(cast["admin"]), part, request_key=KEY)
        assert again.status_code == 200, again.text
        assert (again.json()["id"], again.json()["version"], again.json()["title"]) == (first["id"], 2, "Later")

    def test_the_key_is_not_echoed_and_cannot_be_patched(self, client, db_session, cast):
        first = _created(client, _h(cast["admin"]), _part(db_session), request_key=KEY)
        assert "request_key" not in first
        patched = client.patch(
            f"{LOG}/{first['id']}",
            headers=_h(cast["admin"]),
            json={"expected_version": 1, "request_key": "zz-other-key-0002"},
        )
        assert patched.status_code == 422
        assert db_session.get(PartChangeEntry, first["id"]).request_key == KEY

    def test_any_other_integrity_error_keeps_the_conflict_mapping(self, client, db_session, cast, monkeypatch):
        from sqlalchemy.exc import IntegrityError

        def boom(*args, **kwargs):
            raise IntegrityError("INSERT", {}, Exception("FOREIGN KEY constraint failed"))

        monkeypatch.setattr(service, "record_entry_result", boom)
        response = _create(client, _h(cast["admin"]), _part(db_session), request_key=KEY)
        assert response.status_code == 409
        assert response.json()["detail"] == service.CONFLICT_DETAIL


class TestVerifyViaNestOperation:
    def test_a_nest_entry_verifies_on_the_work_order_of_the_nests_operation(self, client, db_session, cast):
        from app.models.laser_nest import LaserNest, LaserNestPackage
        from tests.api.kiosk_test_helpers import make_wo_with_operation, make_work_center

        part = _part(db_session)
        laser, operation = make_wo_with_operation(db_session, work_center=make_work_center(db_session))
        laser.part_id = None
        laser.work_order_type = "laser_cutting"
        package = LaserNestPackage(company_id=1, child_work_order_id=None, package_name="Pkg", import_status="imported")
        db_session.add(package)
        db_session.flush()
        nest = LaserNest(
            company_id=1,
            package_id=package.id,
            work_order_operation_id=operation.id,
            nest_name="Nest 1",
            planned_runs=1,
        )
        db_session.add(nest)
        db_session.commit()

        entry = _created(client, _h(cast["manager"]), part, laser_nest_id=nest.id)
        # The detail names the laser work order, so the Verify picker can offer it (a part-less job
        # is never in the part's own work-order list).
        detail = client.get(f"{LOG}/{entry['id']}", headers=_h(cast["admin"])).json()
        assert [wo["id"] for wo in detail["nest_work_orders"]] == [laser.id]
        assert detail["nest_work_orders"][0]["work_order_number"] == laser.work_order_number
        stranger, _ = make_wo_with_operation(db_session, work_center=make_work_center(db_session))
        assert _verify(client, cast, entry["id"], stranger.id).status_code == 422
        verified = _verify(client, cast, entry["id"], laser.id)
        assert verified.status_code == 200, verified.text

    def test_another_companys_nest_never_matches(self, client, db_session, cast):
        part = _part(db_session)
        laser = _laser_work_order(db_session)
        nest = _nest(db_session, laser)
        entry = _created(client, _h(cast["manager"]), part, laser_nest_id=nest.id)
        assert service._nest_on_work_order(db_session, 2, nest.id, laser.id) is False
        assert service._nest_on_work_order(db_session, 1, nest.id, laser.id) is True
        assert entry["laser_nest_id"] == nest.id
        assert service._nest_work_order_ids(db_session, 2, nest.id) == set()

    def test_an_entry_without_a_nest_lists_no_nest_work_orders(self, client, db_session, cast):
        entry = _created(client, _h(cast["manager"]), _part(db_session))
        assert client.get(f"{LOG}/{entry['id']}", headers=_h(cast["admin"])).json()["nest_work_orders"] == []

    def test_a_work_order_finished_at_the_instant_of_recording_verifies(self, client, db_session, cast):
        part = _part(db_session)
        entry = _created(client, _h(cast["manager"]), part)
        work_order = _work_order(db_session, part)
        work_order.actual_end = db_session.get(PartChangeEntry, entry["id"]).created_at
        db_session.commit()
        assert _verify(client, cast, entry["id"], work_order.id).status_code == 200


class TestHistoryAndKioskSource:
    def _history(self, client, cast, part):
        response = client.get(f"/api/v1/parts/{part.id}/history?limit=100", headers=_h(cast["manager"]))
        assert response.status_code == 200, response.text
        return response

    def test_a_replay_adds_no_history_row_and_the_key_never_reaches_history(self, client, db_session, cast):
        part = _part(db_session)
        _created(client, _h(cast["admin"]), part, request_key=KEY)
        before = [i for i in self._history(client, cast, part).json()["items"] if i["category"] == "change_log"]
        assert _create(client, _h(cast["admin"]), part, request_key=KEY).status_code == 200
        response = self._history(client, cast, part)
        after = [i for i in response.json()["items"] if i["category"] == "change_log"]
        assert after == before and len(after) == 1
        assert KEY not in response.text

    def test_a_component_edit_reads_as_a_bom_line_change_with_no_revision_value(self, client, db_session, cast):
        part = _part(db_session)
        first = _part(db_session, revision="ZQ")
        second = _part(db_session, revision="ZW")
        body = _created(client, _h(cast["manager"]), part, component_part_id=first.id)
        edited = client.patch(
            f"{LOG}/{body['id']}",
            headers=_h(cast["manager"]),
            json={"expected_version": 1, "component_part_id": second.id},
        )
        assert edited.status_code == 200, edited.text
        response = self._history(client, cast, part)
        rows = [i for i in response.json()["items"] if i["category"] == "change_log"]
        edit = next(row for row in rows if row["title"] == "Engineering change edited")
        assert edit["detail"] == "Updated BOM line"
        for leaked in ("ZQ", "ZW", "component_revision", "component_part_revision_id"):
            assert leaked not in response.text, leaked
        # The new component's own history names the entry (it is now that part's component).
        second_rows = [i for i in self._history(client, cast, second).json()["items"] if i["category"] == "change_log"]
        assert second_rows and all(row["title"].startswith("On ") for row in second_rows)

    def test_a_kiosk_sourced_entry_reads_back_and_renders_in_history(self, client, db_session, cast):
        from app.models.part_change import SOURCE_KIOSK, PartChangeEvent

        part = _part(db_session)
        body = _created(client, _h(cast["operator"]), part, kind="floor_suggestion")
        row = db_session.get(PartChangeEntry, body["id"])
        row.source = SOURCE_KIOSK  # PR 5a's writer; 4a must already read it
        db_session.commit()
        detail = client.get(f"{LOG}/{body['id']}", headers=_h(cast["manager"]))
        assert detail.status_code == 200, detail.text
        assert detail.json()["source"] == "kiosk"
        listed = client.get(f"/api/v1/parts/{part.id}/change-log", headers=_h(cast["manager"]))
        assert listed.status_code == 200, listed.text
        assert any(item["source"] == "kiosk" for item in listed.json()["items"])
        rows = [i for i in self._history(client, cast, part).json()["items"] if i["category"] == "change_log"]
        assert [r["title"] for r in rows] == ["Floor suggestion raised"]
        assert db_session.query(PartChangeEvent).filter(PartChangeEvent.entry_id == body["id"]).count() == 1

    def test_a_client_cannot_claim_the_kiosk_source(self, client, db_session, cast):
        response = _create(client, _h(cast["operator"]), _part(db_session), kind="floor_suggestion", source="kiosk")
        assert response.status_code == 422
