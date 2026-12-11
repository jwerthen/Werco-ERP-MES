"""PR 4c test matrix, second half: ``POST /parts/{part_id}/change-log`` rows the first file does not pin.

``test_part_change_log_bom_change.py`` holds the brief's headline rows. This file adds the rest of the
backend matrix and the edges around it:

* **Bump effects** -- a second bump adds exactly one history row and no second baseline; a bump writes
  exactly two audit rows and a plain record one; ``expected_current_revision`` is compared the way
  labels are (case-insensitively); bumping to the current label is 409; a draft BOM's line works too.
* **Rollback (503)** -- counted explicitly: zero ``part_revisions`` rows, zero entries, zero events,
  zero new audit rows, component revision unchanged -- for either audit failing.
* **Error mapping** -- a concurrent bump of the component (unique ``part_revisions`` label) is the
  revision-race 409; a concurrent same-key create answers as the replay (200, same entry) for its
  author and 409 for anyone else; a ``StaleDataError`` is 409. Nothing is saved on any of them.
* **Tenancy** -- another company's unit, a deleted unit, another company's admin: 404, nothing written.
* **Body** -- ``kind``, ``part_id``, ``component_part_id``, ``find_number`` are refused (422): the
  component always comes from the line.
* **Where-used confirmation** -- a deleted assembly or a deleted BOM does not need confirming; a
  confirmation naming the wrong assembly is still 409; extra confirmed ids are ignored; a second line
  on the same unit is not "another assembly".
* **Idempotency** -- the same key on a different line is 409.
* **No bump on a deleted component** -- answers exactly as the plain create does.

Not provable here: the Postgres deadlock the audit-last order avoids (SQLite has no row locks), and a
real two-connection race -- the races below are simulated by injecting the colliding row in-process.
Every name and value is synthetic (TU-1000-A, ZZ-###-TEST-A).
"""

from __future__ import annotations

from typing import Dict, List

import pytest
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.part import Part
from app.models.part_change import PartChangeEntry, PartChangeEvent
from app.models.part_revision import PartRevision
from app.models.user import User, UserRole
from app.services import part_change_service as service
from app.services.audit_service import AuditService, AuditWriteError
from tests.api.kiosk_test_helpers import make_user, user_headers
from tests.api.test_part_change_log import API, LOG, _bom_line, _part

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

KEY = "zz-bom-matrix-key-01"


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    users = {
        "admin": make_user(db_session, role=UserRole.ADMIN),
        "manager": make_user(db_session, role=UserRole.MANAGER),
        "other_admin": make_user(db_session, role=UserRole.ADMIN, company_id=2),
    }
    db_session.commit()
    return users


def _url(part_id: int) -> str:
    return f"{API}/parts/{part_id}/change-log"


def _bump(new_revision: str = "B", expected: str = "A", reason: str = "DXF trimmed 1 in", **extra) -> dict:
    return {"new_revision": new_revision, "reason": reason, "expected_current_revision": expected, **extra}


def _post(client, headers, unit_id: int, item_id: int, **extra):
    body = {"bom_item_id": item_id, "description": "Trim 1 in off item 29-2 on the DXF.", **extra}
    return client.post(_url(unit_id), headers=headers, json=body)


def _ok(client, headers, unit: Part, item: BOMItem, **extra) -> dict:
    response = _post(client, headers, unit.id, item.id, **extra)
    assert response.status_code == 201, response.text
    return response.json()


def _unit_with_line(db: Session, *, find_number: str = "29-2", company_id: int = 1):
    unit = _part(db, revision="C", company_id=company_id)
    item = _bom_line(db, unit, find_number=find_number)  # released BOM, component at revision A
    component = db.get(Part, item.component_part_id)
    return unit, item, component


def _counts(db: Session, component: Part) -> dict:
    db.expire_all()
    return {
        "unit_revisions": db.query(PartRevision).filter(PartRevision.part_id != component.id).count(),
        "component_revisions": db.query(PartRevision).filter(PartRevision.part_id == component.id).count(),
        "component_revision": db.get(Part, component.id).revision,
        "entries": db.query(PartChangeEntry).count(),
        "events": db.query(PartChangeEvent).count(),
        "audit_rows": db.query(AuditLog).count(),
    }


def _add_line(db: Session, parent: Part, component: Part, *, status: str = "released", find_number: str = "4"):
    bom = db.query(BOM).filter(BOM.part_id == parent.id).first()
    if bom is None:
        bom = BOM(part_id=parent.id, revision="A", status=status, company_id=parent.company_id)
        db.add(bom)
        db.flush()
    line = BOMItem(
        bom_id=bom.id,
        component_part_id=component.id,
        item_number=500 + parent.id,
        quantity=1,
        item_type="buy",
        find_number=find_number,
        company_id=parent.company_id,
    )
    db.add(line)
    db.commit()
    return bom, line


# --------------------------------------------------------------------------- bump effects


class TestBumpEffects:
    def test_a_second_bump_adds_one_row_and_no_second_baseline(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        headers = user_headers(people["admin"])
        first = _ok(client, headers, unit, item, bump=_bump())
        second = _ok(client, headers, unit, item, bump=_bump(new_revision="C", expected="B", reason="Hole moved"))

        db_session.expire_all()
        rows = db_session.query(PartRevision).filter(PartRevision.part_id == component.id).order_by(PartRevision.id)
        assert [(r.revision, r.previous_revision) for r in rows] == [("A", None), ("B", "A"), ("C", "B")]
        assert db_session.get(Part, component.id).revision == "C"
        assert db_session.get(Part, unit.id).revision == "C"  # the unit's own label, untouched both times
        assert first["component_part_revision_id"] != second["component_part_revision_id"]
        assert (first["component_revision"], second["component_revision"]) == ("B", "C")

        seeded = [
            row.extra_data["baseline_seeded"]
            for row in db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "part", AuditLog.resource_id == component.id)
            .order_by(AuditLog.id)
        ]
        assert seeded == [True, False]

    def test_a_bump_writes_two_audit_rows_and_a_plain_record_one(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        headers = user_headers(people["admin"])
        before = _counts(db_session, component)["audit_rows"]
        _ok(client, headers, unit, item, bump=_bump())
        middle = _counts(db_session, component)["audit_rows"]
        _ok(client, headers, unit, item)
        after = _counts(db_session, component)["audit_rows"]
        assert (middle - before, after - middle) == (2, 1)

    def test_the_expected_revision_is_compared_like_a_label(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        body = _ok(client, user_headers(people["admin"]), unit, item, bump=_bump(expected=" a "))
        assert body["component_revision"] == "B"

    def test_bumping_to_the_current_label_is_409_and_writes_nothing(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        before = _counts(db_session, component)
        response = _post(client, user_headers(people["admin"]), unit.id, item.id, bump=_bump(new_revision="a"))
        assert response.status_code == 409, response.text
        assert _counts(db_session, component) == before

    def test_a_draft_boms_line_is_recorded_and_bumped_too(self, client, db_session, people):
        unit = _part(db_session, revision="C")
        component = _part(db_session)
        _, line = _add_line(db_session, unit, component, status="draft", find_number="29-2")
        body = _ok(client, user_headers(people["admin"]), unit, line, bump=_bump())
        assert (body["bom_item_id"], body["component_revision"]) == (line.id, "B")

    def test_a_line_on_a_deleted_bom_is_404(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        bom = db_session.get(BOM, item.bom_id)
        bom.is_deleted = True
        db_session.commit()
        before = _counts(db_session, component)
        response = _post(client, user_headers(people["admin"]), unit.id, item.id, bump=_bump())
        assert response.status_code == 404, response.text
        assert _counts(db_session, component) == before


# --------------------------------------------------------------------------- rollback, counted


class TestRollbackCounts:
    @pytest.mark.parametrize("fail_on", [1, 2], ids=["bump-audit-fails", "entry-audit-fails"])
    def test_a_failed_audit_leaves_zero_rows_of_every_kind(self, client, db_session, people, monkeypatch, fail_on):
        unit, item, component = _unit_with_line(db_session)
        before = _counts(db_session, component)
        assert (before["component_revisions"], before["entries"], before["events"]) == (0, 0, 0)
        calls: List[int] = []
        real = AuditService.log_required

        def flaky(self, *args, **kwargs):
            calls.append(1)
            if len(calls) == fail_on:
                raise AuditWriteError("audit store down")
            return real(self, *args, **kwargs)

        monkeypatch.setattr(AuditService, "log_required", flaky)
        response = _post(client, user_headers(people["admin"]), unit.id, item.id, bump=_bump())
        assert response.status_code == 503, response.text
        assert response.json()["detail"] == service.REQUIRED_AUDIT_DETAIL
        assert _counts(db_session, component) == {**before, "component_revision": "A"}

        # The retry after the outage is a clean first attempt: one baseline, one bump, one entry.
        monkeypatch.setattr(AuditService, "log_required", real)
        body = _ok(client, user_headers(people["admin"]), unit, item, bump=_bump())
        after = _counts(db_session, component)
        assert (after["component_revisions"], after["entries"], body["component_revision"]) == (2, 1, "B")


# --------------------------------------------------------------------------- error mapping


class TestErrorMapping:
    def test_a_concurrent_bump_of_the_component_is_the_revision_race_409(self, client, db_session, people, monkeypatch):
        unit, item, component = _unit_with_line(db_session)
        before = _counts(db_session, component)
        real = service.apply_part_revision_bump

        def raced(db, part, label, *args, **kwargs):
            bump = real(db, part, label, *args, **kwargs)
            # The row a concurrent bump of the same part to the same label committed first.
            db.add(
                PartRevision(
                    company_id=part.company_id,
                    part_id=part.id,
                    revision=bump.label,
                    previous_revision="A",
                    effective_at=bump.row.effective_at,
                    reason="the other request",
                    created_by=bump.row.created_by,
                    created_at=bump.row.created_at,
                )
            )
            db.flush()
            return bump

        monkeypatch.setattr(service, "apply_part_revision_bump", raced)
        response = _post(client, user_headers(people["admin"]), unit.id, item.id, bump=_bump())
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == service.REVISION_RACE_DETAIL
        assert _counts(db_session, component) == before

    def _lose_the_first_replay_lookup(self, monkeypatch) -> List[int]:
        """The concurrent create's row was not yet visible when this request looked: the insert collides."""
        calls: List[int] = []
        real = service.replayed_bom_change

        def late(*args, **kwargs):
            calls.append(1)
            return None if len(calls) == 1 else real(*args, **kwargs)

        monkeypatch.setattr(service, "replayed_bom_change", late)
        return calls

    def test_a_same_key_race_answers_its_author_as_the_replay(self, client, db_session, people, monkeypatch):
        unit, item, component = _unit_with_line(db_session)
        headers = user_headers(people["admin"])
        first = _ok(client, headers, unit, item, request_key=KEY)
        after_first = _counts(db_session, component)

        calls = self._lose_the_first_replay_lookup(monkeypatch)
        again = _post(client, headers, unit.id, item.id, request_key=KEY)
        assert again.status_code == 200, again.text
        assert again.json()["id"] == first["id"]
        assert len(calls) == 2  # the in-service lookup missed; the route's post-collision lookup answered
        assert _counts(db_session, component) == after_first

    def test_a_same_key_race_by_anyone_else_is_409(self, client, db_session, people, monkeypatch):
        unit, item, component = _unit_with_line(db_session)
        _ok(client, user_headers(people["admin"]), unit, item, request_key=KEY)
        after_first = _counts(db_session, component)

        self._lose_the_first_replay_lookup(monkeypatch)
        response = _post(client, user_headers(people["manager"]), unit.id, item.id, request_key=KEY)
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == service.REQUEST_KEY_CONFLICT_DETAIL
        assert _counts(db_session, component) == after_first

    def test_a_stale_write_is_409_and_rolls_the_bump_back(self, client, db_session, people, monkeypatch):
        unit, item, component = _unit_with_line(db_session)
        before = _counts(db_session, component)

        def stale(*args, **kwargs):
            raise StaleDataError("a concurrent update won")

        monkeypatch.setattr(service, "_insert_entry", stale)  # after the bump was written and flushed
        response = _post(client, user_headers(people["admin"]), unit.id, item.id, bump=_bump())
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == service.STALE_DETAIL
        assert _counts(db_session, component) == before


# --------------------------------------------------------------------------- tenancy


class TestTenancy:
    def test_another_companys_unit_is_404(self, client, db_session, people):
        _, _, component = _unit_with_line(db_session)
        foreign_unit, foreign_item, foreign_component = _unit_with_line(db_session, company_id=2)
        before = (_counts(db_session, component), _counts(db_session, foreign_component))
        response = _post(client, user_headers(people["admin"]), foreign_unit.id, foreign_item.id, bump=_bump())
        assert response.status_code == 404, response.text
        assert (_counts(db_session, component), _counts(db_session, foreign_component)) == before

    def test_another_companys_admin_cannot_reach_this_unit(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        before = _counts(db_session, component)
        response = _post(client, user_headers(people["other_admin"]), unit.id, item.id, bump=_bump())
        assert response.status_code == 404, response.text
        assert _counts(db_session, component) == before

    def test_a_deleted_unit_is_404(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        unit.is_deleted = True
        db_session.commit()
        before = _counts(db_session, component)
        for extra in ({}, {"bump": _bump()}):
            response = _post(client, user_headers(people["admin"]), unit.id, item.id, **extra)
            assert response.status_code == 404, response.text
        assert _counts(db_session, component) == before


# --------------------------------------------------------------------------- body


class TestBody:
    @pytest.mark.parametrize(
        "extra",
        [
            {"kind": "engineering_change"},
            {"part_id": 1},
            {"component_part_id": 1},
            {"find_number": "29-2"},
            {"bump": {**_bump(), "part_id": 1}},
        ],
        ids=["kind", "part_id", "component_part_id", "find_number", "bump.part_id"],
    )
    def test_fields_the_line_decides_are_refused(self, client, db_session, people, extra):
        unit, item, component = _unit_with_line(db_session)
        before = _counts(db_session, component)
        response = _post(client, user_headers(people["admin"]), unit.id, item.id, **extra)
        assert response.status_code == 422, response.text
        assert _counts(db_session, component) == before

    @pytest.mark.parametrize("missing", ["bom_item_id", "description"])
    def test_the_line_and_the_description_are_required(self, client, db_session, people, missing):
        unit, item, _ = _unit_with_line(db_session)
        body = {"bom_item_id": item.id, "description": "x"}
        del body[missing]
        assert client.post(_url(unit.id), headers=user_headers(people["admin"]), json=body).status_code == 422


# --------------------------------------------------------------------------- where-used confirmation


class TestWhereUsed:
    def _shared(self, db_session):
        unit, item, component = _unit_with_line(db_session)
        other = _part(db_session)
        bom, _ = _add_line(db_session, other, component)
        return unit, item, component, other, bom

    def test_a_deleted_assembly_or_a_deleted_bom_needs_no_confirmation(self, client, db_session, people):
        unit, item, component, other, _ = self._shared(db_session)
        third = _part(db_session)
        third_bom, _ = _add_line(db_session, third, component)
        other.is_deleted = True
        third_bom.is_deleted = True
        db_session.commit()
        assert _ok(client, user_headers(people["admin"]), unit, item, bump=_bump())["component_revision"] == "B"

    def test_confirming_the_wrong_assembly_is_still_409(self, client, db_session, people):
        unit, item, component, other, _ = self._shared(db_session)
        unrelated = _part(db_session)
        before = _counts(db_session, component)
        response = _post(
            client,
            user_headers(people["admin"]),
            unit.id,
            item.id,
            bump=_bump(confirm_used_on_part_ids=[unrelated.id, unit.id]),
        )
        assert response.status_code == 409, response.text
        assert other.part_number in response.json()["detail"]
        assert _counts(db_session, component) == before

    def test_extra_confirmed_ids_are_ignored(self, client, db_session, people):
        unit, item, component, other, _ = self._shared(db_session)
        body = _ok(
            client,
            user_headers(people["admin"]),
            unit,
            item,
            bump=_bump(confirm_used_on_part_ids=[other.id, 999999, unit.id]),
        )
        assert body["component_revision"] == "B"

    def test_every_other_assembly_is_named_and_each_must_be_confirmed(self, client, db_session, people):
        unit, item, component, other, _ = self._shared(db_session)
        third = _part(db_session)
        _add_line(db_session, third, component)
        response = _post(
            client, user_headers(people["admin"]), unit.id, item.id, bump=_bump(confirm_used_on_part_ids=[other.id])
        )
        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert third.part_number in detail and other.part_number not in detail
        body = _ok(
            client, user_headers(people["admin"]), unit, item, bump=_bump(confirm_used_on_part_ids=[other.id, third.id])
        )
        assert body["component_revision"] == "B"

    def test_a_second_line_on_the_same_unit_is_not_another_assembly(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        _add_line(db_session, unit, component, find_number="29-3")
        assert _ok(client, user_headers(people["admin"]), unit, item, bump=_bump())["component_revision"] == "B"

    def test_another_companys_use_of_a_same_id_is_never_counted(self, client, db_session, people):
        # Tenant-scoped where-used: a company-2 assembly never appears in (or blocks) a company-1 bump.
        unit, item, component = _unit_with_line(db_session)
        foreign_unit = _part(db_session, company_id=2)
        bom = BOM(part_id=foreign_unit.id, revision="A", status="released", company_id=2)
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
                company_id=2,
            )
        )
        db_session.commit()
        assert _ok(client, user_headers(people["admin"]), unit, item, bump=_bump())["component_revision"] == "B"


# --------------------------------------------------------------------------- idempotency and parity


class TestReplayAndParity:
    def test_the_same_key_on_another_line_is_409(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        other_item = _bom_line(db_session, unit, find_number="30-1")
        headers = user_headers(people["admin"])
        _ok(client, headers, unit, item, request_key=KEY, bump=_bump())
        after = _counts(db_session, component)
        response = _post(client, headers, unit.id, other_item.id, request_key=KEY)
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == service.REQUEST_KEY_CONFLICT_DETAIL
        assert _counts(db_session, component) == after

    def test_a_replay_with_a_new_reason_still_returns_the_entry_and_writes_nothing(self, client, db_session, people):
        # The replay compares the bump's presence and label, not its free-text reason: a retry whose
        # reason was retyped is the same submission and must not bump a second time.
        unit, item, component = _unit_with_line(db_session)
        headers = user_headers(people["admin"])
        first = _ok(client, headers, unit, item, request_key=KEY, bump=_bump())
        after = _counts(db_session, component)
        again = _post(client, headers, unit.id, item.id, request_key=KEY, bump=_bump(reason="retyped"))
        assert again.status_code == 200, again.text
        assert again.json()["id"] == first["id"]
        assert _counts(db_session, component) == after

    def test_without_a_bump_a_deleted_component_answers_as_the_plain_create_does(self, client, db_session, people):
        unit, item, component = _unit_with_line(db_session)
        component.is_deleted = True
        db_session.commit()
        headers = user_headers(people["admin"])
        here = _post(client, headers, unit.id, item.id)
        plain = client.post(
            LOG,
            headers=headers,
            json={
                "kind": "engineering_change",
                "part_id": unit.id,
                "bom_item_id": item.id,
                "description": "Trim 1 in off item 29-2 on the DXF.",
            },
        )
        assert here.status_code == plain.status_code, (here.text, plain.text)
