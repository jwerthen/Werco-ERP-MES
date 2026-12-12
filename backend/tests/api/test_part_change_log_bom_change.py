"""PR 4c: ``POST /parts/{part_id}/change-log`` -- record an engineering change from a BOM line.

The verb records the change on the UNIT and, optionally, bumps the line's COMPONENT's revision, in
one transaction:

* **What moves** -- the bump moves only the component (never the unit); the entry keeps the unit's
  revision and snapshots the component's new revision and its history row; the BOM line itself is
  byte-identical afterwards, on a released BOM too. Without a bump it is the plain create.
* **Integrity** -- either required audit failing rolls everything back (503: no revision change, no
  history row, no entry), and both audit rows are written only after every row is flushed (the
  global audit-chain lock is taken last).
* **Gates** -- API tokens (Admin's included), kiosk tokens and badge-only sessions are refused 403
  before anything is read; Admin / Manager or the Engineering grant pass; the route is not an MCP tool.
* **Refusals** -- 404 for another company's or another part's line, a hidden or foreign document, a
  foreign ECO, a deleted component; 422 for a third part's document, a line whose component is the
  unit, a bad label, a blank reason, a customer-supplied component; 409 for a stale
  ``expected_current_revision``, a reused label, and an unconfirmed shared component.
* **Idempotency** -- a ``request_key`` replay by the same person returns the same entry and bumps
  nothing again; another person, or the same key without the bump, is 409.

Not provable here: the Postgres deadlock the audit-last order avoids (SQLite has no row locks).
Every name and value is synthetic (TU-1000-A, ZZ-###-TEST-A).
"""

from __future__ import annotations

from typing import Dict, List

import pytest
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_PART_CHANGE
from app.core.security import create_access_token
from app.main import app
from app.mcp.catalog import EXCLUDED_OPERATIONS, PART_CHANGE_JUDGMENT_OPERATIONS
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.part import Part
from app.models.part_change import PartChangeEntry, PartChangeEvent
from app.models.part_revision import PartRevision
from app.models.user import User, UserRole
from app.services import part_change_service as service
from app.services.audit_service import AuditService, AuditWriteError
from tests.api.kiosk_test_helpers import bearer, make_user, user_headers
from tests.api.test_part_change_log import (
    API,
    LOG,
    _api_token_headers,
    _bom_line,
    _document,
    _eco,
    _part,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

KEY = "zz-bom-change-key-01"
ROUTE = ("POST", "/api/v1/parts/{part_id}/change-log")


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    users = {
        "admin": make_user(db_session, role=UserRole.ADMIN),
        "manager": make_user(db_session, role=UserRole.MANAGER),
        "supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "viewer": make_user(db_session, role=UserRole.VIEWER),
        "granted_operator": make_user(db_session, role=UserRole.OPERATOR),
        "other_admin": make_user(db_session, role=UserRole.ADMIN, company_id=2),
    }
    users["granted_operator"].engineering_authorized = True
    users["granted_operator"].engineering_authorized_by = users["admin"].id
    db_session.commit()
    return users


def _url(part: Part) -> str:
    return f"{API}/parts/{part.id}/change-log"


def _bump(new_revision: str = "B", expected: str = "A", reason: str = "DXF trimmed 1 in", **extra) -> dict:
    return {"new_revision": new_revision, "reason": reason, "expected_current_revision": expected, **extra}


def _post(client, headers, part: Part, item: BOMItem, **extra):
    body = {"bom_item_id": item.id, "description": "Trim 1 in off item 29-2 on the DXF.", **extra}
    return client.post(_url(part), headers=headers, json=body)


def _ok(client, headers, part, item, **extra) -> dict:
    response = _post(client, headers, part, item, **extra)
    assert response.status_code == 201, response.text
    return response.json()


def _unit_with_line(db: Session, *, find_number: str = "29-2"):
    unit = _part(db, revision="C")
    item = _bom_line(db, unit, find_number=find_number)  # released BOM, component at revision A
    component = db.get(Part, item.component_part_id)
    return unit, item, component


def _history(db: Session, part_id: int) -> List[PartRevision]:
    db.expire_all()
    return db.query(PartRevision).filter(PartRevision.part_id == part_id).order_by(PartRevision.id).all()


def _state(db: Session, unit: Part, component: Part):
    """(unit revision, component revision, history rows, entries, events) -- what a refusal must leave alone."""
    db.expire_all()
    return (
        db.get(Part, unit.id).revision,
        db.get(Part, component.id).revision,
        db.query(PartRevision).count(),
        db.query(PartChangeEntry).count(),
        db.query(PartChangeEvent).count(),
    )


def _columns(row) -> dict:
    return {attr.key: getattr(row, attr.key) for attr in sa_inspect(row).mapper.column_attrs}


# --------------------------------------------------------------------------- what moves


class TestBump:
    def test_the_bump_moves_only_the_component_and_the_entry_carries_both_revisions(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        line_before = _columns(db_session.get(BOMItem, item.id))
        body = _ok(client, user_headers(people["admin"]), unit, item, bump=_bump())

        db_session.expire_all()
        assert db_session.get(Part, unit.id).revision == "C"
        assert db_session.get(Part, component.id).revision == "B"
        assert _history(db_session, unit.id) == []
        rows = _history(db_session, component.id)
        assert [(row.revision, row.previous_revision) for row in rows] == [("A", None), ("B", "A")]
        assert rows[1].reason == "DXF trimmed 1 in"

        assert (body["part_id"], body["part_revision"], body["kind"], body["status"]) == (
            unit.id,
            "C",
            "engineering_change",
            "recorded",
        )
        assert (body["bom_item_id"], body["find_number"], body["component_part_id"]) == (item.id, "29-2", component.id)
        assert (body["component_revision"], body["component_part_revision_id"]) == ("B", rows[1].id)
        # A released BOM's line is a record: recording a change from it changes nothing on it.
        assert _columns(db_session.get(BOMItem, item.id)) == line_before
        assert db_session.get(BOM, item.bom_id).status == "released"

    def test_both_required_audit_rows_name_each_other(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        body = _ok(client, user_headers(people["admin"]), unit, item, bump=_bump())
        revision_id = body["component_part_revision_id"]

        part_rows = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "part", AuditLog.resource_id == component.id)
            .all()
        )
        assert len(part_rows) == 1
        assert part_rows[0].extra_data["event"] == "part_revision_bump"
        assert part_rows[0].extra_data["part_revision_id"] == revision_id
        assert part_rows[0].extra_data["part_change_entry_id"] == body["id"]
        assert part_rows[0].extra_data["unit_part_id"] == unit.id
        assert part_rows[0].old_values == {"revision": "A"} and part_rows[0].new_values == {"revision": "B"}

        entry_rows = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "part_change_entry", AuditLog.resource_id == body["id"])
            .all()
        )
        assert len(entry_rows) == 1
        extra = entry_rows[0].extra_data
        assert (extra["part_revision_id"], extra["component_revision_from"], extra["component_revision_to"]) == (
            revision_id,
            "A",
            "B",
        )
        assert part_rows[0].id < entry_rows[0].id
        # Nothing was audited against the unit itself.
        assert (
            db_session.query(AuditLog).filter(AuditLog.resource_type == "part", AuditLog.resource_id == unit.id).count()
            == 0
        )

    def test_the_bump_cites_the_entrys_document_and_eco(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        document = _document(db_session)
        document.part_id = component.id
        db_session.commit()
        eco = _eco(db_session, people)
        body = _ok(
            client, user_headers(people["admin"]), unit, item, document_id=document.id, eco_id=eco.id, bump=_bump()
        )
        row = _history(db_session, component.id)[-1]
        assert (row.source_document_id, row.eco_id) == (document.id, eco.id)
        assert (body["document_id"], body["eco_id"]) == (document.id, eco.id)

    def test_without_a_bump_it_is_the_plain_create(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        headers = user_headers(people["admin"])
        here = _ok(client, headers, unit, item, title="Shorten 29-2", unit_number="TU-1000-A")
        plain = client.post(
            LOG,
            headers=headers,
            json={
                "kind": "engineering_change",
                "part_id": unit.id,
                "bom_item_id": item.id,
                "description": "Trim 1 in off item 29-2 on the DXF.",
                "title": "Shorten 29-2",
                "unit_number": "TU-1000-A",
            },
        )
        assert plain.status_code == 201, plain.text
        # ``component_carried_forward_entry_ids`` (PR 11) is the record-change route's own field.
        differ = {"id", "label", "created_at", "updated_at", "events", "component_carried_forward_entry_ids"}
        assert {k: v for k, v in here.items() if k not in differ} == {
            k: v for k, v in plain.json().items() if k not in differ
        }
        assert here["component_revision"] == "A" and here["component_part_revision_id"] is None
        assert here["component_carried_forward_entry_ids"] == []
        assert _history(db_session, component.id) == []

    def test_a_sub_assembly_component_may_be_bumped(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        _bom_line(db_session, component)  # the component has its own BOM
        body = _ok(client, user_headers(people["admin"]), unit, item, bump=_bump())
        assert body["component_revision"] == "B"

    def test_a_document_with_no_part_or_on_the_unit_is_allowed(self, client, db_session, people):
        unit, item, _ = _unit_with_line(db_session)
        loose = _document(db_session)
        on_unit = _document(db_session)
        on_unit.part_id = unit.id
        db_session.commit()
        headers = user_headers(people["admin"])
        assert _ok(client, headers, unit, item, document_id=loose.id)["document_id"] == loose.id
        assert _ok(client, headers, unit, item, document_id=on_unit.id)["document_id"] == on_unit.id


# --------------------------------------------------------------------------- integrity


class TestIntegrity:
    @pytest.mark.parametrize("fail_on", [1, 2], ids=["bump-audit", "entry-audit"])
    def test_a_failed_required_audit_rolls_everything_back(self, client, db_session, people, monkeypatch, fail_on):
        unit, item, component = _unit_with_line(db_session)
        before = _state(db_session, unit, component)
        calls: List[int] = []
        real = AuditService.log_required

        def flaky(self, *args, **kwargs):
            calls.append(1)
            if len(calls) == fail_on:
                raise AuditWriteError("audit store down")
            return real(self, *args, **kwargs)

        monkeypatch.setattr(AuditService, "log_required", flaky)
        response = _post(client, user_headers(people["admin"]), unit, item, bump=_bump())
        assert response.status_code == 503, response.text
        assert "nothing was changed" in response.json()["detail"]
        assert _state(db_session, unit, component) == before
        assert db_session.get(Part, component.id).revision == "A"

    def test_both_audit_rows_are_written_after_every_row_is_flushed(self, client, db_session, people, monkeypatch):
        unit, item, _ = _unit_with_line(db_session)
        seen: List[tuple] = []
        real = AuditService.log_required

        def spy(self, *args, **kwargs):
            pending = sorted(type(obj).__name__ for obj in self.db.new)
            with self.db.no_autoflush:
                flushed = (
                    self.db.query(PartChangeEntry).count(),
                    self.db.query(PartChangeEvent).count(),
                    self.db.query(PartRevision).count(),
                )
            seen.append((args[1], pending, flushed))
            return real(self, *args, **kwargs)

        monkeypatch.setattr(AuditService, "log_required", spy)
        _ok(client, user_headers(people["admin"]), unit, item, bump=_bump())
        assert [resource for resource, *_ in seen] == ["part", "part_change_entry"]
        for _, pending, flushed in seen:
            assert pending == []  # nothing left to flush when the audit-chain lock is taken
            assert flushed == (1, 1, 2)  # the entry, its event, the baseline and the bump row


# --------------------------------------------------------------------------- gates


class TestGates:
    def test_an_admin_api_token_is_refused_before_anything_is_read(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        headers = _api_token_headers(client, people, make_user(db_session, role=UserRole.ADMIN))
        before = _state(db_session, unit, component)
        response = _post(client, headers, unit, item, bump=_bump())
        assert response.status_code == 403
        assert response.json()["detail"] == API_TOKEN_PART_CHANGE
        assert _state(db_session, unit, component) == before
        # Refused before the line is even looked up: a nonexistent line gets the same answer.
        missing = client.post(_url(unit), headers=headers, json={"bom_item_id": 999999, "description": "x"})
        assert (missing.status_code, missing.json()["detail"]) == (403, API_TOKEN_PART_CHANGE)

    def test_a_kiosk_token_and_a_badge_only_session_are_refused(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        admin = people["admin"]
        before = _state(db_session, unit, component)
        kiosk = bearer(create_access_token(subject=admin.id, company_id=admin.company_id, scope="kiosk"))
        assert _post(client, kiosk, unit, item, bump=_bump()).status_code == 403
        badge = bearer(create_access_token(subject=admin.id, company_id=admin.company_id, auth_methods=["badge"]))
        response = _post(client, badge, unit, item, bump=_bump())
        assert (response.status_code, response.json()["detail"]) == (403, service.BADGE_ONLY_DETAIL)
        assert _state(db_session, unit, component) == before

    @pytest.mark.parametrize("who", ["admin", "manager", "granted_operator"])
    def test_admin_manager_and_the_engineering_grant_pass(self, client, db_session, people, who):
        unit, item, _ = _unit_with_line(db_session)
        assert _ok(client, user_headers(people[who]), unit, item, bump=_bump())["author_id"] == people[who].id

    @pytest.mark.parametrize("who", ["supervisor", "viewer"])
    def test_everyone_else_is_refused(self, client, db_session, people, who):
        unit, item, component = _unit_with_line(db_session)
        before = _state(db_session, unit, component)
        assert _post(client, user_headers(people[who]), unit, item, bump=_bump()).status_code == 403
        assert _state(db_session, unit, component) == before

    def test_the_route_is_excluded_from_mcp(self):
        from app.mcp.catalog import build_catalog
        from app.mcp.convenience import CONVENIENCE_TOOL_NAMES, SHADOWED_OPERATIONS

        assert ROUTE in PART_CHANGE_JUDGMENT_OPERATIONS and ROUTE in EXCLUDED_OPERATIONS
        tools = build_catalog(app.openapi(), shadowed=SHADOWED_OPERATIONS, reserved_names=CONVENIENCE_TOOL_NAMES)
        assert ROUTE not in {(tool.method, tool.path) for tool in tools}
        assert ("GET", "/api/v1/parts/{part_id}/change-log") in {(tool.method, tool.path) for tool in tools}


# --------------------------------------------------------------------------- refusals


class TestRefusals:
    def _refused(self, client, db_session, people, unit, component, status, *, who="admin", item_id=None, **extra):
        before = _state(db_session, unit, component)
        body = {"bom_item_id": item_id, "description": "x", **extra}
        response = client.post(_url(unit), headers=user_headers(people[who]), json=body)
        assert response.status_code == status, response.text
        assert _state(db_session, unit, component) == before
        return response.json()["detail"]

    def test_another_companys_line_is_404(self, client, db_session, people):
        unit, _, component = _unit_with_line(db_session)
        foreign_unit = _part(db_session, company_id=2)
        foreign = _bom_line(db_session, foreign_unit)
        self._refused(client, db_session, people, unit, component, 404, item_id=foreign.id, bump=_bump())

    def test_another_parts_line_is_404(self, client, db_session, people):
        unit, _, component = _unit_with_line(db_session)
        _, other_item, _ = _unit_with_line(db_session)
        self._refused(client, db_session, people, unit, component, 404, item_id=other_item.id, bump=_bump())

    def test_a_hidden_or_foreign_document_is_404(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        hidden = _document(db_session, access_level="restricted")
        foreign = _document(db_session, company_id=2)
        for who, document in (("granted_operator", hidden), ("admin", foreign)):
            self._refused(
                client, db_session, people, unit, component, 404, who=who, item_id=item.id, document_id=document.id
            )

    def test_a_foreign_eco_is_404(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        eco = _eco(db_session, people, company_id=2)
        self._refused(client, db_session, people, unit, component, 404, item_id=item.id, eco_id=eco.id, bump=_bump())

    def test_a_deleted_component_is_404_for_a_bump(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        component.is_deleted = True
        db_session.commit()
        self._refused(client, db_session, people, unit, component, 404, item_id=item.id, bump=_bump())

    def test_a_third_parts_document_is_422(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        third = _part(db_session)
        document = _document(db_session)
        document.part_id = third.id
        db_session.commit()
        detail = self._refused(
            client, db_session, people, unit, component, 422, item_id=item.id, document_id=document.id, bump=_bump()
        )
        assert detail == service.BOM_CHANGE_DOCUMENT_DETAIL

    def test_a_line_whose_component_is_the_unit_is_422(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        own = BOMItem(
            bom_id=item.bom_id,
            component_part_id=unit.id,
            item_number=999,
            quantity=1,
            item_type="make",
            find_number="99",
            company_id=unit.company_id,
        )
        db_session.add(own)
        db_session.commit()
        detail = self._refused(
            client, db_session, people, unit, component, 422, item_id=own.id, bump=_bump(expected="C", new_revision="D")
        )
        assert detail == service.BOM_CHANGE_SELF_DETAIL

    @pytest.mark.parametrize(
        "bump",
        [_bump(new_revision="REV 1"), _bump(reason="   ")],
        ids=["bad-label", "blank-reason"],
    )
    def test_a_bad_label_or_blank_reason_is_422(self, client, db_session, people, bump):
        unit, item, component = _unit_with_line(db_session)
        self._refused(client, db_session, people, unit, component, 422, item_id=item.id, bump=bump)

    def test_a_customer_supplied_component_is_never_bumped(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        component.customer_supplied = True
        db_session.commit()
        detail = self._refused(client, db_session, people, unit, component, 422, item_id=item.id, bump=_bump())
        assert "customer-supplied" in detail
        # The change itself can still be recorded, without the bump.
        assert _ok(client, user_headers(people["admin"]), unit, item)["component_revision"] == "A"

    def test_a_customer_supplied_line_is_never_bumped_even_when_the_part_flag_was_cleared(
        self, client, db_session, people
    ):
        # The line was written customer-supplied (the part flagged); the part flag was cleared later.
        # The line still lists the component as customer-furnished, so the server refuses the bump.
        unit, item, component = _unit_with_line(db_session)
        item.sourcing = "customer_supplied"
        component.customer_supplied = False
        db_session.commit()
        detail = self._refused(client, db_session, people, unit, component, 422, item_id=item.id, bump=_bump())
        assert "customer-supplied" in detail
        assert _ok(client, user_headers(people["admin"]), unit, item)["component_part_revision_id"] is None

    def test_a_blank_component_revision_reads_as_a(self, client, db_session, people):
        # The revision writer records a blank legacy revision as previous 'A'; the CAS reads it the same way.
        unit, item, component = _unit_with_line(db_session)
        component.revision = ""
        db_session.commit()
        body = _ok(client, user_headers(people["admin"]), unit, item, bump=_bump(expected="A", new_revision="B"))
        assert body["component_revision"] == "B"
        bump_row = [row for row in _history(db_session, component.id) if row.revision == "B"][0]
        assert bump_row.previous_revision == "A"

    def test_a_stale_expected_revision_is_409(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        detail = self._refused(
            client, db_session, people, unit, component, 409, item_id=item.id, bump=_bump(expected="Z")
        )
        assert "now at revision A" in detail

    def test_a_reused_label_is_409(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        headers = user_headers(people["admin"])
        _ok(client, headers, unit, item, bump=_bump())
        _ok(client, headers, unit, item, bump=_bump(new_revision="C", expected="B"))
        detail = self._refused(
            client,
            db_session,
            people,
            unit,
            component,
            409,
            item_id=item.id,
            bump=_bump(new_revision="b", expected="C"),
        )
        assert "never reused" in detail

    def test_a_shared_component_needs_every_other_assembly_confirmed(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        other_unit = _part(db_session)
        bom = BOM(part_id=other_unit.id, revision="A", status="released", company_id=1)
        db_session.add(bom)
        db_session.flush()
        db_session.add(
            BOMItem(
                bom_id=bom.id,
                component_part_id=component.id,
                item_number=10,
                quantity=1,
                item_type="buy",
                find_number="4",
                company_id=1,
            )
        )
        db_session.commit()
        detail = self._refused(client, db_session, people, unit, component, 409, item_id=item.id, bump=_bump())
        assert other_unit.part_number in detail
        assert unit.part_number not in detail
        body = _ok(
            client,
            user_headers(people["admin"]),
            unit,
            item,
            bump=_bump(confirm_used_on_part_ids=[other_unit.id]),
        )
        assert body["component_revision"] == "B"


# --------------------------------------------------------------------------- request_key


class TestRequestKey:
    def test_a_replay_returns_the_same_entry_and_bumps_nothing_again(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        headers = user_headers(people["admin"])
        first = _ok(client, headers, unit, item, request_key=KEY, bump=_bump())
        after = _state(db_session, unit, component)
        audits = db_session.query(AuditLog).count()

        again = _post(client, headers, unit, item, request_key=KEY, bump=_bump())
        assert again.status_code == 200, again.text
        assert again.json()["id"] == first["id"]
        assert again.json()["component_part_revision_id"] == first["component_part_revision_id"]
        assert _state(db_session, unit, component) == after
        assert db_session.query(AuditLog).count() == audits

    def test_another_person_or_a_different_bump_is_409(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        _ok(client, user_headers(people["admin"]), unit, item, request_key=KEY, bump=_bump())
        after = _state(db_session, unit, component)
        for headers, extra in (
            (user_headers(people["manager"]), {"bump": _bump()}),
            (user_headers(people["admin"]), {}),
            (user_headers(people["admin"]), {"bump": _bump(new_revision="X")}),
        ):
            response = _post(client, headers, unit, item, request_key=KEY, **extra)
            assert response.status_code == 409, response.text
            assert response.json()["detail"] == service.REQUEST_KEY_CONFLICT_DETAIL
        assert _state(db_session, unit, component) == after
