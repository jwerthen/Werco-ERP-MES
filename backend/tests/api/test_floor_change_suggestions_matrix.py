"""Floor suggestions from the kiosk (PR 5a) -- the rest of the brief's test matrix (pr5map §D).

``test_floor_change_suggestions.py`` holds the happy paths; this file holds the rows it left open:

* **Machine credentials** -- a read-only and an AI-external API token are 403 and write nothing; a
  full API token is refused 403 ``API_TOKEN_PART_CHANGE`` *before any read*, so it cannot tell a
  missing or another company's operation (both would be 404) from a real one, and a known
  ``request_key`` gets the same 403 rather than a replay.
* **Kiosk sessions into the 4a lifecycle** -- a badge + PIN session suggests and its audit row
  carries ``["badge", "pin"]``; the badge-only author cannot withdraw it and a badge-only Admin
  cannot respond to it (owner ruling Q1), while the same Admin signed in with a password can; the
  crew badge token cannot respond at all (fence); the office reads the entry back as ``source:
  kiosk``; another company reads 404.
* **Link derivation edges** -- the find # counts only THIS part's live BOM (another part's BOM
  and a deleted BOM do not make "two matches"); a part-less laser job with a deleted component is
  409; a part-less laser job links its nest; a job whose part is deleted is 404; a component equal
  to the job's part is not linked; no link, kind or source can be sent.
* **The 5c notice** -- one text-free ``part_change_suggestion_created`` event per suggestion.
* **Request-key race** -- a send that races past the lookup and hits the partial unique index is
  answered as the replay (same person) or 409 (anyone else), with nothing written twice.

Every name and value here is synthetic (ZZ-100-TEST-A, ZZ-200-TEST-B, TU-1000-A, badge 9001).
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_PART_CHANGE
from app.core.floor_pin import floor_pin_stamp, hash_floor_pin
from app.core.security import create_access_token
from app.models.bom import BOM
from app.models.operational_event import OperationalEvent
from app.models.part import Part
from app.models.part_change import PartChangeEntry
from app.models.user import User, UserRole
from app.services import part_change_service as service
from tests.api.kiosk_test_helpers import bearer, make_user, user_headers
from tests.api.test_floor_change_suggestions import (
    API,
    FENCE_DETAIL,
    _audit_rows,
    _badge_token,
    _bom_line,
    _counts,
    _job,
    _kiosk_session,
    _nest,
    _part,
    _suggest,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

LOG = f"{API}/part-change-log"
PIN = "482913"


def _mint(client, admin: User, **extra) -> dict:
    minted = client.post(
        f"{API}/api-tokens/", json={"user_id": admin.id, "label": "bot", **extra}, headers=user_headers(admin)
    )
    assert minted.status_code == 201, minted.text
    return bearer(minted.json()["token"])


def _badge_pin_session(db: Session, user: User) -> dict:
    """What ``POST /auth/employee-login`` mints for a badge + floor-PIN sign-in at the single /kiosk."""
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


# --------------------------------------------------------------------------- machine credentials


class TestMachineCredentials:
    @pytest.mark.parametrize(
        "mint",
        [{"scope": "read_only", "ai_external": False}, {"scope": "read_only", "ai_external": True}],
        ids=["read_only", "ai_external"],
    )
    def test_a_narrowed_api_token_is_refused_and_writes_nothing(self, client, db_session, mint):
        admin = make_user(db_session, role=UserRole.ADMIN)
        headers = _mint(client, admin, **mint)
        operation = _job(db_session, _part(db_session))
        before = _counts(db_session)
        response = _suggest(client, headers, operation.id)
        assert response.status_code == 403, response.text
        assert _counts(db_session) == before

    def test_a_full_api_token_is_refused_before_the_operation_is_read(self, client, db_session):
        """403 for a missing and a foreign operation too: the gate runs before any lookup can 404."""
        admin = make_user(db_session, role=UserRole.ADMIN)
        headers = _mint(client, admin)
        foreign = _job(db_session, _part(db_session, company_id=2), company_id=2)
        before = _counts(db_session)
        for operation_id in (999999, foreign.id):
            response = _suggest(client, headers, operation_id)
            assert response.status_code == 403, response.text
            assert response.json()["detail"] == API_TOKEN_PART_CHANGE
        assert _counts(db_session) == before

    def test_a_full_api_token_reusing_a_persons_key_gets_403_not_the_replay(self, client, db_session):
        admin = make_user(db_session, role=UserRole.ADMIN)
        operation = _job(db_session, _part(db_session))
        created = _suggest(client, user_headers(admin), operation.id, request_key="floor-key-0101")
        assert created.status_code == 201, created.text
        before = _counts(db_session)
        response = _suggest(client, _mint(client, admin), operation.id, request_key="floor-key-0101")
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == API_TOKEN_PART_CHANGE
        assert _counts(db_session) == before


# --------------------------------------------------------------------------- kiosk sessions + 4a lifecycle


class TestKioskSessionsAndTheLifecycle:
    def test_a_badge_and_pin_session_suggests_and_the_audit_names_both_factors(self, client, db_session):
        operator = make_user(db_session, role=UserRole.OPERATOR, employee_id="9001")
        operation = _job(db_session, _part(db_session))
        response = _suggest(client, _badge_pin_session(db_session, operator), operation.id)
        assert response.status_code == 201, response.text
        rows = _audit_rows(db_session, response.json()["id"])
        assert len(rows) == 1
        assert rows[0].user_id == operator.id
        assert rows[0].extra_data["credential_scope"] == "session"
        assert rows[0].extra_data["auth_methods"] == ["badge", "pin"]

    def test_a_badge_only_session_raises_it_but_cannot_act_on_it(self, client, db_session):
        """Owner ruling Q1: a badge alone may suggest; withdraw and respond need a PIN or password."""
        operator = make_user(db_session, role=UserRole.OPERATOR, employee_id="9001")
        admin = make_user(db_session, role=UserRole.ADMIN)
        operation = _job(db_session, _part(db_session))
        created = _suggest(client, _kiosk_session(operator), operation.id)
        assert created.status_code == 201, created.text
        entry_id = created.json()["id"]
        before = _counts(db_session)

        withdrawn = client.post(
            f"{LOG}/{entry_id}/withdraw",
            headers=_kiosk_session(operator),
            json={"expected_version": 1, "reason": "Typed the wrong job"},
        )
        responded = client.post(
            f"{LOG}/{entry_id}/respond",
            headers=_kiosk_session(admin),
            json={"expected_version": 1, "response_text": "Looking at it"},
        )
        for response in (withdrawn, responded):
            assert response.status_code == 403, response.text
            assert response.json()["detail"] == service.BADGE_ONLY_DETAIL
        assert _counts(db_session) == before
        db_session.expire_all()
        assert db_session.get(PartChangeEntry, entry_id).version == 1

    def test_the_crew_badge_token_cannot_respond_even_as_an_admin(self, client, db_session):
        admin = make_user(db_session, role=UserRole.ADMIN, employee_id="9003")
        operation = _job(db_session, _part(db_session))
        entry_id = _suggest(client, _badge_token(admin), operation.id).json()["id"]
        response = client.post(
            f"{LOG}/{entry_id}/respond",
            headers=_badge_token(admin),
            json={"expected_version": 1, "response_text": "Looking at it"},
        )
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == FENCE_DETAIL

    def test_the_office_reads_it_back_and_responds_to_it(self, client, db_session):
        operator = make_user(db_session, role=UserRole.OPERATOR, employee_id="9001")
        admin = make_user(db_session, role=UserRole.ADMIN)
        part = _part(db_session)
        operation = _job(db_session, part)
        entry_id = _suggest(client, _badge_token(operator), operation.id, title="Weld prep").json()["id"]

        listed = client.get(f"{API}/parts/{part.id}/change-log", headers=user_headers(admin))
        assert listed.status_code == 200, listed.text
        items = listed.json()["items"]
        assert [item["id"] for item in items] == [entry_id]
        detail = client.get(f"{LOG}/{entry_id}", headers=user_headers(admin))
        assert detail.status_code == 200, detail.text
        assert detail.json()["source"] == "kiosk"
        assert detail.json()["kind"] == "floor_suggestion"

        responded = client.post(
            f"{LOG}/{entry_id}/respond",
            headers=user_headers(admin),
            json={"expected_version": 1, "response_text": "Will add the note at the next revision"},
        )
        assert responded.status_code == 200, responded.text
        assert responded.json()["response_text"] == "Will add the note at the next revision"

    def test_another_company_cannot_read_a_floor_suggestion(self, client, db_session):
        operator = make_user(db_session, role=UserRole.OPERATOR)
        outsider = make_user(db_session, role=UserRole.ADMIN, company_id=2)
        part = _part(db_session)
        operation = _job(db_session, part)
        entry_id = _suggest(client, _badge_token(operator), operation.id).json()["id"]
        assert client.get(f"{LOG}/{entry_id}", headers=user_headers(outsider)).status_code == 404
        assert client.get(f"{API}/parts/{part.id}/change-log", headers=user_headers(outsider)).status_code == 404


# --------------------------------------------------------------------------- link derivation edges


class TestLinkDerivationEdges:
    def test_another_parts_bom_line_for_the_same_component_is_not_a_second_match(self, client, db_session):
        operator = make_user(db_session)
        part = _part(db_session)
        other_assembly = _part(db_session)
        component = _part(db_session)
        line = _bom_line(db_session, part, component, find_number="F-12")
        _bom_line(db_session, other_assembly, component, find_number="F-99")
        operation = _job(db_session, part, component=component)
        body = _suggest(client, _badge_token(operator), operation.id).json()
        assert body["bom_item_id"] == line.id
        assert body["find_number"] == "F-12"

    def test_a_line_on_a_deleted_bom_does_not_count(self, client, db_session):
        operator = make_user(db_session)
        part = _part(db_session)
        component = _part(db_session)
        stale = _bom_line(db_session, part, component, find_number="F-3")
        bom = db_session.get(BOM, stale.bom_id)
        bom.is_deleted = True
        db_session.commit()
        operation = _job(db_session, part, component=component)
        body = _suggest(client, _badge_token(operator), operation.id).json()
        assert body["component_part_id"] == component.id
        assert body["bom_item_id"] is None
        assert body["find_number"] is None

    @pytest.mark.parametrize("field, value", [("status", "obsolete"), ("is_active", False)])
    def test_a_line_on_an_obsolete_or_inactive_bom_does_not_count(self, client, db_session, field, value):
        operator = make_user(db_session)
        part = _part(db_session)
        component = _part(db_session)
        stale = _bom_line(db_session, part, component, find_number="F-4")
        setattr(db_session.get(BOM, stale.bom_id), field, value)
        db_session.commit()
        operation = _job(db_session, part, component=component)
        body = _suggest(client, _badge_token(operator), operation.id).json()
        assert body["component_part_id"] == component.id
        assert body["bom_item_id"] is None
        assert body["find_number"] is None

    def test_a_part_less_laser_job_with_a_deleted_component_is_409(self, client, db_session):
        operator = make_user(db_session)
        operation = _job(db_session, None, component=_part(db_session, deleted=True), unit=None)
        before = _counts(db_session)
        response = _suggest(client, _badge_token(operator), operation.id)
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == service.FLOOR_NO_PART_DETAIL
        assert _counts(db_session) == before

    def test_a_part_less_laser_job_links_its_nest_against_the_component(self, client, db_session):
        operator = make_user(db_session)
        component = _part(db_session)
        operation = _job(db_session, None, component=component, unit=None)
        nest = _nest(db_session, operation)
        body = _suggest(client, _badge_token(operator), operation.id).json()
        assert body["part_id"] == component.id
        assert body["laser_nest_id"] == nest.id
        assert body["bom_item_id"] is None

    def test_a_job_whose_part_was_deleted_is_404_and_writes_nothing(self, client, db_session):
        operator = make_user(db_session)
        part = _part(db_session)
        operation = _job(db_session, part)
        db_session.get(Part, part.id).is_deleted = True
        db_session.commit()
        before = _counts(db_session)
        assert _suggest(client, _badge_token(operator), operation.id).status_code == 404
        assert _counts(db_session) == before

    def test_a_component_that_is_the_jobs_own_part_is_not_linked(self, client, db_session):
        operator = make_user(db_session)
        part = _part(db_session)
        operation = _job(db_session, part, component=part)
        body = _suggest(client, _badge_token(operator), operation.id).json()
        assert body["part_id"] == part.id
        assert body["component_part_id"] is None

    @pytest.mark.parametrize(
        "field,value",
        [
            ("kind", "engineering_change"),
            ("source", "app"),
            ("work_order_id", 1),
            ("laser_nest_id", 1),
            ("bom_item_id", 1),
            ("unit_number", "TU-1001-A"),
        ],
    )
    def test_the_client_cannot_send_a_link_kind_or_source(self, client, db_session, field, value):
        operator = make_user(db_session)
        operation = _job(db_session, _part(db_session))
        before = _counts(db_session)
        response = _suggest(client, _badge_token(operator), operation.id, **{field: value})
        assert response.status_code == 422, response.text
        assert _counts(db_session) == before

    def test_the_unit_comes_from_this_job(self, client, db_session):
        operator = make_user(db_session)
        part = _part(db_session)
        first = _job(db_session, part, unit="TU-1000-A")
        second = _job(db_session, part, unit="TU-1001-A")
        assert _suggest(client, _badge_token(operator), first.id).json()["unit_number"] == "TU-1000-A"
        assert _suggest(client, _badge_token(operator), second.id).json()["unit_number"] == "TU-1001-A"


# --------------------------------------------------------------------------- the 5c notice


class TestFloorSuggestionNotice:
    def test_a_floor_suggestion_emits_one_text_free_suggestion_event(self, client, db_session):
        """5a emitted nothing; 5c emits exactly one ``part_change_suggestion_created`` event, text-free."""
        make_user(db_session, role=UserRole.ADMIN)
        make_user(db_session, role=UserRole.MANAGER)
        operator = make_user(db_session, employee_id="9001")
        operation = _job(db_session, _part(db_session))
        before = db_session.query(OperationalEvent).count()
        response = _suggest(client, _badge_token(operator), operation.id, title="Weld prep note")
        assert response.status_code == 201
        db_session.expire_all()
        events = db_session.query(OperationalEvent).order_by(OperationalEvent.id).all()[before:]
        assert [event.event_type for event in events] == ["part_change_suggestion_created"]
        payload = events[0].event_payload
        assert payload["entry_id"] == response.json()["id"]
        assert "Weld prep note" not in str(payload)
        assert "chamfer" not in str(payload)


# --------------------------------------------------------------------------- request-key race


class TestRequestKeyRace:
    @pytest.mark.parametrize("same_person,status", [(True, 200), (False, 409)])
    def test_a_send_racing_past_the_lookup_is_caught_by_the_unique_index(
        self, client, db_session, monkeypatch, same_person, status
    ):
        operator = make_user(db_session, employee_id="9001")
        other = make_user(db_session)
        operation = _job(db_session, _part(db_session))
        first = _suggest(client, _badge_token(operator), operation.id, request_key="floor-key-0201")
        assert first.status_code == 201, first.text
        before = _counts(db_session)

        real = service._by_request_key
        calls = {"n": 0}

        def miss_once(db, company_id, request_key):
            calls["n"] += 1
            return None if calls["n"] == 1 else real(db, company_id, request_key)

        monkeypatch.setattr(service, "_by_request_key", miss_once)
        sender = operator if same_person else other
        response = _suggest(client, _badge_token(sender), operation.id, request_key="floor-key-0201")
        assert response.status_code == status, response.text
        assert calls["n"] == 2  # the lookup missed, the insert collided, the route re-read
        if same_person:
            assert response.json()["id"] == first.json()["id"]
        else:
            assert response.json()["detail"] == service.REQUEST_KEY_CONFLICT_DETAIL
        assert _counts(db_session) == before
        assert len(_audit_rows(db_session, first.json()["id"])) == 1
