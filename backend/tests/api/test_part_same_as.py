"""Unit change log PR 10a: same-as groups (migration 145).

``POST /parts/{id}/same-as`` / ``.../same-as/unlink`` (a person's assertion, with a reason),
``GET /parts/{id}/same-as`` and ``.../same-as/candidates`` (pure reads, hints only), the
``include_same_as`` / ``include_component`` reads on the change log and nests, and the hard-delete
refusal.

Fictitious data only: units TU-1000-A / TU-2000-B / TU-3000-C (drawings ZZ-100-TEST-A ...), item
parts TU-1000-A-29-2, TU-2000-B-31-2, TU-3000-C-29-2, a same-unit sibling TU-1000-A-30-2, shared
hardware ZZ-HW-1, and a second company for isolation.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Dict

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_PART_SAME_AS
from app.core.security import create_access_token
from app.main import app
from app.mcp.catalog import EXCLUDED_OPERATIONS, PART_SAME_AS_OPERATIONS
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.customer import Customer
from app.models.laser_nest_part import LaserNestPart, LaserNestPartRecord
from app.models.part import Part
from app.models.part_change import PartChangeEntry
from app.models.part_same_as import PartSameAsGroup, PartSameAsMember
from app.models.user import User, UserRole
from app.services import part_same_as_service
from app.services.audit_service import AuditService, AuditWriteError
from app.services.part_change_service import BADGE_ONLY_DETAIL, INSUFFICIENT
from tests.api.kiosk_test_helpers import (
    bearer,
    ensure_company,
    kiosk_token_for,
    make_kiosk_station,
    make_user,
    mint_badge_token,
    user_headers,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"
SAME_AS_RESOURCES = ("part_same_as_group", "part_same_as_member")


# --------------------------------------------------------------------------- fixtures


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    ensure_company(db_session, 1)
    ensure_company(db_session, 2)
    users = {
        "admin": make_user(db_session, role=UserRole.ADMIN),
        "manager": make_user(db_session, role=UserRole.MANAGER),
        "supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "operator": make_user(db_session, role=UserRole.OPERATOR),
        "viewer": make_user(db_session, role=UserRole.VIEWER),
        "granted_operator": make_user(db_session, role=UserRole.OPERATOR),
        "other_admin": make_user(db_session, role=UserRole.ADMIN, company_id=2),
    }
    users["granted_operator"].engineering_authorized = True
    users["granted_operator"].engineering_authorized_at = datetime.utcnow()
    users["granted_operator"].engineering_authorized_by = users["admin"].id
    db_session.commit()
    return users


def _h(people, key: str) -> dict:
    return user_headers(people[key])


def _part(db: Session, number: str, part_type: str = "manufactured", *, company_id: int = 1, **fields) -> Part:
    part = Part(
        part_number=number,
        name=fields.pop("name", "ZZ BRACKET"),
        part_type=part_type,
        unit_of_measure="each",
        revision=fields.pop("revision", "A"),
        is_active=True,
        company_id=company_id,
        **fields,
    )
    db.add(part)
    db.flush()
    return part


def _bom(db: Session, unit: Part, lines, *, company_id: int = 1) -> BOM:
    bom = BOM(part_id=unit.id, revision="A", status="released", is_active=True, company_id=company_id)
    db.add(bom)
    db.flush()
    for n, (component, find, splice) in enumerate(lines, start=1):
        db.add(
            BOMItem(
                bom_id=bom.id,
                component_part_id=component.id,
                item_number=n * 10,
                quantity=1.0,
                item_type="make",
                line_type="component",
                find_number=find,
                splice_group=splice,
                company_id=company_id,
            )
        )
    db.flush()
    return bom


@pytest.fixture
def shop(db_session: Session, people) -> Dict[str, Part]:
    customer = Customer(name="ZZ Test Customer", company_id=1)
    other_customer = Customer(name="ZZ Other Customer", company_id=1)
    db_session.add_all([customer, other_customer])
    db_session.flush()
    unit_a = _part(db_session, "TU-1000-A", "assembly", drawing_number="ZZ-100-TEST-A")
    unit_b = _part(db_session, "TU-2000-B", "assembly", drawing_number="ZZ-200-TEST-B")
    unit_c = _part(db_session, "TU-3000-C", "assembly", drawing_number="ZZ-300-TEST-C")
    a29 = _part(db_session, "TU-1000-A-29-2", customer_id=customer.id)
    b31 = _part(db_session, "TU-2000-B-31-2", customer_id=customer.id)
    c29 = _part(db_session, "TU-3000-C-29-2", name="ZZ SHIELD")
    a30 = _part(db_session, "TU-1000-A-30-2")
    hardware = _part(db_session, "ZZ-HW-1", "hardware")
    foreign = _part(db_session, "TU-2000-B-77-1", customer_id=other_customer.id)
    _bom(db_session, unit_a, [(a29, "29", None), (a30, "30", None), (hardware, "40", None)])
    _bom(db_session, unit_b, [(b31, "31", "S1"), (hardware, "40", None), (foreign, "77", None)])
    _bom(db_session, unit_c, [(c29, "29", None)])
    outsider = _part(db_session, "TU-9000-Z-29-2", company_id=2)
    db_session.commit()
    return {
        "unit_a": unit_a,
        "unit_b": unit_b,
        "unit_c": unit_c,
        "a29": a29,
        "b31": b31,
        "c29": c29,
        "a30": a30,
        "hardware": hardware,
        "foreign": foreign,
        "outsider": outsider,
    }


def _link(client, headers, part_id: int, other_id: int, **body):
    payload = {"other_part_id": other_id, "reason": "Same DXF, rev 2 drawing", **body}
    return client.post(f"{API}/parts/{part_id}/same-as", headers=headers, json=payload)


def _unlink(client, headers, part_id: int, version: int, reason: str = "Not the same item after all"):
    return client.post(
        f"{API}/parts/{part_id}/same-as/unlink", headers=headers, json={"reason": reason, "expected_version": version}
    )


def _snapshot(db: Session):
    db.expire_all()
    return {
        "groups": sorted((g.id, g.version) for g in db.query(PartSameAsGroup).all()),
        "members": sorted((m.group_id, m.part_id) for m in db.query(PartSameAsMember).all()),
        "audit": db.query(AuditLog).count(),
    }


def _audit_rows(db: Session):
    db.expire_all()
    return [
        (row.resource_type, row.action, (row.extra_data or {}).get("part_number"))
        for row in db.query(AuditLog).filter(AuditLog.resource_type.in_(SAME_AS_RESOURCES)).order_by(AuditLog.id)
    ]


def _api_token(client, people, holder: User, **extra) -> dict:
    response = client.post(
        f"{API}/api-tokens/", json={"user_id": holder.id, "label": "zz-bot", **extra}, headers=_h(people, "admin")
    )
    assert response.status_code == 201, response.text
    return bearer(response.json()["token"])


# --------------------------------------------------------------------------- link / unlink


class TestLink:
    def test_two_ungrouped_parts_make_a_group_with_one_audit_row_each(self, client, db_session, people, shop):
        response = _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id)
        assert response.status_code == 200, response.text
        group = response.json()["group"]
        assert group["version"] == 1
        assert [m["part_number"] for m in group["members"]] == ["TU-1000-A-29-2", "TU-2000-B-31-2"]
        assert {m["reason"] for m in group["members"]} == {"Same DXF, rev 2 drawing"}
        assert [u["part_number"] for u in group["members"][0]["units"]] == ["TU-1000-A"]

        db_session.rollback()  # flushed-but-uncommitted rows would vanish here
        assert _audit_rows(db_session) == [
            ("part_same_as_group", "CREATE", None),
            ("part_same_as_member", "CREATE", "TU-1000-A-29-2"),
            ("part_same_as_member", "CREATE", "TU-2000-B-31-2"),
        ]
        member_row = db_session.query(AuditLog).filter(AuditLog.resource_type == "part_same_as_member").first()
        assert member_row.extra_data["reason"] == "Same DXF, rev 2 drawing"
        assert member_row.extra_data["group_id"] == group["id"]
        assert member_row.user_id == people["admin"].id

    def test_a_third_part_joins_the_group_and_bumps_its_version(self, client, db_session, people, shop):
        first = _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id).json()["group"]
        # From the ungrouped side, with the candidate's group version.
        response = _link(client, _h(people, "manager"), shop["c29"].id, shop["b31"].id, expected_group_version=1)
        assert response.status_code == 200, response.text
        group = response.json()["group"]
        assert group["id"] == first["id"] and group["version"] == 2
        assert len(group["members"]) == 3
        assert _audit_rows(db_session)[-1] == ("part_same_as_member", "CREATE", "TU-3000-C-29-2")
        assert db_session.query(PartSameAsGroup).count() == 1

    def test_transitivity_a_b_then_b_c_puts_c_in_as_group(self, client, db_session, people, shop):
        assert _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id).status_code == 200
        response = _link(client, _h(people, "admin"), shop["b31"].id, shop["c29"].id, expected_group_version=1)
        assert response.status_code == 200, response.text
        members = part_same_as_service.member_part_ids(db_session, 1, shop["a29"].id)
        assert members == sorted([shop["a29"].id, shop["b31"].id, shop["c29"].id])
        assert part_same_as_service.member_part_ids(db_session, 1, shop["a30"].id) == [shop["a30"].id]

    def test_a_stale_expected_group_version_is_409(self, client, db_session, people, shop):
        _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id)
        before = _snapshot(db_session)
        response = _link(client, _h(people, "admin"), shop["c29"].id, shop["a29"].id, expected_group_version=7)
        assert response.status_code == 409
        assert response.json()["detail"] == part_same_as_service.STALE_DETAIL
        assert _snapshot(db_session) == before

    def test_already_in_one_group_is_409(self, client, db_session, people, shop):
        _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id)
        before = _snapshot(db_session)
        response = _link(client, _h(people, "admin"), shop["b31"].id, shop["a29"].id)
        assert response.status_code == 409 and "already in the same same-as group" in response.json()["detail"]
        assert _snapshot(db_session) == before

    def test_two_different_groups_is_409_naming_both_and_writes_nothing(self, client, db_session, people, shop):
        g1 = _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id).json()["group"]["id"]
        extra = _part(db_session, "TU-4000-D-29-2")
        unit_d = _part(db_session, "TU-4000-D", "assembly")
        _bom(db_session, unit_d, [(extra, "29", None)])
        db_session.commit()
        g2 = _link(client, _h(people, "admin"), shop["c29"].id, extra.id).json()["group"]["id"]
        before = _snapshot(db_session)
        response = _link(client, _h(people, "admin"), shop["a29"].id, shop["c29"].id)
        assert response.status_code == 409
        assert f"#{g1}" in response.json()["detail"] and f"#{g2}" in response.json()["detail"]
        assert _snapshot(db_session) == before


class TestGroupWideRules:
    """The customer and common-parent rules hold against EVERY member of the group being joined."""

    def test_joining_without_the_group_version_is_422_and_writes_nothing(self, client, db_session, people, shop):
        _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id)
        before = _snapshot(db_session)
        for part_id, other_id in ((shop["c29"].id, shop["b31"].id), (shop["b31"].id, shop["c29"].id)):
            response = _link(client, _h(people, "admin"), part_id, other_id)
            assert response.status_code == 422, response.text
            assert response.json()["detail"] == part_same_as_service.GROUP_VERSION_REQUIRED_DETAIL
        assert _snapshot(db_session) == before

    def test_a_part_on_a_members_unit_cannot_join_through_another_member(self, client, db_session, people, shop):
        """A (unit A) ~ B (unit B); a30 also sits on unit A, so a30 ~ B would make a29 ~ a30: refused."""
        _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id)
        before = _snapshot(db_session)
        for part_id, other_id in ((shop["a30"].id, shop["b31"].id), (shop["b31"].id, shop["a30"].id)):
            response = _link(client, _h(people, "admin"), part_id, other_id, expected_group_version=1)
            assert response.status_code == 409, response.text
            detail = response.json()["detail"]
            assert "TU-1000-A-29-2" in detail and "TU-1000-A-30-2" in detail and "TU-1000-A" in detail
            assert "already in the same-as group" in detail
        assert _snapshot(db_session) == before

    def test_mixed_customers_through_a_customerless_member_are_409(self, client, db_session, people, shop):
        """a29 (customer 1) ~ c29 (no customer); foreign (customer 2) ~ c29 would mix customers: refused."""
        _link(client, _h(people, "admin"), shop["a29"].id, shop["c29"].id)
        before = _snapshot(db_session)
        response = _link(client, _h(people, "admin"), shop["foreign"].id, shop["c29"].id, expected_group_version=1)
        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert "different customers" in detail and "TU-1000-A-29-2" in detail and "TU-2000-B-77-1" in detail
        assert _snapshot(db_session) == before

    def test_a_deleted_member_still_defines_the_group(self, client, db_session, people, shop):
        _link(client, _h(people, "admin"), shop["a29"].id, shop["c29"].id)
        shop["a29"].soft_delete(people["admin"].id)
        db_session.commit()
        response = _link(client, _h(people, "admin"), shop["foreign"].id, shop["c29"].id, expected_group_version=1)
        assert response.status_code == 409 and "different customers" in response.json()["detail"]

    def test_candidates_apply_the_same_group_wide_rules(self, client, db_session, people, shop):
        # Ungrouped asked part, grouped candidate: a30 shares unit A with member a29, so B is not offered.
        _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id)
        a30_name = client.get(f"{API}/parts/{shop['a30'].id}/same-as/candidates", headers=_h(people, "viewer")).json()
        assert all(item["part_id"] != shop["b31"].id for item in a30_name["items"])
        # Grouped asked part (b31's group holds a29), ungrouped candidate a30 (same name as b31, so a
        # hint, but on member a29's unit): not offered either.
        from_group = client.get(f"{API}/parts/{shop['b31'].id}/same-as/candidates", headers=_h(people, "viewer")).json()
        assert all(item["part_id"] != shop["a30"].id for item in from_group["items"])

    def test_candidates_leave_out_a_group_with_another_customer(self, client, db_session, people, shop):
        # a29 (customer 1) ~ c29 (none). foreign (customer 2) shares c29's name: c29 is not offered to it.
        _link(client, _h(people, "admin"), shop["a29"].id, shop["c29"].id)
        shop["foreign"].name = "ZZ SHIELD"
        db_session.commit()
        body = client.get(f"{API}/parts/{shop['foreign'].id}/same-as/candidates", headers=_h(people, "viewer")).json()
        assert all(item["part_id"] != shop["c29"].id for item in body["items"])


class TestRefusals:
    def _refused(self, client, db_session, people, part_id, other_id, status, fragment=None):
        before = _snapshot(db_session)
        response = _link(client, _h(people, "admin"), part_id, other_id)
        assert response.status_code == status, response.text
        if fragment:
            assert fragment in response.json()["detail"]
        assert _snapshot(db_session) == before

    def test_a_deleted_part_is_404(self, client, db_session, people, shop):
        shop["b31"].soft_delete(people["admin"].id)
        db_session.commit()
        self._refused(client, db_session, people, shop["a29"].id, shop["b31"].id, 404)

    def test_another_companys_part_is_404(self, client, db_session, people, shop):
        self._refused(client, db_session, people, shop["a29"].id, shop["outsider"].id, 404)
        self._refused(client, db_session, people, shop["outsider"].id, shop["a29"].id, 404)

    def test_an_inactive_part_is_409(self, client, db_session, people, shop):
        shop["b31"].is_active = False
        db_session.commit()
        self._refused(client, db_session, people, shop["a29"].id, shop["b31"].id, 409, "inactive")

    def test_the_same_part_twice_is_422(self, client, db_session, people, shop):
        self._refused(client, db_session, people, shop["a29"].id, shop["a29"].id, 422)

    def test_a_blank_reason_is_422(self, client, db_session, people, shop):
        before = _snapshot(db_session)
        for reason in ("", "   "):
            response = _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id, reason=reason)
            assert response.status_code == 422
        assert _snapshot(db_session) == before

    def test_mixed_customers_are_409(self, client, db_session, people, shop):
        self._refused(client, db_session, people, shop["a29"].id, shop["foreign"].id, 409, "different customers")

    def test_a_customer_part_may_join_a_customerless_part(self, client, db_session, people, shop):
        assert _link(client, _h(people, "admin"), shop["a29"].id, shop["c29"].id).status_code == 200

    def test_two_items_of_one_unit_are_409(self, client, db_session, people, shop):
        self._refused(client, db_session, people, shop["a29"].id, shop["a30"].id, 409, "TU-1000-A")

    @pytest.mark.parametrize("key", ["hardware", "unit_b"])
    def test_shared_hardware_and_assemblies_are_409(self, client, db_session, people, shop, key):
        self._refused(client, db_session, people, shop["c29"].id, shop[key].id, 409, "Only manufactured parts")


class TestUnlink:
    def test_unlink_deletes_the_member_and_leaves_an_audit_row(self, client, db_session, people, shop):
        _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id)
        _link(client, _h(people, "admin"), shop["c29"].id, shop["a29"].id, expected_group_version=1)
        response = _unlink(client, _h(people, "admin"), shop["c29"].id, 2)
        assert response.status_code == 200, response.text
        assert response.json()["group"] is None  # the asked part is no longer grouped
        db_session.expire_all()
        assert db_session.query(PartSameAsMember).count() == 2
        assert db_session.query(PartSameAsGroup).one().version == 3
        last = db_session.query(AuditLog).filter(AuditLog.resource_type == "part_same_as_member").all()[-1]
        assert (last.action, last.extra_data["part_number"], last.extra_data["reason"]) == (
            "DELETE",
            "TU-3000-C-29-2",
            "Not the same item after all",
        )

    def test_unlinking_down_to_one_member_dissolves_the_group(self, client, db_session, people, shop):
        group_id = _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id).json()["group"]["id"]
        assert _unlink(client, _h(people, "admin"), shop["a29"].id, 1).status_code == 200
        db_session.expire_all()
        assert db_session.query(PartSameAsMember).count() == 0
        assert db_session.query(PartSameAsGroup).count() == 0
        rows = _audit_rows(db_session)[-3:]
        assert rows == [
            ("part_same_as_member", "DELETE", "TU-1000-A-29-2"),
            ("part_same_as_member", "DELETE", "TU-2000-B-31-2"),
            ("part_same_as_group", "DELETE", None),
        ]
        group_row = db_session.query(AuditLog).filter(AuditLog.resource_type == "part_same_as_group").all()[-1]
        assert group_row.resource_id == group_id

    def test_a_stale_expected_version_is_409(self, client, db_session, people, shop):
        _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id)
        before = _snapshot(db_session)
        response = _unlink(client, _h(people, "admin"), shop["a29"].id, 5)
        assert response.status_code == 409 and response.json()["detail"] == part_same_as_service.STALE_DETAIL
        assert _snapshot(db_session) == before

    def test_a_part_in_no_group_is_409(self, client, db_session, people, shop):
        response = _unlink(client, _h(people, "admin"), shop["a29"].id, 1)
        assert response.status_code == 409 and "not in a same-as group" in response.json()["detail"]

    def test_a_soft_deleted_member_can_be_unlinked(self, client, db_session, people, shop):
        _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id)
        shop["b31"].soft_delete(people["admin"].id)
        db_session.commit()
        read = client.get(f"{API}/parts/{shop['a29'].id}/same-as", headers=_h(people, "viewer")).json()
        flags = {m["part_number"]: m["is_deleted"] for m in read["group"]["members"]}
        assert flags == {"TU-1000-A-29-2": False, "TU-2000-B-31-2": True}  # still in its group, flagged
        assert _unlink(client, _h(people, "admin"), shop["b31"].id, 1).status_code == 200
        db_session.expire_all()
        assert db_session.query(PartSameAsGroup).count() == 0

    def test_another_companys_part_is_404(self, client, db_session, people, shop):
        response = _unlink(client, _h(people, "other_admin"), shop["a29"].id, 1)
        assert response.status_code == 404


# --------------------------------------------------------------------------- gates


class TestGates:
    @pytest.mark.parametrize("who", ["admin", "manager", "granted_operator"])
    def test_admin_manager_and_the_grant_may_link_and_unlink(self, client, db_session, people, shop, who):
        assert _link(client, _h(people, who), shop["a29"].id, shop["b31"].id).status_code == 200
        assert _unlink(client, _h(people, who), shop["a29"].id, 1).status_code == 200

    @pytest.mark.parametrize("who", ["supervisor", "operator", "viewer"])
    def test_other_roles_without_the_grant_are_403(self, client, db_session, people, shop, who):
        before = _snapshot(db_session)
        response = _link(client, _h(people, who), shop["a29"].id, shop["b31"].id)
        assert response.status_code == 403 and response.json()["detail"] == INSUFFICIENT
        assert _snapshot(db_session) == before

    def test_a_full_api_token_is_403_with_its_own_text(self, client, db_session, people, shop):
        token = _api_token(client, people, people["manager"])
        before = _snapshot(db_session)
        for response in (
            _link(client, token, shop["a29"].id, shop["b31"].id),
            _unlink(client, token, shop["a29"].id, 1),
        ):
            assert response.status_code == 403
            assert response.json()["detail"] == API_TOKEN_PART_SAME_AS
        assert _snapshot(db_session) == before

    @pytest.mark.parametrize("ai_external", [False, True])
    def test_read_only_and_ai_external_tokens_are_403(self, client, db_session, people, shop, ai_external):
        token = _api_token(client, people, people["admin"], scope="read_only", ai_external=ai_external)
        before = _snapshot(db_session)
        assert _link(client, token, shop["a29"].id, shop["b31"].id).status_code == 403
        assert _snapshot(db_session) == before

    def test_station_and_crew_badge_tokens_are_refused(self, client, db_session, people, shop):
        station = make_kiosk_station(db_session)
        station_token = kiosk_token_for(station)
        badge = mint_badge_token(client, station_token, people["admin"].employee_id)
        assert badge.status_code in (200, 201), badge.text
        before = _snapshot(db_session)
        assert _link(client, bearer(station_token), shop["a29"].id, shop["b31"].id).status_code == 401
        assert _link(client, bearer(badge.json()["access_token"]), shop["a29"].id, shop["b31"].id).status_code == 403
        assert _snapshot(db_session) == before

    def test_an_admins_badge_only_session_is_403(self, client, db_session, people, shop):
        admin = people["admin"]
        headers = bearer(create_access_token(subject=admin.id, company_id=admin.company_id, auth_methods=["badge"]))
        before = _snapshot(db_session)
        response = _link(client, headers, shop["a29"].id, shop["b31"].id)
        assert response.status_code == 403 and response.json()["detail"] == BADGE_ONLY_DETAIL
        assert _snapshot(db_session) == before

    def test_the_gate_runs_before_any_read(self, db_session, monkeypatch):
        def must_not_read(*args, **kwargs):  # pragma: no cover - reached only on a regression
            raise AssertionError("read before the gate")

        monkeypatch.setattr(part_same_as_service, "_lock_part", must_not_read)

        class Token:
            id = 1
            _api_token_id = 9

        for verb in (
            lambda: part_same_as_service.link(db_session, 1, 2, "x", Token(), company_id=1, audit=None),  # type: ignore
            lambda: part_same_as_service.unlink(db_session, 1, "x", 1, Token(), company_id=1, audit=None),  # type: ignore
        ):
            with pytest.raises(HTTPException) as refused:
                verb()
            assert (refused.value.status_code, refused.value.detail) == (403, API_TOKEN_PART_SAME_AS)


# --------------------------------------------------------------------------- audit, races


class TestAuditAndRaces:
    def test_a_failed_audit_is_503_and_saves_nothing(self, client, db_session, people, shop, monkeypatch):
        before = _snapshot(db_session)

        def refuse(self, *args, **kwargs):
            raise AuditWriteError("audit store down")

        monkeypatch.setattr(AuditService, "log_required", refuse)
        response = _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id)
        assert response.status_code == 503
        assert response.json()["detail"] == part_same_as_service.REQUIRED_AUDIT_DETAIL
        assert _snapshot(db_session) == before

    def test_a_racing_link_hits_the_unique_key_and_leaves_no_orphan_group(
        self, client, db_session, people, shop, monkeypatch
    ):
        """SQLite ignores the row locks: the membership probe misses a row a racing link just wrote."""
        _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id)
        before = _snapshot(db_session)
        monkeypatch.setattr(part_same_as_service, "_membership", lambda *args, **kwargs: None)
        response = _link(client, _h(people, "admin"), shop["b31"].id, shop["c29"].id)
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == part_same_as_service.CONFLICT_DETAIL
        assert _snapshot(db_session) == before

    def test_an_integrity_error_is_409(self, client, db_session, people, shop, monkeypatch):
        def collide(*args, **kwargs):
            raise IntegrityError("INSERT", {}, Exception("uq_part_same_as_members_company_part"))

        monkeypatch.setattr(part_same_as_service, "link", collide)
        assert _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id).status_code == 409


# --------------------------------------------------------------------------- reads


class TestGroupRead:
    def test_an_ungrouped_part_reads_null_and_another_company_is_404(self, client, db_session, people, shop):
        read = client.get(f"{API}/parts/{shop['a29'].id}/same-as", headers=_h(people, "viewer"))
        assert read.status_code == 200 and read.json() == {"part_id": shop["a29"].id, "group": None}
        assert client.get(f"{API}/parts/{shop['a29'].id}/same-as", headers=_h(people, "other_admin")).status_code == 404

    def test_a_renumber_keeps_the_link(self, client, db_session, people, shop):
        _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id)
        shop["b31"].part_number = "TU-2000-B-31-3"
        db_session.commit()
        read = client.get(f"{API}/parts/{shop['a29'].id}/same-as", headers=_h(people, "viewer")).json()
        assert "TU-2000-B-31-3" in [m["part_number"] for m in read["group"]["members"]]


class TestCandidates:
    def test_hints_only_in_part_number_order_and_a_pure_read(self, client, db_session, people, shop):
        before = _snapshot(db_session)
        response = client.get(f"{API}/parts/{shop['a29'].id}/same-as/candidates", headers=_h(people, "viewer"))
        assert response.status_code == 200, response.text
        body = response.json()
        numbers = [item["part_number"] for item in body["items"]]
        # c29 shares find 29; b31 shares the name and the customer. Never: a30 (same unit), the
        # hardware, the other customer's part, another company's part.
        assert numbers == ["TU-2000-B-31-2", "TU-3000-C-29-2"]
        by_number = {item["part_number"]: item for item in body["items"]}
        assert by_number["TU-2000-B-31-2"]["signals"] == ["customer", "name"]
        assert by_number["TU-3000-C-29-2"]["signals"] == ["find_number"]
        assert by_number["TU-3000-C-29-2"]["matching_find_numbers"] == ["29"]
        assert (body["total"], body["truncated"], body["blocked_reason"]) == (2, False, None)
        assert _snapshot(db_session) == before

    def test_the_cap_says_it_cut_the_list(self, client, db_session, people, shop):
        body = client.get(
            f"{API}/parts/{shop['a29'].id}/same-as/candidates?limit=1", headers=_h(people, "viewer")
        ).json()
        assert (len(body["items"]), body["total"], body["truncated"]) == (1, 2, True)
        assert body["items"][0]["part_number"] == "TU-2000-B-31-2"

    def test_deleted_and_inactive_parts_are_never_listed(self, client, db_session, people, shop):
        shop["b31"].is_active = False
        shop["c29"].soft_delete(people["admin"].id)
        db_session.commit()
        body = client.get(f"{API}/parts/{shop['a29'].id}/same-as/candidates", headers=_h(people, "viewer")).json()
        assert body["items"] == []

    def test_group_members_and_other_groups_are_left_out_once_grouped(self, client, db_session, people, shop):
        _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id)
        body = client.get(f"{API}/parts/{shop['a29'].id}/same-as/candidates", headers=_h(people, "viewer")).json()
        assert [item["part_number"] for item in body["items"]] == ["TU-3000-C-29-2"]
        # From the ungrouped side, a grouped candidate carries its group and version.
        other = client.get(f"{API}/parts/{shop['c29'].id}/same-as/candidates", headers=_h(people, "viewer")).json()
        [item] = [i for i in other["items"] if i["part_number"] == "TU-1000-A-29-2"]
        assert item["same_as_group_id"] is not None and item["same_as_group_version"] == 1

    def test_a_part_that_cannot_be_linked_says_why(self, client, db_session, people, shop):
        body = client.get(f"{API}/parts/{shop['hardware'].id}/same-as/candidates", headers=_h(people, "viewer")).json()
        assert body["items"] == [] and "Only manufactured parts" in body["blocked_reason"]


# --------------------------------------------------------------------------- combined change log


def _entry(db: Session, part: Part, author: User, **fields) -> PartChangeEntry:
    entry = PartChangeEntry(
        company_id=part.company_id,
        part_id=part.id,
        part_revision=fields.pop("part_revision", "A"),
        kind="engineering_change",
        status=fields.pop("status", "recorded"),
        description=fields.pop("description", f"ZZ change on {part.part_number}"),
        scope="all_units",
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


def _group(db: Session, admin: User, *parts: Part) -> PartSameAsGroup:
    group = PartSameAsGroup(company_id=1, created_by=admin.id)
    db.add(group)
    db.flush()
    for part in parts:
        db.add(PartSameAsMember(company_id=1, group_id=group.id, part_id=part.id, added_by=admin.id, reason="ZZ"))
    db.commit()
    return group


class TestCombinedChangeLog:
    def test_default_read_is_unchanged_with_null_member_keys(self, client, db_session, people, shop):
        admin = people["admin"]
        own = _entry(db_session, shop["a29"], admin)
        _entry(db_session, shop["unit_a"], admin, component_part_id=shop["a29"].id, find_number="29")
        _group(db_session, admin, shop["a29"], shop["b31"])
        _entry(db_session, shop["b31"], admin)
        body = client.get(f"{API}/parts/{shop['a29'].id}/change-log", headers=_h(people, "viewer")).json()
        assert [item["id"] for item in body["items"]] == [own.id]
        assert (body["items"][0]["member_part_id"], body["items"][0]["member_part_number"]) == (None, None)

    def test_include_component_adds_the_unit_rows_and_reads_component_revision(self, client, db_session, people, shop):
        admin = people["admin"]
        own = _entry(db_session, shop["a29"], admin, part_revision="B")
        on_unit = _entry(
            db_session,
            shop["unit_a"],
            admin,
            part_revision="B",
            component_part_id=shop["a29"].id,
            component_revision="A",
            find_number="29",
        )
        url = f"{API}/parts/{shop['a29'].id}/change-log?include_component=true"
        body = client.get(url, headers=_h(people, "viewer")).json()
        assert sorted(item["id"] for item in body["items"]) == sorted([own.id, on_unit.id])
        # Rev B: the item's own entry at B, NOT the unit's entry (the unit is at B, the item was at A).
        rev_b = client.get(url + "&revision=B", headers=_h(people, "viewer")).json()
        assert [item["id"] for item in rev_b["items"]] == [own.id]
        rev_a = client.get(url + "&revision=a", headers=_h(people, "viewer")).json()
        assert [item["id"] for item in rev_a["items"]] == [on_unit.id]
        assert rev_a["status_counts"] == {"recorded": 1}

    def test_include_same_as_lists_every_member_once_with_its_label(self, client, db_session, people, shop):
        admin = people["admin"]
        mine = _entry(db_session, shop["a29"], admin)
        unit_row = _entry(db_session, shop["unit_b"], admin, component_part_id=shop["b31"].id, find_number="31")
        sibling = _entry(db_session, shop["b31"], admin)
        unrelated = _entry(db_session, shop["c29"], admin)
        _group(db_session, admin, shop["a29"], shop["b31"])
        shop["b31"].soft_delete(admin.id)  # a deleted member's history still shows
        db_session.commit()
        url = f"{API}/parts/{shop['a29'].id}/change-log?include_same_as=true"
        body = client.get(url, headers=_h(people, "viewer")).json()
        labels = {item["id"]: (item["member_part_id"], item["member_part_number"]) for item in body["items"]}
        assert unrelated.id not in labels
        assert labels == {
            mine.id: (shop["a29"].id, "TU-1000-A-29-2"),
            unit_row.id: (shop["b31"].id, "TU-2000-B-31-2"),
            sibling.id: (shop["b31"].id, "TU-2000-B-31-2"),
        }
        assert body["total"] == 3

    def test_another_companys_entries_never_appear(self, client, db_session, people, shop):
        _group(db_session, people["admin"], shop["a29"], shop["b31"])
        response = client.get(
            f"{API}/parts/{shop['a29'].id}/change-log?include_same_as=true", headers=_h(people, "other_admin")
        )
        assert response.status_code == 404


class TestCombinedNests:
    def _record(self, db: Session, part: Part, nest_id: int, event: str = "replaced") -> LaserNestPartRecord:
        record = LaserNestPartRecord(
            company_id=1, event=event, laser_nest_id=nest_id, nest_label=f"ZZ-NEST-{nest_id}", part_id=part.id
        )
        db.add(record)
        db.commit()
        return record

    def test_history_is_per_member_and_labelled(self, client, db_session, people, shop):
        admin = people["admin"]
        a_hist = self._record(db_session, shop["a29"], 990001)
        b_hist = self._record(db_session, shop["b31"], 990001)  # the SAME nest id, another member
        b_only = self._record(db_session, shop["b31"], 990002)
        _group(db_session, admin, shop["a29"], shop["b31"])
        default = client.get(f"{API}/parts/{shop['a29'].id}/nests", headers=_h(people, "viewer")).json()
        assert [item["laser_nest_id"] for item in default["items"]] == [990001]
        assert default["items"][0]["member_part_id"] is None

        body = client.get(f"{API}/parts/{shop['a29'].id}/nests?include_same_as=true", headers=_h(people, "viewer"))
        items = body.json()["items"]
        got = sorted((item["laser_nest_id"], item["member_part_number"]) for item in items)
        assert got == [(990001, "TU-1000-A-29-2"), (990001, "TU-2000-B-31-2"), (990002, "TU-2000-B-31-2")]
        assert {a_hist.id, b_hist.id, b_only.id}  # the three ledger rows the read names


# --------------------------------------------------------------------------- hard delete, MCP


class TestHardDelete:
    def test_an_off_bom_member_is_refused_400_until_unlinked(self, client, db_session, people, shop):
        loose_a = _part(db_session, "TU-1000-A-50-1")
        loose_b = _part(db_session, "TU-2000-B-50-1")
        db_session.commit()
        assert _link(client, _h(people, "admin"), loose_a.id, loose_b.id).status_code == 200
        loose_a.soft_delete(people["admin"].id)  # already soft-deleted: still refused
        db_session.commit()
        refused = client.delete(f"{API}/parts/{loose_a.id}?hard_delete=true", headers=_h(people, "admin"))
        assert refused.status_code == 400, refused.text
        assert "same-as group" in refused.json()["detail"] and "Unlink" in refused.json()["detail"]
        assert _unlink(client, _h(people, "admin"), loose_a.id, 1).status_code == 200
        done = client.delete(f"{API}/parts/{loose_a.id}?hard_delete=true", headers=_h(people, "admin"))
        assert done.status_code in (200, 204), done.text
        db_session.expire_all()
        assert db_session.get(Part, loose_a.id) is None

    def test_the_materials_door_refuses_too(self, client, db_session, people, shop):
        loose_a = _part(db_session, "TU-1000-A-51-1")
        loose_b = _part(db_session, "TU-2000-B-51-1")
        db_session.commit()
        assert _link(client, _h(people, "admin"), loose_a.id, loose_b.id).status_code == 200
        loose_b.part_type = "purchased"  # re-typed after the link: now the materials door reaches it
        db_session.commit()
        refused = client.delete(f"{API}/materials/{loose_b.id}?hard_delete=true", headers=_h(people, "admin"))
        assert refused.status_code == 400, refused.text
        assert "same-as group" in refused.json()["detail"]
        db_session.expire_all()
        assert db_session.get(Part, loose_b.id) is not None


class TestMcp:
    def test_the_writes_are_never_tools_and_the_reads_are(self):
        routes = {
            (method, route.path)
            for route in app.routes
            for method in getattr(route, "methods", None) or ()
            if hasattr(route, "path")
        }
        assert PART_SAME_AS_OPERATIONS == {
            ("POST", "/api/v1/parts/{part_id}/same-as"),
            ("POST", "/api/v1/parts/{part_id}/same-as/unlink"),
        }
        assert PART_SAME_AS_OPERATIONS <= routes
        assert PART_SAME_AS_OPERATIONS <= set(EXCLUDED_OPERATIONS)
        for read in (("GET", "/api/v1/parts/{part_id}/same-as"), ("GET", "/api/v1/parts/{part_id}/same-as/candidates")):
            assert read in routes and read not in EXCLUDED_OPERATIONS


# --------------------------------------------------------------------------- test-engineer additions


class TestUnlinkGates:
    """Every refusal on the unlink door too, before any read, nothing written."""

    def _grouped(self, client, people, shop):
        assert _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id).status_code == 200

    @pytest.mark.parametrize("who", ["supervisor", "operator", "viewer"])
    def test_other_roles_without_the_grant_are_403(self, client, db_session, people, shop, who):
        self._grouped(client, people, shop)
        before = _snapshot(db_session)
        response = _unlink(client, _h(people, who), shop["a29"].id, 1)
        assert response.status_code == 403 and response.json()["detail"] == INSUFFICIENT
        assert _snapshot(db_session) == before

    def test_a_supervisor_with_the_grant_may_link(self, client, db_session, people, shop):
        supervisor = people["supervisor"]
        supervisor.engineering_authorized = True
        supervisor.engineering_authorized_at = datetime.utcnow()
        supervisor.engineering_authorized_by = people["admin"].id
        db_session.commit()
        assert _link(client, _h(people, "supervisor"), shop["a29"].id, shop["b31"].id).status_code == 200

    @pytest.mark.parametrize("ai_external", [False, True])
    def test_read_only_and_ai_external_tokens_are_403(self, client, db_session, people, shop, ai_external):
        self._grouped(client, people, shop)
        token = _api_token(client, people, people["admin"], scope="read_only", ai_external=ai_external)
        before = _snapshot(db_session)
        assert _unlink(client, token, shop["a29"].id, 1).status_code == 403
        assert _snapshot(db_session) == before

    def test_crew_badge_and_badge_only_sessions_are_403(self, client, db_session, people, shop):
        self._grouped(client, people, shop)
        station_token = kiosk_token_for(make_kiosk_station(db_session))
        badge = mint_badge_token(client, station_token, people["admin"].employee_id)
        assert badge.status_code in (200, 201), badge.text
        admin = people["admin"]
        badge_only = bearer(create_access_token(subject=admin.id, company_id=admin.company_id, auth_methods=["badge"]))
        before = _snapshot(db_session)
        assert _unlink(client, bearer(badge.json()["access_token"]), shop["a29"].id, 1).status_code == 403
        response = _unlink(client, badge_only, shop["a29"].id, 1)
        assert response.status_code == 403 and response.json()["detail"] == BADGE_ONLY_DETAIL
        assert _snapshot(db_session) == before

    def test_a_failed_audit_on_unlink_is_503_and_keeps_the_group(self, client, db_session, people, shop, monkeypatch):
        self._grouped(client, people, shop)
        before = _snapshot(db_session)

        def refuse(self, *args, **kwargs):
            raise AuditWriteError("audit store down")

        monkeypatch.setattr(AuditService, "log_required", refuse)
        response = _unlink(client, _h(people, "admin"), shop["a29"].id, 1)
        assert response.status_code == 503
        assert response.json()["detail"] == part_same_as_service.REQUIRED_AUDIT_DETAIL
        assert _snapshot(db_session) == before

    def test_unlink_audit_rows_are_committed(self, client, db_session, people, shop):
        self._grouped(client, people, shop)
        assert _unlink(client, _h(people, "manager"), shop["a29"].id, 1).status_code == 200
        db_session.rollback()  # an uncommitted row would vanish here
        rows = db_session.query(AuditLog).filter(AuditLog.resource_type.in_(SAME_AS_RESOURCES)).all()
        deletes = [row for row in rows if row.action == "DELETE"]
        assert len(deletes) == 3 and {row.user_id for row in deletes} == {people["manager"].id}
        assert {row.extra_data["reason"] for row in deletes} == {"Not the same item after all"}

    @pytest.mark.parametrize(
        "body",
        [
            {"reason": "", "expected_version": 1},
            {"reason": "x"},
            {"reason": "x", "expected_version": 0},
            {"reason": "x", "expected_version": 1, "group_id": 1},
        ],
    )
    def test_a_malformed_unlink_body_is_422(self, client, db_session, people, shop, body):
        self._grouped(client, people, shop)
        before = _snapshot(db_session)
        response = client.post(f"{API}/parts/{shop['a29'].id}/same-as/unlink", headers=_h(people, "admin"), json=body)
        assert response.status_code == 422
        assert _snapshot(db_session) == before

    def test_unknown_link_fields_are_422(self, client, db_session, people, shop):
        before = _snapshot(db_session)
        response = _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id, group_id=5)
        assert response.status_code == 422
        assert _snapshot(db_session) == before


class TestTenantScopeOfTheReads:
    def test_candidates_of_another_companys_part_are_404(self, client, people, shop):
        url = f"{API}/parts/{shop['a29'].id}/same-as/candidates"
        assert client.get(url, headers=_h(people, "other_admin")).status_code == 404

    def test_another_companys_group_is_never_read_or_joined(self, client, db_session, people, shop):
        """Company 2 has its own group; company 1 sees neither the group nor its parts."""
        other_a = _part(db_session, "TU-9000-Z-30-2", company_id=2)
        group = PartSameAsGroup(company_id=2, created_by=people["other_admin"].id)
        db_session.add(group)
        db_session.flush()
        for part in (shop["outsider"], other_a):
            db_session.add(
                PartSameAsMember(
                    company_id=2, group_id=group.id, part_id=part.id, added_by=people["other_admin"].id, reason="ZZ"
                )
            )
        db_session.commit()
        assert part_same_as_service.member_part_ids(db_session, 1, shop["outsider"].id) == [shop["outsider"].id]
        read = client.get(f"{API}/parts/{shop['a29'].id}/same-as", headers=_h(people, "viewer")).json()
        assert read["group"] is None
        cands = client.get(f"{API}/parts/{shop['a29'].id}/same-as/candidates", headers=_h(people, "viewer")).json()
        assert all(item["part_id"] not in (shop["outsider"].id, other_a.id) for item in cands["items"])

    def test_group_timestamps_are_served_as_utc_z(self, client, people, shop):
        body = _link(client, _h(people, "admin"), shop["a29"].id, shop["b31"].id).json()["group"]
        assert body["created_at"].endswith("Z") and body["updated_at"].endswith("Z")
        assert all(member["added_at"].endswith("Z") for member in body["members"])


class TestCandidateSignals:
    def test_splice_group_and_customer_part_number_hints_and_customer_alone_is_not_a_hint(
        self, client, db_session, people, shop
    ):
        customer_id = shop["a29"].customer_id
        mine = _part(db_session, "TU-1000-A-60-1", name="ZZ PLATE", customer_part_number="ZZ-CPN-1")
        splice_twin = _part(db_session, "TU-3000-C-61-1", name="ZZ OTHER", customer_part_number=" zz-cpn-1 ")
        customer_only = _part(db_session, "TU-2000-B-62-1", name="ZZ UNRELATED", customer_id=customer_id)
        mine.customer_id = customer_id
        unit_d = _part(db_session, "TU-4000-D", "assembly")
        unit_e = _part(db_session, "TU-5000-E", "assembly")
        unit_f = _part(db_session, "TU-6000-F", "assembly")
        _bom(db_session, unit_d, [(mine, "60", "s2 ")])
        _bom(db_session, unit_e, [(splice_twin, "61", "S2")])
        _bom(db_session, unit_f, [(customer_only, "62", None)])
        db_session.commit()
        body = client.get(f"{API}/parts/{mine.id}/same-as/candidates", headers=_h(people, "viewer")).json()
        by_number = {item["part_number"]: item for item in body["items"]}
        assert by_number["TU-3000-C-61-1"]["signals"] == ["splice_group", "customer_part_number"]
        assert by_number["TU-3000-C-61-1"]["units"] == [{"part_id": unit_e.id, "part_number": "TU-5000-E"}]
        assert "TU-2000-B-62-1" not in by_number  # a shared customer alone is never a hint
        assert body["items"] == sorted(body["items"], key=lambda item: item["part_number"])


class TestCombinedCountsAndScope:
    def test_status_counts_follow_the_same_scope_as_the_rows(self, client, db_session, people, shop):
        admin = people["admin"]
        _entry(db_session, shop["a29"], admin)
        _entry(db_session, shop["unit_a"], admin, component_part_id=shop["a29"].id, find_number="29")
        _entry(
            db_session,
            shop["b31"],
            admin,
            status="verified",
            verified_by=admin.id,
            verified_at=datetime.utcnow(),
            verified_unit_number="ZZ-U1",
        )
        _group(db_session, admin, shop["a29"], shop["b31"])
        base = f"{API}/parts/{shop['a29'].id}/change-log"
        own = client.get(base, headers=_h(people, "viewer")).json()
        component = client.get(base + "?include_component=true", headers=_h(people, "viewer")).json()
        same_as = client.get(base + "?include_same_as=true", headers=_h(people, "viewer")).json()
        assert (own["total"], own["status_counts"]) == (1, {"recorded": 1})
        assert (component["total"], component["status_counts"]) == (2, {"recorded": 2})
        assert (same_as["total"], same_as["status_counts"]) == (3, {"recorded": 2, "verified": 1})
        # limit=1 (the Part page's counter read) carries the same counts as the full tab read.
        counter = client.get(base + "?include_same_as=true&limit=1", headers=_h(people, "viewer")).json()
        assert (counter["total"], counter["status_counts"]) == (same_as["total"], same_as["status_counts"])

    def test_include_same_as_on_an_ungrouped_part_is_the_component_read(self, client, db_session, people, shop):
        admin = people["admin"]
        _entry(db_session, shop["a29"], admin)
        _entry(db_session, shop["unit_a"], admin, component_part_id=shop["a29"].id, find_number="29")
        base = f"{API}/parts/{shop['a29'].id}/change-log"
        same_as = client.get(base + "?include_same_as=true", headers=_h(people, "viewer")).json()
        component = client.get(base + "?include_component=true", headers=_h(people, "viewer")).json()
        assert [i["id"] for i in same_as["items"]] == [i["id"] for i in component["items"]]
        assert {i["member_part_id"] for i in same_as["items"]} == {shop["a29"].id}

    def test_another_companys_entry_naming_this_part_id_never_appears(self, client, db_session, people, shop):
        """Defence in depth: a foreign row carrying this part's id as its component stays out."""
        admin = people["admin"]
        mine = _entry(db_session, shop["a29"], admin)
        foreign = PartChangeEntry(
            company_id=2,
            part_id=shop["outsider"].id,
            component_part_id=shop["a29"].id,
            part_revision="A",
            kind="engineering_change",
            status="recorded",
            description="ZZ foreign change",
            scope="all_units",
            author_id=people["other_admin"].id,
            author_name="ZZ",
            occurred_on=date(2026, 12, 1),
            source="app",
            created_by=people["other_admin"].id,
        )
        db_session.add(foreign)
        db_session.commit()
        _group(db_session, admin, shop["a29"], shop["b31"])
        body = client.get(
            f"{API}/parts/{shop['a29'].id}/change-log?include_same_as=true", headers=_h(people, "viewer")
        ).json()
        assert [item["id"] for item in body["items"]] == [mine.id]

    def test_the_company_wide_log_is_unchanged(self, client, db_session, people, shop):
        admin = people["admin"]
        own = _entry(db_session, shop["a29"], admin)
        _group(db_session, admin, shop["a29"], shop["b31"])
        _entry(db_session, shop["b31"], admin)
        body = client.get(f"{API}/part-change-log?part_id={shop['a29'].id}", headers=_h(people, "viewer"))
        assert body.status_code == 200, body.text
        items = body.json()["items"]
        assert [item["id"] for item in items] == [own.id]
        assert items[0]["member_part_id"] is None


class TestCombinedNestsLive:
    def test_a_live_nest_for_one_member_never_hides_anothers_history(self, client, db_session):
        """Member A has nest N LIVE; member B only has ledger history on N. Both show, labelled."""
        from tests.api.test_laser_nest_parts_reads import _confirmed_job

        admin, unit, _parent, _ = _confirmed_job(client, db_session)
        live_part = unit.part_for("7")
        link = db_session.query(LaserNestPart).filter(LaserNestPart.part_id == live_part.id).first()
        assert link is not None
        nest_id = link.laser_nest_id
        sibling = _part(db_session, "TU-2000-B-70-1")
        db_session.add(
            LaserNestPartRecord(
                company_id=1, event="replaced", laser_nest_id=nest_id, nest_label="ZZ-NEST", part_id=sibling.id
            )
        )
        # A's own history on the same nest stays hidden by A's live row.
        db_session.add(
            LaserNestPartRecord(
                company_id=1, event="replaced", laser_nest_id=nest_id, nest_label="ZZ-NEST", part_id=live_part.id
            )
        )
        db_session.commit()
        _group(db_session, admin, live_part, sibling)
        headers = user_headers(admin)

        own = client.get(f"{API}/parts/{live_part.id}/nests", headers=headers).json()["items"]
        assert len(own) == 1 and own[0]["member_part_id"] is None

        items = client.get(f"{API}/parts/{live_part.id}/nests?include_same_as=true", headers=headers).json()["items"]
        got = sorted((item["laser_nest_id"], item["member_part_id"]) for item in items)
        assert got == sorted([(nest_id, live_part.id), (nest_id, sibling.id)])
        by_member = {item["member_part_id"]: item for item in items}
        assert by_member[sibling.id]["member_part_number"] == "TU-2000-B-70-1"

        # From the sibling's page, the same two rows.
        other = client.get(f"{API}/parts/{sibling.id}/nests?include_same_as=true", headers=headers).json()["items"]
        assert sorted((i["laser_nest_id"], i["member_part_id"]) for i in other) == got


class TestDissolveRace:
    def test_a_group_dissolved_under_a_waiting_link_is_409(self, db_session, people, shop):
        """A concurrent unlink can dissolve the group a link read before it waited on the group lock."""
        with pytest.raises(HTTPException) as caught:
            part_same_as_service._lock_group(db_session, 1, 987654)
        assert caught.value.status_code == 409
        assert caught.value.detail == part_same_as_service.CONFLICT_DETAIL
