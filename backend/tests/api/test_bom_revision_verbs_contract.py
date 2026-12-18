"""PR 7b brief, Tests rows 5-7 (copy, carry-forward + re-confirm, activate), held from the outside.

``test_bom_revision_verbs.py`` (the implementer's file) proves the verbs work. This file is the
test engineer's independent pass over the brief's rows and the six owner decisions of 2026-12-11,
written against literal expected values rather than the service's own helpers (``copied_line_columns``
is not used to decide what "every field" means here), and filling the gaps that file leaves:

* row 5 -- each line attribute the brief names is checked by value; the source BOM is untouched; a
  3d attachment (a document on the component part) is referenced, never duplicated; a lower-case
  or padded label collides with an existing BOM label; the full role matrix; a deleted part and a
  missing reason; a failed audit at EACH of the three required rows (part, BOM, entry) saves nothing;
  a same-numbered part in another company is never touched;
* row 6 -- the brief's exact 3 open / 1 verified / 1 this-unit / 1 withdrawn matrix, plus an entry
  recorded at an older revision and an entry on another part; "still needed" links the new entry and
  carries drawing + ECO; a component tie-break picks the right line; a blank find number links no
  line; answering twice is refused and writes nothing; a failed audit on re-confirm saves nothing;
  another company's entry is 404;
* row 7 -- a deleted BOM and another company's BOM are 404; activation works in both directions
  (rev 1 on, then back to rev 0); exactly one active BOM per part after every flip; a NULL-pin job
  and a pinned job are both left alone and no work-order audit row is written; open re-confirmation
  items stay open; a blocking armed-part refusal writes no audit row at all.

Fictitious data only: ZZ-100-TEST-A (rev 0 / rev 1), ZZ-200-TEST-B, ZZ-201-TEST-C.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Dict, Optional

import pytest
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_BOM_REVISION, API_TOKEN_PART_CHANGE
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.document import Document, DocumentType
from app.models.engineering_change import ECOType, EngineeringChangeOrder
from app.models.part import Part
from app.models.part_change import PartChangeEntry, PartChangeEvent
from app.models.part_revision import PartRevision
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.services.audit_service import AuditService, AuditWriteError
from tests.api.kiosk_test_helpers import _next, ensure_company, make_user, user_headers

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
        "supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "quality": make_user(db_session, role=UserRole.QUALITY),
        "viewer": make_user(db_session, role=UserRole.VIEWER),
        "shipping": make_user(db_session, role=UserRole.SHIPPING),
        "operator": make_user(db_session, role=UserRole.OPERATOR),
        "engineer": make_user(db_session, role=UserRole.OPERATOR),
        "other_admin": make_user(db_session, role=UserRole.ADMIN, company_id=2),
    }
    engineer = users["engineer"]
    engineer.engineering_authorized = True
    engineer.engineering_authorized_at = datetime.utcnow()
    engineer.engineering_authorized_by = users["admin"].id
    db_session.commit()
    return users


def _h(people, key: str) -> dict:
    return user_headers(people[key])


def _part(db: Session, number: str, part_type: str, *, revision: str = "1", company_id: int = 1) -> Part:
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
    db.flush()
    return part


def _unit_bom(db: Session, company_id: int = 1) -> Dict[str, object]:
    """ZZ-100-TEST-A rev 0 with one fully-populated line (B) and one bare line (C), active + released."""
    assembly = _part(db, "ZZ-100-TEST-A", "assembly", revision="0", company_id=company_id)
    b = _part(db, "ZZ-200-TEST-B", "purchased", company_id=company_id)
    c = _part(db, "ZZ-201-TEST-C", "purchased", company_id=company_id)
    center = WorkCenter(
        name=f"ZZ Assembly {company_id}",
        code=f"ZZ-ASM-{company_id}",
        work_center_type="assembly",
        is_active=True,
        company_id=company_id,
    )
    db.add(center)
    db.flush()
    rev0 = BOM(
        part_id=assembly.id,
        revision="0",
        description="ZZ unit BOM",
        bom_type="standard",
        status="released",
        is_active=True,
        company_id=company_id,
    )
    db.add(rev0)
    db.flush()
    line_b = BOMItem(
        bom_id=rev0.id,
        component_part_id=b.id,
        item_number=10,
        quantity=2.5,
        item_type="buy",
        line_type="hardware",
        unit_of_measure="each",
        torque_spec="25 ft-lbs",
        installation_notes="Loctite 242",
        reference_designator="R1",
        find_number="27-1",
        notes="ZZ note",
        sourcing="customer_supplied",
        splice_group="27",
        release_mode="skip",
        work_center_id=center.id,
        operation_sequence=20,
        scrap_factor=0.05,
        lead_time_offset=3,
        is_optional=True,
        is_alternate=True,
        alternate_group="ALT-1",
        company_id=company_id,
    )
    b.customer_supplied = True
    line_c = BOMItem(
        bom_id=rev0.id,
        component_part_id=c.id,
        item_number=20,
        quantity=1.0,
        item_type="buy",
        line_type="component",
        find_number="2",
        release_mode="batch",
        release_group="BRAKE",
        company_id=company_id,
    )
    db.add_all([line_b, line_c])
    db.commit()
    return {"assembly": assembly, "b": b, "c": c, "rev0": rev0, "line_b": line_b, "line_c": line_c, "center": center}


@pytest.fixture
def world(db_session: Session, people):
    return _unit_bom(db_session)


def _entry(
    db: Session,
    part: Part,
    author: User,
    *,
    status: str = "recorded",
    scope: str = "all_units",
    revision: str = "0",
    find_number: Optional[str] = "27-1",
    component: Optional[Part] = None,
    document: Optional[Document] = None,
    eco: Optional[EngineeringChangeOrder] = None,
) -> PartChangeEntry:
    entry = PartChangeEntry(
        company_id=part.company_id,
        part_id=part.id,
        part_revision=revision,
        kind="engineering_change",
        status=status,
        title=f"ZZ {status} {scope} {revision}",
        description=f"ZZ change {status} {scope} at rev {revision}",
        find_number=find_number,
        component_part_id=component.id if component else None,
        document_id=document.id if document else None,
        eco_id=eco.id if eco else None,
        scope=scope,
        unit_number="TU-1" if scope == "this_unit_only" else None,
        author_id=author.id,
        author_name=author.full_name,
        occurred_on=date(2026, 12, 1),
        verified_by=author.id if status == "verified" else None,
        verified_unit_number="TU-1" if status == "verified" else None,
        source="app",
        created_by=author.id,
    )
    db.add(entry)
    db.commit()
    return entry


def _document(db: Session, part: Optional[Part] = None) -> Document:
    document = Document(
        document_number=f"DOC-ZZ-{_next():05d}",
        title="ZZ drawing",
        document_type=DocumentType.DRAWING,
        access_level="standard",
        part_id=part.id if part else None,
        company_id=1,
    )
    db.add(document)
    db.commit()
    return document


def _eco(db: Session, requester: User) -> EngineeringChangeOrder:
    eco = EngineeringChangeOrder(
        eco_number=f"ECO-ZZ-{_next():05d}",
        title="ZZ ECO",
        description="ZZ",
        eco_type=ECOType.DESIGN_CHANGE,
        reason_for_change="ZZ",
        requested_by=requester.id,
        company_id=1,
    )
    db.add(eco)
    db.commit()
    return eco


def _customer_revision(client, headers, part_id: int, **body):
    payload = {"new_revision": "1", "reason": "Customer drawing rev 1", **body}
    return client.post(f"{API}/parts/{part_id}/customer-revision", headers=headers, json=payload)


def _reconfirm(client, headers, entry_id: int, decision: str, *, version: int = 2, reason: str = "Checked rev 1"):
    return client.post(
        f"{LOG}/{entry_id}/reconfirm",
        headers=headers,
        json={"expected_version": version, "decision": decision, "reason": reason},
    )


def _boms(db: Session, part: Part):
    db.expire_all()
    return db.query(BOM).filter(BOM.part_id == part.id).order_by(BOM.id).all()


def _active_count(db: Session, part: Part) -> int:
    db.expire_all()
    return db.query(BOM).filter(BOM.part_id == part.id, BOM.is_active == True).count()  # noqa: E712


def _snapshot(db: Session):
    """Every row count a customer revision or a re-confirm could move, plus the audit log."""
    db.expire_all()
    return {
        "boms": db.query(BOM).count(),
        "lines": db.query(BOMItem).count(),
        "revisions": db.query(PartRevision).count(),
        "entries": db.query(PartChangeEntry).count(),
        "events": db.query(PartChangeEvent).count(),
        "audit": db.query(AuditLog).count(),
        "documents": db.query(Document).count(),
        "statuses": sorted((e.id, e.status) for e in db.query(PartChangeEntry).all()),
        "part_revisions": sorted((p.id, p.revision) for p in db.query(Part).all()),
        "active": sorted((b.id, b.is_active) for b in db.query(BOM).all()),
    }


def _audit(db: Session, resource_type: str, resource_id: int):
    return (
        db.query(AuditLog)
        .filter(AuditLog.resource_type == resource_type, AuditLog.resource_id == resource_id)
        .order_by(AuditLog.id)
        .all()
    )


def _api_token(client, people, holder: User) -> dict:
    response = client.post(
        f"{API}/api-tokens/", json={"user_id": holder.id, "label": "zz-bot"}, headers=_h(people, "admin")
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['token']}", "X-Requested-With": "XMLHttpRequest"}


def _new_revision_bom(client, db: Session, people, world, door: str = "customer_revision") -> BOM:
    """A rev 1 BOM copied from rev 0 through ``door``: the 7b customer revision, or (PR 9) a plain
    revision bump through ``POST /parts/{id}/revision`` followed by ``bom-revision-copy``."""
    part_id = world["assembly"].id
    if door == "customer_revision":
        response = _customer_revision(client, _h(people, "admin"), part_id)
    else:
        bump = client.post(
            f"{API}/parts/{part_id}/revision",
            headers=_h(people, "admin"),
            json={"new_revision": "1", "reason": "Customer drawing rev 1"},
        )
        assert bump.status_code == 200, bump.text
        response = client.post(
            f"{API}/parts/{part_id}/bom-revision-copy",
            headers=_h(people, "admin"),
            json={"reason": "Copy rev 0 BOM to rev 1", "expected_revision": "1"},
        )
    assert response.status_code == 201, response.text
    db.expire_all()
    return db.get(BOM, response.json()["new_bom_id"])


def _release(client, people, bom_id: int) -> None:
    response = client.post(f"{API}/bom/{bom_id}/release", headers=_h(people, "admin"))
    assert response.status_code == 200, response.text


def _activate(client, headers, bom_id: int):
    return client.post(f"{API}/bom/{bom_id}/activate", headers=headers)


# --------------------------------------------------------------------------- row 5: the copy


class TestRow5Copy:
    @pytest.mark.parametrize("door", ["customer_revision", "bom_revision_copy"])
    def test_every_named_line_attribute_is_copied_by_value(self, client, db_session, people, world, door):
        """Both copy doors share one writer (PR 9): each door's copied line equals its source by value."""
        new = _new_revision_bom(client, db_session, people, world, door)
        copy_b = db_session.query(BOMItem).filter(BOMItem.bom_id == new.id, BOMItem.item_number == 10).one()
        assert copy_b.id != world["line_b"].id
        assert {
            "component_part_id": copy_b.component_part_id,
            "quantity": copy_b.quantity,
            "item_type": copy_b.item_type,
            "line_type": copy_b.line_type,
            "unit_of_measure": copy_b.unit_of_measure,
            "torque_spec": copy_b.torque_spec,
            "installation_notes": copy_b.installation_notes,
            "reference_designator": copy_b.reference_designator,
            "find_number": copy_b.find_number,
            "notes": copy_b.notes,
            "sourcing": copy_b.sourcing,
            "splice_group": copy_b.splice_group,
            "release_mode": copy_b.release_mode,
            "release_group": copy_b.release_group,
            "work_center_id": copy_b.work_center_id,
            "operation_sequence": copy_b.operation_sequence,
            "scrap_factor": copy_b.scrap_factor,
            "lead_time_offset": copy_b.lead_time_offset,
            "is_optional": copy_b.is_optional,
            "is_alternate": copy_b.is_alternate,
            "alternate_group": copy_b.alternate_group,
            "company_id": copy_b.company_id,
        } == {
            "component_part_id": world["b"].id,
            "quantity": 2.5,
            "item_type": "buy",
            "line_type": "hardware",
            "unit_of_measure": "each",
            "torque_spec": "25 ft-lbs",
            "installation_notes": "Loctite 242",
            "reference_designator": "R1",
            "find_number": "27-1",
            "notes": "ZZ note",
            "sourcing": "customer_supplied",
            "splice_group": "27",
            "release_mode": "skip",
            "release_group": None,
            "work_center_id": world["center"].id,
            "operation_sequence": 20,
            "scrap_factor": 0.05,
            "lead_time_offset": 3,
            "is_optional": True,
            "is_alternate": True,
            "alternate_group": "ALT-1",
            "company_id": 1,
        }
        copy_c = db_session.query(BOMItem).filter(BOMItem.bom_id == new.id, BOMItem.item_number == 20).one()
        assert (copy_c.component_part_id, copy_c.quantity, copy_c.find_number, copy_c.line_type) == (
            world["c"].id,
            1.0,
            "2",
            "component",
        )
        assert (copy_c.release_mode, copy_c.release_group) == ("batch", "BRAKE")

    def test_the_source_bom_is_not_touched(self, client, db_session, people, world):
        before = sorted(
            (line.id, line.quantity, line.find_number)
            for line in db_session.query(BOMItem).filter(BOMItem.bom_id == world["rev0"].id)
        )
        _new_revision_bom(client, db_session, people, world)
        source = db_session.get(BOM, world["rev0"].id)
        assert (source.revision, source.status, source.is_active) == ("0", "released", True)
        after = sorted(
            (line.id, line.quantity, line.find_number)
            for line in db_session.query(BOMItem).filter(BOMItem.bom_id == world["rev0"].id)
        )
        assert after == before
        assert _audit(db_session, "bom", world["rev0"].id) == []

    def test_the_result_is_a_draft_inactive_bom_and_a_recorded_part_revision(self, client, db_session, people, world):
        response = _customer_revision(client, _h(people, "manager"), world["assembly"].id, reason="Cust rev 1 dwg")
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["part"]["revision"] == "1" and body["part_revision_id"]
        db_session.expire_all()
        new = db_session.get(BOM, body["new_bom_id"])
        assert (new.part_id, new.revision, new.status, new.is_active, new.is_deleted) == (
            world["assembly"].id,
            "1",
            "draft",
            False,
            False,
        )
        assert _active_count(db_session, world["assembly"]) == 1  # the part still builds from rev 0
        row = db_session.get(PartRevision, body["part_revision_id"])
        assert (row.part_id, row.revision, row.previous_revision, row.reason) == (
            world["assembly"].id,
            "1",
            "0",
            "Cust rev 1 dwg",
        )

    def test_a_3d_attachment_follows_by_reference_and_is_never_duplicated(self, client, db_session, people, world):
        drawing = _document(db_session, world["b"])
        documents_before = db_session.query(Document).count()
        new = _new_revision_bom(client, db_session, people, world)
        assert db_session.query(Document).count() == documents_before
        copy_b = db_session.query(BOMItem).filter(BOMItem.bom_id == new.id, BOMItem.item_number == 10).one()
        attached = db_session.query(Document).filter(Document.part_id == copy_b.component_part_id).all()
        assert [d.id for d in attached] == [drawing.id]

    @pytest.mark.parametrize("label", ["1", " 1 "])
    def test_a_label_an_existing_bom_carries_is_409_whatever_its_spelling(
        self, client, db_session, people, world, label
    ):
        db_session.add(BOM(part_id=world["assembly"].id, revision="b", status="draft", is_active=False, company_id=1))
        db_session.add(BOM(part_id=world["assembly"].id, revision="1 ", status="draft", is_active=False, company_id=1))
        db_session.commit()
        before = _snapshot(db_session)
        lower = _customer_revision(client, _h(people, "admin"), world["assembly"].id, new_revision="B")
        assert lower.status_code == 409, lower.text
        padded = _customer_revision(client, _h(people, "admin"), world["assembly"].id, new_revision=label)
        assert padded.status_code == 409, padded.text
        assert _snapshot(db_session) == before

    @pytest.mark.parametrize("who", ["admin", "manager", "supervisor"])
    def test_admin_manager_and_supervisor_may_copy(self, client, db_session, people, world, who):
        assert _customer_revision(client, _h(people, who), world["assembly"].id).status_code == 201

    @pytest.mark.parametrize("who", ["quality", "viewer", "shipping", "operator", "engineer"])
    def test_every_other_role_and_the_engineering_grant_alone_are_403(self, client, db_session, people, world, who):
        before = _snapshot(db_session)
        response = _customer_revision(client, _h(people, who), world["assembly"].id)
        assert response.status_code == 403, response.text
        assert _snapshot(db_session) == before

    @pytest.mark.parametrize("holder", ["admin", "manager"])
    def test_an_api_token_is_403_whoever_holds_it(self, client, db_session, people, world, holder):
        token = _api_token(client, people, people[holder])
        before = _snapshot(db_session)
        response = _customer_revision(client, token, world["assembly"].id)
        assert response.status_code == 403
        assert response.json()["detail"] == API_TOKEN_BOM_REVISION
        assert _snapshot(db_session) == before

    def test_a_missing_reason_and_an_unknown_field_are_422(self, client, db_session, people, world):
        before = _snapshot(db_session)
        path = f"{API}/parts/{world['assembly'].id}/customer-revision"
        blank = client.post(path, headers=_h(people, "admin"), json={"new_revision": "1", "reason": "   "})
        assert blank.status_code == 422
        absent = client.post(path, headers=_h(people, "admin"), json={"new_revision": "1"})
        assert absent.status_code == 422
        extra = client.post(
            path, headers=_h(people, "admin"), json={"new_revision": "1", "reason": "x", "is_active": True}
        )
        assert extra.status_code == 422
        assert _snapshot(db_session) == before

    def test_a_deleted_part_is_404(self, client, db_session, people, world):
        world["assembly"].is_deleted = True
        db_session.commit()
        before = _snapshot(db_session)
        assert _customer_revision(client, _h(people, "admin"), world["assembly"].id).status_code == 404
        assert _snapshot(db_session) == before

    @pytest.mark.parametrize("failing", ["part", "bom", "part_change_entry"])
    def test_a_failed_audit_at_any_required_row_is_503_and_saves_nothing(
        self, client, db_session, people, world, monkeypatch, failing
    ):
        _entry(db_session, world["assembly"], people["admin"])
        before = _snapshot(db_session)
        original = AuditService.log_required

        def refuse(self, action, resource_type, **kwargs):
            if resource_type == failing:
                raise AuditWriteError("audit store down")
            return original(self, action, resource_type, **kwargs)

        monkeypatch.setattr(AuditService, "log_required", refuse)
        response = _customer_revision(client, _h(people, "admin"), world["assembly"].id)
        assert response.status_code == 503, response.text
        assert _snapshot(db_session) == before

    def test_another_companys_same_numbered_part_is_never_touched(self, client, db_session, people, world):
        theirs = _unit_bom(db_session, company_id=2)
        their_entry = _entry(db_session, theirs["assembly"], people["other_admin"])
        assert _customer_revision(client, _h(people, "admin"), world["assembly"].id).status_code == 201
        db_session.expire_all()
        assert db_session.get(Part, theirs["assembly"].id).revision == "0"
        assert [b.revision for b in _boms(db_session, theirs["assembly"])] == ["0"]
        assert db_session.get(PartChangeEntry, their_entry.id).status == "recorded"
        # ... and they can take their own rev 1 of the same part number independently.
        assert _customer_revision(client, _h(people, "other_admin"), theirs["assembly"].id).status_code == 201


# --------------------------------------------------------------------------- row 6: carry-forward + re-confirm


class TestRow6CarryForwardAndReconfirm:
    def test_the_brief_matrix_moves_exactly_the_open_entries(self, client, db_session, people, world):
        part, admin = world["assembly"], people["admin"]
        sibling = _part(db_session, "ZZ-201-TEST-C-SUB", "assembly", revision="0")
        db_session.commit()
        open_ = [_entry(db_session, part, admin, find_number=f"F{i}") for i in range(3)]
        verified = _entry(db_session, part, admin, status="verified")
        this_unit = _entry(db_session, part, admin, scope="this_unit_only")
        withdrawn = _entry(db_session, part, admin, status="withdrawn")
        # PR 11 (owner Q6 default): an entry left recorded at an OLDER label (a pre-PR 11 plain bump
        # carried nothing) moves too -- the carry selector has no label predicate.
        older_revision = _entry(db_session, part, admin, revision="Z")
        other_part = _entry(db_session, sibling, admin)
        staying = [verified, this_unit, withdrawn, other_part]
        carried = open_ + [older_revision]
        before = {e.id: (e.status, e.version) for e in staying}

        response = _customer_revision(client, _h(people, "admin"), part.id)
        assert response.status_code == 201, response.text
        assert sorted(response.json()["carried_forward_entry_ids"]) == sorted(e.id for e in carried)

        db_session.expire_all()
        moved = (
            db_session.query(PartChangeEntry).filter(PartChangeEntry.status == "needs_reconfirmation").order_by("id")
        )
        assert [e.id for e in moved] == sorted(e.id for e in carried)
        for entry in moved:
            # the record keeps the revision it was made against
            assert entry.part_revision == ("Z" if entry.id == older_revision.id else "0")
        for entry in staying:
            row = db_session.get(PartChangeEntry, entry.id)
            assert (row.status, row.version) == before[entry.id]

    def test_still_needed_links_a_new_entry_carrying_drawing_and_eco(self, client, db_session, people, world):
        drawing, eco = _document(db_session), _eco(db_session, people["admin"])
        entry = _entry(db_session, world["assembly"], people["admin"], component=world["b"], document=drawing, eco=eco)
        new = _new_revision_bom(client, db_session, people, world)

        response = _reconfirm(client, _h(people, "engineer"), entry.id, "still_needed")
        assert response.status_code == 200, response.text
        db_session.expire_all()
        old = db_session.get(PartChangeEntry, entry.id)
        assert old.status == "superseded" and old.superseded_by_entry_id is not None
        replacement = db_session.get(PartChangeEntry, old.superseded_by_entry_id)
        line = db_session.query(BOMItem).filter(BOMItem.bom_id == new.id, BOMItem.item_number == 10).one()
        assert (replacement.part_id, replacement.part_revision, replacement.status, replacement.scope) == (
            world["assembly"].id,
            "1",
            "recorded",
            "all_units",
        )
        assert (replacement.title, replacement.document_id, replacement.eco_id, replacement.bom_item_id) == (
            entry.title,
            drawing.id,
            eco.id,
            line.id,
        )
        # The listing exposes the link for the client to follow.
        listed = client.get(f"{LOG}/{entry.id}", headers=_h(people, "admin"))
        assert listed.status_code == 200 and listed.json()["superseded_by_entry_id"] == replacement.id

    def test_a_shared_find_number_is_broken_by_the_component(self, client, db_session, people, world):
        world["line_c"].find_number = "27-1"
        db_session.commit()
        entry = _entry(db_session, world["assembly"], people["admin"], component=world["c"])
        new = _new_revision_bom(client, db_session, people, world)
        response = _reconfirm(client, _h(people, "admin"), entry.id, "still_needed")
        assert response.status_code == 200, response.text
        replacement = db_session.get(PartChangeEntry, response.json()["superseded_by_entry_id"])
        line_c = db_session.query(BOMItem).filter(BOMItem.bom_id == new.id, BOMItem.item_number == 20).one()
        assert replacement.bom_item_id == line_c.id

    def test_a_blank_find_number_links_no_line(self, client, db_session, people, world):
        entry = _entry(db_session, world["assembly"], people["admin"], find_number=None, component=world["b"])
        _new_revision_bom(client, db_session, people, world)
        response = _reconfirm(client, _h(people, "admin"), entry.id, "still_needed")
        assert response.status_code == 200, response.text
        replacement = db_session.get(PartChangeEntry, response.json()["superseded_by_entry_id"])
        assert replacement.bom_item_id is None

    @pytest.mark.parametrize("first", ["still_needed", "obsolete"])
    def test_an_answered_entry_cannot_be_answered_again(self, client, db_session, people, world, first):
        entry = _entry(db_session, world["assembly"], people["admin"])
        _new_revision_bom(client, db_session, people, world)
        assert _reconfirm(client, _h(people, "admin"), entry.id, first).status_code == 200
        before = _snapshot(db_session)
        version = db_session.get(PartChangeEntry, entry.id).version
        again = _reconfirm(client, _h(people, "admin"), entry.id, "still_needed", version=version)
        assert again.status_code == 409, again.text
        assert _snapshot(db_session) == before

    def test_a_blank_reason_is_refused_and_writes_nothing(self, client, db_session, people, world):
        entry = _entry(db_session, world["assembly"], people["admin"])
        _new_revision_bom(client, db_session, people, world)
        before = _snapshot(db_session)
        response = _reconfirm(client, _h(people, "admin"), entry.id, "still_needed", reason="  ")
        assert response.status_code in (400, 422), response.text
        assert _snapshot(db_session) == before

    @pytest.mark.parametrize("decision", ["still_needed", "obsolete"])
    def test_a_failed_audit_is_503_and_saves_nothing(self, client, db_session, people, world, monkeypatch, decision):
        entry = _entry(db_session, world["assembly"], people["admin"])
        _new_revision_bom(client, db_session, people, world)
        before = _snapshot(db_session)

        def refuse(self, *args, **kwargs):
            raise AuditWriteError("audit store down")

        monkeypatch.setattr(AuditService, "log_required", refuse)
        response = _reconfirm(client, _h(people, "admin"), entry.id, decision)
        assert response.status_code == 503, response.text
        assert _snapshot(db_session) == before

    def test_another_companys_entry_is_404(self, client, db_session, people, world):
        entry = _entry(db_session, world["assembly"], people["admin"])
        _new_revision_bom(client, db_session, people, world)
        before = _snapshot(db_session)
        assert _reconfirm(client, _h(people, "other_admin"), entry.id, "obsolete").status_code == 404
        assert _snapshot(db_session) == before

    @pytest.mark.parametrize("who", ["supervisor", "quality", "operator"])
    def test_without_the_engineering_gate_is_403(self, client, db_session, people, world, who):
        entry = _entry(db_session, world["assembly"], people["admin"])
        _new_revision_bom(client, db_session, people, world)
        before = _snapshot(db_session)
        assert _reconfirm(client, _h(people, who), entry.id, "obsolete").status_code == 403
        assert _snapshot(db_session) == before

    def test_an_engineering_holders_api_token_is_403(self, client, db_session, people, world):
        entry = _entry(db_session, world["assembly"], people["admin"])
        _new_revision_bom(client, db_session, people, world)
        token = _api_token(client, people, people["admin"])
        before = _snapshot(db_session)
        response = _reconfirm(client, token, entry.id, "still_needed")
        assert response.status_code == 403 and response.json()["detail"] == API_TOKEN_PART_CHANGE
        assert _snapshot(db_session) == before


# --------------------------------------------------------------------------- row 7: activate


def _job(db: Session, world, number: str, bom_id: Optional[int]) -> WorkOrder:
    job = WorkOrder(
        work_order_number=number,
        part_id=world["assembly"].id,
        quantity_ordered=2,
        status=WorkOrderStatus.RELEASED,
        due_date=date.today() + timedelta(days=5),
        bom_id=bom_id,
        company_id=1,
    )
    db.add(job)
    db.commit()
    return job


class TestRow7Activate:
    def test_a_deleted_bom_and_another_companys_bom_are_404(self, client, db_session, people, world):
        new = _new_revision_bom(client, db_session, people, world)
        _release(client, people, new.id)
        before = _snapshot(db_session)
        assert _activate(client, _h(people, "other_admin"), new.id).status_code == 404
        new.is_deleted = True
        db_session.commit()
        assert _activate(client, _h(people, "admin"), new.id).status_code == 404
        new.is_deleted = False
        db_session.commit()
        assert _snapshot(db_session) == before

    def test_activation_runs_both_ways_and_one_bom_is_ever_active(self, client, db_session, people, world):
        new = _new_revision_bom(client, db_session, people, world)
        _release(client, people, new.id)
        assert _activate(client, _h(people, "admin"), new.id).status_code == 200
        assert [(b.revision, b.status, b.is_active) for b in _boms(db_session, world["assembly"])] == [
            ("0", "released", False),
            ("1", "released", True),
        ]
        assert _active_count(db_session, world["assembly"]) == 1

        back = _activate(client, _h(people, "manager"), world["rev0"].id)  # roll back to rev 0
        assert back.status_code == 200, back.text
        assert (back.json()["previous_bom_id"], back.json()["previous_bom_revision"]) == (new.id, "1")
        assert [(b.revision, b.is_active) for b in _boms(db_session, world["assembly"])] == [("0", True), ("1", False)]
        assert _active_count(db_session, world["assembly"]) == 1

    def test_jobs_keep_their_bom_and_no_work_order_is_written(self, client, db_session, people, world):
        pinned = _job(db_session, world, "WO-ZZ-PIN", world["rev0"].id)
        unpinned = _job(db_session, world, "WO-ZZ-NULL", None)
        versions = {pinned.id: pinned.version, unpinned.id: unpinned.version}
        new = _new_revision_bom(client, db_session, people, world)
        _release(client, people, new.id)
        audit_wo_before = db_session.query(AuditLog).filter(AuditLog.resource_type == "work_order").count()

        assert _activate(client, _h(people, "admin"), new.id).status_code == 200
        db_session.expire_all()
        assert db_session.get(WorkOrder, pinned.id).bom_id == world["rev0"].id
        assert db_session.get(WorkOrder, unpinned.id).bom_id is None
        assert {j: db_session.get(WorkOrder, j).version for j in versions} == versions
        assert db_session.query(AuditLog).filter(AuditLog.resource_type == "work_order").count() == audit_wo_before

    def test_open_reconfirmation_items_stay_open_through_activation(self, client, db_session, people, world):
        entries = [_entry(db_session, world["assembly"], people["admin"]) for _ in range(2)]
        new = _new_revision_bom(client, db_session, people, world)
        _release(client, people, new.id)
        assert _activate(client, _h(people, "admin"), new.id).status_code == 200
        db_session.expire_all()
        assert {db_session.get(PartChangeEntry, e.id).status for e in entries} == {"needs_reconfirmation"}

    def test_both_boms_get_exactly_one_audit_row_for_the_flip(self, client, db_session, people, world):
        new = _new_revision_bom(client, db_session, people, world)
        _release(client, people, new.id)
        old_before = len(_audit(db_session, "bom", world["rev0"].id))
        new_before = len(_audit(db_session, "bom", new.id))
        assert _activate(client, _h(people, "admin"), new.id).status_code == 200
        db_session.expire_all()
        old_rows = _audit(db_session, "bom", world["rev0"].id)[old_before:]
        new_rows = _audit(db_session, "bom", new.id)[new_before:]
        assert [(r.action, r.old_values, r.new_values) for r in old_rows] == [
            ("UPDATE", {"is_active": True}, {"is_active": False})
        ]
        assert [(r.action, r.old_values, r.new_values) for r in new_rows] == [
            ("UPDATE", {"is_active": False}, {"is_active": True})
        ]
        assert new_rows[0].extra_data["previous_bom_ids"] == [world["rev0"].id]
        assert new_rows[0].user_id == people["admin"].id

    def test_a_blocking_armed_refusal_writes_nothing_at_all(self, client, db_session, people, world):
        new = _new_revision_bom(client, db_session, people, world)
        line = db_session.query(BOMItem).filter(BOMItem.bom_id == new.id, BOMItem.item_number == 20).one()
        line.quantity = 0.0  # zero_bom_quantity: a blocking readiness diagnostic
        db_session.commit()
        _release(client, people, new.id)
        world["assembly"].backflush_components = True
        db_session.commit()
        before = _snapshot(db_session)
        response = _activate(client, _h(people, "admin"), new.id)
        assert response.status_code == 409, response.text
        assert _snapshot(db_session) == before

    @pytest.mark.parametrize("who", ["supervisor", "quality", "engineer"])
    def test_outside_admin_and_manager_is_403_and_writes_nothing(self, client, db_session, people, world, who):
        new = _new_revision_bom(client, db_session, people, world)
        _release(client, people, new.id)
        before = _snapshot(db_session)
        assert _activate(client, _h(people, who), new.id).status_code == 403
        assert _snapshot(db_session) == before

    def test_a_managers_api_token_is_403(self, client, db_session, people, world):
        new = _new_revision_bom(client, db_session, people, world)
        _release(client, people, new.id)
        token = _api_token(client, people, people["manager"])
        before = _snapshot(db_session)
        response = _activate(client, token, new.id)
        assert response.status_code == 403 and response.json()["detail"] == API_TOKEN_BOM_REVISION
        assert _snapshot(db_session) == before
