"""The part change log (migration 142): ``/parts/{id}/change-log`` and ``/part-change-log/...``.

Drives the real routes:

* **Gates** -- recording an engineering change and every engineering verb (edit, respond,
  implemented, withdraw, supersede) pass Admin / Manager / Platform Admin and the Engineering
  grant and refuse everyone else; a floor suggestion is open to every person (Operator, Viewer,
  Shipping); verify is Supervisor / Quality / Admin / Manager by ROLE only (a superuser flag on an
  Operator, and the Platform Admin role, are refused), never the author and never anyone who wrote
  or edited the entry.
* **Kind x status** -- every verb's allowed and refused starting statuses, and the decision moves.
* **Access** -- every FK is checked against the active company (404), a restricted document's title
  is never echoed to a caller who cannot open it, and every writer refuses an API token 403 before
  anything is written (enumerated against the MCP exclusion set and the live routes).
* **Integrity** -- a failed required audit rolls back the entry and its event (503), a stale
  ``expected_version`` is 409, and the hard-delete doors refuse a referenced work order and part.

Every name and value here is synthetic (ZZ-100-TEST-A, TU-1000-A, initials xyz).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Dict

import pytest
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_PART_CHANGE
from app.main import app
from app.mcp.catalog import EXCLUDED_OPERATIONS, PART_CHANGE_IMPORT_OPERATIONS, PART_CHANGE_JUDGMENT_OPERATIONS
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.document import Document, DocumentType
from app.models.engineering_change import ECOType, EngineeringChangeOrder
from app.models.laser_nest import LaserNest, LaserNestPackage
from app.models.laser_nest_revision import LaserNestRevision
from app.models.part import Part
from app.models.part_change import PartChangeEntry, PartChangeEvent
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.services.audit_service import AuditService, AuditWriteError
from tests.api.kiosk_test_helpers import _next, ensure_company, make_user, user_headers

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"
LOG = f"{API}/part-change-log"
TODAY = date(2026, 12, 10)


# --------------------------------------------------------------------------- fixtures


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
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


def _h(people, key):
    return user_headers(people[key])


def _part(db: Session, *, company_id: int = 1, revision: str = "A", part_type: str = "manufactured") -> Part:
    ensure_company(db, company_id)
    n = _next()
    part = Part(
        part_number=f"ZZ-{n:03d}-TEST-A",
        name=f"Test unit {n}",
        part_type=part_type,
        unit_of_measure="each",
        revision=revision,
        is_active=True,
        company_id=company_id,
    )
    db.add(part)
    db.commit()
    return part


def _bom_line(db: Session, part: Part, *, find_number: str = "7-2") -> BOMItem:
    component = _part(db, company_id=part.company_id)
    bom = db.query(BOM).filter(BOM.part_id == part.id).first()
    if bom is None:
        bom = BOM(part_id=part.id, revision="A", status="released", company_id=part.company_id)
        db.add(bom)
        db.flush()
    item = BOMItem(
        bom_id=bom.id,
        component_part_id=component.id,
        item_number=10 + _next(),
        quantity=1,
        item_type="make",
        find_number=find_number,
        company_id=part.company_id,
    )
    db.add(item)
    db.commit()
    return item


def _work_order(
    db: Session,
    part: Part,
    *,
    unit: str | None = "TU-1000-A",
    deleted: bool = False,
    status: WorkOrderStatus = WorkOrderStatus.RELEASED,
) -> WorkOrder:
    work_order = WorkOrder(
        work_order_number=f"WO-ZZ-{_next():05d}",
        part_id=part.id,
        quantity_ordered=1,
        status=status,
        priority=3,
        unit_number=unit,
        company_id=part.company_id,
        is_deleted=deleted,
    )
    db.add(work_order)
    db.commit()
    return work_order


def _document(db: Session, *, company_id: int = 1, access_level: str = "standard", title: str = "ZZ DXF") -> Document:
    ensure_company(db, company_id)
    document = Document(
        document_number=f"DOC-ZZ-{_next():05d}",
        title=title,
        document_type=DocumentType.DRAWING,
        access_level=access_level,
        company_id=company_id,
    )
    db.add(document)
    db.commit()
    return document


def _eco(db: Session, people, *, company_id: int = 1) -> EngineeringChangeOrder:
    requester = people["admin"] if company_id == 1 else people["other_admin"]
    eco = EngineeringChangeOrder(
        eco_number=f"ECO-ZZ-{_next():05d}",
        title="Test ECO",
        description="Test",
        eco_type=ECOType.DESIGN_CHANGE,
        reason_for_change="Test",
        requested_by=requester.id,
        company_id=company_id,
    )
    db.add(eco)
    db.commit()
    return eco


def _nest(db: Session, work_order: WorkOrder) -> LaserNest:
    package = LaserNestPackage(
        company_id=work_order.company_id,
        child_work_order_id=work_order.id,
        package_name="Pkg",
        import_status="imported",
    )
    db.add(package)
    db.flush()
    nest = LaserNest(company_id=work_order.company_id, package_id=package.id, nest_name="Nest 1", planned_runs=1)
    db.add(nest)
    db.commit()
    return nest


def _nest_revision(db: Session, nest: LaserNest) -> LaserNestRevision:
    revision = LaserNestRevision(
        company_id=nest.company_id,
        subject_type="work_order_nest",
        laser_nest_id=nest.id,
        nest_label="Nest 1",
        previous_revision_label="A",
        revision_label="B",
        reason_code="program_optimized",
        change_notes="Tighter nest",
        changed_fields={},
    )
    db.add(revision)
    db.commit()
    return revision


def _record(client, people, part, *, who="admin", kind="engineering_change", **extra):
    body = {"kind": kind, "part_id": part.id, "description": "Trim 1 in off item 7-2 on the DXF.", **extra}
    return client.post(LOG, headers=_h(people, who), json=body)


def _recorded(client, people, part, **extra) -> dict:
    response = _record(client, people, part, **extra)
    assert response.status_code == 201, response.text
    return response.json()


def _audit_rows(db: Session, entry_id: int):
    return (
        db.query(AuditLog)
        .filter(AuditLog.resource_type == "part_change_entry", AuditLog.resource_id == entry_id)
        .order_by(AuditLog.id)
        .all()
    )


def _counts(db: Session):
    db.expire_all()
    return db.query(PartChangeEntry).count(), db.query(PartChangeEvent).count()


def _api_token_headers(client, people, holder: User) -> dict:
    response = client.post(
        f"{API}/api-tokens/", json={"user_id": holder.id, "label": "bot"}, headers=_h(people, "admin")
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['token']}", "X-Requested-With": "XMLHttpRequest"}


# --------------------------------------------------------------------------- record


class TestRecord:
    def test_an_engineering_change_snapshots_the_part_and_writes_an_event_and_a_required_audit(
        self, client, db_session, people
    ):
        part = _part(db_session, revision="0")
        body = _recorded(client, people, part, title="Shorten item 7-2")
        assert body["label"] == f"CL-{body['id']:04d}"
        assert (body["kind"], body["status"], body["part_revision"], body["scope"]) == (
            "engineering_change",
            "recorded",
            "0",
            "all_units",
        )
        assert body["author_id"] == people["admin"].id and body["source"] == "app" and body["version"] == 1
        assert [event["kind"] for event in body["events"]] == ["recorded"]
        rows = _audit_rows(db_session, body["id"])
        assert [row.action for row in rows] == ["CREATE"]
        assert rows[0].resource_identifier == body["label"]

    @pytest.mark.parametrize("who", ["admin", "manager", "platform_admin", "granted_operator", "granted_supervisor"])
    def test_engineering_change_passes_admin_manager_and_the_grant(self, client, db_session, people, who):
        assert _record(client, people, _part(db_session), who=who).status_code == 201

    @pytest.mark.parametrize("who", ["supervisor", "quality", "operator", "viewer", "shipping"])
    def test_engineering_change_refuses_everyone_else(self, client, db_session, people, who):
        before = _counts(db_session)
        assert _record(client, people, _part(db_session), who=who).status_code == 403
        assert _counts(db_session) == before

    @pytest.mark.parametrize("who", ["operator", "viewer", "shipping", "supervisor", "quality", "admin"])
    def test_any_person_may_raise_a_floor_suggestion(self, client, db_session, people, who):
        response = _record(client, people, _part(db_session), who=who, kind="floor_suggestion")
        assert response.status_code == 201, response.text
        assert response.json()["status"] == "open"

    def test_a_bom_line_snapshots_its_find_number_and_component(self, client, db_session, people):
        part = _part(db_session)
        item = _bom_line(db_session, part, find_number="29-2")
        body = _recorded(client, people, part, bom_item_id=item.id)
        assert (body["find_number"], body["component_part_id"], body["bom_item_id"]) == (
            "29-2",
            item.component_part_id,
            item.id,
        )
        mismatch = _record(client, people, part, bom_item_id=item.id, find_number="30")
        assert mismatch.status_code == 422

    def test_a_deleted_bom_line_leaves_the_entry_with_its_find_number(self, client, db_session, people):
        part = _part(db_session)
        item = _bom_line(db_session, part, find_number="18a")
        body = _recorded(client, people, part, bom_item_id=item.id)
        db_session.delete(item)
        db_session.commit()
        db_session.expire_all()
        entry = db_session.get(PartChangeEntry, body["id"])
        assert entry.find_number == "18a"
        assert client.get(f"{LOG}/{body['id']}", headers=_h(people, "admin")).json()["find_number"] == "18a"

    def test_another_parts_bom_line_is_404(self, client, db_session, people):
        part, other = _part(db_session), _part(db_session)
        item = _bom_line(db_session, other)
        assert _record(client, people, part, bom_item_id=item.id).status_code == 404

    def test_this_unit_only_needs_a_unit_and_a_work_order_supplies_one(self, client, db_session, people):
        part = _part(db_session)
        assert _record(client, people, part, scope="this_unit_only").status_code == 422
        work_order = _work_order(db_session, part, unit="TU-1000-A")
        body = _recorded(client, people, part, scope="this_unit_only", work_order_id=work_order.id)
        assert body["unit_number"] == "TU-1000-A"
        assert _record(client, people, part, work_order_id=work_order.id, unit_number="TU-9999-Z").status_code == 422

    def test_a_future_date_is_422_and_unknown_fields_are_refused(self, client, db_session, people):
        part = _part(db_session)
        assert _record(client, people, part, occurred_on="2999-01-01").status_code == 422
        assert _record(client, people, part, source="import").status_code == 422
        assert _record(client, people, part, legacy_initials="xyz").status_code == 422

    def test_a_part_with_no_revision_is_refused_rather_than_given_one(self, client, db_session, people):
        part = _part(db_session, revision="A")
        part.revision = None
        db_session.commit()
        before = _counts(db_session)
        response = _record(client, people, part)
        assert response.status_code == 409 and "revision" in response.json()["detail"]
        assert _counts(db_session) == before

    def test_editing_only_the_unit_rechecks_it_against_the_linked_work_order(self, client, db_session, people):
        part = _part(db_session)
        work_order = _work_order(db_session, part, unit="TU-1000-A")
        body = _recorded(client, people, part, work_order_id=work_order.id)
        assert body["unit_number"] == "TU-1000-A"
        response = client.patch(
            f"{LOG}/{body['id']}", headers=_h(people, "admin"), json={"expected_version": 1, "unit_number": "TU-2000-B"}
        )
        assert response.status_code == 422, response.text
        db_session.expire_all()
        assert db_session.get(PartChangeEntry, body["id"]).unit_number == "TU-1000-A"

    def test_a_nest_copied_from_its_revision_must_be_live(self, client, db_session, people):
        part = _part(db_session)
        nest = _nest(db_session, _work_order(db_session, part))
        revision = _nest_revision(db_session, nest)
        nest.is_deleted = True
        db_session.commit()
        response = _record(client, people, part, laser_nest_revision_id=revision.id)
        assert response.status_code == 404 and response.json()["detail"] == "Laser nest not found"

    def test_a_deleted_part_is_404(self, client, db_session, people):
        part = _part(db_session)
        part.is_deleted = True
        db_session.commit()
        assert _record(client, people, part).status_code == 404


# --------------------------------------------------------------------------- tenant checks


class TestTenantChecks:
    @pytest.mark.parametrize(
        "field",
        [
            "part",
            "bom_item_id",
            "component_part_id",
            "laser_nest_id",
            "laser_nest_revision_id",
            "document_id",
            "work_order_id",
            "eco_id",
        ],
    )
    def test_another_companys_record_is_404_and_nothing_is_written(self, client, db_session, people, field):
        part = _part(db_session)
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
        before = _counts(db_session)
        if field == "part":
            response = _record(client, people, foreign)
        else:
            response = _record(client, people, part, **{field: ids[field]()})
        assert response.status_code == 404, response.text
        assert _counts(db_session) == before

    def test_same_company_links_resolve(self, client, db_session, people):
        part = _part(db_session)
        work_order = _work_order(db_session, part)
        nest = _nest(db_session, work_order)
        revision = _nest_revision(db_session, nest)
        document = _document(db_session)
        eco = _eco(db_session, people)
        body = _recorded(
            client,
            people,
            part,
            laser_nest_revision_id=revision.id,
            document_id=document.id,
            work_order_id=work_order.id,
            eco_id=eco.id,
        )
        assert body["laser_nest_id"] == nest.id  # adopted from the revision
        assert (body["document_title"], body["work_order_number"], body["eco_number"]) == (
            "ZZ DXF",
            work_order.work_order_number,
            eco.eco_number,
        )

    def test_a_deleted_work_order_is_404(self, client, db_session, people):
        part = _part(db_session)
        work_order = _work_order(db_session, part, deleted=True)
        assert _record(client, people, part, work_order_id=work_order.id).status_code == 404

    def test_another_companys_entry_is_404_on_read_and_write(self, client, db_session, people):
        body = _recorded(client, people, _part(db_session))
        other = user_headers(people["other_admin"])
        assert client.get(f"{LOG}/{body['id']}", headers=other).status_code == 404
        response = client.post(
            f"{LOG}/{body['id']}/withdraw", headers=other, json={"expected_version": 1, "reason": "x"}
        )
        assert response.status_code == 404
        assert client.get(f"{LOG}?part_id={body['part_id']}", headers=other).json()["total"] == 0


class TestRestrictedDocument:
    def test_a_restricted_title_is_never_echoed_to_a_caller_who_cannot_open_it(self, client, db_session, people):
        part = _part(db_session)
        document = _document(db_session, access_level="restricted", title="ZZ secret drawing")
        body = _recorded(client, people, part, document_id=document.id)
        assert body["document_title"] == "ZZ secret drawing"  # Admin may open it
        for path in (f"{API}/parts/{part.id}/change-log", LOG, f"{LOG}/{body['id']}"):
            response = client.get(path, headers=_h(people, "operator"))
            assert response.status_code == 200, response.text
            assert "ZZ secret drawing" not in response.text

    def test_a_restricted_document_id_is_withheld_from_the_entry_and_its_events(self, client, db_session, people):
        part = _part(db_session)
        hidden = _document(db_session, access_level="restricted", title="ZZ secret drawing")
        shown = _document(db_session, title="ZZ open drawing")
        body = _recorded(client, people, part, document_id=hidden.id)
        edited = client.patch(
            f"{LOG}/{body['id']}", headers=_h(people, "admin"), json={"expected_version": 1, "document_id": shown.id}
        )
        assert edited.status_code == 200, edited.text
        # Point it back at the hidden document so both the entry and an edit pair name it.
        edited = client.patch(
            f"{LOG}/{body['id']}", headers=_h(people, "admin"), json={"expected_version": 2, "document_id": hidden.id}
        )
        assert edited.status_code == 200, edited.text

        admin = client.get(f"{LOG}/{body['id']}", headers=_h(people, "admin")).json()
        assert admin["document_id"] == hidden.id
        assert [e["changes"].get("document_id") for e in admin["events"]] == [
            hidden.id,
            [hidden.id, shown.id],
            [shown.id, hidden.id],
        ]

        operator = client.get(f"{LOG}/{body['id']}", headers=_h(people, "operator")).json()
        assert (operator["document_id"], operator["document_title"]) == (None, None)
        assert [e["changes"].get("document_id") for e in operator["events"]] == [
            None,
            [None, shown.id],
            [shown.id, None],
        ]
        listed = client.get(f"{LOG}?part_id={part.id}", headers=_h(people, "operator")).json()["items"]
        assert [row["document_id"] for row in listed] == [None]
        part_log = client.get(f"{API}/parts/{part.id}/change-log", headers=_h(people, "operator")).json()["items"]
        assert [row["document_id"] for row in part_log] == [None]

    def test_an_operator_cannot_link_a_restricted_document(self, client, db_session, people):
        part = _part(db_session)
        document = _document(db_session, access_level="restricted")
        response = _record(client, people, part, who="operator", kind="floor_suggestion", document_id=document.id)
        assert response.status_code == 404


# --------------------------------------------------------------------------- engineering verbs


def _post(client, people, entry_id, verb, who="admin", **body):
    return client.post(f"{LOG}/{entry_id}/{verb}", headers=_h(people, who), json=body)


def _suggestion(client, people, db_session, who="operator") -> dict:
    return _recorded(client, people, _part(db_session), who=who, kind="floor_suggestion")


class TestEditAndRespond:
    def test_edit_while_recorded_writes_an_edited_event_and_bumps_the_version(self, client, db_session, people):
        body = _recorded(client, people, _part(db_session))
        response = client.patch(
            f"{LOG}/{body['id']}", headers=_h(people, "manager"), json={"expected_version": 1, "title": "New title"}
        )
        assert response.status_code == 200, response.text
        edited = response.json()
        assert edited["title"] == "New title" and edited["version"] == 2
        assert [event["kind"] for event in edited["events"]] == ["recorded", "edited"]
        assert edited["events"][1]["changes"] == {"title": [None, "New title"]}

    def test_an_unchanged_edit_writes_nothing(self, client, db_session, people):
        body = _recorded(client, people, _part(db_session), title="Same")
        response = client.patch(
            f"{LOG}/{body['id']}", headers=_h(people, "admin"), json={"expected_version": 1, "title": "Same"}
        )
        assert response.status_code == 200 and response.json()["version"] == 1
        assert len(_audit_rows(db_session, body["id"])) == 1

    def test_a_stale_version_is_409(self, client, db_session, people):
        body = _recorded(client, people, _part(db_session))
        response = client.patch(
            f"{LOG}/{body['id']}", headers=_h(people, "admin"), json={"expected_version": 7, "title": "x"}
        )
        assert response.status_code == 409

    @pytest.mark.parametrize("who", ["supervisor", "operator", "quality"])
    def test_edit_and_respond_refuse_non_engineers(self, client, db_session, people, who):
        body = _suggestion(client, people, db_session)
        assert (
            client.patch(f"{LOG}/{body['id']}", headers=_h(people, who), json={"expected_version": 1, "title": "x"})
        ).status_code == 403
        assert (
            _post(client, people, body["id"], "respond", who, expected_version=1, response_text="ok").status_code == 403
        )

    def test_the_granted_operator_may_respond(self, client, db_session, people):
        body = _suggestion(client, people, db_session)
        response = _post(
            client, people, body["id"], "respond", "granted_operator", expected_version=1, response_text="Looking"
        )
        assert response.status_code == 200, response.text

    def test_decision_moves(self, client, db_session, people):
        body = _suggestion(client, people, db_session)
        version = 1
        for decision, expected in (
            ("under_review", 200),
            ("approved", 200),
            ("rejected", 200),
            ("under_review", 200),
            ("approved", 200),
        ):
            response = _post(
                client, people, body["id"], "respond", expected_version=version, response_text="r", decision=decision
            )
            assert response.status_code == expected, (decision, response.text)
            version = response.json()["version"]
            assert response.json()["status"] == decision
            assert response.json()["response_text"] == "r"
        # A response with no decision keeps the status.
        response = _post(client, people, body["id"], "respond", expected_version=version, response_text="note")
        assert response.status_code == 200 and response.json()["status"] == "approved"

    def test_open_cannot_be_re_opened_and_an_engineering_change_is_not_responded_to(self, client, db_session, people):
        change = _recorded(client, people, _part(db_session))
        assert _post(client, people, change["id"], "respond", expected_version=1, response_text="x").status_code == 409
        suggestion = _suggestion(client, people, db_session)
        assert (
            _post(
                client, people, suggestion["id"], "respond", expected_version=1, response_text="x", decision="open"
            ).status_code
            == 422
        )

    def test_edit_refused_once_decided(self, client, db_session, people):
        body = _suggestion(client, people, db_session)
        _post(client, people, body["id"], "respond", expected_version=1, response_text="r", decision="approved")
        response = client.patch(
            f"{LOG}/{body['id']}", headers=_h(people, "admin"), json={"expected_version": 2, "title": "x"}
        )
        assert response.status_code == 409


class TestImplemented:
    def _pair(self, client, people, db_session):
        part = _part(db_session)
        suggestion = _recorded(client, people, part, who="operator", kind="floor_suggestion")
        change = _recorded(client, people, part)
        return part, suggestion, change

    def test_implemented_by_a_same_part_change(self, client, db_session, people):
        _, suggestion, change = self._pair(client, people, db_session)
        response = _post(
            client, people, suggestion["id"], "implemented", expected_version=1, implemented_by_entry_id=change["id"]
        )
        assert response.status_code == 200, response.text
        assert (response.json()["status"], response.json()["implemented_by_entry_id"]) == ("implemented", change["id"])
        # Implemented is terminal.
        assert (
            _post(client, people, suggestion["id"], "respond", expected_version=2, response_text="x").status_code == 409
        )

    def test_refusals(self, client, db_session, people):
        part, suggestion, change = self._pair(client, people, db_session)
        other_part_change = _recorded(client, people, _part(db_session))
        another_suggestion = _recorded(client, people, part, who="operator", kind="floor_suggestion")
        for target, status in (
            (other_part_change["id"], 422),
            (another_suggestion["id"], 422),
            (suggestion["id"], 422),
            (999999, 404),
        ):
            response = _post(
                client, people, suggestion["id"], "implemented", expected_version=1, implemented_by_entry_id=target
            )
            assert response.status_code == status, (target, response.text)
        _post(client, people, change["id"], "withdraw", expected_version=1, reason="wrong")
        response = _post(
            client, people, suggestion["id"], "implemented", expected_version=1, implemented_by_entry_id=change["id"]
        )
        assert response.status_code == 409
        # An engineering change cannot be marked implemented; a rejected suggestion cannot either.
        fresh = _recorded(client, people, part)
        assert (
            _post(client, people, fresh["id"], "implemented", expected_version=1, implemented_by_entry_id=fresh["id"])
        ).status_code == 409
        _post(client, people, suggestion["id"], "respond", expected_version=1, response_text="no", decision="rejected")
        assert (
            _post(
                client, people, suggestion["id"], "implemented", expected_version=2, implemented_by_entry_id=fresh["id"]
            )
        ).status_code == 409


class TestWithdrawAndSupersede:
    def test_withdraw_needs_a_reason_and_keeps_the_entry(self, client, db_session, people):
        body = _recorded(client, people, _part(db_session))
        assert _post(client, people, body["id"], "withdraw", expected_version=1, reason="  ").status_code == 422
        response = _post(client, people, body["id"], "withdraw", expected_version=1, reason="Duplicate")
        assert response.status_code == 200 and response.json()["status"] == "withdrawn"
        assert response.json()["events"][-1]["kind"] == "withdrawn"
        assert _post(client, people, body["id"], "withdraw", expected_version=2, reason="again").status_code == 409
        assert client.get(f"{LOG}/{body['id']}", headers=_h(people, "viewer")).status_code == 200

    def test_a_floor_suggestion_is_not_withdrawn(self, client, db_session, people):
        body = _suggestion(client, people, db_session)
        assert _post(client, people, body["id"], "withdraw", expected_version=1, reason="x").status_code == 409

    def test_supersede_by_a_newer_change(self, client, db_session, people):
        part = _part(db_session)
        old, new = _recorded(client, people, part), _recorded(client, people, part)
        response = _post(
            client,
            people,
            old["id"],
            "supersede",
            expected_version=1,
            reason="Replaced",
            superseded_by_entry_id=new["id"],
        )
        assert response.status_code == 200, response.text
        assert (response.json()["status"], response.json()["superseded_by_entry_id"]) == ("superseded", new["id"])
        assert (
            _post(client, people, new["id"], "supersede", "supervisor", expected_version=1, reason="x").status_code
            == 403
        )

    def test_the_supersession_chain_never_points_at_a_retired_change_or_loops(self, client, db_session, people):
        part = _part(db_session)
        old, new, newest = (_recorded(client, people, part) for _ in range(3))
        assert (
            _post(
                client, people, old["id"], "supersede", expected_version=1, reason="r", superseded_by_entry_id=new["id"]
            ).status_code
            == 200
        )
        # B cannot be superseded by A: A is already retired (and naming A would loop the chain).
        response = _post(
            client, people, new["id"], "supersede", expected_version=1, reason="r", superseded_by_entry_id=old["id"]
        )
        assert response.status_code == 409 and "superseded" in response.json()["detail"]
        # A third change cannot point at the superseded one either.
        response = _post(
            client, people, newest["id"], "supersede", expected_version=1, reason="r", superseded_by_entry_id=old["id"]
        )
        assert response.status_code == 409
        # A floor suggestion cannot be implemented by a superseded change.
        suggestion = _recorded(client, people, part, who="operator", kind="floor_suggestion")
        response = _post(
            client, people, suggestion["id"], "implemented", expected_version=1, implemented_by_entry_id=old["id"]
        )
        assert response.status_code == 409
        assert db_session.get(PartChangeEntry, newest["id"]).status == "recorded"


# --------------------------------------------------------------------------- verify


class TestVerify:
    def _change(self, client, people, db_session, **extra):
        part = _part(db_session)
        body = _recorded(client, people, part, who="manager", **extra)
        return part, body

    @pytest.mark.parametrize("who", ["supervisor", "quality", "admin", "manager2", "granted_supervisor"])
    def test_supervisor_quality_admin_manager_verify(self, client, db_session, people, who):
        part, body = self._change(client, people, db_session)
        work_order = _work_order(db_session, part)
        response = _post(client, people, body["id"], "verify", who, expected_version=1, work_order_id=work_order.id)
        assert response.status_code == 200, response.text
        verified = response.json()
        assert verified["status"] == "verified"
        assert (verified["verified_by"], verified["verified_work_order_id"], verified["verified_unit_number"]) == (
            people[who].id,
            work_order.id,
            "TU-1000-A",
        )
        assert verified["events"][-1]["kind"] == "verified"
        row = _audit_rows(db_session, body["id"])[-1]
        assert row.action == "STATUS_CHANGE" and row.extra_data["author_unknown"] is False

    @pytest.mark.parametrize(
        "who", ["operator", "viewer", "shipping", "platform_admin", "superuser_operator", "granted_operator"]
    )
    def test_everyone_else_is_refused_by_role(self, client, db_session, people, who):
        part, body = self._change(client, people, db_session)
        work_order = _work_order(db_session, part)
        response = _post(client, people, body["id"], "verify", who, expected_version=1, work_order_id=work_order.id)
        assert response.status_code == 403

    def test_the_author_cannot_verify(self, client, db_session, people):
        part, body = self._change(client, people, db_session)
        work_order = _work_order(db_session, part)
        response = _post(
            client, people, body["id"], "verify", "manager", expected_version=1, work_order_id=work_order.id
        )
        assert response.status_code == 403
        assert "recorded" in response.json()["detail"]

    def test_an_editor_cannot_verify(self, client, db_session, people):
        part, body = self._change(client, people, db_session)
        edit = client.patch(
            f"{LOG}/{body['id']}", headers=_h(people, "admin"), json={"expected_version": 1, "title": "t"}
        )
        assert edit.status_code == 200
        work_order = _work_order(db_session, part)
        response = _post(client, people, body["id"], "verify", "admin", expected_version=2, work_order_id=work_order.id)
        assert response.status_code == 403
        assert "edited" in response.json()["detail"]

    def test_the_work_order_must_be_for_this_part_and_live(self, client, db_session, people):
        part, body = self._change(client, people, db_session)
        other_wo = _work_order(db_session, _part(db_session))
        assert (
            _post(client, people, body["id"], "verify", "supervisor", expected_version=1, work_order_id=other_wo.id)
        ).status_code == 422
        deleted = _work_order(db_session, part, deleted=True)
        assert (
            _post(client, people, body["id"], "verify", "supervisor", expected_version=1, work_order_id=deleted.id)
        ).status_code == 404
        for status in (WorkOrderStatus.DRAFT, WorkOrderStatus.CANCELLED):
            unbuilt = _work_order(db_session, part, status=status)
            response = _post(
                client, people, body["id"], "verify", "supervisor", expected_version=1, work_order_id=unbuilt.id
            )
            assert response.status_code == 409, status
            assert "released job" in response.json()["detail"]
        foreign = _work_order(db_session, _part(db_session, company_id=2))
        assert (
            _post(client, people, body["id"], "verify", "supervisor", expected_version=1, work_order_id=foreign.id)
        ).status_code == 404

    def test_a_given_unit_must_match_the_work_order(self, client, db_session, people):
        part, body = self._change(client, people, db_session)
        work_order = _work_order(db_session, part, unit="TU-1000-A")
        response = _post(
            client,
            people,
            body["id"],
            "verify",
            "supervisor",
            expected_version=1,
            work_order_id=work_order.id,
            unit_number="TU-2000-B",
        )
        assert response.status_code == 422

    def test_this_unit_only_is_verified_on_its_own_unit(self, client, db_session, people):
        part, body = self._change(client, people, db_session, scope="this_unit_only", unit_number="TU-1000-A")
        wrong = _work_order(db_session, part, unit="TU-2000-B")
        assert (
            _post(client, people, body["id"], "verify", "quality", expected_version=1, work_order_id=wrong.id)
        ).status_code == 422
        right = _work_order(db_session, part, unit="TU-1000-A")
        assert (
            _post(client, people, body["id"], "verify", "quality", expected_version=1, work_order_id=right.id)
        ).status_code == 200

    def test_only_a_recorded_engineering_change_is_verified(self, client, db_session, people):
        suggestion = _suggestion(client, people, db_session)
        work_order = _work_order(db_session, db_session.get(Part, suggestion["part_id"]))
        assert (
            _post(
                client,
                people,
                suggestion["id"],
                "verify",
                "supervisor",
                expected_version=1,
                work_order_id=work_order.id,
            )
        ).status_code == 409

    def test_a_legacy_entry_with_no_author_is_verifiable_and_says_so(self, client, db_session, people):
        part = _part(db_session)
        entry = PartChangeEntry(
            company_id=1,
            part_id=part.id,
            part_revision="A",
            kind="engineering_change",
            status="recorded",
            description="Legacy change from the workbook.",
            legacy_initials="xyz",
            occurred_on=TODAY,
            source="import",
            import_source_ref="ZZ-sheet!r7!c3",
        )
        db_session.add(entry)
        db_session.commit()
        work_order = _work_order(db_session, part)
        response = _post(
            client, people, entry.id, "verify", "supervisor", expected_version=1, work_order_id=work_order.id
        )
        assert response.status_code == 200, response.text
        assert _audit_rows(db_session, entry.id)[-1].extra_data["author_unknown"] is True


# --------------------------------------------------------------------------- reads


class TestReads:
    def test_part_log_filters_and_status_counts(self, client, db_session, people):
        part = _part(db_session)
        item = _bom_line(db_session, part, find_number="7-2")
        change = _recorded(client, people, part, bom_item_id=item.id)
        _recorded(client, people, part, who="operator", kind="floor_suggestion")
        withdrawn = _recorded(client, people, part)
        _post(client, people, withdrawn["id"], "withdraw", expected_version=1, reason="dup")
        _recorded(client, people, _part(db_session))  # another part

        base = f"{API}/parts/{part.id}/change-log"
        listing = client.get(base, headers=_h(people, "viewer")).json()
        assert listing["total"] == 3
        assert listing["status_counts"] == {"recorded": 1, "open": 1, "withdrawn": 1}
        assert [row["id"] for row in listing["items"]][0] == withdrawn["id"]  # newest first
        assert client.get(f"{base}?find_number=7-2", headers=_h(people, "viewer")).json()["total"] == 1
        assert client.get(f"{base}?kind=floor_suggestion", headers=_h(people, "viewer")).json()["total"] == 1
        filtered = client.get(f"{base}?status=recorded&status=withdrawn", headers=_h(people, "viewer")).json()
        assert filtered["total"] == 2 and filtered["status_counts"]["open"] == 1
        assert client.get(f"{base}?open_only=true", headers=_h(people, "viewer")).json()["total"] == 2
        assert client.get(f"{base}?revision=a", headers=_h(people, "viewer")).json()["total"] == 3
        assert client.get(f"{base}?status=bogus", headers=_h(people, "viewer")).status_code == 422
        assert client.get(f"{base}?limit=1", headers=_h(people, "viewer")).json()["items"][0]["id"] == withdrawn["id"]
        assert change["id"] in [row["id"] for row in listing["items"]]

    def test_search_treats_percent_and_underscore_literally(self, client, db_session, people):
        part = _part(db_session)
        _recorded(client, people, part, title="Trim 50% off")
        _recorded(client, people, part, title="Trim 50 in off")
        response = client.get(f"{LOG}", params={"search": "50%"}, headers=_h(people, "viewer"))
        assert response.status_code == 200, response.text
        assert [row["title"] for row in response.json()["items"]] == ["Trim 50% off"]
        assert client.get(f"{LOG}", params={"search": "Trim_5"}, headers=_h(people, "viewer")).json()["total"] == 0

    def test_company_log_search(self, client, db_session, people):
        part = _part(db_session)
        _recorded(client, people, part, title="Shorten the gusset")
        listing = client.get(f"{LOG}?search=gusset", headers=_h(people, "operator")).json()
        assert listing["total"] == 1

    def test_a_deleted_parts_log_is_still_readable_and_another_companys_part_is_404(self, client, db_session, people):
        part = _part(db_session)
        _recorded(client, people, part)
        part.is_deleted = True
        db_session.commit()
        assert client.get(f"{API}/parts/{part.id}/change-log", headers=_h(people, "viewer")).json()["total"] == 1
        foreign = _part(db_session, company_id=2)
        assert client.get(f"{API}/parts/{foreign.id}/change-log", headers=_h(people, "viewer")).status_code == 404

    def test_detail_events_are_oldest_first(self, client, db_session, people):
        body = _suggestion(client, people, db_session)
        _post(client, people, body["id"], "respond", expected_version=1, response_text="r", decision="under_review")
        _post(client, people, body["id"], "respond", expected_version=2, response_text="r", decision="approved")
        detail = client.get(f"{LOG}/{body['id']}", headers=_h(people, "viewer")).json()
        assert [(e["kind"], e["to_status"]) for e in detail["events"]] == [
            ("recorded", "open"),
            ("responded", "under_review"),
            ("responded", "approved"),
        ]


# --------------------------------------------------------------------------- integrity


class TestIntegrity:
    def test_a_failed_required_audit_rolls_back_the_entry_and_its_event(self, client, db_session, people, monkeypatch):
        part = _part(db_session)
        before = _counts(db_session)

        def refuse(self, *args, **kwargs):
            raise AuditWriteError("audit store down")

        monkeypatch.setattr(AuditService, "log_required", refuse)
        response = _record(client, people, part)
        assert response.status_code == 503
        assert "nothing was changed" in response.json()["detail"]
        assert _counts(db_session) == before

    def test_a_failed_required_audit_rolls_back_a_status_change(self, client, db_session, people, monkeypatch):
        body = _recorded(client, people, _part(db_session))

        def refuse(self, *args, **kwargs):
            raise AuditWriteError("audit store down")

        monkeypatch.setattr(AuditService, "log_required", refuse)
        response = _post(client, people, body["id"], "withdraw", expected_version=1, reason="x")
        assert response.status_code == 503
        db_session.expire_all()
        entry = db_session.get(PartChangeEntry, body["id"])
        assert (entry.status, entry.version) == ("recorded", 1)
        assert db_session.query(PartChangeEvent).filter(PartChangeEvent.entry_id == entry.id).count() == 1

    def test_the_work_order_hard_delete_refuses_a_referenced_work_order(self, client, db_session, people):
        part = _part(db_session)
        for field in ("work_order", "verified"):
            work_order = _work_order(db_session, part)
            body = _recorded(
                client,
                people,
                part,
                who="manager",
                **({"work_order_id": work_order.id} if field == "work_order" else {}),
            )
            if field == "verified":
                assert (
                    _post(
                        client,
                        people,
                        body["id"],
                        "verify",
                        "supervisor",
                        expected_version=1,
                        work_order_id=work_order.id,
                    ).status_code
                    == 200
                )
            # Verified on a released job; hard delete is a draft-only door, so put it back to draft.
            db_session.expire_all()
            work_order = db_session.get(WorkOrder, work_order.id)
            work_order.status = WorkOrderStatus.DRAFT
            db_session.commit()
            response = client.delete(f"{API}/work-orders/{work_order.id}?hard_delete=true", headers=_h(people, "admin"))
            assert response.status_code == 409, response.text
            assert "part change log" in response.json()["detail"]
            db_session.expire_all()
            assert db_session.get(WorkOrder, work_order.id) is not None

    @pytest.mark.parametrize("door", ["parts", "materials"])
    @pytest.mark.parametrize("role", ["part", "component"])
    def test_both_part_hard_delete_doors_refuse_a_referenced_part(self, client, db_session, people, door, role):
        part_type = "raw_material" if door == "materials" else "manufactured"
        part = _part(db_session, part_type=part_type)
        target = part
        if role == "component":
            target = _part(db_session, part_type=part_type)
            _recorded(client, people, part, component_part_id=target.id)
        else:
            _recorded(client, people, part)
        response = client.delete(f"{API}/{door}/{target.id}?hard_delete=true", headers=_h(people, "admin"))
        assert response.status_code == 400, response.text
        assert "change-log" in response.json()["detail"]
        db_session.expire_all()
        assert db_session.get(Part, target.id) is not None


# --------------------------------------------------------------------------- API tokens + MCP


def _writer_calls(entry_id: int, part_id: int):
    return {
        ("POST", "/api/v1/part-change-log"): (
            "post",
            LOG,
            {"kind": "floor_suggestion", "part_id": part_id, "description": "x"},
        ),
        ("POST", "/api/v1/parts/{part_id}/change-log"): (
            "post",
            f"{API}/parts/{part_id}/change-log",
            {"bom_item_id": 1, "description": "x"},
        ),
        ("PATCH", "/api/v1/part-change-log/{entry_id}"): (
            "patch",
            f"{LOG}/{entry_id}",
            {"expected_version": 1, "title": "x"},
        ),
        ("POST", "/api/v1/part-change-log/{entry_id}/respond"): (
            "post",
            f"{LOG}/{entry_id}/respond",
            {"expected_version": 1, "response_text": "x"},
        ),
        ("POST", "/api/v1/part-change-log/{entry_id}/implemented"): (
            "post",
            f"{LOG}/{entry_id}/implemented",
            {"expected_version": 1, "implemented_by_entry_id": entry_id},
        ),
        ("POST", "/api/v1/part-change-log/{entry_id}/verify"): (
            "post",
            f"{LOG}/{entry_id}/verify",
            {"expected_version": 1, "work_order_id": 1},
        ),
        ("POST", "/api/v1/part-change-log/{entry_id}/withdraw"): (
            "post",
            f"{LOG}/{entry_id}/withdraw",
            {"expected_version": 1, "reason": "x"},
        ),
        ("POST", "/api/v1/part-change-log/{entry_id}/supersede"): (
            "post",
            f"{LOG}/{entry_id}/supersede",
            {"expected_version": 1, "reason": "x"},
        ),
        # PR 7b: answering a change carried forward to a new customer revision.
        ("POST", "/api/v1/part-change-log/{entry_id}/reconfirm"): (
            "post",
            f"{LOG}/{entry_id}/reconfirm",
            {"expected_version": 1, "decision": "obsolete", "reason": "x"},
        ),
        # PR 10b: carrying a recorded change to the same-as parts.
        ("POST", "/api/v1/part-change-log/{entry_id}/carry"): (
            "post",
            f"{LOG}/{entry_id}/carry",
            {"expected_version": 1, "reason": "x", "targets": [{"component_part_id": 1, "unit_part_id": 1}]},
        ),
    }


class TestApiTokensAndMcp:
    def test_every_writer_is_enumerated(self):
        """A new change-log write route fails here until it is refused to tokens and excluded from MCP."""
        writers = {
            (method.upper(), path)
            for path, item in app.openapi()["paths"].items()
            if path.startswith("/api/v1/part-change-log") or path.endswith("/change-log")
            for method in item
            if method.upper() != "GET"
        }
        # The workbook import routes (PR 4d) are refused to tokens and excluded in their own set,
        # pinned in tests/api/test_part_change_log_import.py.
        assert writers == set(PART_CHANGE_JUDGMENT_OPERATIONS) | set(PART_CHANGE_IMPORT_OPERATIONS)
        assert PART_CHANGE_JUDGMENT_OPERATIONS <= set(EXCLUDED_OPERATIONS)
        assert set(_writer_calls(1, 1)) == set(PART_CHANGE_JUDGMENT_OPERATIONS)

    @pytest.mark.parametrize("holder_role", [UserRole.ADMIN, UserRole.SUPERVISOR])
    def test_every_writer_refuses_an_api_token_and_writes_nothing(self, client, db_session, people, holder_role):
        part = _part(db_session)
        body = _recorded(client, people, part)
        holder = make_user(db_session, role=holder_role)
        headers = _api_token_headers(client, people, holder)
        before = _counts(db_session)
        audit_before = db_session.query(AuditLog).filter(AuditLog.resource_type == "part_change_entry").count()
        for key, (method, url, payload) in _writer_calls(body["id"], part.id).items():
            response = getattr(client, method)(url, headers=headers, json=payload)
            assert response.status_code == 403, (key, response.text)
            assert response.json()["detail"] == API_TOKEN_PART_CHANGE, key
        assert _counts(db_session) == before
        assert db_session.query(AuditLog).filter(AuditLog.resource_type == "part_change_entry").count() == audit_before

    def test_an_api_token_may_read(self, client, db_session, people):
        part = _part(db_session)
        body = _recorded(client, people, part)
        headers = _api_token_headers(client, people, make_user(db_session, role=UserRole.ADMIN))
        assert client.get(f"{LOG}/{body['id']}", headers=headers).status_code == 200
        assert client.get(f"{API}/parts/{part.id}/change-log", headers=headers).status_code == 200

    def test_reads_are_mcp_tools_and_not_ai_external(self):
        from app.core.export_control import AI_EXTERNAL_ALLOWED_ROUTES
        from app.mcp.catalog import build_catalog
        from app.mcp.convenience import CONVENIENCE_TOOL_NAMES, SHADOWED_OPERATIONS

        tools = {
            (tool.method, tool.path): tool
            for tool in build_catalog(
                app.openapi(), shadowed=SHADOWED_OPERATIONS, reserved_names=CONVENIENCE_TOOL_NAMES
            )
        }
        reads = {
            ("GET", "/api/v1/parts/{part_id}/change-log"),
            ("GET", "/api/v1/part-change-log"),
            ("GET", "/api/v1/part-change-log/{entry_id}"),
        }
        for key in reads:
            assert key in tools, key
            assert tools[key].tag == "Part Change Log"
        for key in PART_CHANGE_JUDGMENT_OPERATIONS:
            assert key not in tools, key
        allowed = {(method, path) for method, path in AI_EXTERNAL_ALLOWED_ROUTES}
        assert not ({(m, p.replace("/api/v1", "")) for m, p in reads} | reads) & allowed


# --------------------------------------------------------------------------- Part History feed (PR 3c x 4a)


def _history(client, people, part, who="viewer", query=""):
    response = client.get(f"{API}/parts/{part.id}/history?limit=100{query}", headers=_h(people, who))
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _change_rows(items):
    return [item for item in items if item["category"] == "change_log"]


class TestPartHistoryFeed:
    """Change-log events appear on the part's History tab: titles from the event kind, the edited
    field NAMES only, never an entry's text, reason, response, unit number or ``CL-`` label."""

    SECRET_DESCRIPTION = "Zz secret trim instruction 0.875 in"
    SECRET_REASON = "zz-secret-withdraw-reason"
    SECRET_RESPONSE = "zz-secret-response-text"

    def _lifecycle(self, client, people, db_session):
        part = _part(db_session)
        change = _recorded(client, people, part, who="manager", description=self.SECRET_DESCRIPTION)
        edited = client.patch(
            f"{LOG}/{change['id']}",
            headers=_h(people, "manager"),
            json={"expected_version": 1, "title": "Zz secret title", "unit_number": "TU-1000-A"},
        )
        assert edited.status_code == 200, edited.text
        work_order = _work_order(db_session, part)
        verified = _post(
            client, people, change["id"], "verify", "supervisor", expected_version=2, work_order_id=work_order.id
        )
        assert verified.status_code == 200, verified.text
        withdrawn = _post(
            client, people, change["id"], "withdraw", "manager", expected_version=3, reason=self.SECRET_REASON
        )
        assert withdrawn.status_code == 200, withdrawn.text

        old = _recorded(client, people, part, who="manager")
        new = _recorded(client, people, part, who="manager")
        superseded = _post(
            client,
            people,
            old["id"],
            "supersede",
            expected_version=1,
            reason=self.SECRET_REASON,
            superseded_by_entry_id=new["id"],
        )
        assert superseded.status_code == 200, superseded.text

        suggestion = _recorded(client, people, part, who="operator", kind="floor_suggestion")
        responded = _post(
            client,
            people,
            suggestion["id"],
            "respond",
            expected_version=1,
            response_text=self.SECRET_RESPONSE,
            decision="approved",
        )
        assert responded.status_code == 200, responded.text
        implemented = _post(
            client, people, suggestion["id"], "implemented", expected_version=2, implemented_by_entry_id=new["id"]
        )
        assert implemented.status_code == 200, implemented.text
        return part, change, old, new, suggestion

    def test_every_event_kind_is_titled_and_categorized(self, client, db_session, people):
        part, change, old, new, suggestion = self._lifecycle(client, people, db_session)
        rows = _change_rows(_history(client, people, part))
        titles = sorted(row["title"] for row in rows)
        assert titles == sorted(
            [
                "Engineering change recorded",
                "Engineering change edited",
                "Engineering change verified on a unit",
                "Engineering change withdrawn",
                "Engineering change recorded",
                "Engineering change recorded",
                "Engineering change superseded",
                "Floor suggestion raised",
                "Floor suggestion approved",
                "Floor suggestion implemented",
            ]
        )
        assert {row["evidence"] for row in rows} == {"business_record"}
        assert {row["source_label"] for row in rows} == {"Change log"}
        edit = next(row for row in rows if row["title"] == "Engineering change edited")
        assert edit["detail"] == "Updated title, unit"
        assert all(row["detail"] is None for row in rows if row is not edit)
        assert edit["source_url"] == f"/parts/{part.id}?tab=changes&entry={change['id']}"
        assert edit["actor_id"] == people["manager"].id and edit["actor_name"]

    def test_no_entry_text_reason_response_unit_or_label_leaks(self, client, db_session, people):
        part, change, *_ = self._lifecycle(client, people, db_session)
        # Positive control: the change log itself carries the secrets.
        log = client.get(f"{API}/parts/{part.id}/change-log", headers=_h(people, "viewer")).text
        assert self.SECRET_DESCRIPTION in log
        body = client.get(f"{API}/parts/{part.id}/history?limit=100", headers=_h(people, "viewer")).text
        for secret in (
            self.SECRET_DESCRIPTION,
            self.SECRET_REASON,
            self.SECRET_RESPONSE,
            "Zz secret title",
            "TU-1000-A",
            "CL-",
            "0.875",
        ):
            assert secret not in body, secret

    def test_category_filter_and_paging_span_both_sources(self, client, db_session, people):
        part, *_ = self._lifecycle(client, people, db_session)
        audit = AuditService(db_session, user=people["manager"], company_id=1)
        audit.log_update("part", part.id, part.part_number, old_values={"name": "a"}, new_values={"name": "b"})
        db_session.commit()
        everything = _history(client, people, part)
        changes = _history(client, people, part, query="&category=change_log")
        assert changes == _change_rows(everything) and len(changes) == 10
        assert _change_rows(_history(client, people, part, query="&category=part")) == []
        paged, cursor = [], None
        while True:
            query = "?limit=1" + (f"&cursor={cursor}" if cursor else "")
            response = client.get(f"{API}/parts/{part.id}/history{query}", headers=_h(people, "viewer"))
            assert response.status_code == 200, response.text
            paged.extend(response.json()["items"])
            cursor = response.json()["next_cursor"]
            if not cursor:
                break
        assert [item["id"] for item in paged] == [item["id"] for item in everything]
        assert any(item["category"] != "change_log" for item in everything)

    def test_actor_filter_applies_to_change_events(self, client, db_session, people):
        part, *_ = self._lifecycle(client, people, db_session)
        rows = _history(client, people, part, query=f"&actor_id={people['operator'].id}")
        assert [row["title"] for row in rows] == ["Floor suggestion raised"]

    def test_entry_naming_the_part_as_component_reads_on_parent(self, client, db_session, people):
        assembly = _part(db_session)
        line = _bom_line(db_session, assembly)
        entry = _recorded(client, people, assembly, who="manager", bom_item_id=line.id)
        assert entry["component_part_id"] == line.component_part_id
        component = db_session.get(Part, line.component_part_id)
        rows = _change_rows(_history(client, people, component))
        assert [row["title"] for row in rows] == [f"On {assembly.part_number}: Engineering change recorded"]
        # The assembly's own history carries it without the prefix.
        assert [row["title"] for row in _change_rows(_history(client, people, assembly))] == [
            "Engineering change recorded"
        ]

    def test_other_tenant_and_other_part_entries_are_absent(self, client, db_session, people):
        part = _part(db_session)
        unrelated = _part(db_session)
        _recorded(client, people, unrelated, who="manager")
        foreign_part = _part(db_session, company_id=2)
        response = _record(client, people, foreign_part, who="other_admin")
        assert response.status_code == 201, response.text
        assert _change_rows(_history(client, people, part)) == []
        assert len(_change_rows(_history(client, people, unrelated))) == 1
        # The other company's reader sees its own entry; ours never sees it.
        foreign = client.get(f"{API}/parts/{foreign_part.id}/history", headers=_h(people, "other_admin"))
        assert [row["title"] for row in _change_rows(foreign.json()["items"])] == ["Engineering change recorded"]
        assert client.get(f"{API}/parts/{foreign_part.id}/history", headers=_h(people, "viewer")).status_code == 404

    def test_change_event_subselect_carries_its_own_company_predicate(self, client, db_session, people, monkeypatch):
        from app.services import part_history_service

        part = _part(db_session)
        _recorded(client, people, part, who="manager")
        captured = []
        real = part_history_service.run_timeline

        def spy(db, company_id, sources, **kwargs):
            captured.extend(sources)
            return real(db, company_id, sources, **kwargs)

        monkeypatch.setattr(part_history_service, "run_timeline", spy)
        _history(client, people, part)
        change_source = next(source for source in captured if source.source == "change_event")
        sql = str(change_source.filters[0].compile(compile_kwargs={"literal_binds": True}))
        assert "part_change_entries.company_id = 1" in sql
