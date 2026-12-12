"""PR 7b (D18 / D2): the BOM-revision verbs.

* ``POST /parts/{part_id}/customer-revision`` -- the revision bump through THE door, a server-side
  copy of the active BOM into a DRAFT, INACTIVE BOM at the new label (every line column), and the
  carry-forward of open all-units engineering changes to ``needs_reconfirmation``.
* ``POST /bom/{bom_id}/activate`` -- released only, old off / flush / new on, the backflush
  re-check for armed parts, the activation race.
* ``POST /part-change-log/{entry_id}/reconfirm`` -- still needed (a new linked entry at the new
  revision, BOM line re-pointed by find number) or obsolete (withdrawn).
* duplicate / template use of a job pinned to an older revision keeps it, with a warning.

Every write refuses an API token, a badge-only session and the wrong roles 403 and writes nothing;
a failed required audit is 503 with nothing saved.

Fictitious data only: ZZ-100-TEST-A (rev 0 / rev 1), ZZ-200-TEST-B, ZZ-201-TEST-C.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Dict

import pytest
from sqlalchemy import false
from sqlalchemy.orm import Session

from app.core.credentials import API_TOKEN_BOM_REVISION, API_TOKEN_PART_CHANGE
from app.core.security import create_access_token
from app.main import app
from app.mcp.catalog import BOM_REVISION_OPERATIONS, EXCLUDED_OPERATIONS, PART_CHANGE_JUDGMENT_OPERATIONS
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.document import Document, DocumentType
from app.models.part import Part
from app.models.part_change import PartChangeEntry, PartChangeEvent
from app.models.part_revision import PartRevision
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.services import bom_revision_service
from app.services import part_change_service as change_service
from app.services.audit_service import AuditService, AuditWriteError
from tests.api.kiosk_test_helpers import bearer, ensure_company, make_user, user_headers

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1"
LOG = f"{API}/part-change-log"
QTY = 4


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
        "granted_operator": make_user(db_session, role=UserRole.OPERATOR),
        "other_admin": make_user(db_session, role=UserRole.ADMIN, company_id=2),
    }
    users["granted_operator"].engineering_authorized = True
    users["granted_operator"].engineering_authorized_at = datetime.utcnow()
    users["granted_operator"].engineering_authorized_by = users["admin"].id
    db_session.commit()
    return users


def _h(people, key):
    return user_headers(people[key])


def _badge_only(user: User) -> dict:
    return bearer(create_access_token(subject=user.id, company_id=user.company_id, auth_methods=["badge"]))


def _api_token_headers(client, people, holder: User) -> dict:
    response = client.post(
        f"{API}/api-tokens/", json={"user_id": holder.id, "label": "bot"}, headers=_h(people, "admin")
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['token']}", "X-Requested-With": "XMLHttpRequest"}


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


@pytest.fixture
def world(db_session: Session, people):
    db = db_session
    assembly = _part(db, "ZZ-100-TEST-A", "assembly", revision="0")
    b = _part(db, "ZZ-200-TEST-B", "purchased")
    c = _part(db, "ZZ-201-TEST-C", "purchased")
    center = WorkCenter(name="ZZ Assembly", code="ZZ-ASM", work_center_type="assembly", is_active=True, company_id=1)
    db.add(center)
    db.flush()
    rev0 = BOM(
        part_id=assembly.id,
        revision="0",
        description="ZZ unit BOM",
        bom_type="standard",
        status="released",
        is_active=True,
        company_id=1,
    )
    db.add(rev0)
    db.flush()
    line_b = BOMItem(
        bom_id=rev0.id,
        component_part_id=b.id,
        item_number=10,
        quantity=2.0,
        item_type="buy",
        line_type="hardware",
        unit_of_measure="each",
        torque_spec="25 ft-lbs",
        installation_notes="Loctite",
        reference_designator="R1",
        find_number="27-1",
        notes="ZZ note",
        sourcing="customer_supplied",
        splice_group="27",
        work_center_id=center.id,
        operation_sequence=20,
        scrap_factor=0.05,
        lead_time_offset=3,
        is_optional=True,
        is_alternate=True,
        alternate_group="ALT-1",
        company_id=1,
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
        company_id=1,
    )
    db.add_all([line_b, line_c])
    db.commit()
    return {"assembly": assembly, "b": b, "c": c, "rev0": rev0, "line_b": line_b, "line_c": line_c, "center": center}


def _customer_revision(client, headers, part_id: int, **body):
    payload = {"new_revision": "1", "reason": "Customer drawing rev 1", **body}
    return client.post(f"{API}/parts/{part_id}/customer-revision", headers=headers, json=payload)


def _entry(
    db: Session,
    part: Part,
    author: User,
    *,
    status: str = "recorded",
    scope: str = "all_units",
    revision: str = "0",
    kind: str = "engineering_change",
    find_number: str | None = "27-1",
    component: Part | None = None,
    bom_item: BOMItem | None = None,
) -> PartChangeEntry:
    entry = PartChangeEntry(
        company_id=part.company_id,
        part_id=part.id,
        part_revision=revision,
        kind=kind,
        status=status,
        description=f"ZZ change {status} {scope}",
        find_number=find_number,
        component_part_id=component.id if component else None,
        bom_item_id=bom_item.id if bom_item else None,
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


def _audit(db: Session, resource_type: str, resource_id: int):
    return (
        db.query(AuditLog)
        .filter(AuditLog.resource_type == resource_type, AuditLog.resource_id == resource_id)
        .order_by(AuditLog.id)
        .all()
    )


def _boms(db: Session, part: Part):
    db.expire_all()
    return db.query(BOM).filter(BOM.part_id == part.id).order_by(BOM.id).all()


def _counts(db: Session):
    db.expire_all()
    return (
        db.query(BOM).count(),
        db.query(BOMItem).count(),
        db.query(PartRevision).count(),
        db.query(PartChangeEvent).count(),
        db.query(PartChangeEntry).filter(PartChangeEntry.status == "needs_reconfirmation").count(),
    )


def _new_revision(client, people, world) -> BOM:
    response = _customer_revision(client, _h(people, "admin"), world["assembly"].id)
    assert response.status_code == 201, response.text
    return _boms_by_revision(client, world)["1"]


def _boms_by_revision(_client, world) -> Dict[str, BOM]:
    from sqlalchemy.orm import object_session

    db = object_session(world["assembly"])
    return {bom.revision: bom for bom in _boms(db, world["assembly"])}


def _release_and_activate(client, people, bom_id: int, who: str = "admin"):
    released = client.post(f"{API}/bom/{bom_id}/release", headers=_h(people, "admin"))
    assert released.status_code == 200, released.text
    return client.post(f"{API}/bom/{bom_id}/activate", headers=_h(people, who))


# --------------------------------------------------------------------------- customer revision


class TestCustomerRevision:
    def test_bumps_the_part_and_copies_every_line_into_a_draft_inactive_bom(self, client, db_session, people, world):
        response = _customer_revision(client, _h(people, "supervisor"), world["assembly"].id)
        assert response.status_code == 201, response.text
        body = response.json()
        assert (body["previous_revision"], body["revision"], body["copied_line_count"]) == ("0", "1", 2)
        assert body["source_bom_id"] == world["rev0"].id

        db_session.expire_all()
        assert db_session.get(Part, world["assembly"].id).revision == "1"
        history = db_session.query(PartRevision).filter(PartRevision.part_id == world["assembly"].id).all()
        assert sorted(row.revision for row in history) == ["0", "1"]  # baseline + bump: a recorded revision

        old, new = _boms(db_session, world["assembly"])
        assert (old.revision, old.status, old.is_active) == ("0", "released", True)
        assert new.id == body["new_bom_id"]
        assert (new.revision, new.status, new.is_active) == ("1", "draft", False)
        assert (new.description, new.bom_type, new.approved_by, new.effective_date) == (
            "ZZ unit BOM",
            "standard",
            None,
            None,
        )

        columns = bom_revision_service.copied_line_columns()
        source_lines = sorted(old.items, key=lambda item: item.item_number)
        copied_lines = sorted(new.items, key=lambda item: item.item_number)
        assert len(copied_lines) == 2
        for source, copy in zip(source_lines, copied_lines):
            assert copy.id != source.id and copy.bom_id == new.id and copy.company_id == 1
            assert {c: getattr(copy, c) for c in columns} == {c: getattr(source, c) for c in columns}

        assert [row.action for row in _audit(db_session, "bom", new.id)] == ["CREATE"]
        part_rows = _audit(db_session, "part", world["assembly"].id)
        assert part_rows[-1].extra_data["customer_revision"] is True
        assert part_rows[-1].extra_data["new_bom_id"] == new.id

    def test_every_line_column_is_copied(self):
        """A new ``BOMItem`` column is copied unless it is named here -- never dropped silently."""
        columns = {column.key for column in BOMItem.__table__.columns}
        assert columns - set(bom_revision_service.copied_line_columns()) == {
            "id",
            "bom_id",
            "company_id",
            "created_at",
            "updated_at",
        }

    def test_carries_forward_exactly_the_open_all_units_changes(self, client, db_session, people, world):
        part, admin = world["assembly"], people["admin"]
        moving = [_entry(db_session, part, admin) for _ in range(3)]
        staying = [
            _entry(db_session, part, admin, status="verified"),
            _entry(db_session, part, admin, scope="this_unit_only"),
            _entry(db_session, part, admin, status="withdrawn"),
            _entry(db_session, part, admin, kind="floor_suggestion", status="open"),
        ]
        before = {entry.id: entry.status for entry in staying}

        response = _customer_revision(client, _h(people, "admin"), part.id)
        assert response.status_code == 201, response.text
        assert response.json()["carried_forward_entry_ids"] == [entry.id for entry in moving]

        db_session.expire_all()
        for entry in moving:
            row = db_session.get(PartChangeEntry, entry.id)
            assert (row.status, row.part_revision) == ("needs_reconfirmation", "0")
            events = db_session.query(PartChangeEvent).filter(PartChangeEvent.entry_id == entry.id).all()
            assert [(e.kind, e.from_status, e.to_status) for e in events] == [
                ("status_changed", "recorded", "needs_reconfirmation")
            ]
            assert [r.action for r in _audit(db_session, "part_change_entry", entry.id)] == ["STATUS_CHANGE"]
        for entry in staying:
            assert db_session.get(PartChangeEntry, entry.id).status == before[entry.id]
            assert db_session.query(PartChangeEvent).filter(PartChangeEvent.entry_id == entry.id).count() == 0

    def test_the_old_revision_is_matched_trimmed_and_case_folded(self, client, db_session, people, world):
        """A workbook-imported spelling of the old label moves; since PR 11 (owner Q6 default) an OLDER label
        moves too -- the carry selector has no label predicate, so a backlog left by an earlier bump heals."""
        part, admin = world["assembly"], people["admin"]
        part.revision = "a"
        db_session.commit()
        padded = _entry(db_session, part, admin, revision=" A ")
        older = _entry(db_session, part, admin, revision="z")  # an older label

        response = _customer_revision(client, _h(people, "admin"), part.id, new_revision="B")
        assert response.status_code == 201, response.text
        assert response.json()["carried_forward_entry_ids"] == sorted([padded.id, older.id])
        db_session.expire_all()
        assert db_session.get(PartChangeEntry, padded.id).status == "needs_reconfirmation"
        assert db_session.get(PartChangeEntry, older.id).status == "needs_reconfirmation"

    @pytest.mark.parametrize("deleted", [False, True])
    def test_a_bom_already_at_the_label_is_409_and_nothing_changes(self, client, db_session, people, world, deleted):
        existing = BOM(part_id=world["assembly"].id, revision="1", status="draft", is_active=False, company_id=1)
        existing.is_deleted = deleted
        db_session.add(existing)
        db_session.commit()
        before = _counts(db_session)
        response = _customer_revision(client, _h(people, "admin"), world["assembly"].id)
        assert response.status_code == 409, response.text
        assert _counts(db_session) == before
        assert db_session.get(Part, world["assembly"].id).revision == "0"

    @pytest.mark.parametrize("deleted", [False, True])
    @pytest.mark.parametrize("spelling", [" 1", "1 ", " 1 "])
    def test_a_legacy_spelling_of_the_label_is_the_shared_409(
        self, client, db_session, people, world, spelling, deleted
    ):
        """PR 12a: the door probes through ``assert_bom_label_free`` -- one text with the copy and the rename."""
        existing = BOM(part_id=world["assembly"].id, revision=spelling, status="draft", is_active=False, company_id=1)
        existing.is_deleted = deleted
        db_session.add(existing)
        db_session.commit()
        before = _counts(db_session)
        response = _customer_revision(client, _h(people, "admin"), world["assembly"].id)
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == bom_revision_service.bom_label_taken_detail("ZZ-100-TEST-A", "1")
        assert response.json()["detail"] == (
            "Part ZZ-100-TEST-A already has a BOM at revision 1 (a deleted one counts: restore it)."
        )
        assert _counts(db_session) == before
        assert db_session.get(Part, world["assembly"].id).revision == "0"

    def test_the_normalized_index_backstops_a_probe_that_misses(self, client, db_session, people, world, monkeypatch):
        """Migration 147: a spaced legacy ``" 1"`` passes the RAW key; the normalized index refuses the copy.

        The probe is switched off to stand in for a racing writer (SQLite ignores the part lock); the
        route's existing IntegrityError catch answers 409 and nothing -- not even the revision bump -- is kept.
        """
        db_session.add(BOM(part_id=world["assembly"].id, revision=" 1", status="draft", is_active=False, company_id=1))
        db_session.commit()
        monkeypatch.setattr(bom_revision_service, "_bom_at_label", lambda *args, **kwargs: None)
        before = _counts(db_session)
        response = _customer_revision(client, _h(people, "admin"), world["assembly"].id)
        assert response.status_code == 409, response.text
        assert "changed by another request at the same time" in response.json()["detail"]
        assert _counts(db_session) == before
        assert db_session.get(Part, world["assembly"].id).revision == "0"

    def test_no_active_bom_is_409(self, client, db_session, people, world):
        world["rev0"].is_active = False
        db_session.commit()
        response = _customer_revision(client, _h(people, "admin"), world["assembly"].id)
        assert response.status_code == 409 and "no active BOM" in response.json()["detail"]

    def test_the_revision_door_refusals_apply(self, client, db_session, people, world):
        before = _counts(db_session)
        same = _customer_revision(client, _h(people, "admin"), world["assembly"].id, new_revision="0")
        assert same.status_code == 409, same.text
        bad = _customer_revision(client, _h(people, "admin"), world["assembly"].id, new_revision="1-A")
        assert bad.status_code == 422, bad.text
        assert _counts(db_session) == before

    def test_another_company_cannot_reach_the_part(self, client, db_session, people, world):
        response = _customer_revision(client, _h(people, "other_admin"), world["assembly"].id)
        assert response.status_code == 404

    @pytest.mark.parametrize("who", ["operator", "granted_operator"])
    def test_roles_outside_admin_manager_supervisor_are_403(self, client, db_session, people, world, who):
        before = _counts(db_session)
        response = _customer_revision(client, _h(people, who), world["assembly"].id)
        assert response.status_code == 403, response.text
        assert _counts(db_session) == before

    def test_an_api_token_and_a_badge_only_session_are_403_and_write_nothing(self, client, db_session, people, world):
        token = _api_token_headers(client, people, people["admin"])
        before = _counts(db_session)
        response = _customer_revision(client, token, world["assembly"].id)
        assert response.status_code == 403 and response.json()["detail"] == API_TOKEN_BOM_REVISION
        badge = _customer_revision(client, _badge_only(people["admin"]), world["assembly"].id)
        assert badge.status_code == 403 and badge.json()["detail"] == change_service.BADGE_ONLY_DETAIL
        assert _counts(db_session) == before

    def test_a_failed_required_audit_is_503_and_saves_nothing(self, client, db_session, people, world, monkeypatch):
        _entry(db_session, world["assembly"], people["admin"])
        before = _counts(db_session)
        original = AuditService.log_required

        def refuse_bom(self, action, resource_type, **kwargs):
            if resource_type == "bom":
                raise AuditWriteError("audit store down")
            return original(self, action, resource_type, **kwargs)

        monkeypatch.setattr(AuditService, "log_required", refuse_bom)
        response = _customer_revision(client, _h(people, "admin"), world["assembly"].id)
        assert response.status_code == 503, response.text
        assert response.json()["detail"] == bom_revision_service.CUSTOMER_REVISION_AUDIT_DETAIL
        assert _counts(db_session) == before
        assert db_session.get(Part, world["assembly"].id).revision == "0"


# --------------------------------------------------------------------------- activate


class TestActivate:
    def test_a_draft_is_409(self, client, db_session, people, world):
        new = _new_revision(client, people, world)
        response = client.post(f"{API}/bom/{new.id}/activate", headers=_h(people, "admin"))
        assert response.status_code == 409 and "Release it first" in response.json()["detail"]

    def test_already_active_is_409(self, client, db_session, people, world):
        response = client.post(f"{API}/bom/{world['rev0'].id}/activate", headers=_h(people, "admin"))
        assert response.status_code == 409 and "already the active BOM" in response.json()["detail"]

    def test_flips_both_boms_audits_both_and_leaves_pinned_jobs_alone(self, client, db_session, people, world):
        job = WorkOrder(
            work_order_number="WO-ZZ-PIN-0",
            part_id=world["assembly"].id,
            quantity_ordered=QTY,
            status=WorkOrderStatus.RELEASED,
            due_date=date.today() + timedelta(days=5),
            bom_id=world["rev0"].id,
            company_id=1,
        )
        db_session.add(job)
        db_session.commit()
        new = _new_revision(client, people, world)

        response = _release_and_activate(client, people, new.id, who="manager")
        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["bom_id"], body["revision"], body["is_active"]) == (new.id, "1", True)
        assert (body["previous_bom_id"], body["previous_bom_revision"]) == (world["rev0"].id, "0")

        old, current = _boms(db_session, world["assembly"])
        assert (old.status, old.is_active) == ("released", False)
        assert (current.status, current.is_active) == ("released", True)
        assert db_session.get(WorkOrder, job.id).bom_id == world["rev0"].id
        assert _audit(db_session, "bom", old.id)[-1].extra_data["event"] == "bom_deactivated"
        activated = _audit(db_session, "bom", current.id)[-1].extra_data
        assert (activated["event"], activated["part_revision"]) == ("bom_activated", "1")
        assert "part_revision_differs" not in activated
        assert (body["part_revision"], body["part_revision_differs"]) == ("1", False)

    def test_rolling_back_to_an_older_revision_bom_is_allowed_and_put_on_the_record(
        self, client, db_session, people, world
    ):
        new = _new_revision(client, people, world)
        assert _release_and_activate(client, people, new.id).status_code == 200
        response = client.post(f"{API}/bom/{world['rev0'].id}/activate", headers=_h(people, "admin"))
        assert response.status_code == 200, response.text
        assert (response.json()["part_revision"], response.json()["part_revision_differs"]) == ("1", True)
        row = _audit(db_session, "bom", world["rev0"].id)[-1].extra_data
        assert (row["event"], row["part_revision"], row["part_revision_differs"]) == ("bom_activated", "1", True)

    def test_open_reconfirmation_items_do_not_block_activation(self, client, db_session, people, world):
        entry = _entry(db_session, world["assembly"], people["admin"])
        new = _new_revision(client, people, world)
        assert db_session.get(PartChangeEntry, entry.id).status == "needs_reconfirmation"
        assert _release_and_activate(client, people, new.id).status_code == 200

    @pytest.mark.parametrize("who", ["supervisor", "granted_operator"])
    def test_only_admin_and_manager(self, client, db_session, people, world, who):
        new = _new_revision(client, people, world)
        response = _release_and_activate(client, people, new.id, who=who)
        assert response.status_code == 403
        assert db_session.get(BOM, world["rev0"].id).is_active is True

    def test_an_api_token_and_a_badge_only_session_are_403(self, client, db_session, people, world):
        new = _new_revision(client, people, world)
        assert client.post(f"{API}/bom/{new.id}/release", headers=_h(people, "admin")).status_code == 200
        token = _api_token_headers(client, people, people["admin"])
        response = client.post(f"{API}/bom/{new.id}/activate", headers=token)
        assert response.status_code == 403 and response.json()["detail"] == API_TOKEN_BOM_REVISION
        badge = client.post(f"{API}/bom/{new.id}/activate", headers=_badge_only(people["admin"]))
        assert badge.status_code == 403
        assert db_session.get(BOM, world["rev0"].id).is_active is True

    def test_an_armed_part_with_a_blocking_diagnostic_is_409_and_nothing_changes(
        self, client, db_session, people, world
    ):
        new = _new_revision(client, people, world)
        line = db_session.query(BOMItem).filter(BOMItem.bom_id == new.id, BOMItem.item_number == 20).one()
        line.quantity = 0.0  # zero_bom_quantity is a blocking readiness diagnostic
        world["assembly"].backflush_components = True
        db_session.commit()
        response = _release_and_activate(client, people, new.id)
        assert response.status_code == 409, response.text
        assert "ZZ-100-TEST-A" in response.json()["detail"]
        db_session.expire_all()
        assert db_session.get(BOM, world["rev0"].id).is_active is True
        assert db_session.get(BOM, new.id).is_active is False
        assert not [
            r for r in _audit(db_session, "bom", new.id) if (r.extra_data or {}).get("event") == "bom_activated"
        ]

    def test_an_armed_part_with_a_clean_bom_activates_and_names_it(self, client, db_session, people, world):
        world["line_b"].is_alternate, world["line_b"].alternate_group = False, None  # an orphan alternate blocks
        db_session.commit()
        new = _new_revision(client, people, world)
        world["assembly"].backflush_components = True
        db_session.commit()
        response = _release_and_activate(client, people, new.id)
        assert response.status_code == 200, response.text
        assert response.json()["backflush_armed_parts"] == ["ZZ-100-TEST-A"]

    def test_editing_the_inactive_draft_copy_warns_nothing_for_an_armed_part(self, client, db_session, people, world):
        """Nothing explodes the inactive copy until activation, and activation re-checks armed parts itself."""
        new = _new_revision(client, people, world)
        world["assembly"].backflush_components = True
        db_session.commit()
        response = client.post(
            f"{API}/bom/{new.id}/items",
            headers=_h(people, "admin"),
            json={"component_part_id": world["c"].id, "item_number": 30, "quantity": 1, "item_type": "buy"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["backflush_armed_warning"] is None

    def test_a_concurrent_activation_loses_with_409(self, client, db_session, people, world, monkeypatch):
        """The previous-row probe misses a row a racing request just activated: the partial unique refuses."""
        new = _new_revision(client, people, world)
        assert client.post(f"{API}/bom/{new.id}/release", headers=_h(people, "admin")).status_code == 200
        original = bom_revision_service.tenant_query
        calls = []

        def blind_previous(db, model, company_id):
            query = original(db, model, company_id)
            calls.append(model)
            return query.filter(false()) if len(calls) == 3 else query

        monkeypatch.setattr(bom_revision_service, "tenant_query", blind_previous)
        response = client.post(f"{API}/bom/{new.id}/activate", headers=_h(people, "admin"))
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == bom_revision_service.ACTIVATION_RACE_DETAIL
        db_session.expire_all()
        assert db_session.get(BOM, world["rev0"].id).is_active is True
        assert db_session.get(BOM, new.id).is_active is False

    def test_a_failed_required_audit_is_503_and_nothing_flips(self, client, db_session, people, world, monkeypatch):
        new = _new_revision(client, people, world)
        assert client.post(f"{API}/bom/{new.id}/release", headers=_h(people, "admin")).status_code == 200

        def refuse(self, *args, **kwargs):
            raise AuditWriteError("audit store down")

        monkeypatch.setattr(AuditService, "log_required", refuse)
        response = client.post(f"{API}/bom/{new.id}/activate", headers=_h(people, "admin"))
        assert response.status_code == 503, response.text
        db_session.expire_all()
        assert db_session.get(BOM, world["rev0"].id).is_active is True
        assert db_session.get(BOM, new.id).is_active is False


def test_the_bom_list_narrows_to_one_part_with_every_live_revision(client, db_session, people, world):
    """``GET /bom/?part_id=`` is what the revision panel reads: one part's BOMs, not the company's."""
    other = _part(db_session, "ZZ-300-TEST-D", "assembly")
    db_session.add(BOM(part_id=other.id, revision="1", status="released", is_active=True, company_id=1))
    db_session.commit()
    new = _new_revision(client, people, world)
    response = client.get(
        f"{API}/bom/", headers=_h(people, "admin"), params={"part_id": world["assembly"].id, "active_only": False}
    )
    assert response.status_code == 200, response.text
    assert [(row["id"], row["part_id"]) for row in response.json()] == [
        (world["rev0"].id, world["assembly"].id),
        (new.id, world["assembly"].id),
    ]
    active = client.get(f"{API}/bom/", headers=_h(people, "admin"), params={"part_id": world["assembly"].id})
    assert [row["id"] for row in active.json()] == [world["rev0"].id]


# --------------------------------------------------------------------------- reconfirm


def _reconfirm(client, headers, entry_id: int, decision: str, version: int = 2, reason: str = "Checked rev 1"):
    return client.post(
        f"{LOG}/{entry_id}/reconfirm",
        headers=headers,
        json={"expected_version": version, "decision": decision, "reason": reason},
    )


class TestReconfirm:
    def test_still_needed_records_a_linked_entry_at_the_new_revision(self, client, db_session, people, world):
        entry = _entry(db_session, world["assembly"], people["admin"], component=world["b"], bom_item=world["line_b"])
        new = _new_revision(client, people, world)
        response = _reconfirm(client, _h(people, "granted_operator"), entry.id, "still_needed")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "superseded" and body["superseded_by_entry_id"]
        assert [e["kind"] for e in body["events"]][-1] == "reconfirmed"

        db_session.expire_all()
        old = db_session.get(PartChangeEntry, entry.id)
        assert (old.part_revision, old.bom_item_id) == ("0", world["line_b"].id)  # the old record is untouched
        replacement = db_session.get(PartChangeEntry, body["superseded_by_entry_id"])
        new_line = db_session.query(BOMItem).filter(BOMItem.bom_id == new.id, BOMItem.find_number == "27-1").one()
        assert (replacement.part_revision, replacement.status, replacement.kind, replacement.scope) == (
            "1",
            "recorded",
            "engineering_change",
            "all_units",
        )
        assert (replacement.find_number, replacement.component_part_id, replacement.bom_item_id) == (
            "27-1",
            world["b"].id,
            new_line.id,
        )
        assert replacement.description == entry.description
        assert replacement.author_id == people["granted_operator"].id
        events = db_session.query(PartChangeEvent).filter(PartChangeEvent.entry_id == replacement.id).all()
        assert [e.kind for e in events] == ["recorded"]
        assert events[0].changes["reconfirmed_from_entry_id"] == entry.id
        assert [r.action for r in _audit(db_session, "part_change_entry", replacement.id)] == ["CREATE"]
        assert _audit(db_session, "part_change_entry", entry.id)[-1].extra_data["decision"] == "still_needed"

    @pytest.mark.parametrize("stale", [False, True])
    def test_still_needed_revalidates_the_links_it_copies(self, client, db_session, people, world, stale):
        """A NEW record re-validates its component and drawing; a stale one is dropped and disclosed."""
        document = Document(
            document_number=f"DOC-ZZ-RECONF-{int(stale)}",
            title="ZZ drawing",
            document_type=DocumentType.DRAWING,
            access_level="export_controlled" if stale else "standard",
            company_id=1,
        )
        db_session.add(document)
        db_session.commit()
        entry = _entry(db_session, world["assembly"], people["admin"], component=world["b"])
        entry.document_id = document.id
        db_session.commit()
        _new_revision(client, people, world)
        if stale:
            world["b"].is_deleted = True  # the component was retired after the change was recorded
            db_session.commit()

        db_session.expire_all()
        version = db_session.get(PartChangeEntry, entry.id).version
        response = _reconfirm(client, _h(people, "admin"), entry.id, "still_needed", version=version)
        assert response.status_code == 200, response.text
        db_session.expire_all()
        old = db_session.get(PartChangeEntry, entry.id)
        assert (old.component_part_id, old.document_id) == (world["b"].id, document.id)  # the record stays
        replacement = db_session.get(PartChangeEntry, response.json()["superseded_by_entry_id"])
        recorded = db_session.query(PartChangeEvent).filter(PartChangeEvent.entry_id == replacement.id).one()
        created = _audit(db_session, "part_change_entry", replacement.id)[0]
        if stale:
            assert (replacement.component_part_id, replacement.component_revision, replacement.document_id) == (
                None,
                None,
                None,
            )
            assert replacement.find_number == "27-1"
            assert recorded.changes["dropped_links"] == ["component_part_id", "document_id"]
            assert created.extra_data["dropped_links"] == ["component_part_id", "document_id"]
        else:
            assert (replacement.component_part_id, replacement.document_id) == (world["b"].id, document.id)
            assert "dropped_links" not in recorded.changes
            assert "dropped_links" not in created.extra_data

    def test_obsolete_withdraws_the_entry(self, client, db_session, people, world):
        entry = _entry(db_session, world["assembly"], people["admin"])
        _new_revision(client, people, world)
        entries_before = db_session.query(PartChangeEntry).count()
        response = _reconfirm(client, _h(people, "admin"), entry.id, "obsolete", reason="Rev 1 drawing fixes it")
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "withdrawn"
        event = response.json()["events"][-1]
        assert (event["kind"], event["decision"], event["body"]) == (
            "reconfirmed",
            "obsolete",
            "Rev 1 drawing fixes it",
        )
        assert db_session.query(PartChangeEntry).count() == entries_before

    def test_an_ambiguous_find_number_links_no_line(self, client, db_session, people, world):
        world["line_c"].find_number = "27-1"  # two lines carry 27-1 ...
        db_session.commit()
        entry = _entry(db_session, world["assembly"], people["admin"])  # ... and the entry names no component
        _new_revision(client, people, world)
        response = _reconfirm(client, _h(people, "admin"), entry.id, "still_needed")
        assert response.status_code == 200, response.text
        replacement = db_session.get(PartChangeEntry, response.json()["superseded_by_entry_id"])
        assert replacement.bom_item_id is None and replacement.find_number == "27-1"

    def test_only_a_needs_reconfirmation_entry(self, client, db_session, people, world):
        entry = _entry(db_session, world["assembly"], people["admin"])
        response = _reconfirm(client, _h(people, "admin"), entry.id, "still_needed", version=1)
        assert response.status_code == 409

    def test_a_stale_version_is_409(self, client, db_session, people, world):
        entry = _entry(db_session, world["assembly"], people["admin"])
        _new_revision(client, people, world)
        assert _reconfirm(client, _h(people, "admin"), entry.id, "obsolete", version=1).status_code == 409

    def test_gates(self, client, db_session, people, world):
        entry = _entry(db_session, world["assembly"], people["admin"])
        _new_revision(client, people, world)
        token = _api_token_headers(client, people, people["admin"])
        refused = _reconfirm(client, token, entry.id, "obsolete")
        assert refused.status_code == 403 and refused.json()["detail"] == API_TOKEN_PART_CHANGE
        assert _reconfirm(client, _badge_only(people["admin"]), entry.id, "obsolete").status_code == 403
        assert _reconfirm(client, _h(people, "supervisor"), entry.id, "obsolete").status_code == 403
        db_session.expire_all()
        assert db_session.get(PartChangeEntry, entry.id).status == "needs_reconfirmation"


# --------------------------------------------------------------------------- duplicate / template warning


def _job(db: Session, world, bom_id: int) -> WorkOrder:
    job = WorkOrder(
        work_order_number=f"WO-ZZ-{bom_id}",
        part_id=world["assembly"].id,
        quantity_ordered=QTY,
        status=WorkOrderStatus.RELEASED,
        due_date=date.today() + timedelta(days=5),
        bom_id=bom_id,
        company_id=1,
    )
    db.add(job)
    db.flush()
    db.add(
        WorkOrderOperation(
            work_order_id=job.id,
            work_center_id=world["center"].id,
            sequence=10,
            name="ZZ-200-TEST-B - Kit",
            component_part_id=world["b"].id,
            component_quantity=2.0 * QTY,
            company_id=1,
        )
    )
    db.commit()
    return job


class TestCopiesOfAnOldRevisionJob:
    def test_duplicate_keeps_the_old_bom_with_a_warning(self, client, db_session, people, world):
        job = _job(db_session, world, world["rev0"].id)
        clean = client.post(
            f"{API}/work-orders/{job.id}/duplicate", headers=_h(people, "admin"), json={"quantity_ordered": QTY}
        )
        assert clean.status_code == 201, clean.text
        assert clean.json()["bom_revision_warning"] is None

        new = _new_revision(client, people, world)
        assert _release_and_activate(client, people, new.id).status_code == 200
        response = client.post(
            f"{API}/work-orders/{job.id}/duplicate", headers=_h(people, "admin"), json={"quantity_ordered": QTY}
        )
        assert response.status_code == 201, response.text
        warning = response.json()["bom_revision_warning"]
        assert "revision 0" in warning and "revision 1" in warning
        copy = db_session.get(WorkOrder, response.json()["work_order"]["id"])
        assert copy.bom_id == world["rev0"].id
        row = _audit(db_session, "work_order", copy.id)[0]
        assert row.extra_data["bom_revision_warning"] == warning
        assert row.extra_data["bom_id"] == world["rev0"].id

    def test_template_use_keeps_the_old_bom_with_a_warning(self, client, db_session, people, world):
        job = _job(db_session, world, world["rev0"].id)
        saved = client.post(
            f"{API}/work-order-templates",
            headers=_h(people, "admin"),
            json={"source_work_order_id": job.id, "name": "ZZ rev 0 job"},
        )
        assert saved.status_code == 201, saved.text
        new = _new_revision(client, people, world)
        assert _release_and_activate(client, people, new.id).status_code == 200

        used = client.post(f"{API}/work-order-templates/{saved.json()['id']}/use", headers=_h(people, "admin"), json={})
        assert used.status_code == 201, used.text
        assert "revision 1" in used.json()["bom_revision_warning"]
        assert db_session.get(WorkOrder, used.json()["work_order"]["id"]).bom_id == world["rev0"].id


# --------------------------------------------------------------------------- MCP + credential enumeration


def test_the_new_writes_are_not_mcp_tools():
    routes = {(method.upper(), path) for path, item in app.openapi()["paths"].items() for method in item}
    assert BOM_REVISION_OPERATIONS <= routes
    assert BOM_REVISION_OPERATIONS <= set(EXCLUDED_OPERATIONS)
    assert ("POST", "/api/v1/part-change-log/{entry_id}/reconfirm") in PART_CHANGE_JUDGMENT_OPERATIONS
    assert PART_CHANGE_JUDGMENT_OPERATIONS <= set(EXCLUDED_OPERATIONS)
