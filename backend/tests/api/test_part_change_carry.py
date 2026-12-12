"""Carry a recorded change to the same-as parts (unit change log PR 10b, migration 146).

Drives ``POST /part-change-log/{entry_id}/carry`` and the verbs that learn about carried copies:

* **Gates** -- Admin / Manager / the Engineering grant pass; every other role, every API token (a
  full one with ``API_TOKEN_PART_CHANGE``, read-only / AI-external ones at ``get_current_user``), a
  crew badge token and a badge-only session are refused before anything is read or written.
* **Probes** -- source and target refusals write nothing for ANY target; inactive / deleted members
  and units are skipped; the unit must list the member on its ACTIVE BOM (an older or draft revision
  does not count -- owner Q3).
* **Copies** -- fields re-derived for the sibling, links carried only while valid, never the nest /
  work order / unit / import fields; one required audit row and one notification per copy; the source
  is not touched.
* **Idempotency** -- one copy per member, ever: re-carry, a different unit, a withdrawn copy and a
  re-confirmed replacement all answer ``already_carried``; a manual supersede is a new change. A race
  into the unique index is retried once.
* **Copies elsewhere** -- the component is frozen on edit; the source's writers may not verify a copy
  (owner Q12) and are left out of the verifier notification and the inbox; the floor flag lights on
  the sibling's unit only; a customer revision of the sibling's unit sends the copy back for
  re-confirmation and the replacement is not a copy.

Every name and value here is synthetic (ZZ-100-TEST-A, TU-1000-A).
"""

from __future__ import annotations

import inspect
from datetime import datetime
from typing import Dict

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_PART_CHANGE
from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.document import Document, DocumentType
from app.models.engineering_change import ECOType, EngineeringChangeOrder
from app.models.operational_event import OperationalEvent
from app.models.part import Part
from app.models.part_change import (
    STATUS_NEEDS_RECONFIRMATION,
    PartChangeEntry,
    PartChangeEvent,
    entry_label,
)
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.services import part_change_carry_service as carrier
from app.services import part_change_lineage as lineage
from app.services import part_change_notifications as notifications
from app.services import part_change_service as service
from app.services.audit_service import AuditService, AuditWriteError
from app.services.company_time import company_today
from app.services.part_change_export_service import load_change_log_sheet
from tests.api.kiosk_test_helpers import (
    _next,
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
LOG = f"{API}/part-change-log"
REASON = "Same DXF on the sibling unit"


# --------------------------------------------------------------------------- fixtures


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    ensure_company(db_session, 1)
    ensure_company(db_session, 2)
    users = {
        "admin": make_user(db_session, role=UserRole.ADMIN),
        "manager": make_user(db_session, role=UserRole.MANAGER),
        "manager2": make_user(db_session, role=UserRole.MANAGER),
        "supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "quality": make_user(db_session, role=UserRole.QUALITY),
        "operator": make_user(db_session, role=UserRole.OPERATOR),
        "viewer": make_user(db_session, role=UserRole.VIEWER),
        "granted_operator": make_user(db_session, role=UserRole.OPERATOR),
        "granted_supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "other_admin": make_user(db_session, role=UserRole.ADMIN, company_id=2),
    }
    for key in ("granted_operator", "granted_supervisor"):
        users[key].engineering_authorized = True
        users[key].engineering_authorized_at = datetime.utcnow()
        users[key].engineering_authorized_by = users["admin"].id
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


def _bom(db: Session, unit: Part, lines, *, revision: str = "A", active: bool = True, status: str = "released") -> BOM:
    bom = BOM(part_id=unit.id, revision=revision, status=status, is_active=active, company_id=unit.company_id)
    db.add(bom)
    db.flush()
    for n, (component, find) in enumerate(lines, start=1):
        db.add(
            BOMItem(
                bom_id=bom.id,
                component_part_id=component.id,
                item_number=n * 10,
                quantity=1.0,
                item_type="make",
                line_type="component",
                find_number=find,
                company_id=unit.company_id,
            )
        )
    db.flush()
    return bom


def _line(db: Session, unit: Part, component: Part) -> BOMItem:
    return (
        db.query(BOMItem)
        .join(BOM, BOM.id == BOMItem.bom_id)
        .filter(BOM.part_id == unit.id, BOM.is_active == True, BOMItem.component_part_id == component.id)  # noqa: E712
        .order_by(BOMItem.id)
        .first()
    )


@pytest.fixture
def shop(db_session: Session, client, people) -> Dict[str, Part]:
    unit_a = _part(db_session, "TU-1000-A", "assembly", drawing_number="ZZ-100-TEST-A")
    unit_b = _part(db_session, "TU-2000-B", "assembly", drawing_number="ZZ-200-TEST-B", revision="C")
    unit_c = _part(db_session, "TU-3000-C", "assembly", drawing_number="ZZ-300-TEST-C")
    a29 = _part(db_session, "TU-1000-A-29-2", revision="2")
    b31 = _part(db_session, "TU-2000-B-31-2", revision="3")
    c29 = _part(db_session, "TU-3000-C-29-2")
    a30 = _part(db_session, "TU-1000-A-30-2")
    _bom(db_session, unit_a, [(a29, "29"), (a30, "30")])
    _bom(db_session, unit_b, [(b31, "31")])
    _bom(db_session, unit_c, [(c29, "29")])
    outsider = _part(db_session, "TU-9000-Z-29-2", company_id=2)
    db_session.commit()
    admin = _h(people, "admin")
    first = client.post(
        f"{API}/parts/{a29.id}/same-as", headers=admin, json={"other_part_id": b31.id, "reason": "Same DXF"}
    )
    assert first.status_code == 200, first.text
    joined = client.post(
        f"{API}/parts/{c29.id}/same-as",
        headers=admin,
        json={
            "other_part_id": a29.id,
            "reason": "Same DXF",
            "expected_group_version": first.json()["group"]["version"],
        },
    )
    assert joined.status_code == 200, joined.text
    return {
        "unit_a": unit_a,
        "unit_b": unit_b,
        "unit_c": unit_c,
        "a29": a29,
        "b31": b31,
        "c29": c29,
        "a30": a30,
        "outsider": outsider,
    }


def _source(client, db_session, people, shop, *, who="admin", component="a29", **extra) -> dict:
    line = _line(db_session, shop["unit_a"], shop[component])
    body = {
        "kind": "engineering_change",
        "part_id": shop["unit_a"].id,
        "bom_item_id": line.id,
        "title": "Trim tab",
        "description": "Trim 1 in off the tab.",
        **extra,
    }
    response = client.post(LOG, headers=_h(people, who), json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _target(shop, member: str, unit: str) -> dict:
    return {"component_part_id": shop[member].id, "unit_part_id": shop[unit].id}


def _carry(client, headers, entry: dict, targets, *, reason: str = REASON, version=None):
    payload = {"expected_version": version or entry["version"], "reason": reason, "targets": targets}
    return client.post(f"{LOG}/{entry['id']}/carry", headers=headers, json=payload)


def _state(db: Session):
    db.expire_all()
    return (
        db.query(PartChangeEntry).count(),
        db.query(PartChangeEvent).count(),
        db.query(AuditLog).filter(AuditLog.resource_type == "part_change_entry").count(),
    )


def _copies(db: Session, source_id: int):
    db.expire_all()
    return (
        db.query(PartChangeEntry)
        .filter(PartChangeEntry.carried_from_entry_id == source_id)
        .order_by(PartChangeEntry.id)
        .all()
    )


def _api_token(client, people, holder: User, **extra) -> dict:
    response = client.post(
        f"{API}/api-tokens/", json={"user_id": holder.id, "label": "zz-bot", **extra}, headers=_h(people, "admin")
    )
    assert response.status_code == 201, response.text
    return bearer(response.json()["token"])


def _work_order(db: Session, part: Part, *, unit: str = "TU-2000-B", status=WorkOrderStatus.RELEASED) -> WorkOrder:
    work_order = WorkOrder(
        work_order_number=f"WO-ZZ-{_next():05d}",
        part_id=part.id,
        quantity_ordered=1,
        status=status,
        priority=3,
        unit_number=unit,
        company_id=part.company_id,
    )
    db.add(work_order)
    db.commit()
    return work_order


# --------------------------------------------------------------------------- the happy path


class TestCarry:
    def test_each_target_gets_a_copy_rederived_for_its_unit(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        before = _state(db_session)
        response = _carry(
            client, _h(people, "manager"), source, [_target(shop, "b31", "unit_b"), _target(shop, "c29", "unit_c")]
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert [o["outcome"] for o in body["outcomes"]] == ["created", "created"]
        first = body["outcomes"][0]
        assert first["component_part_number"] == "TU-2000-B-31-2" and first["unit_part_number"] == "TU-2000-B"
        assert first["status"] == "recorded" and first["label"] == entry_label(first["entry_id"])
        assert first["dropped_links"] == [] and first["ambiguous_bom_line"] is False
        assert first["verifiable_now"] is False  # no open work order for TU-2000-B or its part yet

        copy_b, copy_c = _copies(db_session, source["id"])
        assert copy_b.part_id == shop["unit_b"].id and copy_b.part_revision == "C"
        assert copy_b.component_part_id == shop["b31"].id and copy_b.component_revision == "3"
        assert copy_b.find_number == "31" and copy_b.bom_item_id == _line(db_session, shop["unit_b"], shop["b31"]).id
        assert copy_c.find_number == "29" and copy_c.part_id == shop["unit_c"].id
        for copy in (copy_b, copy_c):
            assert copy.kind == "engineering_change" and copy.status == "recorded" and copy.scope == "all_units"
            assert copy.title == "Trim tab" and copy.description == "Trim 1 in off the tab."
            assert copy.author_id == people["manager"].id and copy.created_by == people["manager"].id
            assert copy.occurred_on == company_today(db_session, 1)
            assert copy.source == "app" and copy.component_part_revision_id is None
            event = db_session.query(PartChangeEvent).filter(PartChangeEvent.entry_id == copy.id).one()
            assert event.kind == "recorded" and event.body == f"Carried from {source['label']}: {REASON}"
            assert event.changes["carried_from_entry_id"] == source["id"]
            assert event.actor_id == people["manager"].id
            audit = (
                db_session.query(AuditLog)
                .filter(AuditLog.resource_type == "part_change_entry", AuditLog.resource_id == copy.id)
                .one()
            )
            assert audit.action == "CREATE"
            assert audit.extra_data["carried_from_entry_id"] == source["id"]
            assert audit.extra_data["reason"] == REASON
        # Two rows, two events, two audit rows: the source is not touched.
        assert _state(db_session) == (before[0] + 2, before[1] + 2, before[2] + 2)
        assert body["source"]["version"] == source["version"]
        assert len(body["source"]["events"]) == len(source["events"])
        assert [c["label"] for c in body["source"]["carried_to"]] == [entry_label(copy_b.id), entry_label(copy_c.id)]

    def test_the_copy_detail_names_its_source_and_the_list_row_its_label(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        created = _carry(client, _h(people, "manager"), source, [_target(shop, "b31", "unit_b")]).json()
        copy_id = created["outcomes"][0]["entry_id"]
        detail = client.get(f"{LOG}/{copy_id}", headers=_h(people, "viewer")).json()
        assert detail["carried_from_entry_id"] == source["id"] and detail["carried_from_label"] == source["label"]
        assert detail["carried_from"]["status"] == "recorded"
        assert detail["carried_from"]["part_number"] == "TU-1000-A"
        assert detail["carried_from_writer_ids"] == [people["admin"].id]
        withdrawn = client.post(
            f"{LOG}/{source['id']}/withdraw", headers=_h(people, "admin"), json={"expected_version": 1, "reason": "x"}
        )
        assert withdrawn.status_code == 200, withdrawn.text
        assert client.get(f"{LOG}/{copy_id}", headers=_h(people, "viewer")).json()["carried_from"]["status"] == (
            "withdrawn"
        )
        # Nothing cascades (owner Q5): the copy stays recorded.
        assert db_session.get(PartChangeEntry, copy_id).status == "recorded"

    def test_a_verified_source_is_carried_as_recorded_and_left_unchanged(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        wo = _work_order(db_session, shop["unit_a"], unit="TU-1000-A")
        verified = client.post(
            f"{LOG}/{source['id']}/verify",
            headers=_h(people, "supervisor"),
            json={"expected_version": 1, "work_order_id": wo.id},
        )
        assert verified.status_code == 200, verified.text
        before_version = verified.json()["version"]
        response = _carry(client, _h(people, "admin"), verified.json(), [_target(shop, "b31", "unit_b")])
        assert response.status_code == 200, response.text
        assert response.json()["outcomes"][0]["status"] == "recorded"
        db_session.expire_all()
        row = db_session.get(PartChangeEntry, source["id"])
        assert row.status == "verified" and row.version == before_version

    def test_one_notification_per_copy_and_none_for_skips(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        shop["c29"].is_active = False
        db_session.commit()
        before = (
            db_session.query(OperationalEvent).filter(OperationalEvent.event_type == "part_change_recorded").count()
        )
        body = _carry(
            client, _h(people, "manager"), source, [_target(shop, "b31", "unit_b"), _target(shop, "c29", "unit_c")]
        ).json()
        assert [o["outcome"] for o in body["outcomes"]] == ["created", "skipped_inactive"]
        db_session.expire_all()
        rows = db_session.query(OperationalEvent).filter(OperationalEvent.event_type == "part_change_recorded").all()
        assert len(rows) == before + 1
        assert rows[-1].event_payload["entry_id"] == body["outcomes"][0]["entry_id"]

    def test_verifiable_now_reads_an_open_released_job_for_the_unit_or_part(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        _work_order(db_session, shop["b31"])
        _work_order(db_session, shop["c29"], status=WorkOrderStatus.DRAFT)
        body = _carry(
            client, _h(people, "manager"), source, [_target(shop, "b31", "unit_b"), _target(shop, "c29", "unit_c")]
        ).json()
        assert [o["verifiable_now"] for o in body["outcomes"]] == [True, False]


# --------------------------------------------------------------------------- gates


class TestGates:
    @pytest.mark.parametrize("who", ["admin", "manager", "granted_operator"])
    def test_admin_manager_and_the_grant_carry(self, client, db_session, people, shop, who):
        source = _source(client, db_session, people, shop)
        assert _carry(client, _h(people, who), source, [_target(shop, "b31", "unit_b")]).status_code == 200

    @pytest.mark.parametrize("who", ["supervisor", "quality", "operator", "viewer"])
    def test_everyone_else_is_refused_and_nothing_is_written(self, client, db_session, people, shop, who):
        source = _source(client, db_session, people, shop)
        before = _state(db_session)
        response = _carry(client, _h(people, who), source, [_target(shop, "b31", "unit_b")])
        assert response.status_code == 403 and response.json()["detail"] == service.INSUFFICIENT
        assert _state(db_session) == before

    def test_a_full_api_token_is_403_with_its_own_text(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        token = _api_token(client, people, people["manager"])
        before = _state(db_session)
        response = _carry(client, token, source, [_target(shop, "b31", "unit_b")])
        assert response.status_code == 403 and response.json()["detail"] == API_TOKEN_PART_CHANGE
        assert _state(db_session) == before

    @pytest.mark.parametrize("ai_external", [False, True])
    def test_read_only_and_ai_external_tokens_are_refused_at_the_door(
        self, client, db_session, people, shop, ai_external
    ):
        source = _source(client, db_session, people, shop)
        token = _api_token(client, people, people["admin"], scope="read_only", ai_external=ai_external)
        before = _state(db_session)
        response = _carry(client, token, source, [_target(shop, "b31", "unit_b")])
        assert response.status_code == 403
        assert response.json()["detail"] != API_TOKEN_PART_CHANGE  # refused by get_current_user first
        assert _state(db_session) == before

    def test_crew_badge_token_and_badge_only_session_are_403(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        admin = people["admin"]
        badge = mint_badge_token(client, kiosk_token_for(make_kiosk_station(db_session)), admin.employee_id)
        assert badge.status_code in (200, 201), badge.text
        badge_only = bearer(create_access_token(subject=admin.id, company_id=admin.company_id, auth_methods=["badge"]))
        before = _state(db_session)
        assert (
            _carry(client, bearer(badge.json()["access_token"]), source, [_target(shop, "b31", "unit_b")]).status_code
            == 403
        )
        response = _carry(client, badge_only, source, [_target(shop, "b31", "unit_b")])
        assert response.status_code == 403 and response.json()["detail"] == service.BADGE_ONLY_DETAIL
        assert _state(db_session) == before

    def test_the_gates_run_before_any_read(self, db_session, monkeypatch):
        def must_not_read(*args, **kwargs):  # pragma: no cover - reached only on a regression
            raise AssertionError("read before the gate")

        monkeypatch.setattr(carrier, "tenant_query", must_not_read)

        class Token:
            id = 1
            _api_token_id = 9

        payload = carrier.PartChangeCarryRequest(
            expected_version=1, reason="x", targets=[{"component_part_id": 1, "unit_part_id": 2}]
        )
        with pytest.raises(HTTPException) as refused:
            carrier.carry_to_same_as(db_session, 1, payload, Token(), company_id=1, audit=None)  # type: ignore[arg-type]
        assert (refused.value.status_code, refused.value.detail) == (403, API_TOKEN_PART_CHANGE)

    def test_a_blank_reason_and_a_repeated_part_are_422(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        before = _state(db_session)
        assert (
            _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")], reason="  ").status_code
            == 422
        )
        twice = [_target(shop, "b31", "unit_b"), _target(shop, "b31", "unit_c")]
        response = _carry(client, _h(people, "admin"), source, twice)
        assert response.status_code == 422 and response.json()["detail"] == carrier.DUPLICATE_TARGET_DETAIL
        assert _state(db_session) == before


# --------------------------------------------------------------------------- refusals


class TestSourceRefusals:
    def _refused(self, client, db_session, people, shop, entry, status, contains):
        before = _state(db_session)
        response = _carry(client, _h(people, "admin"), entry, [_target(shop, "b31", "unit_b")])
        assert response.status_code == status, response.text
        assert contains in response.json()["detail"]
        assert _state(db_session) == before

    def test_a_floor_suggestion_is_not_carried(self, client, db_session, people, shop):
        line = _line(db_session, shop["unit_a"], shop["a29"])
        body = {"kind": "floor_suggestion", "part_id": shop["unit_a"].id, "bom_item_id": line.id, "description": "x"}
        suggestion = client.post(LOG, headers=_h(people, "operator"), json=body).json()
        self._refused(client, db_session, people, shop, suggestion, 409, "Only an engineering change")

    def test_a_this_unit_only_change_is_not_carried(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop, scope="this_unit_only", unit_number="TU-1000-A")
        self._refused(client, db_session, people, shop, source, 409, "this-unit-only")

    @pytest.mark.parametrize("status", [STATUS_NEEDS_RECONFIRMATION, "withdrawn", "superseded"])
    def test_only_recorded_or_verified_is_carried(self, client, db_session, people, shop, status):
        source = _source(client, db_session, people, shop)
        db_session.query(PartChangeEntry).filter(PartChangeEntry.id == source["id"]).update(
            {"status": status}, synchronize_session=False
        )
        db_session.commit()
        self._refused(client, db_session, people, shop, source, 409, "cannot be carried")

    def test_a_copy_is_not_carried_again(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        copy_id = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")]).json()["outcomes"][0][
            "entry_id"
        ]
        copy = client.get(f"{LOG}/{copy_id}", headers=_h(people, "admin")).json()
        before = _state(db_session)
        response = _carry(client, _h(people, "admin"), copy, [_target(shop, "c29", "unit_c")])
        assert response.status_code == 409
        assert response.json()["detail"] == carrier.COPY_SOURCE_DETAIL.format(
            label=copy["label"], source=source["label"]
        )
        assert _state(db_session) == before

    def test_an_ungrouped_source_is_refused(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop, component="a30")
        self._refused(client, db_session, people, shop, source, 409, "not on a part in a same-as group")

    def test_a_stale_version_is_409(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        before = _state(db_session)
        response = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")], version=7)
        assert response.status_code == 409 and response.json()["detail"] == service.STALE_DETAIL
        assert _state(db_session) == before

    def test_another_companys_entry_and_part_are_404(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        other = _carry(client, _h(people, "other_admin"), source, [_target(shop, "b31", "unit_b")])
        assert other.status_code == 404 and other.json()["detail"] == service.ENTRY_NOT_FOUND
        outsider = {"component_part_id": shop["outsider"].id, "unit_part_id": shop["unit_b"].id}
        response = _carry(client, _h(people, "admin"), source, [outsider])
        assert response.status_code == 404 and response.json()["detail"] == service.PART_NOT_FOUND


class TestTargetRefusals:
    def _refused(self, client, db_session, people, shop, targets, status, detail):
        source = _source(client, db_session, people, shop)
        before = _state(db_session)
        response = _carry(client, _h(people, "admin"), source, targets)
        assert response.status_code == status, response.text
        assert response.json()["detail"] == detail
        assert _state(db_session) == before

    def test_a_refused_target_stops_every_target(self, client, db_session, people, shop):
        # The valid c29 target comes first: nothing is written for it either.
        self._refused(
            client,
            db_session,
            people,
            shop,
            [_target(shop, "c29", "unit_c"), _target(shop, "a30", "unit_a")],
            409,
            carrier.NOT_A_MEMBER_DETAIL.format(part="TU-1000-A-30-2", member="TU-1000-A-29-2"),
        )

    def test_the_source_member_itself_is_422(self, client, db_session, people, shop):
        self._refused(
            client,
            db_session,
            people,
            shop,
            [_target(shop, "a29", "unit_b")],
            422,
            carrier.TARGET_IS_SOURCE_DETAIL.format(part="TU-1000-A-29-2"),
        )

    def test_a_unit_whose_active_bom_does_not_list_the_member_is_409(self, client, db_session, people, shop):
        self._refused(
            client,
            db_session,
            people,
            shop,
            [_target(shop, "b31", "unit_c")],
            409,
            "TU-3000-C's active BOM does not list TU-2000-B-31-2. Pick the unit that builds TU-2000-B-31-2.",
        )

    def test_a_unit_listing_it_only_on_an_old_or_draft_revision_is_409(self, client, db_session, people, shop):
        _bom(db_session, shop["unit_c"], [(shop["b31"], "31")], revision="B", active=False, status="draft")
        _bom(db_session, shop["unit_c"], [(shop["b31"], "31")], revision="0", active=False, status="obsolete")
        db_session.commit()
        # assemblies_using_component WOULD accept this unit; the carry does not.
        assert shop["unit_c"].id in [
            p.id for p in service.assemblies_using_component(db_session, 1, shop["b31"].id, excluding=-1)
        ]
        self._refused(
            client,
            db_session,
            people,
            shop,
            [_target(shop, "b31", "unit_c")],
            409,
            carrier.NOT_ON_ACTIVE_BOM_DETAIL.format(unit="TU-3000-C", part="TU-2000-B-31-2"),
        )

    def test_where_used_says_which_parent_lists_the_member_on_its_active_bom(self, client, db_session, people, shop):
        unit_d = _part(db_session, "TU-4000-D", "assembly")
        _bom(db_session, unit_d, [(shop["b31"], "31")], active=False, status="draft")
        db_session.commit()
        rows = client.get(f"{API}/parts/{shop['b31'].id}/where-used", headers=_h(people, "admin")).json()["used_in"]
        assert {row["parent_part_number"]: row["bom_is_active"] for row in rows} == {
            "TU-2000-B": True,
            "TU-4000-D": False,
        }

    def test_a_unit_with_no_active_bom_is_409(self, client, db_session, people, shop):
        unit_d = _part(db_session, "TU-4000-D", "assembly")
        _bom(db_session, unit_d, [(shop["b31"], "31")], active=False, status="draft")
        db_session.commit()
        self._refused(
            client,
            db_session,
            people,
            shop,
            [{"component_part_id": shop["b31"].id, "unit_part_id": unit_d.id}],
            409,
            carrier.NO_ACTIVE_BOM_DETAIL.format(unit="TU-4000-D", part="TU-2000-B-31-2"),
        )

    def test_the_source_unit_is_422(self, client, db_session, people, shop):
        self._refused(
            client,
            db_session,
            people,
            shop,
            [_target(shop, "b31", "unit_a")],
            422,
            carrier.UNIT_IS_SOURCE_DETAIL.format(unit="TU-1000-A", part="TU-2000-B-31-2"),
        )

    def test_a_unit_with_a_blank_revision_is_409(self, client, db_session, people, shop):
        shop["unit_b"].revision = "  "
        db_session.commit()
        self._refused(
            client,
            db_session,
            people,
            shop,
            [_target(shop, "b31", "unit_b")],
            409,
            carrier.UNIT_REVISION_DETAIL.format(unit="TU-2000-B"),
        )


class TestSkips:
    @pytest.mark.parametrize(
        "who, field, outcome",
        [
            ("b31", "is_active", "skipped_inactive"),
            ("b31", "is_deleted", "skipped_deleted"),
            ("unit_b", "is_active", "skipped_inactive"),
            ("unit_b", "is_deleted", "skipped_deleted"),
        ],
    )
    def test_inactive_or_deleted_member_or_unit_is_skipped_and_the_rest_carried(
        self, client, db_session, people, shop, who, field, outcome
    ):
        source = _source(client, db_session, people, shop)
        setattr(shop[who], field, field == "is_deleted")
        db_session.commit()
        response = _carry(
            client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b"), _target(shop, "c29", "unit_c")]
        )
        assert response.status_code == 200, response.text
        assert [o["outcome"] for o in response.json()["outcomes"]] == [outcome, "created"]
        assert [c.component_part_id for c in _copies(db_session, source["id"])] == [shop["c29"].id]

    def test_all_skipped_writes_nothing_and_answers_200(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        shop["b31"].is_active = False
        db_session.commit()
        before = _state(db_session)
        response = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")])
        assert response.status_code == 200 and response.json()["outcomes"][0]["outcome"] == "skipped_inactive"
        assert _state(db_session) == before


# --------------------------------------------------------------------------- copy fields


class TestCopyFields:
    def test_several_lines_leave_the_line_and_find_number_blank_and_say_so(self, client, db_session, people, shop):
        bom = db_session.query(BOM).filter(BOM.part_id == shop["unit_b"].id).one()
        db_session.add(
            BOMItem(
                bom_id=bom.id,
                component_part_id=shop["b31"].id,
                item_number=90,
                quantity=1.0,
                item_type="make",
                line_type="component",
                find_number="32",
                company_id=1,
            )
        )
        db_session.commit()
        source = _source(client, db_session, people, shop)
        outcome = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")]).json()["outcomes"][0]
        assert outcome["ambiguous_bom_line"] is True
        copy = db_session.get(PartChangeEntry, outcome["entry_id"])
        assert copy.bom_item_id is None and copy.find_number is None

    def test_import_nest_work_order_and_unit_fields_never_carry(self, client, db_session, people, shop):
        wo = _work_order(db_session, shop["unit_a"], unit="TU-1000-A")
        source = _source(client, db_session, people, shop, work_order_id=wo.id)
        db_session.query(PartChangeEntry).filter(PartChangeEntry.id == source["id"]).update(
            {"import_source_ref": "ZZ-SHEET!R9", "legacy_initials": "xyz"}, synchronize_session=False
        )
        db_session.commit()
        outcome = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")]).json()["outcomes"][0]
        copy = db_session.get(PartChangeEntry, outcome["entry_id"])
        assert copy.work_order_id is None and copy.unit_number is None
        assert copy.laser_nest_id is None and copy.laser_nest_revision_id is None
        assert copy.import_source_ref is None and copy.legacy_initials is None
        assert copy.verified_by is None and copy.response_text is None and copy.superseded_by_entry_id is None
        event = db_session.query(PartChangeEvent).filter(PartChangeEvent.entry_id == copy.id).one()
        assert event.changes["not_carried"] == ["work_order_id", "unit_number"]

    def test_eco_and_an_unowned_drawing_carry_a_source_unit_drawing_is_dropped(self, client, db_session, people, shop):
        eco = EngineeringChangeOrder(
            eco_number=f"ECO-ZZ-{_next():05d}",
            title="Test ECO",
            description="Test",
            eco_type=ECOType.DESIGN_CHANGE,
            reason_for_change="Test",
            requested_by=people["admin"].id,
            company_id=1,
        )
        loose = Document(
            document_number=f"DOC-ZZ-{_next():05d}", title="ZZ DXF", document_type=DocumentType.DRAWING, company_id=1
        )
        owned = Document(
            document_number=f"DOC-ZZ-{_next():05d}",
            title="ZZ unit A drawing",
            document_type=DocumentType.DRAWING,
            company_id=1,
            part_id=shop["unit_a"].id,
        )
        db_session.add_all([eco, loose, owned])
        db_session.commit()
        kept = _source(client, db_session, people, shop, eco_id=eco.id, document_id=loose.id)
        out = _carry(client, _h(people, "admin"), kept, [_target(shop, "b31", "unit_b")]).json()["outcomes"][0]
        copy = db_session.get(PartChangeEntry, out["entry_id"])
        assert (copy.eco_id, copy.document_id, out["dropped_links"]) == (eco.id, loose.id, [])

        dropped = _source(client, db_session, people, shop, component="a29", document_id=owned.id)
        out = _carry(client, _h(people, "admin"), dropped, [_target(shop, "c29", "unit_c")]).json()["outcomes"][0]
        copy = db_session.get(PartChangeEntry, out["entry_id"])
        assert copy.document_id is None and out["dropped_links"] == ["document_id"]
        audit = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "part_change_entry", AuditLog.resource_id == copy.id)
            .one()
        )
        assert audit.extra_data["dropped_links"] == ["document_id"]


# --------------------------------------------------------------------------- idempotency and races


class TestIdempotency:
    def test_re_carry_writes_nothing_and_names_the_existing_copys_unit(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        first = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")]).json()
        unit_d = _part(db_session, "TU-4000-D", "assembly")
        _bom(db_session, unit_d, [(shop["b31"], "12")])
        db_session.commit()
        before = _state(db_session)
        for unit_id in (shop["unit_b"].id, unit_d.id):
            response = _carry(
                client, _h(people, "manager"), source, [{"component_part_id": shop["b31"].id, "unit_part_id": unit_id}]
            )
            outcome = response.json()["outcomes"][0]
            assert outcome["outcome"] == "already_carried"
            assert outcome["entry_id"] == first["outcomes"][0]["entry_id"]
            assert outcome["existing_unit_part_id"] == shop["unit_b"].id
            assert outcome["existing_unit_part_number"] == "TU-2000-B"
        assert _state(db_session) == before

    def test_a_withdrawn_copy_still_holds_the_slot(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        copy_id = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")]).json()["outcomes"][0][
            "entry_id"
        ]
        assert (
            client.post(
                f"{LOG}/{copy_id}/withdraw", headers=_h(people, "admin"), json={"expected_version": 1, "reason": "No"}
            ).status_code
            == 200
        )
        outcome = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")]).json()["outcomes"][0]
        assert (outcome["outcome"], outcome["entry_id"], outcome["status"]) == ("already_carried", copy_id, "withdrawn")

    def test_a_reconfirmed_replacement_is_already_carried_but_a_manual_supersede_is_new(
        self, client, db_session, people, shop
    ):
        source = _source(client, db_session, people, shop)
        _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")])
        # A customer revision of unit A sends the source back for re-confirmation; still needed.
        shop["unit_a"].revision = "B"
        db_session.commit()
        db_session.query(PartChangeEntry).filter(PartChangeEntry.id == source["id"]).update(
            {"status": STATUS_NEEDS_RECONFIRMATION}, synchronize_session=False
        )
        db_session.commit()
        answered = client.post(
            f"{LOG}/{source['id']}/reconfirm",
            headers=_h(people, "admin"),
            json={"expected_version": source["version"], "decision": "still_needed", "reason": "Rev B keeps it"},
        )
        assert answered.status_code == 200, answered.text
        replacement = client.get(
            f"{LOG}/{answered.json()['superseded_by_entry_id']}", headers=_h(people, "admin")
        ).json()
        assert replacement["carried_from_entry_id"] is None  # reconfirm never inherits the link
        outcome = _carry(client, _h(people, "admin"), replacement, [_target(shop, "b31", "unit_b")]).json()["outcomes"][
            0
        ]
        assert outcome["outcome"] == "already_carried"

        # A DIFFERENT change that supersedes the replacement by hand is a new change: carried anew.
        other = _source(client, db_session, people, shop, description="Trim 2 in off the tab.")
        superseded = client.post(
            f"{LOG}/{replacement['id']}/supersede",
            headers=_h(people, "admin"),
            json={"expected_version": replacement["version"], "reason": "x", "superseded_by_entry_id": other["id"]},
        )
        assert superseded.status_code == 200, superseded.text
        outcome = _carry(client, _h(people, "admin"), other, [_target(shop, "b31", "unit_b")]).json()["outcomes"][0]
        assert outcome["outcome"] == "created"


class TestRace:
    def test_a_collision_is_retried_once_and_reports_the_winner(self, client, db_session, people, shop, monkeypatch):
        source = _source(client, db_session, people, shop)
        winner = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")]).json()["outcomes"][0]
        real = carrier._existing_copy
        calls = {"n": 0}

        def blind_first_attempt(*args, **kwargs):
            calls["n"] += 1
            return None if calls["n"] <= 2 else real(*args, **kwargs)

        monkeypatch.setattr(carrier, "_existing_copy", blind_first_attempt)
        response = _carry(
            client, _h(people, "manager"), source, [_target(shop, "b31", "unit_b"), _target(shop, "c29", "unit_c")]
        )
        assert response.status_code == 200, response.text
        outcomes = response.json()["outcomes"]
        assert [o["outcome"] for o in outcomes] == ["already_carried", "created"]
        assert outcomes[0]["entry_id"] == winner["entry_id"]
        assert [c.component_part_id for c in _copies(db_session, source["id"])] == [shop["b31"].id, shop["c29"].id]

    def test_a_second_collision_is_409_and_never_a_second_copy(self, client, db_session, people, shop, monkeypatch):
        source = _source(client, db_session, people, shop)
        _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")])
        monkeypatch.setattr(carrier, "_existing_copy", lambda *args, **kwargs: None)
        before = _state(db_session)
        response = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")])
        assert response.status_code == 409 and response.json()["detail"] == service.CONFLICT_DETAIL
        assert _state(db_session) == before

    def test_parts_are_locked_one_by_one_in_ascending_id_before_the_entry(self):
        lock_parts = inspect.getsource(carrier._lock_parts)
        assert "sorted(part_ids)" in lock_parts and ".with_for_update()" in lock_parts
        verb = inspect.getsource(carrier.carry_to_same_as)
        assert verb.index("_lock_parts(") < verb.index("_lock_entry_or_404(")
        assert verb.index("_require_engineering(") < verb.index("tenant_query(")

    def test_a_failed_required_audit_writes_no_copy(self, client, db_session, people, shop, monkeypatch):
        source = _source(client, db_session, people, shop)

        def boom(self, *args, **kwargs):
            raise AuditWriteError("down")

        monkeypatch.setattr(AuditService, "log_required", boom)
        before = _state(db_session)
        response = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")])
        assert response.status_code == 503 and response.json()["detail"] == service.REQUIRED_AUDIT_DETAIL
        assert _state(db_session) == before


# --------------------------------------------------------------------------- copies in the other verbs


def _carried(client, db_session, people, shop, *, author="admin", carrier_who="manager") -> tuple:
    source = _source(client, db_session, people, shop, who=author)
    outcome = _carry(client, _h(people, carrier_who), source, [_target(shop, "b31", "unit_b")]).json()["outcomes"][0]
    return source, client.get(f"{LOG}/{outcome['entry_id']}", headers=_h(people, "admin")).json()


class TestEditFreeze:
    def test_changing_or_clearing_the_component_of_a_copy_is_409(self, client, db_session, people, shop):
        _, copy = _carried(client, db_session, people, shop)
        before = _state(db_session)
        for change in ({"component_part_id": shop["c29"].id}, {"component_part_id": None}):
            response = client.patch(
                f"{LOG}/{copy['id']}", headers=_h(people, "admin"), json={"expected_version": 1, **change}
            )
            assert response.status_code == 409, response.text
            assert "cannot be changed" in response.json()["detail"]
        assert _state(db_session) == before

    def test_a_bom_line_naming_another_component_is_409_the_same_component_passes(
        self, client, db_session, people, shop
    ):
        _, copy = _carried(client, db_session, people, shop)
        other = _part(db_session, "TU-2000-B-50-1")
        bom = db_session.query(BOM).filter(BOM.part_id == shop["unit_b"].id).one()
        for component, find in ((other, "50"), (shop["b31"], "33")):
            db_session.add(
                BOMItem(
                    bom_id=bom.id,
                    component_part_id=component.id,
                    item_number=100 + int(find),
                    quantity=1.0,
                    item_type="make",
                    line_type="component",
                    find_number=find,
                    company_id=1,
                )
            )
        db_session.commit()
        other_line = db_session.query(BOMItem).filter(BOMItem.component_part_id == other.id).one()
        same_line = db_session.query(BOMItem).filter(BOMItem.find_number == "33").one()
        refused = client.patch(
            f"{LOG}/{copy['id']}",
            headers=_h(people, "admin"),
            json={"expected_version": 1, "bom_item_id": other_line.id},
        )
        assert refused.status_code == 409, refused.text
        passed = client.patch(
            f"{LOG}/{copy['id']}",
            headers=_h(people, "admin"),
            json={"expected_version": 1, "bom_item_id": same_line.id, "title": "Trim tab (B)"},
        )
        assert passed.status_code == 200, passed.text
        assert passed.json()["find_number"] == "33" and passed.json()["component_part_id"] == shop["b31"].id

    def test_a_non_copy_may_still_change_its_component(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        response = client.patch(
            f"{LOG}/{source['id']}",
            headers=_h(people, "admin"),
            json={"expected_version": 1, "bom_item_id": None, "component_part_id": shop["a30"].id},
        )
        assert response.status_code == 200, response.text


class TestVerifyIndependence:
    def test_the_carrier_and_the_sources_writers_cannot_verify_the_copy(self, client, db_session, people, shop):
        source, copy = _carried(client, db_session, people, shop, author="admin", carrier_who="manager")
        edited = client.patch(
            f"{LOG}/{source['id']}", headers=_h(people, "manager2"), json={"expected_version": 1, "title": "Tab"}
        )
        assert edited.status_code == 200, edited.text
        wo = _work_order(db_session, shop["unit_b"])
        body = {"expected_version": copy["version"], "work_order_id": wo.id}
        carrier_refusal = client.post(f"{LOG}/{copy['id']}/verify", headers=_h(people, "manager"), json=body)
        assert carrier_refusal.status_code == 403
        assert "recorded a change" in carrier_refusal.json()["detail"]
        for who in ("admin", "manager2"):
            response = client.post(f"{LOG}/{copy['id']}/verify", headers=_h(people, who), json=body)
            assert response.status_code == 403, (who, response.text)
            assert response.json()["detail"] == service.CARRIED_SOURCE_WRITER_DETAIL
        detail = client.get(f"{LOG}/{copy['id']}", headers=_h(people, "admin")).json()
        assert sorted(detail["carried_from_writer_ids"]) == sorted([people["admin"].id, people["manager2"].id])
        verified = client.post(f"{LOG}/{copy['id']}/verify", headers=_h(people, "supervisor"), json=body)
        assert verified.status_code == 200, verified.text

    def test_a_unit_a_job_cannot_verify_the_copy_but_the_parts_own_job_can(self, client, db_session, people, shop):
        _, copy = _carried(client, db_session, people, shop)
        unit_a_wo = _work_order(db_session, shop["unit_a"], unit="TU-1000-A")
        body = {"expected_version": copy["version"], "work_order_id": unit_a_wo.id}
        assert client.post(f"{LOG}/{copy['id']}/verify", headers=_h(people, "supervisor"), json=body).status_code == 422
        part_wo = _work_order(db_session, shop["b31"])
        body["work_order_id"] = part_wo.id
        assert client.post(f"{LOG}/{copy['id']}/verify", headers=_h(people, "quality"), json=body).status_code == 200

    def test_the_sources_writers_get_no_verify_prompt_and_no_inbox_row(self, client, db_session, people, shop):
        source, copy = _carried(client, db_session, people, shop, author="granted_supervisor", carrier_who="admin")
        event = (
            db_session.query(PartChangeEvent)
            .filter(PartChangeEvent.entry_id == copy["id"], PartChangeEvent.kind == "recorded")
            .one()
        )
        stub = type("Event", (), {"event_payload": {"entry_id": copy["id"]}, "entity_id": event.id})()
        audience = {u.id for u in notifications.change_verifiers(db_session, stub, 1)}
        assert people["supervisor"].id in audience and people["quality"].id in audience
        assert people["granted_supervisor"].id not in audience

        def inbox(user: User):
            response = client.get(f"{API}/operations-inbox/", headers=user_headers(user))
            assert response.status_code == 200, response.text
            return [i["source_id"] for i in response.json()["items"] if i["source_kind"] == "part_change_verification"]

        assert copy["id"] not in inbox(people["granted_supervisor"])
        assert source["id"] not in inbox(people["granted_supervisor"])
        assert copy["id"] in inbox(people["supervisor"])


class TestFloorFlagAndRevisions:
    def test_the_copy_flags_the_siblings_jobs_not_unit_as(self, client, db_session, people, shop):
        unit_a_wo = _work_order(db_session, shop["unit_a"], unit="TU-1000-A")
        unit_b_wo = _work_order(db_session, shop["unit_b"])
        part_wo = _work_order(db_session, shop["b31"])
        finished = _work_order(db_session, shop["b31"], status=WorkOrderStatus.COMPLETE)
        finished.actual_end = datetime(2020, 1, 1)
        db_session.commit()
        source, copy = _carried(client, db_session, people, shop)

        def flagged(wo):
            response = client.get(f"{LOG}/work-orders/{wo.id}/unverified", headers=_h(people, "supervisor"))
            assert response.status_code == 200, response.text
            return {item["id"] for item in response.json()["items"]}

        assert copy["id"] in flagged(unit_b_wo) and copy["id"] in flagged(part_wo)
        assert copy["id"] not in flagged(unit_a_wo) and source["id"] in flagged(unit_a_wo)
        assert copy["id"] not in flagged(finished)

    def test_the_siblings_customer_revision_sends_the_copy_back_and_reconfirm_is_not_a_copy(
        self, client, db_session, people, shop
    ):
        _, copy = _carried(client, db_session, people, shop)
        # PR 11: any revision change of unit B (here the plain New revision door) sends the copy back.
        bumped = client.post(
            f"/api/v1/parts/{shop['unit_b'].id}/revision",
            headers=_h(people, "admin"),
            json={"new_revision": "D", "reason": "Rev D"},
        )
        assert bumped.status_code == 200, bumped.text
        assert bumped.json()["carried_forward_entry_ids"] == [copy["id"]]
        answered = client.post(
            f"{LOG}/{copy['id']}/reconfirm",
            headers=_h(people, "admin"),
            json={"expected_version": copy["version"] + 1, "decision": "still_needed", "reason": "Still on rev D"},
        )
        assert answered.status_code == 200, answered.text
        replacement = db_session.get(PartChangeEntry, answered.json()["superseded_by_entry_id"])
        assert replacement.carried_from_entry_id is None and replacement.part_revision == "D"


def _reconfirmed_copy(client, db_session, people, shop, *, author="admin", carrier_who="manager") -> tuple:
    """A copy on unit B, sent back by a revision change of unit B and re-confirmed (by admin) into a
    replacement whose own ``carried_from_entry_id`` is NULL. Returns (source, copy, replacement)."""
    source, copy = _carried(client, db_session, people, shop, author=author, carrier_who=carrier_who)
    bumped = client.post(
        f"/api/v1/parts/{shop['unit_b'].id}/revision",
        headers=_h(people, "admin"),
        json={"new_revision": "D", "reason": "Rev D"},
    )
    assert bumped.status_code == 200, bumped.text
    answered = client.post(
        f"{LOG}/{copy['id']}/reconfirm",
        headers=_h(people, "admin"),
        json={"expected_version": copy["version"] + 1, "decision": "still_needed", "reason": "Still on rev D"},
    )
    assert answered.status_code == 200, answered.text
    replacement = client.get(f"{LOG}/{answered.json()['superseded_by_entry_id']}", headers=_h(people, "admin")).json()
    assert replacement["carried_from_entry_id"] is None
    return source, copy, replacement


class TestReconfirmedCopy:
    """A copy re-confirmed at a new revision is still a copy (review S1 / S2): read through its chain."""

    def test_its_replacement_is_not_carried_back_or_on(self, client, db_session, people, shop):
        source, _, replacement = _reconfirmed_copy(client, db_session, people, shop)
        before = _state(db_session)
        for member, unit in (("a29", "unit_a"), ("c29", "unit_c")):
            response = _carry(client, _h(people, "admin"), replacement, [_target(shop, member, unit)])
            assert response.status_code == 409, response.text
            assert response.json()["detail"] == carrier.COPY_SOURCE_DETAIL.format(
                label=replacement["label"], source=source["label"]
            )
        assert _state(db_session) == before
        assert len(_copies(db_session, source["id"])) == 1  # the original copy, nothing more

    def test_the_sources_writers_cannot_verify_its_replacement(self, client, db_session, people, shop):
        source, _, replacement = _reconfirmed_copy(
            client, db_session, people, shop, author="granted_supervisor", carrier_who="manager"
        )
        edited = client.patch(
            f"{LOG}/{source['id']}", headers=_h(people, "manager2"), json={"expected_version": 1, "title": "Tab"}
        )
        assert edited.status_code == 200, edited.text
        wo = _work_order(db_session, shop["unit_b"])
        body = {"expected_version": replacement["version"], "work_order_id": wo.id}
        for who in ("granted_supervisor", "manager2"):
            response = client.post(f"{LOG}/{replacement['id']}/verify", headers=_h(people, who), json=body)
            assert response.status_code == 403, (who, response.text)
            assert response.json()["detail"] == service.CARRIED_SOURCE_WRITER_DETAIL
        detail = client.get(f"{LOG}/{replacement['id']}", headers=_h(people, "admin")).json()
        assert sorted(detail["carried_from_writer_ids"]) == sorted(
            [people["granted_supervisor"].id, people["manager2"].id]
        )
        verified = client.post(f"{LOG}/{replacement['id']}/verify", headers=_h(people, "quality"), json=body)
        assert verified.status_code == 200, verified.text

    def test_the_sources_writers_get_no_prompt_and_no_inbox_row_for_its_replacement(
        self, client, db_session, people, shop
    ):
        _, _, replacement = _reconfirmed_copy(
            client, db_session, people, shop, author="granted_supervisor", carrier_who="manager"
        )
        event = (
            db_session.query(PartChangeEvent)
            .filter(PartChangeEvent.entry_id == replacement["id"], PartChangeEvent.kind == "recorded")
            .one()
        )
        stub = type("Event", (), {"event_payload": {"entry_id": replacement["id"]}, "entity_id": event.id})()
        audience = {u.id for u in notifications.change_verifiers(db_session, stub, 1)}
        assert people["supervisor"].id in audience and people["quality"].id in audience
        assert people["granted_supervisor"].id not in audience

        def inbox(user: User):
            response = client.get(f"{API}/operations-inbox/", headers=user_headers(user))
            assert response.status_code == 200, response.text
            return [i["source_id"] for i in response.json()["items"] if i["source_kind"] == "part_change_verification"]

        assert replacement["id"] not in inbox(people["granted_supervisor"])
        assert replacement["id"] in inbox(people["supervisor"])

    def test_a_plain_reconfirmed_change_is_not_a_copy(self, db_session, people, shop, client):
        source = _source(client, db_session, people, shop)
        entry = db_session.get(PartChangeEntry, source["id"])
        assert lineage.carried_source_id(db_session, 1, entry) is None
        assert lineage.carried_source_writer_ids(db_session, 1, entry) == set()


class TestProbeOrderAndObsolete:
    def test_re_carry_after_the_unit_stops_listing_the_member_is_already_carried(
        self, client, db_session, people, shop
    ):
        source = _source(client, db_session, people, shop)
        first = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")]).json()
        bom = db_session.query(BOM).filter(BOM.part_id == shop["unit_b"].id).one()
        db_session.query(BOMItem).filter(BOMItem.bom_id == bom.id).delete(synchronize_session=False)
        db_session.commit()
        before = _state(db_session)
        outcome = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")]).json()["outcomes"][0]
        assert (outcome["outcome"], outcome["entry_id"]) == ("already_carried", first["outcomes"][0]["entry_id"])
        assert _state(db_session) == before

    def test_an_active_but_obsolete_bom_builds_nothing(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        bom = db_session.query(BOM).filter(BOM.part_id == shop["unit_b"].id).one()
        bom.status = "obsolete"
        db_session.commit()
        before = _state(db_session)
        response = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")])
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == carrier.NO_ACTIVE_BOM_DETAIL.format(unit="TU-2000-B", part="TU-2000-B-31-2")
        assert _state(db_session) == before


def test_the_change_log_export_says_a_copy_was_carried(client, db_session, people, shop):
    source, copy = _carried(client, db_session, people, shop)
    sheet = load_change_log_sheet(db_session, 1, db_session.get(Part, shop["unit_b"].id), revision=None)
    row = next(r for r in sheet.entries if r.id == copy["id"])
    assert row.description == f"Trim 1 in off the tab. (carried from {source['label']})"
    sheet_a = load_change_log_sheet(db_session, 1, db_session.get(Part, shop["unit_a"].id), revision=None)
    assert next(r for r in sheet_a.entries if r.id == source["id"]).description == "Trim 1 in off the tab."


# --------------------------------------------------------------------------- test-engineer pass: the remaining brief rows


class TestTenantScope:
    def test_another_companys_unit_is_404_and_nothing_is_written(self, client, db_session, people, shop):
        source = _source(client, db_session, people, shop)
        foreign_unit = _part(db_session, "TU-9000-Z", "assembly", company_id=2)
        db_session.commit()
        before = _state(db_session)
        response = _carry(
            client,
            _h(people, "admin"),
            source,
            [_target(shop, "c29", "unit_c"), {"component_part_id": shop["b31"].id, "unit_part_id": foreign_unit.id}],
        )
        assert response.status_code == 404 and response.json()["detail"] == service.PART_NOT_FOUND
        assert _state(db_session) == before

    def test_a_copy_is_unreadable_by_another_company_and_foreign_links_never_surface(
        self, client, db_session, people, shop
    ):
        source, copy = _carried(client, db_session, people, shop)
        assert client.get(f"{LOG}/{copy['id']}", headers=_h(people, "other_admin")).status_code == 404
        # A company-2 row that names company 1's entry as its source cannot be made through the API (the carry
        # only ever reads its own company); written directly, neither side's detail may surface the other.
        foreign = PartChangeEntry(
            company_id=2,
            part_id=shop["outsider"].id,
            part_revision="A",
            kind="engineering_change",
            status="recorded",
            title="ZZ foreign",
            description="ZZ foreign copy",
            component_part_id=shop["outsider"].id,
            scope="all_units",
            author_id=people["other_admin"].id,
            occurred_on=company_today(db_session, 2),
            source="app",
            carried_from_entry_id=source["id"],
            created_by=people["other_admin"].id,
            updated_by=people["other_admin"].id,
        )
        db_session.add(foreign)
        db_session.commit()
        own = client.get(f"{LOG}/{source['id']}", headers=_h(people, "admin")).json()
        assert [row["entry_id"] for row in own["carried_to"]] == [copy["id"]]
        theirs = client.get(f"{LOG}/{foreign.id}", headers=_h(people, "other_admin")).json()
        assert theirs["carried_from"] is None and theirs["carried_from_writer_ids"] == []
        assert client.get(f"{LOG}/{source['id']}", headers=_h(people, "other_admin")).status_code == 404

    def test_the_copy_its_audit_row_and_its_notification_are_the_carriers_company(
        self, client, db_session, people, shop
    ):
        _, copy = _carried(client, db_session, people, shop)
        db_session.expire_all()
        assert db_session.get(PartChangeEntry, copy["id"]).company_id == 1
        audit = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "part_change_entry", AuditLog.resource_id == copy["id"])
            .one()
        )
        assert audit.company_id == 1 and audit.extra_data["carried_from_label"].startswith("CL-")
        event = (
            db_session.query(OperationalEvent)
            .filter(OperationalEvent.event_type == "part_change_recorded")
            .order_by(OperationalEvent.id.desc())
            .first()
        )
        assert event.company_id == 1 and event.event_payload["entry_id"] == copy["id"]


class TestNotificationAudience:
    def test_the_carrier_gets_no_verify_prompt_for_the_copy(self, client, db_session, people, shop):
        # A grant-holding Supervisor carries: they are in the verifier audience by role, but not for their copy.
        _, copy = _carried(client, db_session, people, shop, author="admin", carrier_who="granted_supervisor")
        event = (
            db_session.query(PartChangeEvent)
            .filter(PartChangeEvent.entry_id == copy["id"], PartChangeEvent.kind == "recorded")
            .one()
        )
        stub = type("Event", (), {"event_payload": {"entry_id": copy["id"]}, "entity_id": event.id})()
        audience = {u.id for u in notifications.change_verifiers(db_session, stub, 1)}
        assert people["granted_supervisor"].id not in audience
        assert {people["supervisor"].id, people["quality"].id} <= audience


class TestVerifyReachOfACopy:
    def test_the_sources_laser_work_order_cannot_verify_the_copy(self, client, db_session, people, shop):
        from tests.api.test_part_change_log import _nest

        laser = WorkOrder(
            work_order_number=f"WO-ZZ-L{_next():05d}",
            part_id=None,
            work_order_type="laser_cutting",
            quantity_ordered=1,
            status=WorkOrderStatus.RELEASED,
            priority=3,
            company_id=1,
        )
        db_session.add(laser)
        db_session.commit()
        nest = _nest(db_session, laser)
        source = _source(client, db_session, people, shop, laser_nest_id=nest.id)
        outcome = _carry(client, _h(people, "manager"), source, [_target(shop, "b31", "unit_b")]).json()["outcomes"][0]
        copy = db_session.get(PartChangeEntry, outcome["entry_id"])
        assert copy.laser_nest_id is None
        body = {"expected_version": copy.version, "work_order_id": laser.id}
        refused = client.post(f"{LOG}/{copy.id}/verify", headers=_h(people, "supervisor"), json=body)
        assert refused.status_code == 422, refused.text
        # The source itself still verifies there: the nest is the source's, not the copy's.
        body = {"expected_version": source["version"], "work_order_id": laser.id}
        assert (
            client.post(f"{LOG}/{source['id']}/verify", headers=_h(people, "supervisor"), json=body).status_code == 200
        )


class TestCommitPaths:
    def test_the_collision_classifier_matches_only_the_carried_from_index(self):
        from sqlalchemy.exc import IntegrityError

        from app.api.endpoints import part_change_log as router

        def error(text: str) -> IntegrityError:
            return IntegrityError("INSERT", {}, Exception(text))

        postgres = error('duplicate key value violates unique constraint "uq_part_change_entries_company_carried_from"')
        sqlite = error(
            "UNIQUE constraint failed: part_change_entries.company_id, part_change_entries.carried_from_entry_id, "
            "part_change_entries.component_part_id"
        )
        request_key = error("UNIQUE constraint failed: part_change_entries.company_id, part_change_entries.request_key")
        assert router._is_carry_collision(postgres) and router._is_carry_collision(sqlite)
        assert not router._is_carry_collision(request_key)
        assert not router._is_request_key_collision(postgres) and not router._is_request_key_collision(sqlite)

    def test_any_other_integrity_error_is_409_without_a_retry(self, client, db_session, people, shop, monkeypatch):
        from sqlalchemy.exc import IntegrityError

        source = _source(client, db_session, people, shop)
        calls = {"n": 0}

        def broken(*args, **kwargs):
            calls["n"] += 1
            raise IntegrityError("INSERT", {}, Exception("FOREIGN KEY constraint failed"))

        monkeypatch.setattr(carrier, "carry_to_same_as", broken)
        before = _state(db_session)
        response = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")])
        assert response.status_code == 409 and response.json()["detail"] == service.CONFLICT_DETAIL
        assert calls["n"] == 1
        assert _state(db_session) == before

    def test_a_source_moved_between_the_unlocked_read_and_the_lock_is_stale(
        self, client, db_session, people, shop, monkeypatch
    ):
        source = _source(client, db_session, people, shop)
        real = service._lock_entry_or_404

        def moved(db, company_id, entry_id):
            entry = real(db, company_id, entry_id)
            entry.component_part_id = shop["a30"].id  # as if edited after the unlocked read
            return entry

        monkeypatch.setattr(service, "_lock_entry_or_404", moved)
        before = _state(db_session)
        response = _carry(client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b")])
        assert response.status_code == 409 and response.json()["detail"] == service.STALE_DETAIL
        assert _state(db_session) == before
        assert db_session.get(PartChangeEntry, source["id"]).component_part_id == shop["a29"].id

    def test_a_failed_required_audit_leaves_no_notification_either(self, client, db_session, people, shop, monkeypatch):
        source = _source(client, db_session, people, shop)

        def boom(self, *args, **kwargs):
            raise AuditWriteError("down")

        monkeypatch.setattr(AuditService, "log_required", boom)
        db_session.expire_all()
        events_before = db_session.query(OperationalEvent).count()
        response = _carry(
            client, _h(people, "admin"), source, [_target(shop, "b31", "unit_b"), _target(shop, "c29", "unit_c")]
        )
        assert response.status_code == 503
        db_session.expire_all()
        assert db_session.query(OperationalEvent).count() == events_before
        assert _copies(db_session, source["id"]) == []


# --------------------------------------------------------------------------- PR 11: every bump carries


def _door_bump(client, people, part: Part, label: str) -> dict:
    """``POST /parts/{id}/revision`` (the plain New revision door), which since PR 11 carries."""
    response = client.post(
        f"{API}/parts/{part.id}/revision",
        headers=_h(people, "admin"),
        json={"new_revision": label, "reason": f"Customer drawing rev {label}"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _still_needed(client, people, entry_id: int) -> dict:
    current = client.get(f"{LOG}/{entry_id}", headers=_h(people, "admin")).json()
    answered = client.post(
        f"{LOG}/{entry_id}/reconfirm",
        headers=_h(people, "admin"),
        json={"expected_version": current["version"], "decision": "still_needed", "reason": "Still on the new rev"},
    )
    assert answered.status_code == 200, answered.text
    return client.get(f"{LOG}/{answered.json()['superseded_by_entry_id']}", headers=_h(people, "admin")).json()


class TestEveryBumpLengthensTheChain:
    """PR 11 brief test 12 (owner Q10 / Q12): the 10b chain walk stays transitive across plain bumps, and a
    re-confirmed copy is still a copy (10b's ``carried_source_id``), so it is never laundered into a second record."""

    def test_multi_hop_chain_and_the_laundered_copy(self, client, db_session, people, shop):
        source, copy = _carried(client, db_session, people, shop)

        # Unit A moves twice through the plain door; each time the change is re-confirmed.
        assert _door_bump(client, people, shop["unit_a"], "B")["carried_forward_entry_ids"] == [source["id"]]
        second = _still_needed(client, people, source["id"])
        assert _door_bump(client, people, shop["unit_a"], "C")["carried_forward_entry_ids"] == [second["id"]]
        third = _still_needed(client, people, second["id"])

        def outcome_for(entry: dict, member: str, unit: str) -> dict:
            response = _carry(client, _h(people, "admin"), entry, [_target(shop, member, unit)])
            assert response.status_code == 200, response.text
            return response.json()["outcomes"][0]

        # Two hops back to S, whose copy C1 already holds unit B's slot.
        before = _state(db_session)
        found = outcome_for(third, "b31", "unit_b")
        assert (found["outcome"], found["entry_id"]) == ("already_carried", copy["id"])
        assert _state(db_session) == before

        # Unit B moves too: C1 goes back for re-confirmation and its replacement has no carried-from link.
        assert _door_bump(client, people, shop["unit_b"], "D")["carried_forward_entry_ids"] == [copy["id"]]
        copy_again = _still_needed(client, people, copy["id"])
        assert copy_again["carried_from_entry_id"] is None
        found = outcome_for(third, "b31", "unit_b")
        assert found["outcome"] == "already_carried"

        # Laundering: the re-confirmed copy cannot be carried back to unit A, where S's change already is.
        before = _state(db_session)
        refused = _carry(client, _h(people, "admin"), copy_again, [_target(shop, "a29", "unit_a")])
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"] == carrier.COPY_SOURCE_DETAIL.format(
            label=copy_again["label"], source=source["label"]
        )
        assert _state(db_session) == before

    def test_the_chain_walk_reaches_past_twenty_hops(self, client, db_session, people, shop):
        from app.services.part_change_lineage import CHAIN_MAX_HOPS, reconfirm_chain

        assert CHAIN_MAX_HOPS == 100
        entry = _source(client, db_session, people, shop)
        first_id = entry["id"]
        for hop in range(25):
            _door_bump(client, people, shop["unit_a"], f"R{hop}")
            entry = _still_needed(client, people, entry["id"])
        db_session.expire_all()
        chain = reconfirm_chain(db_session, 1, db_session.get(PartChangeEntry, entry["id"]))
        assert len(chain) == 26 and chain[-1].id == first_id
