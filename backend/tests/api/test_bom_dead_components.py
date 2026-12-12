"""Unit change log PR 12b: BOM lines whose component part is deleted, inactive or not in the company.

* ONE predicate, ``bom_revision_service.dead_component_lines`` (deleted tested first; a NULL
  ``is_active`` counts as inactive; a foreign part is ``not_in_company`` and never named);
* the two copy verbs never refuse, and list the dead lines in their responses;
* ``POST /bom/{id}/release`` refuses 409 naming the lines; ``POST /bom/{id}/activate`` re-checks for
  EVERY part (armed or not) and refuses 409 before anything changes; no override;
* the line selection doors (``POST /bom/`` lines, ``POST /bom/{id}/items``) answer a deleted
  component with their own not-found and an inactive one 409; ``POST /bom/`` 404s a deleted parent;
* ``ComponentPartInfo`` carries ``is_deleted`` / ``is_active`` on every BOM read;
* the importers warn per inactive component instead of refusing.

Fictitious data only: ZZ-100-TEST-A (assembly), ZZ-201-TEST-C / ZZ-202-TEST-D / ZZ-203-TEST-E /
ZZ-204-TEST-F (components), revisions 0 / 1.
"""

from __future__ import annotations

from typing import Dict

import pytest
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.part import Part
from app.models.user import User, UserRole
from app.schemas.bom_revision import DeadComponentLine
from app.services import bom_revision_service
from tests.api.kiosk_test_helpers import ensure_company, make_user, user_headers

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    ensure_company(db_session, 1)
    ensure_company(db_session, 2)
    users = {
        "admin": make_user(db_session, role=UserRole.ADMIN),
        "other_admin": make_user(db_session, role=UserRole.ADMIN, company_id=2),
    }
    db_session.commit()
    return users


def _h(people, key: str = "admin") -> dict:
    return user_headers(people[key])


def _part(db: Session, number: str, part_type: str = "purchased", *, revision="0", company_id=1, **state) -> Part:
    part = Part(
        part_number=number,
        name=f"{number} name",
        part_type=part_type,
        unit_of_measure="each",
        revision=revision,
        is_active=True,
        company_id=company_id,
    )
    for key, value in state.items():
        setattr(part, key, value)
    db.add(part)
    db.flush()
    return part


def _kill(part: Part, how: str) -> None:
    if how == "deleted":
        part.is_deleted = True
        part.is_active = False  # soft delete always forces the mask too (parts.py delete_part)
    elif how == "inactive":
        part.is_active = False
    elif how == "null":
        part.is_active = None


def _bom(db: Session, part: Part, revision: str, components, *, status="draft", active=True, company_id=1) -> BOM:
    bom = BOM(
        part_id=part.id,
        revision=revision,
        description="ZZ BOM",
        bom_type="standard",
        status=status,
        is_active=active,
        company_id=company_id,
    )
    db.add(bom)
    db.flush()
    for index, component in enumerate(components, start=1):
        db.add(
            BOMItem(
                bom_id=bom.id,
                component_part_id=component.id,
                item_number=index * 10,
                quantity=1.0,
                item_type="buy",
                line_type="component",
                find_number=str(index),
                company_id=company_id,
            )
        )
    db.flush()
    return bom


@pytest.fixture
def world(db_session: Session, people):
    """ZZ-100-TEST-A, active released BOM rev 0: C (live), D, E, F. A foreign part sits in company 2."""
    unit = _part(db_session, "ZZ-100-TEST-A", "assembly")
    c = _part(db_session, "ZZ-201-TEST-C")
    d = _part(db_session, "ZZ-202-TEST-D")
    e = _part(db_session, "ZZ-203-TEST-E")
    f = _part(db_session, "ZZ-204-TEST-F")
    foreign = _part(db_session, "ZZ-900-TEST-X", company_id=2)
    bom = _bom(db_session, unit, "0", [c, d, e, f], status="released", active=True)
    db_session.commit()
    return {"unit": unit, "c": c, "d": d, "e": e, "f": f, "foreign": foreign, "bom": bom}


def _foreign_line(db: Session, bom: BOM, foreign: Part, item_number: int = 90) -> BOMItem:
    """A mis-parented line (written before the line doors were scoped): this company's BOM, another's part."""
    line = BOMItem(
        bom_id=bom.id,
        component_part_id=foreign.id,
        item_number=item_number,
        quantity=1.0,
        item_type="buy",
        line_type="component",
        company_id=bom.company_id,
    )
    db.add(line)
    db.flush()
    return line


def _audit_count(db: Session) -> int:
    db.expire_all()
    return db.query(AuditLog).count()


# --------------------------------------------------------------------------- the predicate


class TestPredicate:
    def test_classifies_every_dead_line_and_never_names_a_foreign_part(self, db_session, world):
        _kill(world["d"], "deleted")
        _kill(world["e"], "inactive")
        _kill(world["f"], "null")
        _foreign_line(db_session, world["bom"], world["foreign"])
        db_session.commit()

        lines = bom_revision_service.dead_component_lines(db_session, world["bom"], 1)

        assert [(line.item_number, line.reason, line.component_part_number) for line in lines] == [
            (20, "deleted", "ZZ-202-TEST-D"),
            (30, "inactive", "ZZ-203-TEST-E"),
            (40, "inactive", "ZZ-204-TEST-F"),
            (90, "not_in_company", None),
        ]
        foreign = lines[-1]
        assert foreign.component_part_id is None and foreign.component_part_number is None
        assert "ZZ-900" not in foreign.model_dump_json()

    def test_a_live_bom_has_none(self, db_session, world):
        assert bom_revision_service.dead_component_lines(db_session, world["bom"], 1) == []

    def test_scoped_to_the_active_company(self, db_session, world):
        """A company-2 BOM naming a company-1 part reads it as not_in_company: company 1's row is never read."""
        other_unit = _part(db_session, "ZZ-100-TEST-A", "assembly", company_id=2)
        other_bom = _bom(db_session, other_unit, "0", [world["foreign"]], company_id=2)
        _foreign_line(db_session, other_bom, world["c"])
        db_session.commit()

        lines = bom_revision_service.dead_component_lines(db_session, other_bom, 2)
        assert [(line.reason, line.component_part_id, line.component_part_number) for line in lines] == [
            ("not_in_company", None, None)
        ]
        # Company 1's view of its own BOM does not see company 2's line.
        assert bom_revision_service.dead_component_lines(db_session, world["bom"], 1) == []

    def test_detail_names_at_most_ten_lines(self):
        lines = [
            DeadComponentLine(
                bom_item_id=i,
                item_number=i * 10,
                component_part_id=i,
                component_part_number=f"ZZ-{i}",
                reason="inactive",
            )
            for i in range(1, 14)
        ]
        detail = bom_revision_service.dead_component_detail(lines, lead="BOM rev B cannot be released")
        assert detail.startswith("BOM rev B cannot be released: line 10 (ZZ-1) is an inactive part; ")
        assert "line 100 (ZZ-10)" in detail and "ZZ-11" not in detail
        assert "; and 3 more." in detail
        assert detail.endswith(bom_revision_service.DEAD_COMPONENT_REMEDY)


# --------------------------------------------------------------------------- copies warn, never refuse


class TestCopiesWarn:
    def test_customer_revision_copies_and_lists_dead_lines(self, client, db_session, people, world):
        _kill(world["d"], "deleted")
        _kill(world["e"], "inactive")
        _foreign_line(db_session, world["bom"], world["foreign"])
        db_session.commit()

        response = client.post(
            f"{API}/parts/{world['unit'].id}/customer-revision",
            headers=_h(people),
            json={"new_revision": "1", "reason": "Customer drawing moved"},
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["copied_line_count"] == 5
        dead = body["dead_component_lines"]
        assert [(line["reason"], line["component_part_number"]) for line in dead] == [
            ("deleted", "ZZ-202-TEST-D"),
            ("inactive", "ZZ-203-TEST-E"),
            ("not_in_company", None),
        ]
        new_ids = {line["bom_item_id"] for line in dead}
        db_session.expire_all()
        assert {row.id for row in db_session.query(BOMItem).filter(BOMItem.bom_id == body["new_bom_id"])} >= new_ids
        assert "ZZ-900" not in response.text

    def test_bom_revision_copy_lists_dead_lines(self, client, db_session, people, world):
        _kill(world["e"], "inactive")
        db_session.commit()
        bumped = client.post(
            f"{API}/parts/{world['unit'].id}/revision",
            headers=_h(people),
            json={"new_revision": "1", "reason": "Customer drawing moved"},
        )
        assert bumped.status_code == 200, bumped.text

        response = client.post(
            f"{API}/parts/{world['unit'].id}/bom-revision-copy",
            headers=_h(people),
            json={"reason": "Give rev 1 its BOM", "expected_revision": "1"},
        )
        assert response.status_code == 201, response.text
        assert [(d["item_number"], d["reason"]) for d in response.json()["dead_component_lines"]] == [(30, "inactive")]

    def test_a_live_copy_has_an_empty_list(self, client, people, world):
        response = client.post(
            f"{API}/parts/{world['unit'].id}/customer-revision",
            headers=_h(people),
            json={"new_revision": "1", "reason": "Customer drawing moved"},
        )
        assert response.status_code == 201, response.text
        assert response.json()["dead_component_lines"] == []


# --------------------------------------------------------------------------- release and activate refuse


class TestRelease:
    def test_release_refuses_409_naming_the_lines_and_writes_nothing(self, client, db_session, people, world):
        draft = _bom(db_session, world["unit"], "1", [world["c"], world["d"], world["e"]], active=False)
        _foreign_line(db_session, draft, world["foreign"], item_number=40)
        _kill(world["d"], "deleted")
        _kill(world["e"], "inactive")
        db_session.commit()
        before = _audit_count(db_session)

        response = client.post(f"{API}/bom/{draft.id}/release", headers=_h(people))

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == (
            "BOM rev 1 cannot be released: line 20 (ZZ-202-TEST-D) is a deleted part; line 30 (ZZ-203-TEST-E) is "
            "an inactive part; line 40 names a part that is not in this company. "
            + bom_revision_service.DEAD_COMPONENT_REMEDY
        )
        assert "ZZ-900" not in response.text
        db_session.expire_all()
        row = db_session.get(BOM, draft.id)
        assert row.status == "draft" and row.approved_by is None and row.approved_at is None
        assert _audit_count(db_session) == before

    def test_null_is_active_counts_as_inactive(self, client, db_session, people, world):
        draft = _bom(db_session, world["unit"], "1", [world["f"]], active=False)
        _kill(world["f"], "null")
        db_session.commit()
        response = client.post(f"{API}/bom/{draft.id}/release", headers=_h(people))
        assert response.status_code == 409
        assert "line 10 (ZZ-204-TEST-F) is an inactive part" in response.json()["detail"]

    def test_a_live_draft_still_releases(self, client, db_session, people, world):
        draft = _bom(db_session, world["unit"], "1", [world["c"]], active=False)
        db_session.commit()
        assert client.post(f"{API}/bom/{draft.id}/release", headers=_h(people)).status_code == 200


class TestActivate:
    def test_component_deleted_after_release_refuses_activate_for_an_unarmed_part(
        self, client, db_session, people, world
    ):
        draft = _bom(db_session, world["unit"], "1", [world["c"], world["d"]], active=False)
        db_session.commit()
        assert client.post(f"{API}/bom/{draft.id}/release", headers=_h(people)).status_code == 200
        assert not world["unit"].backflush_components
        _kill(world["d"], "deleted")
        db_session.commit()
        before = _audit_count(db_session)

        response = client.post(f"{API}/bom/{draft.id}/activate", headers=_h(people))

        assert response.status_code == 409, response.text
        assert response.json()["detail"].startswith(
            "BOM rev 1 cannot become the active BOM of part ZZ-100-TEST-A: line 20 (ZZ-202-TEST-D) is a deleted part"
        )
        db_session.expire_all()
        assert db_session.get(BOM, world["bom"].id).is_active is True
        assert db_session.get(BOM, draft.id).is_active is False
        assert _audit_count(db_session) == before

    def test_an_inactive_component_refuses_activate_too(self, client, db_session, people, world):
        draft = _bom(db_session, world["unit"], "1", [world["e"]], status="released", active=False)
        _kill(world["e"], "inactive")
        db_session.commit()
        response = client.post(f"{API}/bom/{draft.id}/activate", headers=_h(people))
        assert response.status_code == 409
        assert "line 10 (ZZ-203-TEST-E) is an inactive part" in response.json()["detail"]

    def test_an_already_active_bom_is_left_alone(self, client, db_session, people, world):
        """Owner Q4: the warning shows; nothing on an active BOM changes."""
        _kill(world["d"], "deleted")
        db_session.commit()
        response = client.get(f"{API}/bom/{world['bom'].id}", headers=_h(people))
        assert response.status_code == 200
        db_session.expire_all()
        row = db_session.get(BOM, world["bom"].id)
        assert row.is_active is True and row.status == "released"


# --------------------------------------------------------------------------- reads carry the flags


class TestReadFlags:
    def test_component_part_info_flags(self, client, db_session, people, world):
        _kill(world["d"], "deleted")
        _kill(world["e"], "inactive")
        _kill(world["f"], "null")
        _foreign_line(db_session, world["bom"], world["foreign"])
        db_session.commit()

        response = client.get(f"{API}/bom/{world['bom'].id}", headers=_h(people))
        assert response.status_code == 200, response.text
        by_line = {item["item_number"]: item["component_part"] for item in response.json()["items"]}
        assert (by_line[10]["is_deleted"], by_line[10]["is_active"]) == (False, True)
        assert (by_line[20]["is_deleted"], by_line[20]["is_active"]) == (True, False)
        assert (by_line[30]["is_deleted"], by_line[30]["is_active"]) == (False, False)
        assert (by_line[40]["is_deleted"], by_line[40]["is_active"]) == (False, False)
        assert by_line[90] is None
        assert "ZZ-900" not in response.text

    def test_list_carries_the_flags(self, client, db_session, people, world):
        _kill(world["e"], "inactive")
        db_session.commit()
        response = client.get(f"{API}/bom/", headers=_h(people))
        assert response.status_code == 200, response.text
        (bom,) = [b for b in response.json() if b["id"] == world["bom"].id]
        flags = {item["item_number"]: item["component_part"]["is_active"] for item in bom["items"]}
        assert flags == {10: True, 20: True, 30: False, 40: True}


# --------------------------------------------------------------------------- selection doors


class TestSelectionDoors:
    @pytest.mark.parametrize(
        "how,status,detail",
        [
            ("deleted", 404, "Component part not found"),
            ("inactive", 409, "Component part ZZ-203-TEST-E is inactive. Reactivate the part or choose another one."),
            ("null", 409, "Component part ZZ-203-TEST-E is inactive. Reactivate the part or choose another one."),
        ],
    )
    def test_add_item(self, client, db_session, people, world, how, status, detail):
        draft = _bom(db_session, world["unit"], "1", [world["c"]], active=False)
        _kill(world["e"], how)
        db_session.commit()
        before = db_session.query(BOMItem).filter(BOMItem.bom_id == draft.id).count()

        response = client.post(
            f"{API}/bom/{draft.id}/items",
            headers=_h(people),
            json={"component_part_id": world["e"].id, "item_number": 20, "quantity": 1, "item_type": "buy"},
        )
        assert response.status_code == status, response.text
        assert response.json()["detail"] == detail
        db_session.expire_all()
        assert db_session.query(BOMItem).filter(BOMItem.bom_id == draft.id).count() == before

    @pytest.mark.parametrize(
        "how,status",
        [("deleted", 400), ("inactive", 409), ("null", 409)],
    )
    def test_create_bom_lines(self, client, db_session, people, world, how, status):
        parent = _part(db_session, "ZZ-110-TEST-G", "assembly")
        _kill(world["e"], how)
        db_session.commit()
        response = client.post(
            f"{API}/bom/",
            headers=_h(people),
            json={
                "part_id": parent.id,
                "revision": "A",
                "items": [{"component_part_id": world["e"].id, "item_number": 10, "quantity": 1, "item_type": "buy"}],
            },
        )
        assert response.status_code == status, response.text
        if how == "deleted":
            assert response.json()["detail"] == f"Component part ID {world['e'].id} not found"
        db_session.expire_all()
        assert db_session.query(BOM).filter(BOM.part_id == parent.id).count() == 0

    def test_create_bom_refuses_a_deleted_parent_404(self, client, db_session, people, world):
        parent = _part(db_session, "ZZ-110-TEST-G", "assembly")
        _kill(parent, "deleted")
        db_session.commit()
        response = client.post(f"{API}/bom/", headers=_h(people), json={"part_id": parent.id, "revision": "A"})
        assert response.status_code == 404
        assert response.json()["detail"] == "Part not found"

    def test_create_bom_with_live_lines_still_works(self, client, db_session, people, world):
        parent = _part(db_session, "ZZ-110-TEST-G", "assembly")
        db_session.commit()
        response = client.post(
            f"{API}/bom/",
            headers=_h(people),
            json={
                "part_id": parent.id,
                "revision": "A",
                "items": [{"component_part_id": world["c"].id, "item_number": 10, "quantity": 1, "item_type": "buy"}],
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["items"][0]["component_part"]["is_active"] is True

    def test_update_item_on_a_now_deleted_component_still_works(self, client, db_session, people, world):
        """The line update cannot change the component, so it is not a selection door."""
        draft = _bom(db_session, world["unit"], "1", [world["d"]], active=False)
        _kill(world["d"], "deleted")
        db_session.commit()
        line = db_session.query(BOMItem).filter(BOMItem.bom_id == draft.id).one()
        response = client.put(f"{API}/bom/items/{line.id}", headers=_h(people), json={"quantity": 2})
        assert response.status_code == 200, response.text
        assert response.json()["component_part"]["is_deleted"] is True


# --------------------------------------------------------------------------- importers warn


def _legacy_payload(assembly: str, components, **extra) -> dict:
    return {
        "document_type": "bom",
        "assembly": {"part_number": assembly, "name": "ZZ assembly", "revision": "A"},
        "items": [
            {
                "line_number": (index + 1) * 10,
                "part_number": number,
                "description": f"ZZ {number}",
                "quantity": 1,
                "item_type": "buy",
                "line_type": "component",
            }
            for index, number in enumerate(components)
        ],
        "create_missing_parts": True,
        **extra,
    }


class TestImporterWarnings:
    def test_legacy_commit_warns_per_inactive_component(self, client, db_session, people, world):
        _kill(world["e"], "inactive")
        _kill(world["f"], "null")
        db_session.commit()
        response = client.post(
            f"{API}/bom/import/commit",
            headers=_h(people),
            json=_legacy_payload("ZZ-120-TEST-H", ["ZZ-201-TEST-C", "ZZ-203-TEST-E", "ZZ-204-TEST-F"]),
        )
        assert response.status_code == 201, response.text
        warnings = [w for w in response.json()["warnings"] if "inactive part" in w]
        assert warnings == [
            "Line 20: component ZZ-203-TEST-E is an inactive part; the line was imported, but the BOM cannot be "
            "released until it is replaced or the part is reactivated.",
            "Line 30: component ZZ-204-TEST-F is an inactive part; the line was imported, but the BOM cannot be "
            "released until it is replaced or the part is reactivated.",
        ]
        bom_id = response.json()["bom_id"]
        release = client.post(f"{API}/bom/{bom_id}/release", headers=_h(people))
        assert release.status_code == 409

    def test_legacy_dry_run_warns(self, client, db_session, people, world):
        _kill(world["e"], "inactive")
        db_session.commit()
        response = client.post(
            f"{API}/bom/import/commit",
            headers=_h(people),
            json=_legacy_payload("ZZ-120-TEST-H", ["ZZ-203-TEST-E"], dry_run=True),
        )
        assert response.status_code in (200, 201), response.text
        assert any("ZZ-203-TEST-E is an inactive part" in w for w in response.json()["warnings"])

    def test_legacy_dry_run_and_commit_name_the_same_line(self, client, db_session, people, world):
        """The dry run labels a line as the commit will: its stated number, else previous + 10."""
        _kill(world["e"], "inactive")
        db_session.commit()
        payload = _legacy_payload("ZZ-120-TEST-H", ["ZZ-201-TEST-C", "ZZ-203-TEST-E"])
        for item in payload["items"]:
            item["line_number"] = None  # derived: 10, 20

        def inactive_warnings(response):
            assert response.status_code in (200, 201), response.text
            return [w for w in response.json()["warnings"] if "inactive part" in w]

        dry = inactive_warnings(
            client.post(f"{API}/bom/import/commit", headers=_h(people), json={**payload, "dry_run": True})
        )
        committed = inactive_warnings(client.post(f"{API}/bom/import/commit", headers=_h(people), json=payload))
        assert dry == committed
        assert dry and dry[0].startswith("Line 20: component ZZ-203-TEST-E")

    def test_live_components_add_no_warning(self, client, db_session, people, world):
        response = client.post(
            f"{API}/bom/import/commit",
            headers=_h(people),
            json=_legacy_payload("ZZ-120-TEST-H", ["ZZ-201-TEST-C"]),
        )
        assert response.status_code == 201, response.text
        assert not [w for w in response.json()["warnings"] if "inactive part" in w]


# --------------------------------------------------------------------------- the first BOM is gated by release


class TestFirstBomGatedByRelease:
    """Owner Q3: a part's first BOM is already active as a draft, so release is its only gate."""

    def test_an_active_first_draft_with_a_dead_line_cannot_be_released(self, client, db_session, people, world):
        unit = _part(db_session, "ZZ-130-TEST-J", "assembly")
        first = _bom(db_session, unit, "0", [world["c"], world["d"]], status="draft", active=True)
        _kill(world["d"], "deleted")
        db_session.commit()
        before = _audit_count(db_session)

        response = client.post(f"{API}/bom/{first.id}/release", headers=_h(people))

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == (
            "BOM rev 0 cannot be released: line 20 (ZZ-202-TEST-D) is a deleted part. "
            + bom_revision_service.DEAD_COMPONENT_REMEDY
        )
        db_session.expire_all()
        row = db_session.get(BOM, first.id)
        assert (row.status, row.is_active, row.approved_by) == ("draft", True, None)
        assert _audit_count(db_session) == before

    def test_removing_the_dead_line_lets_it_release(self, client, db_session, people, world):
        unit = _part(db_session, "ZZ-130-TEST-J", "assembly")
        first = _bom(db_session, unit, "0", [world["c"], world["e"]], status="draft", active=True)
        _kill(world["e"], "inactive")
        db_session.commit()
        assert client.post(f"{API}/bom/{first.id}/release", headers=_h(people)).status_code == 409
        dead = db_session.query(BOMItem).filter(BOMItem.bom_id == first.id, BOMItem.item_number == 20).one()
        assert client.delete(f"{API}/bom/items/{dead.id}", headers=_h(people)).status_code == 200
        assert client.post(f"{API}/bom/{first.id}/release", headers=_h(people)).status_code == 200

    def test_reactivating_the_part_lets_it_release(self, client, db_session, people, world):
        unit = _part(db_session, "ZZ-130-TEST-J", "assembly")
        first = _bom(db_session, unit, "0", [world["e"]], status="draft", active=True)
        _kill(world["e"], "inactive")
        db_session.commit()
        assert client.post(f"{API}/bom/{first.id}/release", headers=_h(people)).status_code == 409
        world["e"].is_active = True
        db_session.commit()
        assert client.post(f"{API}/bom/{first.id}/release", headers=_h(people)).status_code == 200


# --------------------------------------------------------------------------- an active BOM: warn, change nothing


class TestActiveBomUntouched:
    """Owner Q4: an active BOM with a dead line shows the flags and nothing on it is refused or changed."""

    def test_reads_flag_it_but_do_not_change_it(self, client, db_session, people, world):
        _kill(world["d"], "deleted")
        db_session.commit()
        snapshot = (world["bom"].status, world["bom"].is_active, world["bom"].approved_by, world["bom"].approved_at)
        before = _audit_count(db_session)

        for path in (f"/bom/{world['bom'].id}", f"/bom/by-part/{world['unit'].id}", "/bom/"):
            assert client.get(f"{API}{path}", headers=_h(people)).status_code == 200, path
        exploded = client.get(f"{API}/bom/{world['bom'].id}/explode", headers=_h(people))
        assert exploded.status_code == 200, exploded.text
        by_line = {item["item_number"]: item["component_part"] for item in exploded.json()["items"]}
        assert (by_line[20]["is_deleted"], by_line[20]["is_active"]) == (True, False)
        assert by_line[10]["is_active"] is True

        db_session.expire_all()
        row = db_session.get(BOM, world["bom"].id)
        assert (row.status, row.is_active, row.approved_by, row.approved_at) == snapshot
        assert _audit_count(db_session) == before

    def test_unrelease_is_not_gated(self, client, db_session, people, world):
        _kill(world["e"], "inactive")
        db_session.commit()
        response = client.post(f"{API}/bom/{world['bom'].id}/unrelease", headers=_h(people))
        assert response.status_code == 200, response.text
        db_session.expire_all()
        assert db_session.get(BOM, world["bom"].id).status == "draft"
        # ...and the re-release is now refused (named in the PR body as a behavior change).
        again = client.post(f"{API}/bom/{world['bom'].id}/release", headers=_h(people))
        assert again.status_code == 409
        assert "line 30 (ZZ-203-TEST-E) is an inactive part" in again.json()["detail"]

    def test_delete_of_a_draft_with_a_dead_line_is_not_gated(self, client, db_session, people, world):
        draft = _bom(db_session, world["unit"], "1", [world["d"]], active=False)
        _kill(world["d"], "deleted")
        db_session.commit()
        response = client.delete(f"{API}/bom/{draft.id}", headers=_h(people))
        assert response.status_code == 200, response.text


# --------------------------------------------------------------------------- backflush gate interplay unchanged


class TestBackflushInterplay:
    def test_armed_part_dead_component_text_wins_over_the_readiness_refusal(self, client, db_session, people, world):
        """A foreign line is also a blocking readiness diagnostic; the 12b refusal runs first and never names it."""
        draft = _bom(db_session, world["unit"], "1", [world["c"]], status="released", active=False)
        _foreign_line(db_session, draft, world["foreign"], item_number=20)
        world["unit"].backflush_components = True
        db_session.commit()
        before = _audit_count(db_session)

        response = client.post(f"{API}/bom/{draft.id}/activate", headers=_h(people))

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == (
            "BOM rev 1 cannot become the active BOM of part ZZ-100-TEST-A: line 20 names a part that is not in "
            "this company. " + bom_revision_service.DEAD_COMPONENT_REMEDY
        )
        assert "ZZ-900" not in response.text
        db_session.expire_all()
        assert db_session.get(BOM, world["bom"].id).is_active is True
        assert db_session.get(BOM, draft.id).is_active is False
        assert _audit_count(db_session) == before

    def test_armed_part_with_live_lines_still_activates(self, client, db_session, people, world):
        draft = _bom(db_session, world["unit"], "1", [world["c"]], status="released", active=False)
        world["unit"].backflush_components = True
        db_session.commit()
        response = client.post(f"{API}/bom/{draft.id}/activate", headers=_h(people))
        assert response.status_code == 200, response.text
        assert response.json()["backflush_armed_parts"] == ["ZZ-100-TEST-A"]

    def test_readiness_is_not_changed_by_an_inactive_component(self, client, db_session, people, world):
        """12b adds no readiness diagnostic: the readiness answer is the same with the component live or retired."""

        def codes():
            response = client.get(f"{API}/parts/{world['unit'].id}/backflush-readiness", headers=_h(people))
            assert response.status_code == 200, response.text
            body = response.json()
            return (
                body["eligible"],
                sorted(d["code"] for d in body["blockers"]),
                sorted(d["code"] for d in body["advisories"]),
            )

        live = codes()
        _kill(world["e"], "inactive")
        db_session.commit()
        before = _audit_count(db_session)
        assert codes() == live
        assert _audit_count(db_session) == before


# --------------------------------------------------------------------------- tenant scope through the HTTP doors


class TestTenantScope:
    def test_another_company_cannot_release_or_activate_this_bom(self, client, db_session, people, world):
        draft = _bom(db_session, world["unit"], "1", [world["c"]], active=False)
        db_session.commit()
        for verb in ("release", "activate"):
            response = client.post(f"{API}/bom/{draft.id}/{verb}", headers=_h(people, "other_admin"))
            assert response.status_code == 404, (verb, response.text)
            assert "ZZ-" not in response.text

    def test_a_foreign_component_is_that_door_s_own_not_found(self, client, db_session, people, world):
        """Company 2 naming company 1's part: the item add 404s and POST /bom/ 400s, never a 409 naming it."""
        other_unit = _part(db_session, "ZZ-100-TEST-A", "assembly", company_id=2)
        other_bom = _bom(db_session, other_unit, "0", [world["foreign"]], company_id=2)
        _kill(world["c"], "inactive")  # an inactive company-1 part must still read as not found, not 409
        db_session.commit()

        added = client.post(
            f"{API}/bom/{other_bom.id}/items",
            headers=_h(people, "other_admin"),
            json={"component_part_id": world["c"].id, "item_number": 20, "quantity": 1, "item_type": "buy"},
        )
        assert added.status_code == 404 and added.json()["detail"] == "Component part not found"

        parent = _part(db_session, "ZZ-140-TEST-K", "assembly", company_id=2)
        db_session.commit()
        created = client.post(
            f"{API}/bom/",
            headers=_h(people, "other_admin"),
            json={
                "part_id": parent.id,
                "revision": "A",
                "items": [{"component_part_id": world["c"].id, "item_number": 10, "quantity": 1, "item_type": "buy"}],
            },
        )
        assert created.status_code == 400
        assert created.json()["detail"] == f"Component part ID {world['c'].id} not found"
        assert "ZZ-201" not in added.text + created.text

    def test_post_bom_with_another_company_s_parent_is_404(self, client, db_session, people, world):
        response = client.post(
            f"{API}/bom/", headers=_h(people, "other_admin"), json={"part_id": world["unit"].id, "revision": "A"}
        )
        assert response.status_code == 404 and response.json()["detail"] == "Part not found"


# --------------------------------------------------------------------------- Unit Setup and alias importer warnings

UNIT_DRAWING = "ZZ-150-TEST-L"


def _unit_setup_payload(items, **flags) -> dict:
    payload = {
        "document_type": "bom",
        "assembly": {
            "part_number": "ZZ-150-TEST-UNIT",
            "name": "ZZ TEST UNIT",
            "revision": "0",
            "drawing_number": UNIT_DRAWING,
        },
        "items": items,
        "number_components_from_drawing": True,
    }
    payload.update(flags)
    return payload


class TestUnitSetupAndAliasWarnings:
    def _inactive_component(self, db_session):
        part = _part(db_session, f"{UNIT_DRAWING}-2", "manufactured")
        _kill(part, "inactive")
        db_session.commit()
        return part

    def _items(self):
        return [
            {"find_number": "2", "name": "ZZ PLATE", "description": "ZZ PL", "quantity": 1},
            {"find_number": "3", "name": "ZZ GUSSET", "description": "ZZ PL", "quantity": 1},
        ]

    def test_dry_run_warns_once(self, client, db_session, people, world):
        self._inactive_component(db_session)
        response = client.post(
            f"{API}/bom/import/commit", headers=_h(people), json=_unit_setup_payload(self._items(), dry_run=True)
        )
        assert response.status_code == 200, response.text
        warnings = [w for w in response.json()["warnings"] if "inactive part" in w]
        assert len(warnings) == 1 and f"component {UNIT_DRAWING}-2 is an inactive part" in warnings[0]

    def test_commit_warns_once_and_release_refuses(self, client, db_session, people, world):
        self._inactive_component(db_session)
        response = client.post(f"{API}/bom/import/commit", headers=_h(people), json=_unit_setup_payload(self._items()))
        assert response.status_code == 201, response.text
        warnings = [w for w in response.json()["warnings"] if "inactive part" in w]
        assert len(warnings) == 1 and f"component {UNIT_DRAWING}-2 is an inactive part" in warnings[0]
        release = client.post(f"{API}/bom/{response.json()['bom_id']}/release", headers=_h(people))
        assert release.status_code == 409
        assert f"({UNIT_DRAWING}-2) is an inactive part" in release.json()["detail"]

    def test_a_retired_alias_bound_to_an_inactive_part_warns(self, client, db_session, people, world):
        from app.models.part_number_alias import PartNumberAlias, normalize_alias_key

        _kill(world["e"], "inactive")
        db_session.add(
            PartNumberAlias(
                company_id=1,
                part_id=world["e"].id,
                alias_number="ZZ-OLD-TEST-E",
                alias_number_key=normalize_alias_key("ZZ-OLD-TEST-E"),
                reason="fictitious renumber",
            )
        )
        db_session.commit()
        response = client.post(
            f"{API}/bom/import/commit",
            headers=_h(people),
            json=_legacy_payload("ZZ-120-TEST-H", ["ZZ-OLD-TEST-E"]),
        )
        assert response.status_code == 201, response.text
        assert [w for w in response.json()["warnings"] if "inactive part" in w] == [
            "Line 10: component ZZ-203-TEST-E is an inactive part; the line was imported, but the BOM cannot be "
            "released until it is replaced or the part is reactivated."
        ]
