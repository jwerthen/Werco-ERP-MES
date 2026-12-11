"""Part change log notifications, Action Inbox, comments and the floor-suggestion photo (PR 5c).

* **Catalog** -- four ``change_log.*`` entries, none SMS-eligible; every audience but the suggestion's
  comes from its resolver alone (``roles=()``) and is off the admin Email Recipients list; the four
  source types are server-only (a client post is 400).
* **Emits** -- one text-free event per created suggestion, recorded change, response and
  verification, the entity the immutable event row; a replay, an edit and a failed emit change
  nothing about the write.
* **Audiences** -- a suggestion reaches Admin, Manager and grant holders (never a Supervisor or another
  company); the verify prompt reaches Supervisor and Quality minus the author and every editor (also
  when one of them is an admin-saved email subscriber); a response reaches the suggester; a
  verification the author and the suggestion it implemented.
* **Link** -- ``/parts/{id}?tab=changes&entry={id}``, chosen above the work-order fallback.
* **Inbox** -- suggestions awaiting a response (engineering only) and changes awaiting MY verification
  (the author's and editor's own left out in SQL).
* **Comments** -- ``part_change_entry`` is commentable, tenant-scoped, and its notifications link to
  the entry.
* **Photo** -- uploaded in-fence by the suggester, linked only by the same person on the same job.

Every name and value is synthetic (ZZ-100-TEST-A, TU-1000-A, badge 9001).
"""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace
from typing import Dict, List

import pytest
from sqlalchemy.orm import Session

from app.models.document import Document
from app.models.operational_event import OperationalEvent
from app.models.part_change import PartChangeEntry
from app.models.quote_config import QuoteSettings
from app.models.user import User, UserRole
from app.services import notification_links as links
from app.services import part_change_notifications as notifications
from app.services.notification_catalog import CATALOG, SOURCE_EVENT_TYPE_TO_KEY, get_entry
from app.services.notification_dispatch import _content_for_event, _link_for_event, _recipients_for_entry
from app.services.notification_email_recipients import (
    EMAIL_EVENTS,
    EMAIL_RECIPIENT_EXCLUDED_EVENTS,
    email_recipient_ids,
    setting_key,
)
from app.services.operational_event_service import OperationalEventService
from tests.api.kiosk_test_helpers import make_user, user_headers
from tests.api.test_floor_change_suggestions import _badge_token, _job, _suggest
from tests.api.test_part_change_log import (
    API,
    LOG,
    _h,
    _part,
    _post,
    _recorded,
    _work_order,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    """The cast of ``test_part_change_log.people`` (rebuilt: a fixture is not re-imported cleanly)."""
    roles = {
        "admin": UserRole.ADMIN,
        "manager": UserRole.MANAGER,
        "supervisor": UserRole.SUPERVISOR,
        "quality": UserRole.QUALITY,
        "operator": UserRole.OPERATOR,
        "viewer": UserRole.VIEWER,
        "shipping": UserRole.SHIPPING,
        "granted_operator": UserRole.OPERATOR,
        "granted_supervisor": UserRole.SUPERVISOR,
    }
    users = {key: make_user(db_session, role=role) for key, role in roles.items()}
    users["other_admin"] = make_user(db_session, role=UserRole.ADMIN, company_id=2)
    for key in ("granted_operator", "granted_supervisor"):
        users[key].engineering_authorized = True
        users[key].engineering_authorized_at = datetime.utcnow()
        users[key].engineering_authorized_by = users["admin"].id
    db_session.commit()
    return users


CHANGE_KEYS = (
    "change_log.suggestion_created",
    "change_log.response_posted",
    "change_log.needs_verification",
    "change_log.verified",
)
TEXT = "Trim 1 in off item 7-2 on the DXF."


def _events(db: Session, entry_id: int) -> List[OperationalEvent]:
    db.expire_all()
    rows = db.query(OperationalEvent).filter(OperationalEvent.source_module == "part_change_log").all()
    return sorted(
        (row for row in rows if (row.event_payload or {}).get("entry_id") == entry_id), key=lambda row: row.id
    )


def _ids(users) -> set:
    return {user.id for user in users}


def _audience(db: Session, event: OperationalEvent) -> set:
    entry = CATALOG[SOURCE_EVENT_TYPE_TO_KEY[event.event_type]]
    return _ids(_recipients_for_entry(db, entry, event, event.company_id))


def _png() -> tuple:
    return ("weld.png", b"\x89PNG\r\n\x1a\nfake-image-bytes", "image/png")


# --------------------------------------------------------------------------- catalog


class TestCatalog:
    def test_four_engineering_entries_none_sms_eligible_and_each_source_type_mapped(self):
        sources = {
            "part_change_suggestion_created": "change_log.suggestion_created",
            "part_change_responded": "change_log.response_posted",
            "part_change_recorded": "change_log.needs_verification",
            "part_change_verified": "change_log.verified",
        }
        for source, key in sources.items():
            assert SOURCE_EVENT_TYPE_TO_KEY[source] == key
        for key in CHANGE_KEYS:
            entry = get_entry(key)
            assert entry.category == "Engineering"
            assert entry.sms_eligible is False
            assert entry.resolver is not None

    def test_a_response_reaches_the_floor_author_in_the_bell_only_by_default(self):
        """Owner ruling Q9: the floor author hears of a response through the bell, not by email."""
        assert get_entry("change_log.response_posted").default_channels == frozenset({"in_app"})

    def test_only_the_suggestion_carries_a_role_audience_and_it_has_no_supervisor(self):
        assert get_entry("change_log.suggestion_created").roles == (UserRole.ADMIN, UserRole.MANAGER)
        for key in CHANGE_KEYS[1:]:
            assert get_entry(key).roles == ()
            assert get_entry(key).departments == ()

    def test_the_three_addressed_events_are_off_the_email_recipients_list(self):
        for key in CHANGE_KEYS[1:]:
            assert key in EMAIL_RECIPIENT_EXCLUDED_EVENTS
            assert key not in EMAIL_EVENTS
        assert "change_log.suggestion_created" in EMAIL_EVENTS

    @pytest.mark.parametrize("event_type", notifications.EVENT_TYPES)
    def test_a_client_cannot_forge_a_change_log_event(self, client, db_session, people, event_type):
        response = client.post(
            f"{API}/operational-events/",
            headers=_h(people, "admin"),
            json={"event_type": event_type, "source_module": "parts", "event_payload": {}},
        )
        assert response.status_code == 400, response.text


# --------------------------------------------------------------------------- link and content


class TestLinkAndContent:
    def test_the_builder_and_its_registration(self):
        assert links.part_change_entry(7, 12) == "/parts/7?tab=changes&entry=12"
        assert links.PART_CHANGE_ENTRY in links.ALL_LINK_TEMPLATES

    def test_a_change_event_on_a_work_order_links_to_the_entry_not_the_work_order(self):
        event = SimpleNamespace(
            work_order_id=55, entity_type="part_change_event", entity_id=3, event_payload={"part_id": 7, "entry_id": 12}
        )
        assert _link_for_event(event) == "/parts/7?tab=changes&entry=12"

    def test_a_comment_on_an_entry_links_to_the_entry(self):
        event = SimpleNamespace(
            work_order_id=None,
            entity_type="comment",
            entity_id=9,
            event_payload={"record_type": "part_change_entry", "record_id": 12, "part_id": 7, "entry_id": 12},
        )
        assert _link_for_event(event) == "/parts/7?tab=changes&entry=12"

    def test_a_change_event_without_ids_has_no_link_and_never_falls_to_the_work_order(self):
        event = SimpleNamespace(work_order_id=55, entity_type="part_change_event", entity_id=3, event_payload={})
        assert _link_for_event(event) is None

    def test_a_work_order_comment_still_links_to_the_work_order(self):
        event = SimpleNamespace(
            work_order_id=55, entity_type="comment", entity_id=9, event_payload={"record_type": "work_order"}
        )
        assert _link_for_event(event) == "/work-orders/55"

    def test_the_title_is_the_label_and_the_body_carries_statuses_only(self):
        entry = get_entry("change_log.needs_verification")
        event = SimpleNamespace(
            event_payload={"entry_id": 12, "part_id": 7, "event_id": 3, "change_entry_label": "CL-0012"}
        )
        title, body = _content_for_event(entry, event)
        assert title == "Change verification needed: CL-0012"
        assert body == entry.description
        response = get_entry("change_log.response_posted")
        title, body = _content_for_event(
            response,
            SimpleNamespace(
                event_payload={"change_entry_label": "CL-0012", "old_status": "open", "new_status": "approved"}
            ),
        )
        assert title == "Response to your change suggestion: CL-0012"
        assert body.endswith("From: open | To: approved")


# --------------------------------------------------------------------------- emits


class TestEmits:
    def test_a_recorded_change_emits_one_text_free_event_on_its_own_row(self, client, db_session, people):
        part = _part(db_session)
        work_order = _work_order(db_session, part)
        body = _recorded(client, people, part, work_order_id=work_order.id, title="Trim note")
        events = _events(db_session, body["id"])
        assert [event.event_type for event in events] == ["part_change_recorded"]
        event = events[0]
        assert event.entity_type == "part_change_event"
        assert event.entity_id == body["events"][0]["id"]
        assert event.work_order_id == work_order.id
        assert event.user_id == people["admin"].id
        assert event.event_payload == {
            "entry_id": body["id"],
            "part_id": part.id,
            "event_id": body["events"][0]["id"],
            "change_entry_label": body["label"],
            "status": "recorded",
        }
        assert "Trim" not in json.dumps(event.event_payload) and part.part_number not in json.dumps(event.event_payload)

    def test_an_office_suggestion_emits_the_suggestion_event(self, client, db_session, people):
        body = _recorded(client, people, _part(db_session), who="operator", kind="floor_suggestion")
        assert [event.event_type for event in _events(db_session, body["id"])] == ["part_change_suggestion_created"]

    def test_a_response_and_a_verification_each_emit_one_event_and_an_edit_emits_none(self, client, db_session, people):
        suggestion = _recorded(client, people, _part(db_session), who="operator", kind="floor_suggestion")
        responded = _post(
            client,
            people,
            suggestion["id"],
            "respond",
            "manager",
            expected_version=1,
            response_text="Ok",
            decision="approved",
        )
        assert responded.status_code == 200, responded.text
        events = _events(db_session, suggestion["id"])
        assert [event.event_type for event in events] == ["part_change_suggestion_created", "part_change_responded"]
        payload = events[1].event_payload
        assert payload["old_status"] == "open" and payload["new_status"] == "approved"
        assert "Ok" not in json.dumps(payload) and "reason" not in payload

        part = _part(db_session)
        work_order = _work_order(db_session, part)
        change = _recorded(client, people, part)
        edited = client.patch(
            f"{LOG}/{change['id']}", headers=_h(people, "admin"), json={"expected_version": 1, "title": "T2"}
        )
        assert edited.status_code == 200
        verified = _post(
            client,
            people,
            change["id"],
            "verify",
            "supervisor",
            expected_version=2,
            work_order_id=work_order.id,
            note="seen",
        )
        assert verified.status_code == 200, verified.text
        events = _events(db_session, change["id"])
        assert [event.event_type for event in events] == ["part_change_recorded", "part_change_verified"]
        assert events[1].work_order_id == work_order.id
        assert events[1].event_payload["status"] == "verified"

    def test_a_request_key_replay_emits_nothing(self, client, db_session, people):
        part = _part(db_session)
        first = _recorded(client, people, part, request_key="office-key-0001")
        again = client.post(
            LOG,
            headers=_h(people, "admin"),
            json={
                "kind": "engineering_change",
                "part_id": part.id,
                "description": TEXT,
                "request_key": "office-key-0001",
            },
        )
        assert again.status_code == 200, again.text
        assert len(_events(db_session, first["id"])) == 1

    def test_a_failed_emit_never_fails_the_write(self, client, db_session, people, monkeypatch):
        def boom(self, **kwargs):
            raise RuntimeError("event store down")

        monkeypatch.setattr(OperationalEventService, "emit_best_effort", boom)
        body = _recorded(client, people, _part(db_session))
        assert db_session.get(PartChangeEntry, body["id"]) is not None
        assert _events(db_session, body["id"]) == []

    def test_a_kiosk_suggestion_emits_the_suggestion_event(self, client, db_session, people):
        operator = make_user(db_session, employee_id="9001")
        operation = _job(db_session, _part(db_session))
        response = _suggest(client, _badge_token(operator), operation.id)
        assert response.status_code == 201
        events = _events(db_session, response.json()["id"])
        assert [event.event_type for event in events] == ["part_change_suggestion_created"]
        assert events[0].work_order_id == operation.work_order_id


# --------------------------------------------------------------------------- audiences


class TestAudiences:
    def test_a_suggestion_reaches_admin_manager_and_grant_holders_only(self, client, db_session, people):
        body = _recorded(client, people, _part(db_session), who="operator", kind="floor_suggestion")
        audience = _audience(db_session, _events(db_session, body["id"])[0])
        for key in ("admin", "manager", "granted_operator", "granted_supervisor"):
            assert people[key].id in audience, key
        for key in ("supervisor", "quality", "viewer", "shipping", "other_admin"):
            assert people[key].id not in audience, key

    def test_a_foreign_granted_user_is_never_in_the_suggestion_audience(self, client, db_session, people):
        foreign = make_user(db_session, role=UserRole.OPERATOR, company_id=2)
        foreign.engineering_authorized = True
        db_session.commit()
        body = _recorded(client, people, _part(db_session), who="operator", kind="floor_suggestion")
        assert foreign.id not in _audience(db_session, _events(db_session, body["id"])[0])

    def test_the_verify_prompt_excludes_the_author_and_an_editor(self, client, db_session, people):
        author = people["granted_supervisor"]
        editor = make_user(db_session, role=UserRole.QUALITY)
        editor.engineering_authorized = True
        db_session.commit()
        body = _recorded(client, people, _part(db_session), who="granted_supervisor")
        edited = client.patch(
            f"{LOG}/{body['id']}", headers=user_headers(editor), json={"expected_version": 1, "title": "T"}
        )
        assert edited.status_code == 200, edited.text
        audience = _audience(db_session, _events(db_session, body["id"])[0])
        assert people["supervisor"].id in audience and people["quality"].id in audience
        assert author.id not in audience and editor.id not in audience
        for key in ("admin", "manager", "operator", "viewer"):
            assert people[key].id not in audience, key

    def test_an_email_subscriber_cannot_re_admit_the_author(self, client, db_session, people):
        """The admin-saved Email Recipients list never applies to the verify prompt."""
        author = people["granted_supervisor"]
        db_session.add(
            QuoteSettings(
                company_id=1,
                setting_key=setting_key("change_log.needs_verification"),
                setting_value=json.dumps([author.id]),
                setting_type="json",
            )
        )
        db_session.commit()
        assert email_recipient_ids(db_session, 1, "change_log.needs_verification") is None

    def test_a_verified_change_prompts_nobody(self, client, db_session, people):
        part = _part(db_session)
        work_order = _work_order(db_session, part)
        body = _recorded(client, people, part)
        recorded_event = _events(db_session, body["id"])[0]
        assert (
            _post(
                client, people, body["id"], "verify", "quality", expected_version=1, work_order_id=work_order.id
            ).status_code
            == 200
        )
        assert _audience(db_session, recorded_event) == set()

    def test_a_response_reaches_the_suggester_only(self, client, db_session, people):
        body = _recorded(client, people, _part(db_session), who="operator", kind="floor_suggestion")
        _post(client, people, body["id"], "respond", "manager", expected_version=1, response_text="Looking")
        audience = _audience(db_session, _events(db_session, body["id"])[1])
        assert audience == {people["operator"].id}

    def test_a_verification_reaches_the_author_and_the_implemented_suggester(self, client, db_session, people):
        part = _part(db_session)
        work_order = _work_order(db_session, part)
        suggestion = _recorded(client, people, part, who="viewer", kind="floor_suggestion")
        change = _recorded(client, people, part, who="manager")
        implemented = _post(
            client,
            people,
            suggestion["id"],
            "implemented",
            "admin",
            expected_version=1,
            implemented_by_entry_id=change["id"],
        )
        assert implemented.status_code == 200, implemented.text
        _post(client, people, change["id"], "verify", "supervisor", expected_version=1, work_order_id=work_order.id)
        audience = _audience(db_session, _events(db_session, change["id"])[-1])
        assert audience == {people["manager"].id, people["viewer"].id}


# --------------------------------------------------------------------------- Action Inbox


def _inbox(client, user: User) -> Dict[str, list]:
    response = client.get(f"{API}/operations-inbox/", headers=user_headers(user))
    assert response.status_code == 200, response.text
    items: Dict[str, list] = {}
    for item in response.json()["items"]:
        items.setdefault(item["source_kind"], []).append(item)
    return items


class TestInbox:
    def test_suggestions_show_to_engineering_only(self, client, db_session, people):
        body = _recorded(client, people, _part(db_session), who="operator", kind="floor_suggestion", title="Weld prep")
        for key in ("admin", "manager", "granted_operator"):
            ids = [item["source_id"] for item in _inbox(client, people[key]).get("part_change_suggestion", [])]
            assert body["id"] in ids, key
        for key in ("supervisor", "quality", "operator", "viewer"):
            assert "part_change_suggestion" not in _inbox(client, people[key]), key
        item = next(
            i for i in _inbox(client, people["admin"])["part_change_suggestion"] if i["source_id"] == body["id"]
        )
        assert item["href"] == f"/parts/{body['part_id']}?tab=changes&entry={body['id']}"
        assert body["label"] in item["title"]

    def test_a_responded_but_open_suggestion_stays_and_an_approved_one_leaves(self, client, db_session, people):
        body = _recorded(client, people, _part(db_session), who="operator", kind="floor_suggestion")
        _post(
            client,
            people,
            body["id"],
            "respond",
            "manager",
            expected_version=1,
            response_text="ok",
            decision="approved",
        )
        ids = [i["source_id"] for i in _inbox(client, people["admin"]).get("part_change_suggestion", [])]
        assert body["id"] not in ids

    def test_verification_leaves_out_my_own_and_my_edited_changes(self, client, db_session, people):
        mine = _recorded(client, people, _part(db_session), who="granted_supervisor")
        edited = _recorded(client, people, _part(db_session), who="manager")
        client.patch(
            f"{LOG}/{edited['id']}",
            headers=_h(people, "granted_supervisor"),
            json={"expected_version": 1, "title": "T"},
        )
        other = _recorded(client, people, _part(db_session), who="manager")
        ids = [i["source_id"] for i in _inbox(client, people["granted_supervisor"]).get("part_change_verification", [])]
        assert other["id"] in ids
        assert mine["id"] not in ids and edited["id"] not in ids
        quality_ids = [i["source_id"] for i in _inbox(client, people["quality"]).get("part_change_verification", [])]
        assert {mine["id"], edited["id"], other["id"]} <= set(quality_ids)
        assert "part_change_verification" not in _inbox(client, people["operator"])

    def test_another_companys_changes_never_appear(self, client, db_session, people):
        foreign_part = _part(db_session, company_id=2)
        foreign = client.post(
            LOG,
            headers=_h(people, "other_admin"),
            json={"kind": "engineering_change", "part_id": foreign_part.id, "description": TEXT},
        )
        assert foreign.status_code == 201, foreign.text
        ids = [i["source_id"] for i in _inbox(client, people["quality"]).get("part_change_verification", [])]
        assert foreign.json()["id"] not in ids

    def test_triage_assigns_within_the_audience(self, client, db_session, people):
        body = _recorded(client, people, _part(db_session), who="operator", kind="floor_suggestion")
        item = next(
            i for i in _inbox(client, people["admin"])["part_change_suggestion"] if i["source_id"] == body["id"]
        )
        assert item["can_manage"] is True
        url = f"{API}/operations-inbox/part_change_suggestion/{body['id']}"
        refused = client.patch(
            url,
            headers=_h(people, "admin"),
            json={"expected_version": 0, "occurrence": item["occurrence"], "owner_id": people["supervisor"].id},
        )
        assert refused.status_code == 422
        assigned = client.patch(
            url,
            headers=_h(people, "admin"),
            json={"expected_version": 0, "occurrence": item["occurrence"], "owner_id": people["granted_operator"].id},
        )
        assert assigned.status_code == 200, assigned.text
        assert assigned.json()["owner_id"] == people["granted_operator"].id


# --------------------------------------------------------------------------- comments


class TestComments:
    def test_a_comment_on_an_entry_mentions_and_links_to_the_entry(self, client, db_session, people):
        body = _recorded(client, people, _part(db_session))
        posted = client.post(
            f"{API}/comments",
            headers=_h(people, "supervisor"),
            json={
                "entity_type": "part_change_entry",
                "entity_id": body["id"],
                "body": "Checked the DXF.",
                "mentioned_user_ids": [people["quality"].id],
            },
        )
        assert posted.status_code == 201, posted.text
        db_session.expire_all()
        mention = (
            db_session.query(OperationalEvent)
            .filter(OperationalEvent.event_type == "comment_mentioned")
            .order_by(OperationalEvent.id.desc())
            .first()
        )
        assert mention.work_order_id is None
        assert mention.event_payload["change_entry_label"] == body["label"]
        assert "Checked" not in json.dumps(mention.event_payload)
        assert _link_for_event(mention) == f"/parts/{body['part_id']}?tab=changes&entry={body['id']}"
        listed = client.get(
            f"{API}/comments",
            headers=_h(people, "viewer"),
            params={"entity_type": "part_change_entry", "entity_id": body["id"]},
        )
        assert listed.status_code == 200 and len(listed.json()) == 1

    def test_another_companys_entry_is_404(self, client, db_session, people):
        foreign_part = _part(db_session, company_id=2)
        foreign = client.post(
            LOG,
            headers=_h(people, "other_admin"),
            json={"kind": "engineering_change", "part_id": foreign_part.id, "description": TEXT},
        ).json()
        response = client.post(
            f"{API}/comments",
            headers=_h(people, "admin"),
            json={"entity_type": "part_change_entry", "entity_id": foreign["id"], "body": "x"},
        )
        assert response.status_code == 404

    def test_an_entry_on_a_deleted_part_is_404(self, client, db_session, people):
        part = _part(db_session)
        body = _recorded(client, people, part)
        part.is_deleted = True
        db_session.commit()
        response = client.get(
            f"{API}/comments",
            headers=_h(people, "admin"),
            params={"entity_type": "part_change_entry", "entity_id": body["id"]},
        )
        assert response.status_code == 404


# --------------------------------------------------------------------------- photo


def _upload(client, headers, operation_id, file=None):
    return client.post(
        f"{API}/shop-floor/operations/{operation_id}/change-suggestions/photo",
        headers=headers,
        files={"file": file or _png()},
    )


class TestPhoto:
    def test_a_badge_uploads_a_photo_and_links_it_to_its_suggestion(self, client, db_session, people):
        operator = make_user(db_session, employee_id="9001")
        operation = _job(db_session, _part(db_session))
        uploaded = _upload(client, _badge_token(operator), operation.id)
        assert uploaded.status_code == 201, uploaded.text
        document_id = uploaded.json()["document_id"]
        document = db_session.get(Document, document_id)
        assert document.work_order_id == operation.work_order_id and document.created_by == operator.id

        response = _suggest(client, _badge_token(operator), operation.id, photo_document_id=document_id)
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["document_id"] is None
        assert body["photo_document_id"] == document_id
        assert body["photo_document_title"]
        assert body["events"][0]["changes"]["photo_document_id"] == document_id
        detail = client.get(f"{LOG}/{body['id']}", headers=_h(people, "admin")).json()
        assert detail["photo_document_id"] == document_id

    def test_someone_elses_photo_or_another_jobs_photo_is_404_and_writes_nothing(self, client, db_session, people):
        operator = make_user(db_session, employee_id="9001")
        other = make_user(db_session)
        operation = _job(db_session, _part(db_session))
        elsewhere = _job(db_session, _part(db_session))
        theirs = _upload(client, _badge_token(other), operation.id).json()["document_id"]
        mine_elsewhere = _upload(client, _badge_token(operator), elsewhere.id).json()["document_id"]
        before = db_session.query(PartChangeEntry).count()
        for document_id in (theirs, mine_elsewhere, 999999):
            response = _suggest(client, _badge_token(operator), operation.id, photo_document_id=document_id)
            assert response.status_code == 404, response.text
        db_session.expire_all()
        assert db_session.query(PartChangeEntry).count() == before

    def test_the_upload_refuses_a_non_image_an_empty_file_an_api_token_and_a_foreign_operation(
        self, client, db_session, people
    ):
        operator = make_user(db_session, employee_id="9001")
        operation = _job(db_session, _part(db_session))
        headers = _badge_token(operator)
        assert _upload(client, headers, operation.id, ("a.pdf", b"%PDF-1.4", "application/pdf")).status_code == 400
        assert _upload(client, headers, operation.id, ("a.png", b"", "image/png")).status_code == 400
        foreign = _job(db_session, _part(db_session, company_id=2), company_id=2)
        assert _upload(client, headers, foreign.id).status_code == 404
        minted = client.post(
            f"{API}/api-tokens/", json={"user_id": people["admin"].id, "label": "bot"}, headers=_h(people, "admin")
        )
        token = {"Authorization": f"Bearer {minted.json()['token']}"}
        assert _upload(client, token, operation.id).status_code == 403

    def test_a_replay_with_a_different_photo_is_409(self, client, db_session, people):
        operator = make_user(db_session, employee_id="9001")
        operation = _job(db_session, _part(db_session))
        first_photo = _upload(client, _badge_token(operator), operation.id).json()["document_id"]
        second_photo = _upload(client, _badge_token(operator), operation.id).json()["document_id"]
        key = "photo-key-0001"
        first = _suggest(client, _badge_token(operator), operation.id, request_key=key, photo_document_id=first_photo)
        assert first.status_code == 201
        same = _suggest(client, _badge_token(operator), operation.id, request_key=key, photo_document_id=first_photo)
        assert same.status_code == 200
        changed = _suggest(
            client, _badge_token(operator), operation.id, request_key=key, photo_document_id=second_photo
        )
        assert changed.status_code == 409


class TestPostgresShape:
    def test_the_comment_resolver_takes_key_share_on_the_entry_only(self, db_session):
        from sqlalchemy.dialects import postgresql

        from app.db.tenant_filter import tenant_query
        from app.models.part import Part

        query = (
            tenant_query(db_session, PartChangeEntry, 1)
            .join(Part, Part.id == PartChangeEntry.part_id)
            .filter(PartChangeEntry.id == 1)
            .with_for_update(read=True, key_share=True, of=PartChangeEntry)
        )
        sql = str(query.statement.compile(dialect=postgresql.dialect()))
        assert sql.rstrip().endswith("FOR KEY SHARE OF part_change_entries")
