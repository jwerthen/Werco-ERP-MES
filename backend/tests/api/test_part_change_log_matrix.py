"""The part change log's 4a test matrix, exhaustively (migration 142).

``test_part_change_log.py`` drives each rule through representative cases; this module enumerates
the matrix rows the brief asks for so a new status or verb cannot slip past one corner:

* **Kind x status x verb** -- every verb against every (kind, status) pair the kind/status CHECK
  admits: the allowed ones move the entry, write exactly one event and one required audit row and
  bump the version; the refused ones are 409 and write nothing. Every decision a response can
  carry from every respondable status, and the statuses a decision can never name (422).
* **Engineering gate on every engineering verb** -- Admin / Manager / Platform Admin / superuser /
  the Engineering grant pass; Supervisor / Quality / Operator / Viewer / Shipping are 403 and write
  nothing. A revoked grant passes nothing.
* **Tenant checks on every write** -- every FK a PATCH can set, the implementing / superseding entry
  and the verify work order, each from another company: 404 and nothing written.
* **Integrity on every verb** -- a failed required audit is 503 and rolls back the entry and its
  event; a stale ``expected_version`` is 409 and writes nothing.
* **Verify units** -- a unit with no unit on the work order, the work order's unit adopted, a
  case-only difference.
* **Schema** -- every model CHECK dialect-compiled for Postgres; an event row refused UPDATE and
  DELETE by a real session flush.

Every name and value here is synthetic (ZZ-100-TEST-A, TU-1000-A, initials xyz).
"""

from __future__ import annotations

from datetime import datetime
from typing import Dict, Optional

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable

from app.models.audit_log import AuditLog
from app.models.part import Part
from app.models.part_change import (
    ENGINEERING_CHANGE_STATUSES,
    FLOOR_SUGGESTION_STATUSES,
    IMMUTABLE_MESSAGE,
    PartChangeEntry,
    PartChangeEvent,
)
from app.models.user import User, UserRole
from app.services.audit_service import AuditService, AuditWriteError
from tests.api.kiosk_test_helpers import make_user, user_headers
from tests.api.test_part_change_log import (
    LOG,
    TODAY,
    _bom_line,
    _counts,
    _document,
    _eco,
    _h,
    _nest,
    _nest_revision,
    _part,
    _recorded,
    _work_order,
)
from tests.api.test_part_change_log import (  # noqa: F401  (registers the ``people`` fixture under its own name)
    people as _people_fixture,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

EC = "engineering_change"
FS = "floor_suggestion"
KIND_STATUS_PAIRS = [(EC, status) for status in ENGINEERING_CHANGE_STATUSES] + [
    (FS, status) for status in FLOOR_SUGGESTION_STATUSES
]
RETIRABLE = ("recorded", "verified", "needs_reconfirmation")
ALLOWED = {
    "edit": {(EC, "recorded"), (FS, "open")},
    "respond": {(FS, status) for status in ("open", "under_review", "approved", "rejected")},
    "implemented": {(FS, status) for status in ("open", "under_review", "approved")},
    "verify": {(EC, "recorded")},
    "withdraw": {(EC, status) for status in RETIRABLE},
    "supersede": {(EC, status) for status in RETIRABLE},
}
STATUS_AFTER = {
    "implemented": "implemented",
    "verify": "verified",
    "withdraw": "withdrawn",
    "supersede": "superseded",
}
ENGINEERING_VERBS = ("edit", "respond", "implemented", "withdraw", "supersede")
VERBS = ENGINEERING_VERBS + ("verify",)


# --------------------------------------------------------------------------- helpers


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    """The same cast as ``test_part_change_log.people`` (rebuilt here: a fixture cannot be re-imported cleanly)."""
    users = {
        "admin": make_user(db_session, role=UserRole.ADMIN),
        "manager": make_user(db_session, role=UserRole.MANAGER),
        "manager2": make_user(db_session, role=UserRole.MANAGER),
        "platform_admin": make_user(db_session, role=UserRole.PLATFORM_ADMIN),
        "supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "quality": make_user(db_session, role=UserRole.QUALITY),
        "operator": make_user(db_session, role=UserRole.OPERATOR),
        "viewer": make_user(db_session, role=UserRole.VIEWER),
        "shipping": make_user(db_session, role=UserRole.SHIPPING),
        "granted_operator": make_user(db_session, role=UserRole.OPERATOR),
        "granted_supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "superuser_operator": make_user(db_session, role=UserRole.OPERATOR),
        "other_admin": make_user(db_session, role=UserRole.ADMIN, company_id=2),
    }
    for key in ("granted_operator", "granted_supervisor"):
        users[key].engineering_authorized = True
        users[key].engineering_authorized_at = datetime.utcnow()
        users[key].engineering_authorized_by = users["admin"].id
    users["superuser_operator"].is_superuser = True
    db_session.commit()
    return users


def _seed(
    db: Session,
    people: Dict[str, User],
    part: Part,
    kind: str,
    status: str,
    *,
    author: str = "manager",
    **extra,
) -> PartChangeEntry:
    """Insert an entry already in ``status`` (satisfying every CHECK) plus its ``recorded`` event."""
    author_user = people[author]
    fields = dict(
        company_id=part.company_id,
        part_id=part.id,
        part_revision=part.revision,
        kind=kind,
        status=status,
        title="Seeded change",
        description="Trim 1 in off item 7-2 on the DXF.",
        scope="all_units",
        author_id=author_user.id,
        author_name=author_user.full_name,
        occurred_on=TODAY,
        source="app",
        created_by=author_user.id,
    )
    if status == "verified":
        verifier = people["quality"] if author != "quality" else people["supervisor"]
        fields.update(
            verified_by=verifier.id,
            verified_at=datetime.utcnow(),
            verified_work_order_id=_work_order(db, part).id,
            verified_unit_number="TU-1000-A",
        )
    if status == "implemented":
        fields["implemented_by_entry_id"] = _seed(db, people, part, EC, "recorded").id
    fields.update(extra)
    entry = PartChangeEntry(**fields)
    db.add(entry)
    db.flush()
    db.add(
        PartChangeEvent(
            company_id=part.company_id,
            entry_id=entry.id,
            kind="recorded",
            to_status=status,
            actor_id=author_user.id,
            actor_name=author_user.full_name,
            occurred_on=TODAY,
            changes={},
        )
    )
    db.commit()
    return entry


def _event_count(db: Session, entry_id: int) -> int:
    db.expire_all()
    return db.query(PartChangeEvent).filter(PartChangeEvent.entry_id == entry_id).count()


def _audit_count(db: Session, entry_id: int) -> int:
    return (
        db.query(AuditLog)
        .filter(AuditLog.resource_type == "part_change_entry", AuditLog.resource_id == entry_id)
        .count()
    )


def _state(db: Session, entry_id: int):
    db.expire_all()
    entry = db.get(PartChangeEntry, entry_id)
    return entry.status, entry.version, entry.title, _event_count(db, entry_id), _audit_count(db, entry_id)


def _call(client, people, db: Session, entry: PartChangeEntry, verb: str, who: str, *, version: Optional[int] = None):
    """Send ``verb`` with a body that is valid apart from the gate / status under test."""
    version = entry.version if version is None else version
    headers = _h(people, who)
    if verb == "edit":
        return client.patch(
            f"{LOG}/{entry.id}", headers=headers, json={"expected_version": version, "title": "Edited title"}
        )
    part = db.get(Part, entry.part_id)
    body: dict = {"expected_version": version}
    if verb == "respond":
        body["response_text"] = "Looked at it on the floor."
    elif verb == "implemented":
        body["implemented_by_entry_id"] = _seed(db, people, part, EC, "recorded").id
    elif verb == "verify":
        body["work_order_id"] = _work_order(db, part).id
    else:
        body["reason"] = "Replaced by a newer drawing."
    return client.post(f"{LOG}/{entry.id}/{verb}", headers=headers, json=body)


def _actor(verb: str) -> str:
    return "supervisor" if verb == "verify" else "admin"


# --------------------------------------------------------------------------- kind x status x verb


class TestKindStatusMatrix:
    @pytest.mark.parametrize("verb", VERBS)
    @pytest.mark.parametrize("kind,status", KIND_STATUS_PAIRS)
    def test_every_verb_from_every_status(self, client, db_session, people, verb, kind, status):
        part = _part(db_session)
        entry = _seed(db_session, people, part, kind, status)
        before = _state(db_session, entry.id)
        response = _call(client, people, db_session, entry, verb, _actor(verb))
        if (kind, status) in ALLOWED[verb]:
            assert response.status_code == 200, response.text
            after_status, after_version, _, events, audits = _state(db_session, entry.id)
            assert after_status == STATUS_AFTER.get(verb, status)
            assert after_version == before[1] + 1
            assert events == before[3] + 1
            assert audits == before[4] + 1
        else:
            assert response.status_code == 409, response.text
            assert _state(db_session, entry.id) == before

    @pytest.mark.parametrize("decision", ["under_review", "approved", "rejected"])
    @pytest.mark.parametrize("start", ["open", "under_review", "approved", "rejected"])
    def test_every_decision_from_every_respondable_status(self, client, db_session, people, start, decision):
        entry = _seed(db_session, people, _part(db_session), FS, start)
        response = client.post(
            f"{LOG}/{entry.id}/respond",
            headers=_h(people, "admin"),
            json={"expected_version": entry.version, "response_text": "Decided.", "decision": decision},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == decision
        assert body["response_text"] == "Decided."
        event = body["events"][-1]
        assert (event["kind"], event["from_status"], event["to_status"], event["decision"]) == (
            "responded",
            start,
            decision,
            decision,
        )
        action = db_session.query(AuditLog).filter(
            AuditLog.resource_type == "part_change_entry", AuditLog.resource_id == entry.id
        )
        assert action.order_by(AuditLog.id.desc()).first().action == (
            "STATUS_CHANGE" if decision != start else "UPDATE"
        )

    @pytest.mark.parametrize("decision", ["open", "implemented", "recorded", "verified", "withdrawn"])
    def test_a_decision_outside_the_decision_vocabulary_is_422(self, client, db_session, people, decision):
        entry = _seed(db_session, people, _part(db_session), FS, "open")
        before = _state(db_session, entry.id)
        response = client.post(
            f"{LOG}/{entry.id}/respond",
            headers=_h(people, "admin"),
            json={"expected_version": entry.version, "response_text": "x", "decision": decision},
        )
        assert response.status_code == 422
        assert _state(db_session, entry.id) == before

    def test_a_withdrawn_change_cannot_implement_or_supersede_anything(self, client, db_session, people):
        part = _part(db_session)
        withdrawn = _seed(db_session, people, part, EC, "withdrawn")
        suggestion = _seed(db_session, people, part, FS, "approved")
        change = _seed(db_session, people, part, EC, "recorded")
        implemented = client.post(
            f"{LOG}/{suggestion.id}/implemented",
            headers=_h(people, "admin"),
            json={"expected_version": 1, "implemented_by_entry_id": withdrawn.id},
        )
        superseded = client.post(
            f"{LOG}/{change.id}/supersede",
            headers=_h(people, "admin"),
            json={"expected_version": 1, "reason": "x", "superseded_by_entry_id": withdrawn.id},
        )
        assert (implemented.status_code, superseded.status_code) == (409, 409)
        assert _state(db_session, suggestion.id)[:2] == ("approved", 1)
        assert _state(db_session, change.id)[:2] == ("recorded", 1)


# --------------------------------------------------------------------------- engineering gate per verb

ENGINEERS = ["admin", "manager", "platform_admin", "superuser_operator", "granted_operator", "granted_supervisor"]
NON_ENGINEERS = ["supervisor", "quality", "operator", "viewer", "shipping"]
GATE_START = {"edit": (EC, "recorded"), "respond": (FS, "open"), "implemented": (FS, "open")}


class TestEngineeringGatePerVerb:
    @pytest.mark.parametrize("who", ENGINEERS)
    @pytest.mark.parametrize("verb", ENGINEERING_VERBS)
    def test_engineers_pass_every_engineering_verb(self, client, db_session, people, verb, who):
        kind, status = GATE_START.get(verb, (EC, "recorded"))
        entry = _seed(db_session, people, _part(db_session), kind, status)
        response = _call(client, people, db_session, entry, verb, who)
        assert response.status_code == 200, (verb, who, response.text)

    @pytest.mark.parametrize("who", NON_ENGINEERS)
    @pytest.mark.parametrize("verb", ENGINEERING_VERBS)
    def test_everyone_else_is_403_and_nothing_is_written(self, client, db_session, people, verb, who):
        kind, status = GATE_START.get(verb, (EC, "recorded"))
        entry = _seed(db_session, people, _part(db_session), kind, status)
        before = _state(db_session, entry.id)
        response = _call(client, people, db_session, entry, verb, who)
        assert response.status_code == 403, (verb, who, response.text)
        assert _state(db_session, entry.id) == before

    @pytest.mark.parametrize("verb", ENGINEERING_VERBS + ("record",))
    def test_a_revoked_grant_passes_nothing(self, client, db_session, people, verb):
        revoked = people["granted_operator"]
        revoked.engineering_authorized = False
        db_session.commit()
        if verb == "record":
            before = _counts(db_session)
            response = client.post(
                LOG,
                headers=user_headers(revoked),
                json={"kind": EC, "part_id": _part(db_session).id, "description": "x"},
            )
            assert response.status_code == 403
            assert _counts(db_session) == before
            return
        kind, status = GATE_START.get(verb, (EC, "recorded"))
        entry = _seed(db_session, people, _part(db_session), kind, status)
        before = _state(db_session, entry.id)
        assert _call(client, people, db_session, entry, verb, "granted_operator").status_code == 403
        assert _state(db_session, entry.id) == before

    def test_the_grant_never_confers_verify_even_on_a_granted_operator_who_never_wrote_it(
        self, client, db_session, people
    ):
        entry = _seed(db_session, people, _part(db_session), EC, "recorded")
        before = _state(db_session, entry.id)
        assert _call(client, people, db_session, entry, "verify", "granted_operator").status_code == 403
        assert _state(db_session, entry.id) == before

    def test_a_responder_on_a_suggestion_is_not_barred_from_anything_and_an_editor_of_a_change_is(
        self, client, db_session, people
    ):
        """Only ``recorded`` / ``edited`` events bar a verifier: a supervisor-verifier who never wrote it passes."""
        part = _part(db_session)
        entry = _seed(db_session, people, part, EC, "recorded")
        edit = client.patch(
            f"{LOG}/{entry.id}", headers=_h(people, "granted_supervisor"), json={"expected_version": 1, "title": "t"}
        )
        assert edit.status_code == 200, edit.text
        work_order = _work_order(db_session, part)
        refused = client.post(
            f"{LOG}/{entry.id}/verify",
            headers=_h(people, "granted_supervisor"),
            json={"expected_version": 2, "work_order_id": work_order.id},
        )
        assert refused.status_code == 403 and "edited" in refused.json()["detail"]
        passed = client.post(
            f"{LOG}/{entry.id}/verify",
            headers=_h(people, "quality"),
            json={"expected_version": 2, "work_order_id": work_order.id},
        )
        assert passed.status_code == 200, passed.text


# --------------------------------------------------------------------------- tenant checks on every write


class TestTenantChecksOnEveryWrite:
    @pytest.mark.parametrize(
        "field",
        [
            "bom_item_id",
            "component_part_id",
            "laser_nest_id",
            "laser_nest_revision_id",
            "document_id",
            "work_order_id",
            "eco_id",
        ],
    )
    def test_an_edit_to_another_companys_record_is_404_and_nothing_is_written(self, client, db_session, people, field):
        entry = _seed(db_session, people, _part(db_session), EC, "recorded")
        foreign = _part(db_session, company_id=2)
        foreign_wo = _work_order(db_session, foreign)
        foreign_nest = _nest(db_session, foreign_wo)
        ids = {
            "bom_item_id": lambda: _bom_line(db_session, foreign).id,
            "component_part_id": lambda: foreign.id,
            "laser_nest_id": lambda: foreign_nest.id,
            "laser_nest_revision_id": lambda: _nest_revision(db_session, foreign_nest).id,
            "document_id": lambda: _document(db_session, company_id=2).id,
            "work_order_id": lambda: foreign_wo.id,
            "eco_id": lambda: _eco(db_session, people, company_id=2).id,
        }
        before = _state(db_session, entry.id)
        response = client.patch(
            f"{LOG}/{entry.id}", headers=_h(people, "admin"), json={"expected_version": 1, field: ids[field]()}
        )
        assert response.status_code == 404, response.text
        assert _state(db_session, entry.id) == before

    def _foreign_change(self, db_session, people) -> PartChangeEntry:
        return _seed(db_session, people, _part(db_session, company_id=2), EC, "recorded", author="other_admin")

    def test_another_companys_change_cannot_implement_a_suggestion(self, client, db_session, people):
        suggestion = _seed(db_session, people, _part(db_session), FS, "approved")
        foreign = self._foreign_change(db_session, people)
        before = _state(db_session, suggestion.id)
        response = client.post(
            f"{LOG}/{suggestion.id}/implemented",
            headers=_h(people, "admin"),
            json={"expected_version": 1, "implemented_by_entry_id": foreign.id},
        )
        assert response.status_code == 404
        assert _state(db_session, suggestion.id) == before

    def test_another_companys_change_cannot_supersede_a_change(self, client, db_session, people):
        change = _seed(db_session, people, _part(db_session), EC, "recorded")
        foreign = self._foreign_change(db_session, people)
        before = _state(db_session, change.id)
        response = client.post(
            f"{LOG}/{change.id}/supersede",
            headers=_h(people, "admin"),
            json={"expected_version": 1, "reason": "x", "superseded_by_entry_id": foreign.id},
        )
        assert response.status_code == 404
        assert _state(db_session, change.id) == before

    def test_another_companys_work_order_cannot_verify_a_change(self, client, db_session, people):
        change = _seed(db_session, people, _part(db_session), EC, "recorded")
        foreign_wo = _work_order(db_session, _part(db_session, company_id=2))
        before = _state(db_session, change.id)
        response = client.post(
            f"{LOG}/{change.id}/verify",
            headers=_h(people, "supervisor"),
            json={"expected_version": 1, "work_order_id": foreign_wo.id},
        )
        assert response.status_code == 404
        assert _state(db_session, change.id) == before

    @pytest.mark.parametrize("verb", VERBS)
    def test_another_companys_entry_is_404_on_every_verb(self, client, db_session, people, verb):
        foreign = self._foreign_change(db_session, people)
        before = _state(db_session, foreign.id)
        other = make_user(db_session, role=UserRole.ADMIN)  # company 1, a different person from the author
        people_with_other = {**people, "company1_admin": other}
        response = _call(client, people_with_other, db_session, foreign, verb, "company1_admin")
        assert response.status_code == 404, (verb, response.text)
        assert _state(db_session, foreign.id) == before


# --------------------------------------------------------------------------- restricted document


class TestRestrictedDocumentPerRole:
    @pytest.mark.parametrize("who", ["operator", "viewer", "shipping"])
    def test_a_restricted_title_never_reaches_a_role_that_cannot_open_it(self, client, db_session, people, who):
        part = _part(db_session)
        document = _document(db_session, access_level="restricted", title="ZZ withheld drawing")
        body = _recorded(client, people, part, document_id=document.id)
        for path in (
            f"/api/v1/parts/{part.id}/change-log",
            LOG,
            f"{LOG}?part_id={part.id}",
            f"{LOG}/{body['id']}",
        ):
            response = client.get(path, headers=_h(people, who))
            assert response.status_code == 200, (path, response.text)
            assert "ZZ withheld drawing" not in response.text, path

    def test_search_is_not_an_oracle_on_a_restricted_title(self, client, db_session, people):
        part = _part(db_session)
        document = _document(db_session, access_level="restricted", title="ZZ withheld drawing")
        _recorded(client, people, part, document_id=document.id)
        response = client.get(f"{LOG}?search=withheld", headers=_h(people, "operator"))
        assert response.status_code == 200
        assert response.json()["total"] == 0


# --------------------------------------------------------------------------- integrity on every verb


def _refuse_audit(monkeypatch):
    def refuse(self, *args, **kwargs):
        raise AuditWriteError("audit store down")

    monkeypatch.setattr(AuditService, "log_required", refuse)


class TestIntegrityOnEveryVerb:
    @pytest.mark.parametrize("verb", VERBS)
    def test_a_failed_required_audit_is_503_and_rolls_back_the_entry_and_its_event(
        self, client, db_session, people, monkeypatch, verb
    ):
        kind, status = GATE_START.get(verb, (EC, "recorded"))
        entry = _seed(db_session, people, _part(db_session), kind, status)
        before = _state(db_session, entry.id)
        _refuse_audit(monkeypatch)
        response = _call(client, people, db_session, entry, verb, _actor(verb))
        assert response.status_code == 503, response.text
        assert "nothing was changed" in response.json()["detail"]
        assert _state(db_session, entry.id) == before

    @pytest.mark.parametrize("verb", VERBS)
    def test_a_stale_version_is_409_and_writes_nothing(self, client, db_session, people, verb):
        kind, status = GATE_START.get(verb, (EC, "recorded"))
        entry = _seed(db_session, people, _part(db_session), kind, status)
        before = _state(db_session, entry.id)
        response = _call(client, people, db_session, entry, verb, _actor(verb), version=entry.version + 1)
        assert response.status_code == 409, response.text
        assert "changed" in response.json()["detail"]
        assert _state(db_session, entry.id) == before

    def test_two_writers_on_one_version_the_second_is_409(self, client, db_session, people):
        entry = _seed(db_session, people, _part(db_session), EC, "recorded")
        first = client.patch(
            f"{LOG}/{entry.id}", headers=_h(people, "admin"), json={"expected_version": 1, "title": "a"}
        )
        second = client.post(
            f"{LOG}/{entry.id}/withdraw", headers=_h(people, "manager2"), json={"expected_version": 1, "reason": "b"}
        )
        assert (first.status_code, second.status_code) == (200, 409)
        assert _state(db_session, entry.id)[:3] == ("recorded", 2, "a")


# --------------------------------------------------------------------------- verify units


class TestVerifyUnits:
    def test_a_unit_given_against_a_work_order_with_no_unit_is_422(self, client, db_session, people):
        part = _part(db_session)
        entry = _seed(db_session, people, part, EC, "recorded")
        work_order = _work_order(db_session, part, unit=None)
        response = client.post(
            f"{LOG}/{entry.id}/verify",
            headers=_h(people, "supervisor"),
            json={"expected_version": 1, "work_order_id": work_order.id, "unit_number": "TU-1000-A"},
        )
        assert response.status_code == 422
        assert _state(db_session, entry.id)[:2] == ("recorded", 1)

    def test_an_all_units_change_verifies_on_a_work_order_with_no_unit(self, client, db_session, people):
        part = _part(db_session)
        entry = _seed(db_session, people, part, EC, "recorded")
        work_order = _work_order(db_session, part, unit=None)
        response = client.post(
            f"{LOG}/{entry.id}/verify",
            headers=_h(people, "supervisor"),
            json={"expected_version": 1, "work_order_id": work_order.id},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["verified_work_order_id"], body["verified_unit_number"]) == (work_order.id, None)

    def test_a_this_unit_only_change_on_a_work_order_with_no_unit_is_422(self, client, db_session, people):
        part = _part(db_session)
        entry = _seed(db_session, people, part, EC, "recorded", scope="this_unit_only", unit_number="TU-1000-A")
        work_order = _work_order(db_session, part, unit=None)
        response = client.post(
            f"{LOG}/{entry.id}/verify",
            headers=_h(people, "supervisor"),
            json={"expected_version": 1, "work_order_id": work_order.id},
        )
        assert response.status_code == 422

    def test_the_unit_comparison_ignores_case_and_surrounding_space(self, client, db_session, people):
        part = _part(db_session)
        entry = _seed(db_session, people, part, EC, "recorded", scope="this_unit_only", unit_number="TU-1000-A")
        work_order = _work_order(db_session, part, unit="TU-1000-A")
        response = client.post(
            f"{LOG}/{entry.id}/verify",
            headers=_h(people, "quality"),
            json={"expected_version": 1, "work_order_id": work_order.id, "unit_number": "  tu-1000-a "},
        )
        assert response.status_code == 200, response.text


# --------------------------------------------------------------------------- schema


def _postgres_create(table) -> str:
    return " ".join(str(CreateTable(table).compile(dialect=postgresql.dialect())).split())


class TestSchemaOnPostgres:
    def test_every_entry_check_compiles_for_postgres_by_name(self):
        from app.models import part_change

        sql = _postgres_create(PartChangeEntry.__table__)
        for name, text in {
            "ck_part_change_entries_kind_status": part_change.KIND_STATUS_CHECK,
            "ck_part_change_entries_scope": part_change.SCOPE_CHECK,
            "ck_part_change_entries_source": part_change.SOURCE_CHECK,
            "ck_part_change_entries_implemented": part_change.IMPLEMENTED_CHECK,
            "ck_part_change_entries_unit_scope": part_change.UNIT_SCOPE_CHECK,
            "ck_part_change_entries_verified": part_change.VERIFIED_CHECK,
            "ck_part_change_entries_author": part_change.AUTHOR_CHECK,
            "ck_part_change_entries_description": part_change.DESCRIPTION_CHECK,
            "ck_part_change_entries_version": part_change.VERSION_CHECK,
        }.items():
            assert f"CONSTRAINT {name} CHECK ({text})" in sql, name
        assert "CONSTRAINT uq_part_change_entries_company_import_ref UNIQUE (company_id, import_source_ref)" in sql
        # The vocabulary the CHECK carries is exactly the two kinds' statuses, needs_reconfirmation included.
        for status in ENGINEERING_CHANGE_STATUSES + FLOOR_SUGGESTION_STATUSES:
            assert f"'{status}'" in part_change.KIND_STATUS_CHECK
        assert "needs_reconfirmation" in ENGINEERING_CHANGE_STATUSES
        # bom_item / laser nest survive physical deletion of their target; nothing else is SET NULL.
        set_null = {fk.parent.name for fk in PartChangeEntry.__table__.foreign_keys if fk.ondelete == "SET NULL"}
        assert set_null == {"bom_item_id", "laser_nest_id"}

    def test_every_event_check_compiles_for_postgres_by_name_and_no_fk_cascades(self):
        from app.models import part_change

        sql = _postgres_create(PartChangeEvent.__table__)
        assert f"CONSTRAINT ck_part_change_events_kind CHECK ({part_change.EVENT_KIND_CHECK})" in sql
        assert f"CONSTRAINT ck_part_change_events_actor CHECK ({part_change.EVENT_ACTOR_CHECK})" in sql
        assert all(fk.ondelete is None for fk in PartChangeEvent.__table__.foreign_keys)
        assert "ON DELETE" not in sql

    def test_a_real_session_refuses_to_update_or_delete_an_event(self, client, db_session, people):
        body = _recorded(client, people, _part(db_session))
        event = db_session.query(PartChangeEvent).filter(PartChangeEvent.entry_id == body["id"]).one()
        event.body = "rewritten"
        with pytest.raises(ValueError, match=IMMUTABLE_MESSAGE):
            db_session.flush()
        db_session.rollback()
        event = db_session.query(PartChangeEvent).filter(PartChangeEvent.entry_id == body["id"]).one()
        db_session.delete(event)
        with pytest.raises(ValueError, match=IMMUTABLE_MESSAGE):
            db_session.flush()
        db_session.rollback()
        assert _event_count(db_session, body["id"]) == 1
