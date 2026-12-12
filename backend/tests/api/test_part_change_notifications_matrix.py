"""PR 5c test matrix: the rows of the brief's Tests section (and pr5map.txt section D) that the 5c
build file (``test_part_change_notifications.py``) leaves open.

* **Payload hygiene, structurally** -- every change-log event a full lifecycle emits carries ids, the
  label and closed-vocabulary statuses only: no description, title, response, verification note,
  withdraw reason, part number, unit number or photo; nothing under ``reason``; and every value under
  an email ``_DETAIL_KEYS`` key is a status word.
* **Dispatch end to end** (``dispatch_for_event``, the worker's own entry point) -- the verify prompt
  reaches Supervisor and Quality as an in-app row linking to the entry, and never the author or an
  editor even when both are saved as email subscribers; a grant-holding author is never told of their
  own suggestion; two responses on one entry are two notifications (the entity is the event row); a
  verification on a work order links to the entry, not the job.
* **Resolvers fail closed** -- an event in another company, an entry on a deleted part, an inactive or
  foreign Supervisor, and a change withdrawn or superseded before the worker ran reach nobody.
* **Inbox** -- a grant-holding Viewer sees suggestions but not verifications; an ungranted Viewer sees
  neither; terminal, deleted-part and wrong-kind entries never appear in either source.
* **Comments** -- API tokens and crew badge tokens are refused; an absent id and a foreign list are
  404; a comment writes its audit row; a mention dispatches to the entry link only for a live record.
* **Photo** -- the upload writes a required audit row (503 and no document when it cannot); a same-person
  same-job document that is not an image quality record cannot be named; a badge-only /kiosk session
  may upload.

Every name and value is synthetic (ZZ-100-TEST-A, TU-1000-A, badge 9001).
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Dict, List
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.orm import Session

import app.services.notification_dispatch as dispatch
from app.models.audit_log import AuditLog
from app.models.document import Document, DocumentType
from app.models.notification import Notification
from app.models.operational_event import OperationalEvent
from app.models.quote_config import QuoteSettings
from app.models.user import User, UserRole
from app.services import part_change_notifications as notifications
from app.services.audit_service import AuditService, AuditWriteError
from app.services.notification_catalog import CATALOG, SOURCE_EVENT_TYPE_TO_KEY
from app.services.notification_dispatch import _DETAIL_KEYS, _recipients_for_entry
from app.services.notification_email_recipients import setting_key
from tests.api.kiosk_test_helpers import make_user, user_headers
from tests.api.test_floor_change_suggestions import _badge_token, _job, _kiosk_session, _suggest
from tests.api.test_part_change_log import API, LOG, _h, _part, _post, _recorded, _work_order

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

DESCRIPTION = "Trim 1 in off item 7-2 on the DXF."
TITLE = "Weld prep chamfer"
RESPONSE = "Engineering will redraw the weld prep."
NOTE = "Seen on the floor, chamfer present."
WITHDRAW_REASON = "Recorded against the wrong item."
ALLOWED_PAYLOAD_KEYS = {"entry_id", "part_id", "event_id", "change_entry_label", "status", "old_status", "new_status"}
STATUS_WORDS = {
    "open",
    "under_review",
    "approved",
    "rejected",
    "implemented",
    "recorded",
    "verified",
    "withdrawn",
    "superseded",
    "needs_reconfirmation",
}


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    roles = {
        "admin": UserRole.ADMIN,
        "manager": UserRole.MANAGER,
        "supervisor": UserRole.SUPERVISOR,
        "quality": UserRole.QUALITY,
        "operator": UserRole.OPERATOR,
        "viewer": UserRole.VIEWER,
        "granted_operator": UserRole.OPERATOR,
        "granted_supervisor": UserRole.SUPERVISOR,
        "granted_viewer": UserRole.VIEWER,
    }
    users = {key: make_user(db_session, role=role) for key, role in roles.items()}
    users["other_admin"] = make_user(db_session, role=UserRole.ADMIN, company_id=2)
    for key in ("granted_operator", "granted_supervisor", "granted_viewer"):
        users[key].engineering_authorized = True
        users[key].engineering_authorized_at = datetime.utcnow()
        users[key].engineering_authorized_by = users["admin"].id
    db_session.commit()
    return users


def _events(db: Session, entry_id: int) -> List[OperationalEvent]:
    db.expire_all()
    rows = db.query(OperationalEvent).filter(OperationalEvent.source_module == notifications.SOURCE_MODULE).all()
    return sorted(
        (row for row in rows if (row.event_payload or {}).get("entry_id") == entry_id), key=lambda row: row.id
    )


def _audience(db: Session, event) -> set:
    entry = CATALOG[SOURCE_EVENT_TYPE_TO_KEY[event.event_type]]
    return {user.id for user in _recipients_for_entry(db, entry, event, event.company_id)}


@pytest.fixture
def fan_out(db_session, monkeypatch):
    """Run the worker's ``dispatch_for_event`` with the email queue and the Redis dedup stubbed."""
    email = AsyncMock()
    monkeypatch.setattr(dispatch, "_enqueue_email", email)
    monkeypatch.setattr(dispatch, "_dedup_reserve", AsyncMock(return_value=True))

    def run(event) -> List[Notification]:
        before = {row.id for row in db_session.query(Notification.id).all()}
        asyncio.run(dispatch.dispatch_for_event(db_session, event))
        db_session.flush()
        return [row for row in db_session.query(Notification).order_by(Notification.id) if row.id not in before]

    run.email = email
    return run


def _png() -> tuple:
    return ("weld.png", b"\x89PNG\r\n\x1a\nfake-image-bytes", "image/png")


def _upload(client, headers, operation_id, file=None):
    return client.post(
        f"{API}/shop-floor/operations/{operation_id}/change-suggestions/photo",
        headers=headers,
        files={"file": file or _png()},
    )


def _inbox(client, user: User) -> Dict[str, list]:
    response = client.get(f"{API}/operations-inbox/", headers=user_headers(user))
    assert response.status_code == 200, response.text
    items: Dict[str, list] = {}
    for item in response.json()["items"]:
        items.setdefault(item["source_kind"], []).append(item["source_id"])
    return items


# --------------------------------------------------------------------------- payload hygiene


class TestPayloadHygiene:
    def _assert_text_free(self, events, *forbidden: str):
        assert events, "expected at least one change-log event"
        for event in events:
            payload = event.event_payload or {}
            assert set(payload) <= ALLOWED_PAYLOAD_KEYS, (event.event_type, payload)
            assert "reason" not in payload
            dumped = json.dumps(payload)
            for text in forbidden:
                assert text not in dumped, (event.event_type, text)
            for key, _label in _DETAIL_KEYS:
                if key in payload:
                    assert payload[key] in STATUS_WORDS, (event.event_type, key, payload[key])

    def test_a_whole_office_lifecycle_emits_only_ids_label_and_status_words(self, client, db_session, people):
        part = _part(db_session)
        work_order = _work_order(db_session, part)
        suggestion = _recorded(
            client, people, part, who="operator", kind="floor_suggestion", title=TITLE, description=DESCRIPTION
        )
        assert (
            _post(
                client,
                people,
                suggestion["id"],
                "respond",
                "manager",
                expected_version=1,
                response_text=RESPONSE,
                decision="under_review",
            ).status_code
            == 200
        )
        change = _recorded(client, people, part, who="manager", title=TITLE, work_order_id=work_order.id)
        verified = _post(
            client,
            people,
            change["id"],
            "verify",
            "supervisor",
            expected_version=1,
            work_order_id=work_order.id,
            note=NOTE,
        )
        assert verified.status_code == 200, verified.text
        events = _events(db_session, suggestion["id"]) + _events(db_session, change["id"])
        assert [event.event_type for event in events] == [
            "part_change_suggestion_created",
            "part_change_responded",
            "part_change_recorded",
            "part_change_verified",
        ]
        self._assert_text_free(events, DESCRIPTION, TITLE, RESPONSE, NOTE, part.part_number, "TU-1000-A")
        for event in events:
            assert event.company_id == 1
            assert event.entity_type == notifications.EVENT_ENTITY_TYPE

    def test_an_old_revision_job_verify_emits_only_ids_label_and_a_status_word(self, client, db_session, people):
        """Unit change log PR 13: a needs_reconfirmation change verified on an old-revision job emits the
        existing ``part_change_verified`` with ``status=needs_reconfirmation`` -- no new catalog key, no text;
        and ``change_verifiers`` reaches nobody for a needs_reconfirmation entry (no new prompt)."""
        part = _part(db_session)
        work_order = _work_order(db_session, part)
        change = _recorded(client, people, part, who="manager", title=TITLE, description=DESCRIPTION)
        bumped = client.post(
            f"{API}/parts/{part.id}/revision",
            headers=_h(people, "admin"),
            json={"new_revision": "B", "reason": "Customer drawing moved"},
        )
        assert bumped.status_code == 200, bumped.text
        recorded_event = _events(db_session, change["id"])[0]
        assert _audience(db_session, recorded_event) == set()  # change_verifiers: not recorded any more
        verified = _post(
            client,
            people,
            change["id"],
            "verify",
            "quality",
            expected_version=2,
            work_order_id=work_order.id,
            note=NOTE,
        )
        assert verified.status_code == 200, verified.text
        assert verified.json()["status"] == "needs_reconfirmation"
        events = [e for e in _events(db_session, change["id"]) if e.event_type == "part_change_verified"]
        assert len(events) == 1
        assert events[0].event_payload["status"] == "needs_reconfirmation"
        assert "status" in dict(_DETAIL_KEYS)
        self._assert_text_free(events, DESCRIPTION, TITLE, NOTE)

    def test_a_withdraw_emits_nothing_so_its_reason_cannot_leave(self, client, db_session, people):
        change = _recorded(client, people, _part(db_session), who="manager")
        withdrawn = _post(client, people, change["id"], "withdraw", "admin", expected_version=1, reason=WITHDRAW_REASON)
        assert withdrawn.status_code == 200, withdrawn.text
        events = _events(db_session, change["id"])
        assert [event.event_type for event in events] == ["part_change_recorded"]
        self._assert_text_free(events, WITHDRAW_REASON)

    def test_a_kiosk_suggestion_with_a_photo_carries_neither_its_text_nor_the_photo(self, client, db_session, people):
        operator = make_user(db_session, employee_id="9001")
        part = _part(db_session)
        operation = _job(db_session, part)
        photo = _upload(client, _badge_token(operator), operation.id)
        assert photo.status_code == 201, photo.text
        response = _suggest(
            client,
            _badge_token(operator),
            operation.id,
            description=DESCRIPTION,
            photo_document_id=photo.json()["document_id"],
        )
        assert response.status_code == 201, response.text
        events = _events(db_session, response.json()["id"])
        self._assert_text_free(events, DESCRIPTION, part.part_number, photo.json()["document_number"])
        assert "photo_document_id" not in events[0].event_payload


# --------------------------------------------------------------------------- dispatch end to end


class TestDispatch:
    def test_the_verify_prompt_never_reaches_an_author_or_editor_saved_as_email_subscribers(
        self, client, db_session, people, fan_out
    ):
        author = people["granted_supervisor"]
        editor = make_user(db_session, role=UserRole.QUALITY)
        editor.engineering_authorized = True
        db_session.commit()
        part = _part(db_session)
        body = _recorded(client, people, part, who="granted_supervisor", title=TITLE)
        edited = client.patch(
            f"{LOG}/{body['id']}", headers=user_headers(editor), json={"expected_version": 1, "title": "T2"}
        )
        assert edited.status_code == 200, edited.text
        db_session.add(
            QuoteSettings(
                company_id=1,
                setting_key=setting_key("change_log.needs_verification"),
                setting_value=json.dumps([author.id, editor.id]),
                setting_type="json",
            )
        )
        db_session.commit()

        rows = fan_out(_events(db_session, body["id"])[0])
        recipients = {row.user_id for row in rows}
        assert people["supervisor"].id in recipients and people["quality"].id in recipients
        assert author.id not in recipients and editor.id not in recipients
        emailed = {call.kwargs["user"].id for call in fan_out.email.call_args_list}
        assert author.id not in emailed and editor.id not in emailed
        for row in rows:
            assert row.event_key == "change_log.needs_verification"
            assert row.link == f"/parts/{part.id}?tab=changes&entry={body['id']}"
            assert body["label"] in row.title
            assert TITLE not in (row.title + (row.body or "")) and DESCRIPTION not in (row.body or "")
            assert part.part_number not in (row.title + (row.body or ""))

    def test_a_grant_holding_author_is_not_told_of_their_own_suggestion(self, client, db_session, people, fan_out):
        body = _recorded(client, people, _part(db_session), who="granted_operator", kind="floor_suggestion")
        rows = fan_out(_events(db_session, body["id"])[0])
        recipients = {row.user_id for row in rows}
        assert people["granted_operator"].id not in recipients
        for key in ("admin", "manager", "granted_supervisor", "granted_viewer"):
            assert people[key].id in recipients, key
        for key in ("supervisor", "quality", "operator", "viewer", "other_admin"):
            assert people[key].id not in recipients, key

    def test_two_responses_on_one_entry_are_two_notifications(self, client, db_session, people, fan_out):
        body = _recorded(client, people, _part(db_session), who="operator", kind="floor_suggestion")
        first = _post(client, people, body["id"], "respond", "manager", expected_version=1, response_text="One")
        assert first.status_code == 200, first.text
        second = _post(
            client,
            people,
            body["id"],
            "respond",
            "admin",
            expected_version=first.json()["version"],
            response_text="Two",
        )
        assert second.status_code == 200, second.text
        responses = [e for e in _events(db_session, body["id"]) if e.event_type == "part_change_responded"]
        assert len(responses) == 2
        rows = fan_out(responses[0]) + fan_out(responses[1])
        assert [row.user_id for row in rows] == [people["operator"].id, people["operator"].id]
        assert rows[0].related_id != rows[1].related_id
        assert all(row.related_type == notifications.EVENT_ENTITY_TYPE for row in rows)

    def test_a_verification_on_a_work_order_links_to_the_entry_not_the_job(self, client, db_session, people, fan_out):
        part = _part(db_session)
        work_order = _work_order(db_session, part)
        change = _recorded(client, people, part, who="manager")
        assert (
            _post(
                client, people, change["id"], "verify", "quality", expected_version=1, work_order_id=work_order.id
            ).status_code
            == 200
        )
        verified = _events(db_session, change["id"])[-1]
        assert verified.work_order_id == work_order.id
        rows = fan_out(verified)
        assert [row.user_id for row in rows] == [people["manager"].id]
        assert rows[0].link == f"/parts/{part.id}?tab=changes&entry={change['id']}"


# --------------------------------------------------------------------------- resolvers fail closed


class TestResolversFailClosed:
    def test_an_event_in_another_company_naming_this_companys_entry_reaches_nobody(self, client, db_session, people):
        body = _recorded(client, people, _part(db_session), who="operator", kind="floor_suggestion")
        real = _events(db_session, body["id"])[0]
        make_user(db_session, role=UserRole.SUPERVISOR, company_id=2)
        for event_type in notifications.EVENT_TYPES:
            forged = OperationalEvent(
                company_id=2,
                event_type=event_type,
                source_module=notifications.SOURCE_MODULE,
                entity_type=notifications.EVENT_ENTITY_TYPE,
                entity_id=real.entity_id,
                event_payload=dict(real.event_payload),
            )
            entry = CATALOG[SOURCE_EVENT_TYPE_TO_KEY[event_type]]
            assert entry.resolver(db_session, forged, 2) == [], event_type
            assert all(user.company_id == 2 for user in _recipients_for_entry(db_session, entry, forged, 2))

    def test_an_entry_on_a_deleted_part_reaches_nobody_through_its_resolver(self, client, db_session, people):
        part = _part(db_session)
        suggestion = _recorded(client, people, part, who="operator", kind="floor_suggestion")
        change = _recorded(client, people, part, who="manager")
        events = _events(db_session, suggestion["id"]) + _events(db_session, change["id"])
        part.is_deleted = True
        db_session.commit()
        for event in events:
            entry = CATALOG[SOURCE_EVENT_TYPE_TO_KEY[event.event_type]]
            assert entry.resolver(db_session, event, 1) == [], event.event_type

    def test_inactive_and_foreign_supervisors_are_never_asked_to_verify(self, client, db_session, people):
        inactive = make_user(db_session, role=UserRole.SUPERVISOR, is_active=False)
        foreign = make_user(db_session, role=UserRole.QUALITY, company_id=2)
        body = _recorded(client, people, _part(db_session), who="manager")
        audience = _audience(db_session, _events(db_session, body["id"])[0])
        assert people["supervisor"].id in audience
        assert inactive.id not in audience and foreign.id not in audience

    @pytest.mark.parametrize("verb", ["withdraw", "supersede"])
    def test_a_change_closed_before_the_worker_ran_prompts_nobody(self, client, db_session, people, verb):
        body = _recorded(client, people, _part(db_session), who="manager")
        recorded = _events(db_session, body["id"])[0]
        closed = _post(client, people, body["id"], verb, "admin", expected_version=1, reason="Duplicate")
        assert closed.status_code == 200, closed.text
        assert _audience(db_session, recorded) == set()


# --------------------------------------------------------------------------- Action Inbox


class TestInboxVisibility:
    def test_a_grant_holding_viewer_sees_suggestions_but_never_verifications(self, client, db_session, people):
        suggestion = _recorded(client, people, _part(db_session), who="operator", kind="floor_suggestion")
        change = _recorded(client, people, _part(db_session), who="manager")
        granted = _inbox(client, people["granted_viewer"])
        assert suggestion["id"] in granted.get("part_change_suggestion", [])
        assert "part_change_verification" not in granted
        plain = _inbox(client, people["viewer"])
        assert "part_change_suggestion" not in plain and "part_change_verification" not in plain
        # Admin and Manager may verify (VERIFY_ROLES), so a change they did not write is theirs to verify.
        assert change["id"] in _inbox(client, people["admin"]).get("part_change_verification", [])

    def test_terminal_deleted_part_and_wrong_kind_entries_never_appear(self, client, db_session, people):
        part = _part(db_session)
        work_order = _work_order(db_session, part)
        # A suggestion leaves the queue by a decision (rejected); withdraw is for recorded changes.
        rejected_suggestion = _recorded(client, people, part, who="operator", kind="floor_suggestion")
        rejected = _post(
            client,
            people,
            rejected_suggestion["id"],
            "respond",
            "admin",
            expected_version=1,
            response_text="No",
            decision="rejected",
        )
        assert rejected.status_code == 200, rejected.text
        verified = _recorded(client, people, part, who="manager")
        assert (
            _post(
                client, people, verified["id"], "verify", "supervisor", expected_version=1, work_order_id=work_order.id
            ).status_code
            == 200
        )
        withdrawn_change = _recorded(client, people, part, who="manager")
        assert (
            _post(
                client, people, withdrawn_change["id"], "withdraw", "admin", expected_version=1, reason="Dup"
            ).status_code
            == 200
        )
        open_suggestion = _recorded(client, people, part, who="operator", kind="floor_suggestion")
        live_change = _recorded(client, people, part, who="manager")

        doomed_part = _part(db_session)
        doomed_suggestion = _recorded(client, people, doomed_part, who="operator", kind="floor_suggestion")
        doomed_change = _recorded(client, people, doomed_part, who="manager")
        doomed_part.is_deleted = True
        db_session.commit()

        items = _inbox(client, people["admin"])
        suggestions = set(items.get("part_change_suggestion", []))
        verifications = set(items.get("part_change_verification", []))
        assert open_suggestion["id"] in suggestions
        assert live_change["id"] in verifications
        assert not suggestions & {rejected_suggestion["id"], doomed_suggestion["id"], live_change["id"]}
        assert not verifications & {
            verified["id"],
            withdrawn_change["id"],
            doomed_change["id"],
            open_suggestion["id"],
        }


# --------------------------------------------------------------------------- comments


class TestCommentsOnEntries:
    def test_api_tokens_and_crew_badge_tokens_are_refused(self, client, db_session, people):
        body = _recorded(client, people, _part(db_session), who="manager")
        minted = client.post(
            f"{API}/api-tokens/", json={"user_id": people["admin"].id, "label": "bot"}, headers=_h(people, "admin")
        )
        assert minted.status_code == 201, minted.text
        token = {"Authorization": f"Bearer {minted.json()['token']}", "X-Requested-With": "XMLHttpRequest"}
        payload = {"entity_type": "part_change_entry", "entity_id": body["id"], "body": "Checked."}
        assert client.post(f"{API}/comments", headers=token, json=payload).status_code == 403
        badge = _badge_token(make_user(db_session, employee_id="9001"))
        assert client.post(f"{API}/comments", headers=badge, json=payload).status_code == 403
        listed = client.get(
            f"{API}/comments", headers=badge, params={"entity_type": "part_change_entry", "entity_id": body["id"]}
        )
        assert listed.status_code == 403
        db_session.expire_all()
        assert db_session.query(OperationalEvent).filter(OperationalEvent.source_module == "comments").count() == 0

    def test_a_badge_only_session_reads_the_thread_but_cannot_write_or_watch_it(self, client, db_session, people):
        """Owner ruling Q1: a badge alone raises a floor suggestion, nothing more -- not a comment, an
        edit, a delete or a watch on the engineering record. A password session passes; work orders are unchanged."""
        from app.services.part_change_service import BADGE_ONLY_DETAIL

        body = _recorded(client, people, _part(db_session), who="manager")
        operator = make_user(db_session, employee_id="9001")
        badge_only = _kiosk_session(operator)
        with_password = user_headers(operator)
        target = {"entity_type": "part_change_entry", "entity_id": body["id"]}

        listed = client.get(f"{API}/comments", headers=badge_only, params=target)
        assert listed.status_code == 200, listed.text
        refused = client.post(f"{API}/comments", headers=badge_only, json={**target, "body": "Checked."})
        assert refused.status_code == 403 and refused.json()["detail"] == BADGE_ONLY_DETAIL
        watched = client.post(f"{API}/watchers", headers=badge_only, json=target)
        assert watched.status_code == 403 and watched.json()["detail"] == BADGE_ONLY_DETAIL

        own = client.post(f"{API}/comments", headers=with_password, json={**target, "body": "Checked."})
        assert own.status_code == 201, own.text
        comment_id = own.json()["id"]
        edited = client.patch(
            f"{API}/comments/{comment_id}", headers=badge_only, json={"body": "Changed.", "mentioned_user_ids": []}
        )
        assert edited.status_code == 403 and edited.json()["detail"] == BADGE_ONLY_DETAIL
        deleted = client.delete(f"{API}/comments/{comment_id}", headers=badge_only)
        assert deleted.status_code == 403 and deleted.json()["detail"] == BADGE_ONLY_DETAIL
        assert client.delete(f"{API}/watchers", headers=badge_only, params=target).status_code == 200

        db_session.expire_all()
        rows = db_session.query(AuditLog).filter(AuditLog.resource_type == "comment").all()
        assert [row.resource_id for row in rows] == [comment_id]

        work_order = _work_order(db_session, _part(db_session))
        on_job = client.post(
            f"{API}/comments",
            headers=badge_only,
            json={"entity_type": "work_order", "entity_id": work_order.id, "body": "Checked."},
        )
        assert on_job.status_code == 201, on_job.text

    def test_an_absent_entry_and_a_foreign_thread_are_404(self, client, db_session, people):
        foreign_part = _part(db_session, company_id=2)
        foreign = client.post(
            LOG,
            headers=_h(people, "other_admin"),
            json={"kind": "engineering_change", "part_id": foreign_part.id, "description": DESCRIPTION},
        )
        assert foreign.status_code == 201, foreign.text
        for entity_id in (foreign.json()["id"], 999999):
            listed = client.get(
                f"{API}/comments",
                headers=_h(people, "admin"),
                params={"entity_type": "part_change_entry", "entity_id": entity_id},
            )
            assert listed.status_code == 404, entity_id
            posted = client.post(
                f"{API}/comments",
                headers=_h(people, "admin"),
                json={"entity_type": "part_change_entry", "entity_id": entity_id, "body": "x"},
            )
            assert posted.status_code == 404, entity_id

    def test_a_comment_writes_its_audit_row_and_its_mention_dispatches_to_the_entry(
        self, client, db_session, people, fan_out
    ):
        part = _part(db_session)
        work_order = _work_order(db_session, part)
        body = _recorded(client, people, part, who="manager", work_order_id=work_order.id)
        posted = client.post(
            f"{API}/comments",
            headers=_h(people, "supervisor"),
            json={
                "entity_type": "part_change_entry",
                "entity_id": body["id"],
                "body": "Checked the weld prep.",
                "mentioned_user_ids": [people["quality"].id],
            },
        )
        assert posted.status_code == 201, posted.text
        db_session.expire_all()
        audit = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "comment", AuditLog.resource_id == posted.json()["id"])
            .all()
        )
        assert len(audit) == 1 and audit[0].company_id == 1
        mention = (
            db_session.query(OperationalEvent)
            .filter(OperationalEvent.event_type == "comment_mentioned")
            .order_by(OperationalEvent.id.desc())
            .first()
        )
        rows = fan_out(mention)
        assert people["quality"].id in {row.user_id for row in rows}
        for row in rows:
            assert row.link == f"/parts/{part.id}?tab=changes&entry={body['id']}"
            assert "Checked the weld prep" not in (row.title + (row.body or ""))

    def test_a_mention_on_an_entry_whose_part_was_deleted_reaches_nobody(self, client, db_session, people, fan_out):
        part = _part(db_session)
        body = _recorded(client, people, part, who="manager")
        posted = client.post(
            f"{API}/comments",
            headers=_h(people, "supervisor"),
            json={
                "entity_type": "part_change_entry",
                "entity_id": body["id"],
                "body": "Checked.",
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
        part.is_deleted = True
        db_session.commit()
        assert fan_out(mention) == []


# --------------------------------------------------------------------------- photo


class TestPhotoEvidence:
    def test_the_upload_writes_a_required_audit_row(self, client, db_session, people):
        operator = make_user(db_session, employee_id="9001")
        operation = _job(db_session, _part(db_session))
        uploaded = _upload(client, _badge_token(operator), operation.id)
        assert uploaded.status_code == 201, uploaded.text
        db_session.expire_all()
        rows = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "document", AuditLog.resource_id == uploaded.json()["document_id"])
            .all()
        )
        assert len(rows) == 1
        row = rows[0]
        assert row.user_id == operator.id and row.company_id == 1
        extra = row.extra_data or {}
        assert extra.get("channel") == "kiosk" and extra.get("operation_id") == operation.id

    def test_a_failed_audit_stores_no_document(self, client, db_session, people, monkeypatch):
        operator = make_user(db_session, employee_id="9001")
        operation = _job(db_session, _part(db_session))
        before = db_session.query(Document).count()

        def refuse(self, *args, **kwargs):
            raise AuditWriteError("audit store down")

        monkeypatch.setattr(AuditService, "log_required", refuse)
        response = _upload(client, _badge_token(operator), operation.id)
        assert response.status_code == 503
        db_session.expire_all()
        assert db_session.query(Document).count() == before

    @pytest.mark.parametrize(
        ("document_type", "mime_type"),
        [(DocumentType.DRAWING, "image/png"), (DocumentType.QUALITY_RECORD, "application/pdf")],
    )
    def test_a_same_person_same_job_document_that_is_not_an_image_quality_record_cannot_be_named(
        self, client, db_session, people, document_type, mime_type
    ):
        operator = make_user(db_session, employee_id="9001")
        operation = _job(db_session, _part(db_session))
        document = Document(
            document_number=f"DOC-ZZ-PHOTO-{document_type.value}-{operation.id}",
            title="ZZ evidence",
            document_type=document_type,
            mime_type=mime_type,
            work_order_id=operation.work_order_id,
            created_by=operator.id,
            company_id=1,
        )
        db_session.add(document)
        db_session.commit()
        response = _suggest(client, _badge_token(operator), operation.id, photo_document_id=document.id)
        assert response.status_code == 404, response.text

    def test_a_badge_only_single_kiosk_session_may_upload(self, client, db_session, people):
        operator = make_user(db_session, employee_id="9001")
        operation = _job(db_session, _part(db_session))
        uploaded = _upload(client, _kiosk_session(operator), operation.id)
        assert uploaded.status_code == 201, uploaded.text
        response = _suggest(
            client, _kiosk_session(operator), operation.id, photo_document_id=uploaded.json()["document_id"]
        )
        assert response.status_code == 201, response.text
        assert response.json()["photo_document_id"] == uploaded.json()["document_id"]
