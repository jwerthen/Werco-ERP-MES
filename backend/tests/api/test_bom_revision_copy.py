"""Unit change log PR 9: ``POST /parts/{part_id}/bom-revision-copy`` -- copy a part's active BOM to a
DRAFT, INACTIVE BOM at the part's CURRENT recorded revision, for a part bumped by another door.

* the same copy core as the 7b customer revision (one writer), no bump, no carry-forward, no cascade;
* the target label is always ``parts.revision`` -- an invalid one is the verb's own 409, never the
  revision door's 422 naming ``new_revision``, and a blank one is never read as ``A``;
* two compare-and-swap fields (``expected_revision``, ``source_bom_id``) stand in for the version
  column ``Part`` / ``BOM`` do not have;
* Admin / Manager / Supervisor by role; every API token, station / badge token and badge-only session 403;
* one required ``bom`` CREATE audit row (503, nothing saved);
* ``PUT /bom/{id}``'s rename probe now compares trimmed and case-folded, tombstones included (owner Q12).

Fictitious data only: ZZ-100-TEST-A (unit), ZZ-200-TEST-B (sub-assembly), ZZ-201-TEST-C /
ZZ-202-TEST-D / ZZ-203-TEST-E (components), revisions 0 / 1 / A / B.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Dict

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.endpoints.work_orders import _collect_bom_components, bom_for_work_order
from app.core.credentials import API_TOKEN_BOM_REVISION
from app.core.security import create_access_token
from app.main import app
from app.mcp.catalog import BOM_REVISION_OPERATIONS, EXCLUDED_OPERATIONS
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.document import Document, DocumentType
from app.models.part import Part
from app.models.part_change import PartChangeEntry, PartChangeEvent
from app.models.part_revision import PartRevision
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.services import bom_revision_service
from app.services.audit_service import AuditService, AuditWriteError
from app.services.part_change_service import BADGE_ONLY_DETAIL, INSUFFICIENT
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
ROUTE = ("POST", "/api/v1/parts/{part_id}/bom-revision-copy")


# --------------------------------------------------------------------------- fixtures


@pytest.fixture
def people(db_session: Session) -> Dict[str, User]:
    ensure_company(db_session, 1)
    ensure_company(db_session, 2)
    users = {
        "admin": make_user(db_session, role=UserRole.ADMIN),
        "manager": make_user(db_session, role=UserRole.MANAGER),
        "supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "granted_supervisor": make_user(db_session, role=UserRole.SUPERVISOR),
        "operator": make_user(db_session, role=UserRole.OPERATOR),
        "quality": make_user(db_session, role=UserRole.QUALITY),
        "viewer": make_user(db_session, role=UserRole.VIEWER),
        "granted_operator": make_user(db_session, role=UserRole.OPERATOR),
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


def _part(db: Session, number: str, part_type: str, *, revision: str = "0", company_id: int = 1) -> Part:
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


def _bom(db: Session, part: Part, revision: str, lines, *, status="released", active=True, company_id=1) -> BOM:
    bom = BOM(
        part_id=part.id,
        revision=revision,
        description=f"ZZ {part.part_number} BOM",
        bom_type="standard",
        status=status,
        is_active=active,
        company_id=company_id,
    )
    db.add(bom)
    db.flush()
    for item_number, (component, quantity, item_type) in enumerate(lines, start=1):
        db.add(
            BOMItem(
                bom_id=bom.id,
                component_part_id=component.id,
                item_number=item_number * 10,
                quantity=quantity,
                item_type=item_type,
                line_type="component",
                find_number=str(item_number),
                company_id=company_id,
            )
        )
    db.flush()
    return bom


def _tree(db: Session, company_id: int = 1) -> Dict[str, object]:
    """ZZ-100-TEST-A (BOM rev 0: 2 x ZZ-200-TEST-B) -> ZZ-200-TEST-B (BOM rev 0: C, D, E) -> ZZ-201-TEST-C (BOM A: D).

    ZZ-200-TEST-B's part revision is "0"; the tests move it with the plain revision door first.
    """
    unit = _part(db, "ZZ-100-TEST-A", "assembly", company_id=company_id)
    sub = _part(db, "ZZ-200-TEST-B", "assembly", company_id=company_id)
    c = _part(db, "ZZ-201-TEST-C", "assembly", revision="A", company_id=company_id)
    d = _part(db, "ZZ-202-TEST-D", "purchased", revision="A", company_id=company_id)
    e = _part(db, "ZZ-203-TEST-E", "purchased", revision="A", company_id=company_id)
    unit_bom = _bom(db, unit, "0", [(sub, 2.0, "make")], company_id=company_id)
    sub_bom = _bom(db, sub, "0", [(c, 1.0, "make"), (d, 3.0, "buy"), (e, 4.0, "buy")], company_id=company_id)
    c_bom = _bom(db, c, "A", [(d, 5.0, "buy")], company_id=company_id)
    db.commit()
    return {"unit": unit, "sub": sub, "c": c, "d": d, "e": e, "unit_bom": unit_bom, "sub_bom": sub_bom, "c_bom": c_bom}


@pytest.fixture
def tree(db_session: Session, people):
    return _tree(db_session)


def _bump(client, people, part: Part, label: str = "1", who: str = "admin"):
    response = client.post(
        f"{API}/parts/{part.id}/revision",
        headers=_h(people, who),
        json={"new_revision": label, "reason": "Customer drawing moved"},
    )
    assert response.status_code == 200, response.text
    return response


def _copy(client, headers, part_id: int, **body):
    payload = {"reason": "Give rev 1 its BOM", "expected_revision": "1", **body}
    return client.post(f"{API}/parts/{part_id}/bom-revision-copy", headers=headers, json=payload)


def _boms(db: Session, part: Part):
    db.expire_all()
    return db.query(BOM).filter(BOM.part_id == part.id).order_by(BOM.id).all()


def _lines(db: Session, bom_id: int):
    return sorted(
        (line.component_part_id, line.item_number, line.quantity, line.find_number, line.item_type)
        for line in db.query(BOMItem).filter(BOMItem.bom_id == bom_id)
    )


def _snapshot(db: Session):
    db.expire_all()
    return {
        "boms": sorted((b.id, b.part_id, b.revision, b.status, b.is_active, b.is_deleted) for b in db.query(BOM).all()),
        "lines": db.query(BOMItem).count(),
        "revisions": db.query(PartRevision).count(),
        "entries": sorted((e.id, e.status) for e in db.query(PartChangeEntry).all()),
        "events": db.query(PartChangeEvent).count(),
        "audit": db.query(AuditLog).count(),
        "parts": sorted((p.id, p.revision) for p in db.query(Part).all()),
    }


def _api_token(client, people, holder: User, **extra) -> dict:
    response = client.post(
        f"{API}/api-tokens/", json={"user_id": holder.id, "label": "zz-bot", **extra}, headers=_h(people, "admin")
    )
    assert response.status_code == 201, response.text
    return bearer(response.json()["token"])


# --------------------------------------------------------------------------- the copy


class TestCopy:
    def test_copies_the_active_bom_to_a_draft_at_the_bumped_revision(self, client, db_session, people, tree):
        sub = tree["sub"]
        _bump(client, people, sub)
        revisions_before = db_session.query(PartRevision).count()

        response = _copy(client, _h(people, "supervisor"), sub.id, source_bom_id=tree["sub_bom"].id)
        assert response.status_code == 201, response.text
        body = response.json()
        assert body == {
            "part_id": sub.id,
            "part_number": "ZZ-200-TEST-B",
            "revision": "1",
            "source_bom_id": tree["sub_bom"].id,
            "source_bom_revision": "0",
            "new_bom_id": body["new_bom_id"],
            "copied_line_count": 3,
            "status": "draft",
            "is_active": False,
            "dead_component_lines": [],
        }

        old, new = _boms(db_session, sub)
        assert (old.id, old.revision, old.status, old.is_active) == (tree["sub_bom"].id, "0", "released", True)
        assert (new.id, new.revision, new.status, new.is_active, new.approved_by) == (
            body["new_bom_id"],
            "1",
            "draft",
            False,
            None,
        )
        assert (new.description, new.bom_type) == (old.description, old.bom_type)
        assert _lines(db_session, new.id) == _lines(db_session, old.id)
        assert db_session.get(Part, sub.id).revision == "1"
        # Not a revision event: no PartRevision row, nothing carried forward.
        assert db_session.query(PartRevision).count() == revisions_before
        assert db_session.query(PartChangeEntry).filter(PartChangeEntry.status == "needs_reconfirmation").count() == 0

    def test_the_label_is_the_recorded_revision_trimmed_and_upper_cased(self, client, db_session, people, tree):
        sub = tree["sub"]
        sub.revision = " b "  # a legacy spelling nothing normalized
        db_session.commit()
        response = _copy(client, _h(people, "admin"), sub.id, expected_revision="B")
        assert response.status_code == 201, response.text
        assert response.json()["revision"] == "B"
        assert [b.revision for b in _boms(db_session, sub)] == ["0", "B"]

    def test_a_3d_attachment_follows_by_reference(self, client, db_session, people, tree):
        drawing = Document(
            document_number=f"DOC-ZZ-{_next():05d}",
            title="ZZ drawing",
            document_type=DocumentType.DRAWING,
            access_level="standard",
            part_id=tree["d"].id,
            company_id=1,
        )
        db_session.add(drawing)
        db_session.commit()
        documents = db_session.query(Document).count()
        _bump(client, people, tree["sub"])
        assert _copy(client, _h(people, "admin"), tree["sub"].id).status_code == 201
        assert db_session.query(Document).count() == documents
        new = _boms(db_session, tree["sub"])[-1]
        copied_d = db_session.query(BOMItem).filter(BOMItem.bom_id == new.id, BOMItem.component_part_id == tree["d"].id)
        assert [
            d.id for d in db_session.query(Document).filter(Document.part_id == copied_d.one().component_part_id)
        ] == [drawing.id]

    def test_no_cascade_child_and_parent_boms_are_untouched(self, client, db_session, people, tree):
        unit_lines = _lines(db_session, tree["unit_bom"].id)
        c_lines = _lines(db_session, tree["c_bom"].id)
        _bump(client, people, tree["sub"])
        assert _copy(client, _h(people, "admin"), tree["sub"].id).status_code == 201
        assert [(b.id, b.revision, b.is_active) for b in _boms(db_session, tree["c"])] == [
            (tree["c_bom"].id, "A", True)
        ]
        assert _lines(db_session, tree["c_bom"].id) == c_lines
        assert [(b.id, b.revision, b.is_active) for b in _boms(db_session, tree["unit"])] == [
            (tree["unit_bom"].id, "0", True)
        ]
        assert _lines(db_session, tree["unit_bom"].id) == unit_lines


# --------------------------------------------------------------------------- refusals


class TestRefusals:
    def _refused(self, client, db_session, headers, part_id, status, detail=None, **body):
        before = _snapshot(db_session)
        response = _copy(client, headers, part_id, **body)
        assert response.status_code == status, response.text
        if detail is not None:
            assert response.json()["detail"] == detail
        assert _snapshot(db_session) == before
        return response

    def test_no_active_bom_is_409(self, client, db_session, people, tree):
        _bump(client, people, tree["sub"])
        tree["sub_bom"].is_active = False
        db_session.commit()
        self._refused(
            client,
            db_session,
            _h(people, "admin"),
            tree["sub"].id,
            409,
            "Part ZZ-200-TEST-B has no active BOM to copy.",
        )

    def test_the_active_bom_already_at_the_label_is_409(self, client, db_session, people, tree):
        self._refused(
            client,
            db_session,
            _h(people, "admin"),
            tree["sub"].id,
            409,
            "The active BOM of ZZ-200-TEST-B is already Rev 0; there is nothing to copy.",
            expected_revision="0",
        )

    @pytest.mark.parametrize("status", ["draft", "released", "deleted"])
    @pytest.mark.parametrize("spelling", ["1", " 1 "])
    def test_any_bom_at_the_label_is_409_whatever_its_status_or_spelling(
        self, client, db_session, people, tree, status, spelling
    ):
        _bump(client, people, tree["sub"])
        existing = BOM(
            part_id=tree["sub"].id,
            revision=spelling,
            status="draft" if status == "deleted" else status,
            is_active=False,
            company_id=1,
        )
        existing.is_deleted = status == "deleted"
        db_session.add(existing)
        db_session.commit()
        self._refused(
            client,
            db_session,
            _h(people, "admin"),
            tree["sub"].id,
            409,
            "Part ZZ-200-TEST-B already has a BOM at revision 1 (a deleted one counts: restore it).",
        )

    def test_a_lower_case_label_collides_too(self, client, db_session, people, tree):
        _bump(client, people, tree["sub"], label="B")
        db_session.add(BOM(part_id=tree["sub"].id, revision="b", status="draft", is_active=False, company_id=1))
        db_session.commit()
        self._refused(client, db_session, _h(people, "admin"), tree["sub"].id, 409, expected_revision="B")

    def test_a_stale_expected_revision_is_409(self, client, db_session, people, tree):
        _bump(client, people, tree["sub"])
        _bump(client, people, tree["sub"], label="2")  # a second bump landed after the person looked
        self._refused(
            client,
            db_session,
            _h(people, "admin"),
            tree["sub"].id,
            409,
            "Part ZZ-200-TEST-B is now at revision 2, not 1. Reload and retry.",
        )

    def test_a_stale_source_bom_is_409(self, client, db_session, people, tree):
        _bump(client, people, tree["sub"])
        self._refused(
            client,
            db_session,
            _h(people, "admin"),
            tree["sub"].id,
            409,
            "The active BOM of ZZ-200-TEST-B changed. Reload and retry.",
            source_bom_id=tree["c_bom"].id,
        )

    @pytest.mark.parametrize("raw", ["", "   ", "REV-C1", "ABCDEF"])
    def test_an_invalid_recorded_revision_is_the_verbs_own_409(self, client, db_session, people, tree, raw):
        """Never the revision door's 422 naming new_revision, and a blank is never read as A."""
        tree["sub"].revision = raw
        db_session.commit()
        response = self._refused(
            client,
            db_session,
            _h(people, "admin"),
            tree["sub"].id,
            409,
            f"Part ZZ-200-TEST-B's recorded revision '{raw}' is not a valid revision label (1-5 letters or digits). "
            "Move it to a valid revision with New revision first.",
            expected_revision=raw if raw.strip() else " ",
        )
        assert "new_revision" not in response.json()["detail"]

    def test_a_blank_reason_a_missing_field_and_an_unknown_field_are_422(self, client, db_session, people, tree):
        _bump(client, people, tree["sub"])
        self._refused(client, db_session, _h(people, "admin"), tree["sub"].id, 422, reason="   ")
        self._refused(client, db_session, _h(people, "admin"), tree["sub"].id, 422, is_active=True)
        before = _snapshot(db_session)
        absent = client.post(
            f"{API}/parts/{tree['sub'].id}/bom-revision-copy", headers=_h(people, "admin"), json={"reason": "x"}
        )
        assert absent.status_code == 422
        assert _snapshot(db_session) == before

    def test_a_deleted_part_is_404(self, client, db_session, people, tree):
        _bump(client, people, tree["sub"])
        tree["sub"].is_deleted = True
        db_session.commit()
        self._refused(client, db_session, _h(people, "admin"), tree["sub"].id, 404)

    def test_another_companys_part_is_404(self, client, db_session, people, tree):
        _bump(client, people, tree["sub"])
        self._refused(client, db_session, _h(people, "other_admin"), tree["sub"].id, 404)


# --------------------------------------------------------------------------- roles and credentials


class TestRolesAndCredentials:
    @pytest.mark.parametrize("who", ["admin", "manager", "supervisor", "granted_supervisor"])
    def test_admin_manager_and_supervisor_may_copy(self, client, db_session, people, tree, who):
        _bump(client, people, tree["sub"])
        assert _copy(client, _h(people, who), tree["sub"].id).status_code == 201

    @pytest.mark.parametrize("who", ["operator", "quality", "viewer", "granted_operator"])
    def test_every_other_role_and_the_grant_alone_are_403(self, client, db_session, people, tree, who):
        _bump(client, people, tree["sub"])
        before = _snapshot(db_session)
        assert _copy(client, _h(people, who), tree["sub"].id).status_code == 403
        assert _snapshot(db_session) == before

    @pytest.mark.parametrize("holder", ["admin", "supervisor"])
    def test_a_full_api_token_is_403_with_its_own_text(self, client, db_session, people, tree, holder):
        _bump(client, people, tree["sub"])
        token = _api_token(client, people, people[holder])
        before = _snapshot(db_session)
        response = _copy(client, token, tree["sub"].id)
        assert response.status_code == 403
        assert response.json()["detail"] == API_TOKEN_BOM_REVISION
        assert _snapshot(db_session) == before

    @pytest.mark.parametrize("ai_external", [False, True])
    def test_a_read_only_or_ai_external_token_is_403(self, client, db_session, people, tree, ai_external):
        """``get_current_user`` refuses a narrowed token's POST first (status only)."""
        _bump(client, people, tree["sub"])
        token = _api_token(client, people, people["admin"], scope="read_only", ai_external=ai_external)
        before = _snapshot(db_session)
        assert _copy(client, token, tree["sub"].id).status_code == 403
        assert _snapshot(db_session) == before

    def test_station_and_crew_badge_tokens_are_refused(self, client, db_session, people, tree):
        _bump(client, people, tree["sub"])
        station = make_kiosk_station(db_session)
        station_token = kiosk_token_for(station)
        badge = mint_badge_token(client, station_token, people["supervisor"].employee_id)
        assert badge.status_code in (200, 201), badge.text
        before = _snapshot(db_session)
        # A crew-station token is not a user credential at all on this route (401); the badge-minted
        # operator token is a person's, fenced to the shop floor and refused 403.
        assert _copy(client, bearer(station_token), tree["sub"].id).status_code == 401
        assert _copy(client, bearer(badge.json()["access_token"]), tree["sub"].id).status_code == 403
        assert _snapshot(db_session) == before

    def test_a_badge_only_session_is_403(self, client, db_session, people, tree):
        _bump(client, people, tree["sub"])
        supervisor = people["supervisor"]
        headers = bearer(
            create_access_token(subject=supervisor.id, company_id=supervisor.company_id, auth_methods=["badge"])
        )
        before = _snapshot(db_session)
        response = _copy(client, headers, tree["sub"].id)
        assert response.status_code == 403 and response.json()["detail"] == BADGE_ONLY_DETAIL
        assert _snapshot(db_session) == before

    def test_a_non_person_is_refused_by_the_service_before_any_read(self, db_session, monkeypatch):
        """The gate runs first: a station principal never reaches the part lock."""

        class Station:
            id = 0

        def must_not_lock(*args, **kwargs):  # pragma: no cover - reached only on a regression
            raise AssertionError("read before the person gate")

        monkeypatch.setattr(bom_revision_service, "lock_live_part_or_404", must_not_lock)
        monkeypatch.setattr(bom_revision_service, "is_api_token_credential", lambda user: False)
        monkeypatch.setattr(bom_revision_service, "is_interactive_person", lambda user: False)
        from fastapi import HTTPException

        from app.schemas.bom_revision import BOMRevisionCopyRequest

        with pytest.raises(HTTPException) as refused:
            bom_revision_service.copy_bom_to_current_revision(
                db_session,
                1,
                BOMRevisionCopyRequest(reason="x", expected_revision="1"),
                Station(),
                company_id=1,
                audit=None,  # type: ignore[arg-type]
            )
        assert (refused.value.status_code, refused.value.detail) == (403, INSUFFICIENT)


# --------------------------------------------------------------------------- audit


class TestAudit:
    def test_exactly_one_committed_bom_create_row(self, client, db_session, people, tree):
        _bump(client, people, tree["sub"])
        response = _copy(client, _h(people, "manager"), tree["sub"].id, source_bom_id=tree["sub_bom"].id)
        assert response.status_code == 201, response.text
        new_id = response.json()["new_bom_id"]

        db_session.rollback()  # a flushed-but-uncommitted row would vanish here
        rows = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "bom", AuditLog.resource_id == new_id)
            .order_by(AuditLog.id)
            .all()
        )
        assert [row.action for row in rows] == ["CREATE"]
        row = rows[0]
        assert row.resource_identifier == bom_revision_service.bom_identifier("ZZ-200-TEST-B", "1")
        assert row.new_values == {"revision": "1", "status": "draft", "is_active": False, "line_count": 3}
        assert row.extra_data["event"] == "bom_revision_copy"
        assert {
            k: row.extra_data[k] for k in ("source_bom_id", "source_bom_revision", "part_revision", "line_count")
        } == {
            "source_bom_id": tree["sub_bom"].id,
            "source_bom_revision": "0",
            "part_revision": "1",
            "line_count": 3,
        }
        assert row.extra_data["reason"] == "Give rev 1 its BOM"
        assert row.user_id == people["manager"].id
        # No other audit row from the copy: no part bump, no per-line rows, nothing on the source.
        assert db_session.query(AuditLog).filter(AuditLog.resource_type == "bom_line").count() == 0
        source_rows = db_session.query(AuditLog).filter(
            AuditLog.resource_type == "bom", AuditLog.resource_id == tree["sub_bom"].id
        )
        assert source_rows.count() == 0

    def test_a_failed_audit_is_503_and_saves_nothing(self, client, db_session, people, tree, monkeypatch):
        _bump(client, people, tree["sub"])
        before = _snapshot(db_session)

        def refuse(self, *args, **kwargs):
            raise AuditWriteError("audit store down")

        monkeypatch.setattr(AuditService, "log_required", refuse)
        response = _copy(client, _h(people, "admin"), tree["sub"].id)
        assert response.status_code == 503, response.text
        assert response.json()["detail"] == bom_revision_service.BOM_REVISION_COPY_AUDIT_DETAIL
        assert _snapshot(db_session) == before


# --------------------------------------------------------------------------- races


class TestRaces:
    def test_a_concurrent_copy_loses_with_409(self, client, db_session, people, tree, monkeypatch):
        """The label probe misses a row a racing request just wrote: the unique key refuses the second copy.

        SQLite ignores the part row lock that serializes the two on Postgres; this shows the backstop.
        """
        _bump(client, people, tree["sub"])
        monkeypatch.setattr(bom_revision_service, "_bom_at_label", lambda *args, **kwargs: None)
        db_session.add(BOM(part_id=tree["sub"].id, revision="1", status="draft", is_active=False, company_id=1))
        db_session.commit()
        before = _snapshot(db_session)
        response = _copy(client, _h(people, "admin"), tree["sub"].id)
        assert response.status_code == 409, response.text
        assert "changed by another request at the same time" in response.json()["detail"]
        assert _snapshot(db_session) == before

    @pytest.mark.parametrize("spelling", [" 1", "1 "])
    def test_the_normalized_index_refuses_a_twin_the_raw_key_allows(
        self, client, db_session, people, tree, monkeypatch, spelling
    ):
        """PR 12a / migration 147: a legacy spaced label is not a RAW-key twin of ``"1"``; the index still refuses."""
        _bump(client, people, tree["sub"])
        monkeypatch.setattr(bom_revision_service, "_bom_at_label", lambda *args, **kwargs: None)
        db_session.add(BOM(part_id=tree["sub"].id, revision=spelling, status="draft", is_active=False, company_id=1))
        db_session.commit()
        before = _snapshot(db_session)
        response = _copy(client, _h(people, "admin"), tree["sub"].id)
        assert response.status_code == 409, response.text
        assert "changed by another request at the same time" in response.json()["detail"]
        assert _snapshot(db_session) == before

    def test_an_integrity_error_at_the_flush_is_409(self, client, db_session, people, tree, monkeypatch):
        _bump(client, people, tree["sub"])
        before = _snapshot(db_session)

        def collide(*args, **kwargs):
            raise IntegrityError("INSERT INTO boms", {}, Exception("uq_boms_company_part_revision"))

        monkeypatch.setattr(bom_revision_service, "copy_bom_to_label", collide)
        response = _copy(client, _h(people, "admin"), tree["sub"].id)
        assert response.status_code == 409, response.text
        assert _snapshot(db_session) == before


# --------------------------------------------------------------------------- work orders


def _job(db: Session, part: Part, bom: BOM, number: str) -> WorkOrder:
    job = WorkOrder(
        work_order_number=number,
        part_id=part.id,
        quantity_ordered=3,
        status=WorkOrderStatus.RELEASED,
        due_date=date.today() + timedelta(days=5),
        bom_id=bom.id,
        company_id=1,
    )
    db.add(job)
    db.commit()
    return job


def _explosion(db: Session, job: WorkOrder):
    db.expire_all()
    bom = bom_for_work_order(db, db.get(WorkOrder, job.id), 1)
    return bom.id, sorted((component.part_number, qty) for _, component, qty in _collect_bom_components(db, bom, 1))


class TestWorkOrders:
    def test_pinned_jobs_are_untouched_by_the_copy(self, client, db_session, people, tree):
        unit_job = _job(db_session, tree["unit"], tree["unit_bom"], "WO-ZZ-UNIT")
        sub_job = _job(db_session, tree["sub"], tree["sub_bom"], "WO-ZZ-SUB")
        reads = {}
        for job in (unit_job, sub_job):
            reads[job.id] = client.get(f"{API}/work-orders/{job.id}/material-requirements", headers=_h(people, "admin"))
            assert reads[job.id].status_code == 200, reads[job.id].text
        explosions = {job.id: _explosion(db_session, job) for job in (unit_job, sub_job)}

        _bump(client, people, tree["sub"])
        assert _copy(client, _h(people, "admin"), tree["sub"].id).status_code == 201

        db_session.expire_all()
        assert db_session.get(WorkOrder, unit_job.id).bom_id == tree["unit_bom"].id
        assert db_session.get(WorkOrder, sub_job.id).bom_id == tree["sub_bom"].id
        for job in (unit_job, sub_job):
            again = client.get(f"{API}/work-orders/{job.id}/material-requirements", headers=_h(people, "admin"))
            assert again.json() == reads[job.id].json()
            assert _explosion(db_session, job) == explosions[job.id]

    def test_after_activation_only_the_top_level_bom_is_pinned(self, client, db_session, people, tree):
        """Documents the known limit: a parent job's sub-assembly explosion follows the child's active BOM."""
        unit_job = _job(db_session, tree["unit"], tree["unit_bom"], "WO-ZZ-UNIT")
        sub_job = _job(db_session, tree["sub"], tree["sub_bom"], "WO-ZZ-SUB")
        _bump(client, people, tree["sub"])
        new_id = _copy(client, _h(people, "admin"), tree["sub"].id).json()["new_bom_id"]
        line_c = db_session.query(BOMItem).filter(BOMItem.bom_id == new_id, BOMItem.component_part_id == tree["c"].id)
        line_c.one().quantity = 7.0
        db_session.commit()
        assert client.post(f"{API}/bom/{new_id}/release", headers=_h(people, "admin")).status_code == 200
        assert client.post(f"{API}/bom/{new_id}/activate", headers=_h(people, "admin")).status_code == 200

        sub_bom_id, sub_parts = _explosion(db_session, sub_job)
        assert sub_bom_id == tree["sub_bom"].id
        assert ("ZZ-201-TEST-C", 1.0) in sub_parts  # the sub-assembly's own job keeps rev 0

        unit_bom_id, unit_parts = _explosion(db_session, unit_job)
        assert unit_bom_id == tree["unit_bom"].id
        assert ("ZZ-201-TEST-C", 14.0) in unit_parts  # 2 x 7: the parent job follows the newly active rev 1


# --------------------------------------------------------------------------- the 4c sequence


class TestAfterARecordedChangeBump:
    def test_a_sub_assembly_bumped_by_record_change_then_copied(self, client, db_session, people, tree):
        line = db_session.query(BOMItem).filter(BOMItem.bom_id == tree["unit_bom"].id).one()
        body = {
            "bom_item_id": line.id,
            "description": "ZZ sub-assembly moved to rev B",
            "request_key": "zz-record-change-0001",
            "bump": {"new_revision": "B", "reason": "Customer rev B", "expected_current_revision": "0"},
        }
        # Before the bump there is nothing to copy: the active BOM is at the part's revision.
        early = _copy(client, _h(people, "admin"), tree["sub"].id, expected_revision="0")
        assert early.status_code == 409 and "nothing to copy" in early.json()["detail"]

        recorded = client.post(f"{API}/parts/{tree['unit'].id}/change-log", headers=_h(people, "admin"), json=body)
        assert recorded.status_code == 201, recorded.text
        copied = _copy(client, _h(people, "admin"), tree["sub"].id, expected_revision="B")
        assert copied.status_code == 201, copied.text
        assert copied.json()["revision"] == "B"

        before = _snapshot(db_session)
        replay = client.post(f"{API}/parts/{tree['unit'].id}/change-log", headers=_h(people, "admin"), json=body)
        assert replay.status_code == 200, replay.text
        again = _copy(client, _h(people, "admin"), tree["sub"].id, expected_revision="B")
        assert again.status_code == 409
        assert _snapshot(db_session) == before
        assert [b.revision for b in _boms(db_session, tree["sub"])] == ["0", "B"]


# --------------------------------------------------------------------------- the rename probe (Q12)


class TestRenameProbe:
    @pytest.mark.parametrize("spelling", ["b", " B", "B "])
    @pytest.mark.parametrize("deleted", [False, True])
    def test_a_draft_cannot_be_renamed_to_another_spelling_of_a_taken_label(
        self, client, db_session, people, tree, spelling, deleted
    ):
        taken = BOM(part_id=tree["sub"].id, revision="B", status="draft", is_active=False, company_id=1)
        taken.is_deleted = deleted
        draft = BOM(part_id=tree["sub"].id, revision="9", status="draft", is_active=False, company_id=1)
        db_session.add_all([taken, draft])
        db_session.commit()
        response = client.put(f"{API}/bom/{draft.id}", headers=_h(people, "admin"), json={"revision": spelling})
        assert response.status_code == 409, response.text
        # PR 12a: the rename answers with the copy verbs' own text (one probe, one 409).
        assert response.json()["detail"] == (
            "Part ZZ-200-TEST-B already has a BOM at revision B (a deleted one counts: restore it)."
        )
        db_session.expire_all()
        assert db_session.get(BOM, draft.id).revision == "9"

    def test_a_free_label_and_a_respelling_of_its_own_label_still_rename(self, client, db_session, people, tree):
        draft = BOM(part_id=tree["sub"].id, revision="c", status="draft", is_active=False, company_id=1)
        db_session.add(draft)
        db_session.commit()
        own = client.put(f"{API}/bom/{draft.id}", headers=_h(people, "admin"), json={"revision": "C"})
        assert own.status_code == 200, own.text
        free = client.put(f"{API}/bom/{draft.id}", headers=_h(people, "admin"), json={"revision": "D"})
        assert free.status_code == 200, free.text


# --------------------------------------------------------------------------- MCP


class TestMcp:
    def test_the_copy_is_a_bom_revision_operation_and_never_a_tool(self):
        routes = {
            (method, route.path)
            for route in app.routes
            for method in getattr(route, "methods", None) or ()
            if hasattr(route, "path")
        }
        assert ROUTE in routes
        assert ROUTE in BOM_REVISION_OPERATIONS
        assert ROUTE in EXCLUDED_OPERATIONS


# --------------------------------------------------------------------------- no carry-forward (owner Q6)


def _change_entry(db: Session, part: Part, author: User, revision: str, **fields) -> PartChangeEntry:
    entry = PartChangeEntry(
        company_id=part.company_id,
        part_id=part.id,
        part_revision=revision,
        kind=fields.pop("kind", "engineering_change"),
        status=fields.pop("status", "recorded"),
        description=f"ZZ change at rev {revision}",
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


class TestNoCarryForward:
    def test_open_all_units_changes_stay_recorded_whatever_their_revision(self, client, db_session, people, tree):
        """The copy is not a revision event and moves nothing. Since PR 11 the plain bump that precedes it
        DOES carry the rev-0 entry (every revision door carries); the copy then leaves both entries -- the
        carried one and the one recorded at the current revision -- exactly as they were."""
        sub = tree["sub"]
        at_old = _change_entry(db_session, sub, people["admin"], "0")
        _bump(client, people, sub)
        db_session.expire_all()
        assert db_session.get(PartChangeEntry, at_old.id).status == "needs_reconfirmation"  # the bump (PR 11)
        at_new = _change_entry(db_session, sub, people["admin"], " 1 ")
        events_before = db_session.query(PartChangeEvent).count()
        audits_before = db_session.query(AuditLog).filter(AuditLog.resource_type == "part_change_entry").count()

        assert _copy(client, _h(people, "admin"), sub.id).status_code == 201

        db_session.expire_all()
        assert [db_session.get(PartChangeEntry, e.id).status for e in (at_old, at_new)] == [
            "needs_reconfirmation",
            "recorded",
        ]
        assert db_session.query(PartChangeEvent).count() == events_before
        assert db_session.query(AuditLog).filter(AuditLog.resource_type == "part_change_entry").count() == audits_before

        # Control: the fixture is one the 7b door DOES carry forward, so the assertions above are not vacuous.
        moved = client.post(
            f"{API}/parts/{sub.id}/customer-revision",
            headers=_h(people, "admin"),
            json={"new_revision": "2", "reason": "Customer rev 2"},
        )
        assert moved.status_code == 201, moved.text
        assert moved.json()["carried_forward_entry_ids"] == [at_new.id]


# --------------------------------------------------------------------------- the import never appends to the copy


UNIT_SETUP = f"{API}/bom/import/commit"


def _unit_setup(items, **flags):
    return {
        "document_type": "bom",
        "assembly": {
            "part_number": "ZZ-300-TEST-F",
            "name": "ZZ TEST UNIT",
            "revision": "0",
            "drawing_number": "ZZ-300-TEST-F",
        },
        "items": items,
        "number_components_from_drawing": True,
        **flags,
    }


_FIRST_ITEMS = [
    {"find_number": "2", "name": "ZZ PLATE", "description": "PL 0.25", "quantity": 1},
    {"find_number": "29-1", "name": "ZZ RAIL", "description": "RAIL PIECE", "quantity": 2},
]
_RERUN_ITEMS = _FIRST_ITEMS + [{"find_number": "50", "description": "ZZ COVER", "quantity": 1}]


class TestImportRerun:
    def _copied_unit(self, client, db_session, people):
        created = client.post(UNIT_SETUP, headers=_h(people, "manager"), json=_unit_setup(_FIRST_ITEMS))
        assert created.status_code == 201, created.text
        db_session.expire_all()
        unit = db_session.query(Part).filter(Part.part_number == "ZZ-300-TEST-F").one()
        (first,) = _boms(db_session, unit)
        assert (first.revision, first.status, first.is_active) == ("0", "draft", True)
        _bump(client, people, unit)
        copied = _copy(client, _h(people, "admin"), unit.id, source_bom_id=first.id)
        assert copied.status_code == 201, copied.text
        copy_id = copied.json()["new_bom_id"]
        return unit, first, copy_id, _lines(db_session, copy_id)

    def test_a_rerun_appends_to_the_active_draft_and_never_to_the_inactive_copy(self, client, db_session, people):
        unit, first, copy_id, copy_lines = self._copied_unit(client, db_session, people)
        assert first.status == "draft"
        rerun = client.post(
            UNIT_SETUP,
            headers=_h(people, "manager"),
            json=_unit_setup(_RERUN_ITEMS, reconcile_existing_draft=True),
        )
        assert rerun.status_code == 201, rerun.text
        db_session.expire_all()
        assert _lines(db_session, copy_id) == copy_lines
        copy = db_session.get(BOM, copy_id)
        assert (copy.revision, copy.status, copy.is_active) == ("1", "draft", False)
        finds = {line.find_number for line in db_session.query(BOMItem).filter(BOMItem.bom_id == first.id)}
        assert "50" in finds  # the append landed on the ACTIVE revision

    def test_a_rerun_refused_on_a_released_active_bom_does_not_fall_through_to_the_copy(
        self, client, db_session, people
    ):
        unit, first, copy_id, copy_lines = self._copied_unit(client, db_session, people)
        first.status = "released"
        db_session.commit()
        before = _snapshot(db_session)
        rerun = client.post(
            UNIT_SETUP,
            headers=_h(people, "manager"),
            json=_unit_setup(_RERUN_ITEMS, reconcile_existing_draft=True),
        )
        assert rerun.status_code == 409, rerun.text
        assert f"/bom/{first.id}/unrelease" in rerun.json()["detail"]  # names the active BOM, not the copy
        assert _snapshot(db_session) == before
        assert _lines(db_session, copy_id) == copy_lines


# --------------------------------------------------------------------------- tenant scope


class TestTenantScope:
    def test_a_same_numbered_tree_in_another_company_is_untouched(self, client, db_session, people, tree):
        other = _tree(db_session, company_id=2)
        other_boms = sorted((b.id, b.revision, b.is_active) for b in db_session.query(BOM).filter_by(company_id=2))
        other_lines = db_session.query(BOMItem).filter(BOMItem.company_id == 2).count()
        _bump(client, people, tree["sub"])
        response = _copy(client, _h(people, "admin"), tree["sub"].id)
        assert response.status_code == 201, response.text
        db_session.expire_all()
        new = db_session.get(BOM, response.json()["new_bom_id"])
        assert new.company_id == 1
        assert {line.company_id for line in db_session.query(BOMItem).filter(BOMItem.bom_id == new.id)} == {1}
        assert sorted((b.id, b.revision, b.is_active) for b in db_session.query(BOM).filter_by(company_id=2)) == (
            other_boms
        )
        assert db_session.query(BOMItem).filter(BOMItem.company_id == 2).count() == other_lines
        assert db_session.get(Part, other["sub"].id).revision == "0"
        row = db_session.query(AuditLog).filter(AuditLog.resource_type == "bom", AuditLog.resource_id == new.id).one()
        assert row.company_id == 1

    def test_another_companys_bom_as_the_source_is_the_stale_source_409(self, client, db_session, people, tree):
        """A foreign ``source_bom_id`` is never read: it is simply not this part's active BOM."""
        other = _tree(db_session, company_id=2)
        _bump(client, people, tree["sub"])
        before = _snapshot(db_session)
        response = _copy(client, _h(people, "admin"), tree["sub"].id, source_bom_id=other["sub_bom"].id)
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "The active BOM of ZZ-200-TEST-B changed. Reload and retry."
        assert _snapshot(db_session) == before

    def test_the_route_reaches_get_current_company_id(self):
        from app.api.deps import get_current_company_id

        def reaches(dependant) -> bool:
            return dependant.call is get_current_company_id or any(reaches(d) for d in dependant.dependencies)

        (route,) = [
            r
            for r in app.routes
            if getattr(r, "path", None) == ROUTE[1] and ROUTE[0] in (getattr(r, "methods", None) or ())
        ]
        assert reaches(route.dependant)


# --------------------------------------------------------------------------- response datetimes


def test_the_response_schema_is_a_utc_model():
    """The datetime offset guard's contract: a response model inherits UTCModel (none of its fields is a
    datetime today; one added later still serializes with ``Z``)."""
    from app.schemas.base import UTCModel
    from app.schemas.bom_revision import BOMRevisionCopyResponse

    assert issubclass(BOMRevisionCopyResponse, UTCModel)


# --------------------------------------------------------------------------- frontend parity


def test_the_frontend_reason_limit_matches_the_server():
    """The 4c follow-up cuts its prefixed reason to ``BOM_COPY_REASON_MAX_LENGTH`` so the copy is not a 422;
    that constant is a hand copy of the server limit, held equal here."""
    import re
    from pathlib import Path

    from app.schemas.part_revision import REASON_MAX_LENGTH

    source = (Path(__file__).resolve().parents[3] / "frontend" / "src" / "utils" / "revisionLabel.ts").read_text()
    match = re.search(r"export const BOM_COPY_REASON_MAX_LENGTH = (\d+);", source)
    assert match, "BOM_COPY_REASON_MAX_LENGTH not found in frontend/src/utils/revisionLabel.ts"
    assert int(match.group(1)) == REASON_MAX_LENGTH
