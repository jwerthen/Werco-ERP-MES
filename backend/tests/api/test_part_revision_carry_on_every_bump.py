"""Unit change log PR 11: every revision change carries the part's open all-units changes forward.

The carry moved inside THE revision writer (``part_revision_service.apply_part_revision_bump``), so all
three doors -- New revision (``POST /parts/{id}/revision``), a new customer revision (7b) and a unit
change log component bump (4c) -- send every ``recorded`` all-units engineering change on the bumped
part to ``needs_reconfirmation``, one event and one required audit row each. Pinned here:

* each door carries, names itself as ``bump_source`` and says what it carried in its response;
* what does not move (this-unit-only, closed statuses, suggestions, other parts, other companies);
* the selector has no label predicate (owner Q6 default): a backlog left by an earlier bump heals,
  and an entry at a pre-history label the bump re-uses moves;
* a double bump writes nothing more for an entry already waiting (owner Q5);
* a failed carry audit rolls the whole bump back (503);
* owner decision Q2 (B): an API token's bump with anything to carry is 403 ``API_TOKEN_REVISION_CARRY``
  and writes nothing; with nothing to carry it works as before;
* ``GET /parts/{id}/revision-carry-preview`` is the same query, pure read, tenant-scoped;
* reconfirm's same-revision refusal is trimmed and case-folded;
* the candidate select (and the token check) runs before the first ``part_revisions`` insert.

Fictitious data only: ZZ-300-TEST-E (unit), ZZ-310-TEST-F (sub-assembly), ZZ-301-TEST-H, TU-1000-A.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Dict, List

import pytest
from fastapi import HTTPException
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_REVISION_CARRY
from app.main import app
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.part import Part
from app.models.part_change import PartChangeEntry, PartChangeEvent
from app.models.part_revision import PartRevision
from app.models.user import User, UserRole
from app.services.audit_service import AuditService, AuditWriteError
from app.services.part_change_service import RECONFIRM_SAME_REVISION_DETAIL
from tests.api.kiosk_test_helpers import bearer, ensure_company, make_user, user_headers

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"
LOG = f"{API}/part-change-log"


# --------------------------------------------------------------------------- fixtures


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    ensure_company(db_session, 1)
    ensure_company(db_session, 2)
    users = {
        "admin": make_user(db_session, role=UserRole.ADMIN),
        "manager": make_user(db_session, role=UserRole.MANAGER),
        "granted_operator": make_user(db_session, role=UserRole.OPERATOR),
        "viewer": make_user(db_session, role=UserRole.VIEWER),
        "other_admin": make_user(db_session, role=UserRole.ADMIN, company_id=2),
    }
    users["granted_operator"].engineering_authorized = True
    users["granted_operator"].engineering_authorized_at = datetime.utcnow()
    users["granted_operator"].engineering_authorized_by = users["admin"].id
    db_session.commit()
    return users


def _h(people, key: str) -> dict:
    return user_headers(people[key])


def _token(client, people, holder: User, **extra) -> dict:
    response = client.post(
        f"{API}/api-tokens/", json={"user_id": holder.id, "label": "zz-bot", **extra}, headers=_h(people, "admin")
    )
    assert response.status_code == 201, response.text
    return bearer(response.json()["token"])


def _part(db: Session, number: str, *, revision: str = "0", part_type: str = "assembly", company_id: int = 1) -> Part:
    part = Part(
        part_number=number,
        name=f"{number} name",
        part_type=part_type,
        unit_of_measure="each",
        revision=revision,
        is_active=True,
        company_id=company_id,
    )
    db.add(part)
    db.commit()
    return part


def _bom(db: Session, unit: Part, component: Part, *, find_number: str = "29-2") -> BOMItem:
    bom = BOM(part_id=unit.id, revision=unit.revision, status="released", is_active=True, company_id=unit.company_id)
    db.add(bom)
    db.flush()
    line = BOMItem(
        bom_id=bom.id,
        component_part_id=component.id,
        item_number=10,
        quantity=1.0,
        item_type="make",
        line_type="component",
        find_number=find_number,
        company_id=unit.company_id,
    )
    db.add(line)
    db.commit()
    return line


def _entry(db: Session, part: Part, author: User, revision: str = "0", **fields) -> PartChangeEntry:
    entry = PartChangeEntry(
        company_id=part.company_id,
        part_id=part.id,
        part_revision=revision,
        kind=fields.pop("kind", "engineering_change"),
        status=fields.pop("status", "recorded"),
        description=fields.pop("description", f"ZZ change at rev {revision}"),
        find_number="2",
        scope=fields.pop("scope", "all_units"),
        author_id=author.id,
        author_name=author.full_name,
        occurred_on=date(2026, 12, 1),
        source="app",
        created_by=author.id,
        **fields,
    )
    db.add(entry)
    db.commit()
    return entry


def _door(client, headers, part: Part, label: str = "1", reason: str = "Customer drawing moved"):
    return client.post(
        f"{API}/parts/{part.id}/revision", headers=headers, json={"new_revision": label, "reason": reason}
    )


def _status(db: Session, entries) -> List[str]:
    db.expire_all()
    return [db.get(PartChangeEntry, e.id).status for e in entries]


def _carry_events(db: Session, entry_id: int) -> List[PartChangeEvent]:
    db.expire_all()
    return (
        db.query(PartChangeEvent)
        .filter(PartChangeEvent.entry_id == entry_id, PartChangeEvent.kind == "status_changed")
        .order_by(PartChangeEvent.id)
        .all()
    )


def _entry_audits(db: Session, entry_id: int) -> List[AuditLog]:
    return (
        db.query(AuditLog)
        .filter(AuditLog.resource_type == "part_change_entry", AuditLog.resource_id == entry_id)
        .order_by(AuditLog.id)
        .all()
    )


def _bump_row(db: Session, part: Part) -> AuditLog:
    rows = [
        row
        for row in db.query(AuditLog).filter(AuditLog.resource_type == "part", AuditLog.resource_id == part.id)
        if (row.extra_data or {}).get("event") == "part_revision_bump"
    ]
    assert len(rows) == 1
    return rows[0]


def _snapshot(db: Session):
    db.expire_all()
    return {
        "parts": sorted((p.id, p.revision) for p in db.query(Part).all()),
        "revisions": db.query(PartRevision).count(),
        "entries": sorted((e.id, e.status, e.version) for e in db.query(PartChangeEntry).all()),
        "events": db.query(PartChangeEvent).count(),
        "audit": db.query(AuditLog).count(),
    }


def _assert_carried(db: Session, entries, *, source: str, revision_row_id: int, new: str, previous: str) -> None:
    for entry in entries:
        (event_row,) = _carry_events(db, entry.id)
        assert (event_row.from_status, event_row.to_status) == ("recorded", "needs_reconfirmation")
        assert event_row.changes == {
            "new_part_revision": new,
            "previous_part_revision": previous,
            "bump_source": source,
            "part_revision_id": revision_row_id,
        }
        assert event_row.body.startswith(f"Part moved to revision {new}: ")
        (audit_row,) = _entry_audits(db, entry.id)
        assert audit_row.action == "STATUS_CHANGE"
        assert audit_row.new_values == {"status": "needs_reconfirmation"}
        assert (audit_row.extra_data["bump_source"], audit_row.extra_data["part_revision_id"]) == (
            source,
            revision_row_id,
        )
        assert audit_row.description.endswith(f"needs re-confirmation at revision {new}")


# --------------------------------------------------------------------------- 1, 2, 4: every door carries


class TestEveryDoorCarries:
    def test_the_new_revision_door(self, client, db_session, people):
        sub = _part(db_session, "ZZ-310-TEST-F")
        entries = [_entry(db_session, sub, people["admin"]) for _ in range(3)]

        response = _door(client, _h(people, "admin"), sub)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["revision"] == "1" and body["carried_forward_entry_ids"] == [e.id for e in entries]

        assert _status(db_session, entries) == ["needs_reconfirmation"] * 3
        row = db_session.query(PartRevision).filter(PartRevision.part_id == sub.id, PartRevision.revision == "1").one()
        _assert_carried(db_session, entries, source="revision_door", revision_row_id=row.id, new="1", previous="0")
        bump = _bump_row(db_session, sub)
        assert bump.extra_data["carried_forward_entry_ids"] == [e.id for e in entries]
        # Audit order: the bump row, then the carried rows.
        assert all(bump.id < _entry_audits(db_session, e.id)[0].id for e in entries)

    def test_the_customer_revision_door_writes_one_event_and_row_each_then_the_bom_row(
        self, client, db_session, people
    ):
        sub = _part(db_session, "ZZ-310-TEST-F")
        _bom(db_session, sub, _part(db_session, "ZZ-311-TEST-G", part_type="manufactured"))
        entries = [_entry(db_session, sub, people["admin"]) for _ in range(2)]

        response = client.post(
            f"{API}/parts/{sub.id}/customer-revision",
            headers=_h(people, "admin"),
            json={"new_revision": "1", "reason": "Customer rev 1"},
        )
        assert response.status_code == 201, response.text
        assert response.json()["carried_forward_entry_ids"] == [e.id for e in entries]
        row_id = response.json()["part_revision_id"]
        _assert_carried(db_session, entries, source="customer_revision", revision_row_id=row_id, new="1", previous="0")

        bump = _bump_row(db_session, sub)
        bom_row = db_session.query(AuditLog).filter(AuditLog.resource_type == "bom").one()
        assert bom_row.extra_data["carried_forward_entry_ids"] == [e.id for e in entries]
        carried_ids = [_entry_audits(db_session, e.id)[0].id for e in entries]
        # PR 11 order: bump row, carried rows, then the BOM CREATE row (the carry now lives in the writer).
        assert bump.id < min(carried_ids) and max(carried_ids) < bom_row.id

    def test_the_bom_change_component_bump_moves_only_the_components_changes(self, client, db_session, people):
        unit = _part(db_session, "ZZ-300-TEST-E")
        component = _part(db_session, "ZZ-310-TEST-F")
        line = _bom(db_session, unit, component)
        on_component = [_entry(db_session, component, people["admin"]) for _ in range(2)]
        on_unit = _entry(db_session, unit, people["admin"])

        payload = {
            "bom_item_id": line.id,
            "description": "Trim 1 in off item 29-2 on the DXF.",
            "request_key": "zz-pr11-carry-key-01",
            "bump": {"new_revision": "1", "reason": "DXF trimmed", "expected_current_revision": "0"},
        }
        first = client.post(f"{API}/parts/{unit.id}/change-log", headers=_h(people, "admin"), json=payload)
        assert first.status_code == 201, first.text
        body = first.json()
        assert body["component_carried_forward_entry_ids"] == [e.id for e in on_component]
        assert _status(db_session, on_component) == ["needs_reconfirmation"] * 2
        assert _status(db_session, [on_unit])[0] == "recorded"
        assert db_session.get(PartChangeEntry, body["id"]).status == "recorded"  # the new 4c entry
        _assert_carried(
            db_session,
            on_component,
            source="bom_change",
            revision_row_id=body["component_part_revision_id"],
            new="1",
            previous="0",
        )

        # A replay re-carries nothing and answers the same ids, read from the record.
        before = _snapshot(db_session)
        replay = client.post(f"{API}/parts/{unit.id}/change-log", headers=_h(people, "admin"), json=payload)
        assert replay.status_code == 200, replay.text
        assert replay.json()["id"] == body["id"]
        assert replay.json()["component_carried_forward_entry_ids"] == body["component_carried_forward_entry_ids"]
        assert _snapshot(db_session) == before

    def test_a_bom_change_replay_that_carried_nothing_answers_empty(self, client, db_session, people):
        unit = _part(db_session, "ZZ-300-TEST-E")
        line = _bom(db_session, unit, _part(db_session, "ZZ-310-TEST-F"))
        payload = {
            "bom_item_id": line.id,
            "description": "Trim 1 in off item 29-2 on the DXF.",
            "request_key": "zz-pr11-carry-key-02",
            "bump": {"new_revision": "1", "reason": "DXF trimmed", "expected_current_revision": "0"},
        }
        for status_code in (201, 200):
            response = client.post(f"{API}/parts/{unit.id}/change-log", headers=_h(people, "admin"), json=payload)
            assert response.status_code == status_code, response.text
            assert response.json()["component_carried_forward_entry_ids"] == []


# --------------------------------------------------------------------------- 3: what does not move


class TestUntouched:
    def test_only_recorded_all_units_engineering_changes_on_this_part_move(self, client, db_session, people):
        admin = people["admin"]
        sub = _part(db_session, "ZZ-310-TEST-F")
        other = _part(db_session, "ZZ-301-TEST-H")
        elsewhere = _part(db_session, "ZZ-310-TEST-F", company_id=2)
        moving = _entry(db_session, sub, admin)
        staying = [
            _entry(db_session, sub, admin, scope="this_unit_only", unit_number="TU-1000-A"),
            _entry(db_session, sub, admin, status="verified", verified_by=admin.id, verified_unit_number="TU-1000-A"),
            _entry(db_session, sub, admin, status="withdrawn"),
            _entry(db_session, sub, admin, status="superseded"),
            _entry(db_session, sub, admin, kind="floor_suggestion", status="open"),
            _entry(db_session, other, admin),
            _entry(db_session, elsewhere, people["other_admin"]),
        ]
        before = {e.id: (e.status, e.version) for e in staying}

        response = _door(client, _h(people, "admin"), sub)
        assert response.status_code == 200, response.text
        assert response.json()["carried_forward_entry_ids"] == [moving.id]
        db_session.expire_all()
        for entry in staying:
            row = db_session.get(PartChangeEntry, entry.id)
            assert (row.status, row.version) == before[entry.id]
            assert _carry_events(db_session, entry.id) == []


# --------------------------------------------------------------------------- 6, 7: no label predicate; double bump


class TestSelector:
    def test_a_backlog_at_older_labels_heals_on_the_next_bump(self, client, db_session, people):
        sub = _part(db_session, "ZZ-310-TEST-F", revision="1")  # bumped before PR 11, nothing carried
        stranded = [
            _entry(db_session, sub, people["admin"], revision="0"),
            _entry(db_session, sub, people["admin"], revision=" 0 "),
            _entry(db_session, sub, people["admin"], revision="a"),
        ]
        response = _door(client, _h(people, "admin"), sub, "2")
        assert response.status_code == 200, response.text
        assert response.json()["carried_forward_entry_ids"] == [e.id for e in stranded]

    def test_an_entry_at_a_pre_history_label_the_bump_reuses_moves(self, client, db_session, people):
        sub = _part(db_session, "ZZ-310-TEST-F", revision="C")  # no history: only C is known
        old = _entry(db_session, sub, people["admin"], revision="B")
        preview = client.get(f"{API}/parts/{sub.id}/revision-carry-preview", headers=_h(people, "admin"))
        assert preview.json()["entry_ids"] == [old.id]

        response = _door(client, _h(people, "admin"), sub, "B")
        assert response.status_code == 200, response.text
        assert response.json()["carried_forward_entry_ids"] == [old.id]

    def test_a_double_bump_writes_nothing_more_and_reconfirm_answers_at_the_newest(self, client, db_session, people):
        sub = _part(db_session, "ZZ-310-TEST-F")
        entry = _entry(db_session, sub, people["admin"])
        assert _door(client, _h(people, "admin"), sub, "1").json()["carried_forward_entry_ids"] == [entry.id]
        audits = len(_entry_audits(db_session, entry.id))

        second = _door(client, _h(people, "admin"), sub, "2")
        assert second.status_code == 200 and second.json()["carried_forward_entry_ids"] == []
        assert len(_carry_events(db_session, entry.id)) == 1
        assert len(_entry_audits(db_session, entry.id)) == audits
        assert _bump_row_for(db_session, sub, "2").extra_data["carried_forward_entry_ids"] == []

        version = db_session.get(PartChangeEntry, entry.id).version
        answered = client.post(
            f"{LOG}/{entry.id}/reconfirm",
            headers=_h(people, "admin"),
            json={"expected_version": version, "decision": "still_needed", "reason": "Still on rev 2"},
        )
        assert answered.status_code == 200, answered.text
        replacement = db_session.get(PartChangeEntry, answered.json()["superseded_by_entry_id"])
        assert (replacement.part_revision, replacement.status) == ("2", "recorded")


def _bump_row_for(db: Session, part: Part, label: str) -> AuditLog:
    db.expire_all()
    for row in db.query(AuditLog).filter(AuditLog.resource_type == "part", AuditLog.resource_id == part.id):
        if (row.extra_data or {}).get("event") == "part_revision_bump" and row.new_values == {"revision": label}:
            return row
    raise AssertionError(f"no bump row to {label}")


# --------------------------------------------------------------------------- 8: required audit


class TestRequiredAudit:
    def test_a_failed_carry_audit_rolls_the_whole_bump_back(self, client, db_session, people, monkeypatch):
        sub = _part(db_session, "ZZ-310-TEST-F")
        entries = [_entry(db_session, sub, people["admin"]) for _ in range(2)]
        before = _snapshot(db_session)
        real = AuditService.log_required

        def failing(self, action, resource_type, *args, **kwargs):
            if resource_type == "part_change_entry":
                raise AuditWriteError("boom")
            return real(self, action, resource_type, *args, **kwargs)

        monkeypatch.setattr(AuditService, "log_required", failing)
        response = _door(client, _h(people, "admin"), sub)
        assert response.status_code == 503, response.text
        assert _snapshot(db_session) == before
        assert _status(db_session, entries) == ["recorded", "recorded"]


# --------------------------------------------------------------------------- 5: API tokens (owner Q2 (B))


class TestApiTokens:
    def test_a_token_bump_with_anything_to_carry_is_403_and_writes_nothing(self, client, db_session, people):
        sub = _part(db_session, "ZZ-310-TEST-F")
        entry = _entry(db_session, sub, people["admin"])
        headers = _token(client, people, people["admin"])
        before = _snapshot(db_session)

        response = _door(client, headers, sub)
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == API_TOKEN_REVISION_CARRY.format(part_id=sub.id)
        assert f"/parts/{sub.id}/revision-carry-preview" in response.json()["detail"]
        assert _snapshot(db_session) == before  # no baseline row, no bump row, entry recorded, no event, no audit
        assert _status(db_session, [entry]) == ["recorded"]

        preview = client.get(f"{API}/parts/{sub.id}/revision-carry-preview", headers=headers)
        assert preview.status_code == 200 and preview.json()["token_would_be_refused"] is True

    def test_a_token_bump_with_nothing_to_carry_works_as_before(self, client, db_session, people):
        sub = _part(db_session, "ZZ-310-TEST-F")
        _entry(db_session, sub, people["admin"], scope="this_unit_only", unit_number="TU-1000-A")
        headers = _token(client, people, people["admin"])
        preview = client.get(f"{API}/parts/{sub.id}/revision-carry-preview", headers=headers)
        assert preview.json()["token_would_be_refused"] is False

        response = _door(client, headers, sub)
        assert response.status_code == 200, response.text
        assert response.json()["carried_forward_entry_ids"] == []
        bump = _bump_row(db_session, sub)
        assert bump.extra_data["carried_forward_entry_ids"] == []
        assert "credential" in bump.extra_data

    @pytest.mark.parametrize("who", ["admin", "granted_operator"])
    def test_a_person_carries(self, client, db_session, people, who):
        sub = _part(db_session, "ZZ-310-TEST-F")
        entry = _entry(db_session, sub, people["admin"])
        response = _door(client, _h(people, who), sub)
        assert response.status_code == 200, response.text
        assert response.json()["carried_forward_entry_ids"] == [entry.id]

    @pytest.mark.parametrize(
        "extra", [{"scope": "read_only", "ai_external": False}, {"scope": "read_only", "ai_external": True}]
    )
    def test_narrowed_tokens_stay_refused_by_their_own_gates(self, client, db_session, people, extra):
        sub = _part(db_session, "ZZ-310-TEST-F")
        _entry(db_session, sub, people["admin"])
        headers = _token(client, people, people["admin"], **extra)
        before = _snapshot(db_session)
        response = _door(client, headers, sub)
        assert response.status_code == 403, response.text
        assert response.json()["detail"] != API_TOKEN_REVISION_CARRY.format(part_id=sub.id)
        assert _snapshot(db_session) == before

    async def test_the_mcp_tool_returns_the_403_verbatim(self, client, db_session, people):
        from app.mcp.catalog import build_catalog
        from app.mcp.convenience import CONVENIENCE_TOOL_NAMES, SHADOWED_OPERATIONS
        from tests.test_mcp_server import call, make_server

        sub = _part(db_session, "ZZ-310-TEST-F")
        _entry(db_session, sub, people["admin"])
        catalog = build_catalog(app.openapi(), shadowed=SHADOWED_OPERATIONS, reserved_names=CONVENIENCE_TOOL_NAMES)
        server, _ = make_server(catalog, headers=_token(client, people, people["admin"]))
        before = _snapshot(db_session)
        result = await call(
            server, "create_new_revision", {"part_id": sub.id, "body_new_revision": "1", "body_reason": "Rev 1"}
        )
        assert result.is_error
        assert result.structured_content["status"] == 403, result.structured_content
        assert result.structured_content["detail"] == API_TOKEN_REVISION_CARRY.format(part_id=sub.id)
        assert _snapshot(db_session) == before

    def test_a_scoped_jwt_without_the_token_marker_still_fails_closed(self, db_session, people):
        """Should-fix (compliance): the gate is ``is_api_token_credential`` OR not an interactive person,
        so a scoped ``api`` / ``kiosk`` principal that lost its ``_api_token_id`` marker is not a person."""
        from types import SimpleNamespace

        from app.services.part_revision_service import apply_part_revision_bump, revision_carry_preview

        sub = _part(db_session, "ZZ-310-TEST-F")
        entry = _entry(db_session, sub, people["admin"])
        for scope in ("api", "kiosk"):
            stub = SimpleNamespace(id=people["admin"].id, _token_scope=scope)
            before = _snapshot(db_session)
            with pytest.raises(HTTPException) as refused:
                apply_part_revision_bump(
                    db_session, sub, "1", "Rev 1", stub, company_id=sub.company_id, carry_source="revision_door"
                )
            assert refused.value.status_code == 403
            assert refused.value.detail == API_TOKEN_REVISION_CARRY.format(part_id=sub.id)
            assert _snapshot(db_session) == before  # refused before the first write
            assert revision_carry_preview(db_session, sub.company_id, sub.id, stub).token_would_be_refused is True
        assert _status(db_session, [entry]) == ["recorded"]


# --------------------------------------------------------------------------- 10: the preview


class TestPreview:
    def test_it_is_the_set_the_bump_moves_and_writes_nothing(self, client, db_session, people):
        sub = _part(db_session, "ZZ-310-TEST-F", revision="1")
        entries = [
            _entry(db_session, sub, people["admin"], revision="0"),
            _entry(db_session, sub, people["admin"], revision="1"),
        ]
        _entry(
            db_session,
            sub,
            people["admin"],
            status="verified",
            verified_by=people["admin"].id,
            verified_unit_number="TU-1000-A",
        )
        before = _snapshot(db_session)

        preview = client.get(f"{API}/parts/{sub.id}/revision-carry-preview", headers=_h(people, "viewer"))
        assert preview.status_code == 200, preview.text
        body = preview.json()
        assert body == {
            "part_id": sub.id,
            "part_number": "ZZ-310-TEST-F",
            "revision": "1",
            "entry_ids": [e.id for e in entries],
            "count": 2,
            "labels": body["labels"],
            "token_would_be_refused": False,
        }
        assert len(body["labels"]) == 2
        assert _snapshot(db_session) == before

        moved = _door(client, _h(people, "admin"), sub, "2").json()["carried_forward_entry_ids"]
        assert moved == body["entry_ids"]
        after = client.get(f"{API}/parts/{sub.id}/revision-carry-preview", headers=_h(people, "admin")).json()
        assert (after["entry_ids"], after["count"]) == ([], 0)

    def test_tenant_scoped_and_live_parts_only(self, client, db_session, people):
        theirs = _part(db_session, "ZZ-310-TEST-F", company_id=2)
        deleted = _part(db_session, "ZZ-301-TEST-H")
        deleted.is_deleted = True
        db_session.commit()
        for part in (theirs, deleted):
            response = client.get(f"{API}/parts/{part.id}/revision-carry-preview", headers=_h(people, "admin"))
            assert response.status_code == 404, response.text

    def test_a_read_only_token_may_ask_an_ai_external_one_may_not(self, client, db_session, people):
        sub = _part(db_session, "ZZ-310-TEST-F")
        _entry(db_session, sub, people["admin"])
        read_only = _token(client, people, people["admin"], scope="read_only", ai_external=False)
        response = client.get(f"{API}/parts/{sub.id}/revision-carry-preview", headers=read_only)
        assert response.status_code == 200, response.text
        assert response.json()["token_would_be_refused"] is True
        ai_external = _token(client, people, people["admin"], scope="read_only", ai_external=True)
        response = client.get(f"{API}/parts/{sub.id}/revision-carry-preview", headers=ai_external)
        assert response.status_code == 403, response.text


# --------------------------------------------------------------------------- 9: reconfirm compare


class TestReconfirmCompare:
    def test_a_padded_label_equal_to_the_parts_revision_is_409(self, client, db_session, people):
        sub = _part(db_session, "ZZ-310-TEST-F", revision="a")
        entry = _entry(db_session, sub, people["admin"], revision=" A ", status="needs_reconfirmation")
        before = _snapshot(db_session)
        response = client.post(
            f"{LOG}/{entry.id}/reconfirm",
            headers=_h(people, "admin"),
            json={"expected_version": entry.version, "decision": "still_needed", "reason": "Still needed"},
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == RECONFIRM_SAME_REVISION_DETAIL
        assert "customer" not in RECONFIRM_SAME_REVISION_DETAIL
        assert _snapshot(db_session) == before


# --------------------------------------------------------------------------- 13: order inside the writer


class TestOrder:
    def test_the_carry_select_runs_after_the_part_lock_and_before_the_first_history_insert(
        self, client, db_session, people
    ):
        sub = _part(db_session, "ZZ-310-TEST-F")
        _entry(db_session, sub, people["admin"])
        engine = db_session.get_bind()
        engine = getattr(engine, "engine", engine)
        statements: List[str] = []

        def record(conn, cursor, statement, parameters, context, executemany):
            statements.append(" ".join(statement.split()).lower())

        event.listen(engine, "before_cursor_execute", record)
        try:
            response = _door(client, _h(people, "admin"), sub)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert response.status_code == 200, response.text

        def first(predicate) -> int:
            return next(i for i, sql in enumerate(statements) if predicate(sql))

        part_lock = first(lambda sql: sql.startswith("select") and "from parts" in sql and "parts.id =" in sql)
        candidates = first(
            lambda sql: sql.startswith("select")
            and "from part_change_entries" in sql
            and "part_change_entries.scope" in sql
            and "part_change_entries.status" in sql
        )
        history_insert = first(lambda sql: sql.startswith("insert into part_revisions"))
        entry_update = first(lambda sql: sql.startswith("update part_change_entries"))
        assert part_lock < candidates < history_insert < entry_update


# --------------------------------------------------------------------------- 13 (every door): lock, select, insert


def _bom_change_payload(line: BOMItem, key: str) -> dict:
    return {
        "bom_item_id": line.id,
        "description": "Trim 1 in off item 29-2 on the DXF.",
        "request_key": key,
        "bump": {"new_revision": "1", "reason": "DXF trimmed", "expected_current_revision": "0"},
    }


class TestOrderOnEveryDoor:
    """The bumped part is locked, then its candidates are selected WITH the lock, then the first
    ``part_revisions`` row is written -- on all three doors. On 4c the one part lock is the COMPONENT's.

    SQLite emits no ``FOR UPDATE``, so the locks are observed as calls (the lock helper, then
    ``carry_forward_candidates(lock=True)``) interleaved with the INSERT statements the engine runs.
    The Postgres lock behavior itself is a review item, not something this suite can prove.
    """

    @pytest.mark.parametrize("door", ["revision_door", "customer_revision", "bom_change"])
    def test_part_lock_then_locked_select_then_first_history_insert(
        self, client, db_session, people, monkeypatch, door
    ):
        from app.api.endpoints import parts as parts_router
        from app.services import bom_revision_service
        from app.services import part_change_service as pcs

        unit = _part(db_session, "ZZ-300-TEST-E")
        sub = _part(db_session, "ZZ-310-TEST-F")
        line = _bom(db_session, unit, sub)
        if door == "customer_revision":
            _bom(db_session, sub, _part(db_session, "ZZ-311-TEST-G", part_type="manufactured"))
        _entry(db_session, sub, people["admin"])

        calls: List[tuple] = []

        def spy_lock(real):
            def wrapper(db, company_id, part_id, *args, **kwargs):
                calls.append(("lock", part_id))
                return real(db, company_id, part_id, *args, **kwargs)

            return wrapper

        real_candidates = pcs.carry_forward_candidates

        def spy_candidates(db, part, *, company_id, lock):
            calls.append(("candidates", part.id, lock))
            return real_candidates(db, part, company_id=company_id, lock=lock)

        monkeypatch.setattr(parts_router, "lock_live_part_or_404", spy_lock(parts_router.lock_live_part_or_404))
        monkeypatch.setattr(
            bom_revision_service, "lock_live_part_or_404", spy_lock(bom_revision_service.lock_live_part_or_404)
        )
        monkeypatch.setattr(pcs, "lock_live_part_or_404", spy_lock(pcs.lock_live_part_or_404))
        monkeypatch.setattr(pcs, "carry_forward_candidates", spy_candidates)

        engine = db_session.get_bind()
        engine = getattr(engine, "engine", engine)

        def record(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().lower().startswith("insert into part_revisions"):
                calls.append(("insert_part_revisions",))

        event.listen(engine, "before_cursor_execute", record)
        try:
            if door == "revision_door":
                response = _door(client, _h(people, "admin"), sub)
            elif door == "customer_revision":
                response = client.post(
                    f"{API}/parts/{sub.id}/customer-revision",
                    headers=_h(people, "admin"),
                    json={"new_revision": "1", "reason": "Customer rev 1"},
                )
            else:
                response = client.post(
                    f"{API}/parts/{unit.id}/change-log",
                    headers=_h(people, "admin"),
                    json=_bom_change_payload(line, "zz-pr11-order-key"),
                )
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert response.status_code in (200, 201), response.text

        lock_at = calls.index(("lock", sub.id))
        select_at = calls.index(("candidates", sub.id, True))
        insert_at = calls.index(("insert_part_revisions",))
        assert lock_at < select_at < insert_at, calls
        # 4c never locks the unit (the brief: do not add a unit lock in PR 11).
        assert ("lock", unit.id) not in calls


# --------------------------------------------------------------------------- 8 (committed): the rows survive the commit


class TestCommitted:
    def test_the_bump_row_and_every_carried_row_are_committed(self, client, db_session, people):
        sub = _part(db_session, "ZZ-310-TEST-F")
        entries = [_entry(db_session, sub, people["admin"]) for _ in range(2)]
        response = _door(client, _h(people, "admin"), sub)
        assert response.status_code == 200, response.text

        # rollback() discards anything merely flushed: what is left was COMMITTED by the handler.
        db_session.rollback()
        db_session.expire_all()
        for entry in entries:
            rows = _entry_audits(db_session, entry.id)
            assert [row.action for row in rows] == ["STATUS_CHANGE"]
            assert db_session.get(PartChangeEntry, entry.id).status == "needs_reconfirmation"
            assert len(_carry_events(db_session, entry.id)) == 1
        bump = _bump_row(db_session, sub)
        assert bump.extra_data["carried_forward_entry_ids"] == [e.id for e in entries]
        assert db_session.get(Part, sub.id).revision == "1"

    @pytest.mark.parametrize("door", ["customer_revision", "bom_change"])
    def test_a_failed_carry_audit_on_the_other_doors_is_503_and_writes_nothing(
        self, client, db_session, people, monkeypatch, door
    ):
        unit = _part(db_session, "ZZ-300-TEST-E")
        sub = _part(db_session, "ZZ-310-TEST-F")
        line = _bom(db_session, unit, sub)
        _bom(db_session, sub, _part(db_session, "ZZ-311-TEST-G", part_type="manufactured"))
        entries = [_entry(db_session, sub, people["admin"]) for _ in range(2)]
        before = _snapshot(db_session)
        boms_before = db_session.query(BOM).count()
        real = AuditService.log_required

        def failing(self, action, resource_type, *args, **kwargs):
            if resource_type == "part_change_entry" and action == "STATUS_CHANGE":
                raise AuditWriteError("boom")
            return real(self, action, resource_type, *args, **kwargs)

        monkeypatch.setattr(AuditService, "log_required", failing)
        if door == "customer_revision":
            response = client.post(
                f"{API}/parts/{sub.id}/customer-revision",
                headers=_h(people, "admin"),
                json={"new_revision": "1", "reason": "Customer rev 1"},
            )
        else:
            response = client.post(
                f"{API}/parts/{unit.id}/change-log",
                headers=_h(people, "admin"),
                json=_bom_change_payload(line, "zz-pr11-fail-key"),
            )
        assert response.status_code == 503, response.text
        assert _snapshot(db_session) == before
        assert db_session.query(BOM).count() == boms_before
        assert _status(db_session, entries) == ["recorded", "recorded"]


# --------------------------------------------------------------------------- the door's StaleDataError branch


class TestStale:
    def test_a_stale_entry_during_the_carry_is_409_and_writes_nothing(self, client, db_session, people, monkeypatch):
        from sqlalchemy.orm.exc import StaleDataError

        from app.services import part_change_service as pcs

        sub = _part(db_session, "ZZ-310-TEST-F")
        entry = _entry(db_session, sub, people["admin"])
        before = _snapshot(db_session)

        def stale(*args, **kwargs):
            raise StaleDataError("part_change_entries row changed under the carry")

        monkeypatch.setattr(pcs, "carry_forward_for_new_revision", stale)
        response = _door(client, _h(people, "admin"), sub)
        assert response.status_code == 409, response.text
        assert "changed by another request" in response.json()["detail"]
        assert _snapshot(db_session) == before
        assert _status(db_session, [entry]) == ["recorded"]


class TestCarriedIdsReadback:
    """The replay readback reads the bump's own ``part_revisions`` row, never the change-log entry."""

    def test_ids_come_from_the_bump_row_and_stay_in_its_company(self, client, db_session, people):
        from app.services.part_change_service import carried_entry_ids_for_bump

        sub = _part(db_session, "ZZ-310-TEST-F")
        entries = [_entry(db_session, sub, people["admin"]) for _ in range(2)]
        first = _door(client, _h(people, "admin"), sub, label="1")
        assert first.status_code == 200, first.text
        second = _door(client, _h(people, "admin"), sub, label="2")  # nothing left to carry
        assert second.status_code == 200, second.text
        db_session.expire_all()
        rows = {r.revision: r.id for r in db_session.query(PartRevision).filter(PartRevision.part_id == sub.id)}
        ids = sorted(e.id for e in entries)
        assert carried_entry_ids_for_bump(db_session, sub.company_id, rows["1"]) == ids
        assert carried_entry_ids_for_bump(db_session, sub.company_id, rows["2"]) == []
        assert carried_entry_ids_for_bump(db_session, sub.company_id, None) == []
        assert carried_entry_ids_for_bump(db_session, sub.company_id + 999, rows["1"]) == []


# --------------------------------------------------------------------------- 14: the MCP catalog


class TestMcpCatalog:
    @pytest.fixture(scope="class")
    def catalog(self):
        from app.mcp.catalog import build_catalog
        from app.mcp.convenience import CONVENIENCE_TOOL_NAMES, SHADOWED_OPERATIONS

        return build_catalog(app.openapi(), shadowed=SHADOWED_OPERATIONS, reserved_names=CONVENIENCE_TOOL_NAMES)

    def test_the_preview_is_a_generated_read_tool_under_parts(self, catalog):
        (tool,) = [t for t in catalog if t.name == "get_revision_carry_preview"]
        assert (tool.method, tool.path, tool.tag) == ("GET", f"{API}/parts/{{part_id}}/revision-carry-preview", "Parts")
        assert tool.hints.read_only is True
        assert "403" in tool.description and "Pure read" in tool.description

    def test_read_only_tokens_see_it_ai_external_tokens_do_not(self, catalog):
        from app.core.config import settings
        from app.mcp.server import ai_external_view, read_only_view

        read_only, _ = read_only_view(catalog, deny_tags=settings.read_only_deny_tags)
        names = {tool.name for tool in read_only}
        assert "get_revision_carry_preview" in names
        assert "create_new_revision" not in names
        ai_external, _ = ai_external_view(catalog, deny_tags=settings.read_only_deny_tags)
        assert "get_revision_carry_preview" not in {tool.name for tool in ai_external}

    def test_create_new_revision_tells_the_agent_about_the_carry(self, catalog):
        (tool,) = [t for t in catalog if t.name == "create_new_revision"]
        assert "needs_reconfirmation" in tool.description
        assert "revision-carry-preview" in tool.description
        assert "403" in tool.description

    def test_the_disclosures_say_old_revision_jobs_keep_their_badge(self):
        """PR 13: the carry no longer takes the floor badge off in-flight jobs -- it narrows it to jobs
        released before the change. Neither route's description may still promise the old behavior."""
        paths = app.openapi()["paths"]
        for path, method in (
            (f"{API}/parts/{{part_id}}/revision", "post"),
            (f"{API}/parts/{{part_id}}/revision-carry-preview", "get"),
        ):
            text = " ".join(paths[path][method]["description"].split())
            assert "badges off" not in text and "badges come off" not in text, path
            assert "released before the change" in text, path


# --------------------------------------------------------------------------- Q10: the 100-hop walk keeps its cycle guard


class TestChainWalkCycleGuard:
    def test_a_two_entry_cycle_terminates_and_lists_each_entry_once(self, db_session, people):
        """Owner Q10 raised ``CHAIN_MAX_HOPS`` to 100 and kept the cycle guard: a corrupt chain where two
        entries name each other as replacement and ancestor must not walk 100 hops or repeat an entry."""
        from app.services.part_change_lineage import CHAIN_MAX_HOPS, reconfirm_chain

        assert CHAIN_MAX_HOPS == 100
        admin = people["admin"]
        sub = _part(db_session, "ZZ-310-TEST-F")
        a = _entry(db_session, sub, admin, status="superseded")
        b = _entry(db_session, sub, admin, status="superseded")
        a.superseded_by_entry_id = b.id
        b.superseded_by_entry_id = a.id
        for entry, ancestor in ((a, b), (b, a)):
            db_session.add(
                PartChangeEvent(
                    company_id=1,
                    entry_id=entry.id,
                    kind="recorded",
                    actor_id=admin.id,
                    changes={"reconfirmed_from_entry_id": ancestor.id},
                )
            )
            db_session.add(
                PartChangeEvent(
                    company_id=1,
                    entry_id=entry.id,
                    kind="reconfirmed",
                    decision="still_needed",
                    actor_id=admin.id,
                    changes={},
                )
            )
        db_session.commit()

        chain = reconfirm_chain(db_session, 1, a)
        assert [entry.id for entry in chain] == [a.id, b.id]
