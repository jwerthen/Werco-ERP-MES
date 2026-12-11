"""Smoke coverage for the part revision door and the part -> customer link (migration 139).

``POST /parts/{id}/revision`` is the only writer of ``parts.revision`` after create; ``PUT /parts``
and ``PUT /materials`` refuse a CHANGED revision 409 and pass an unchanged one. ``customer_id`` must
be a live customer of the active company. Fixture names are fictitious.
"""

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.company import Company
from app.models.customer import Customer
from app.models.part import Part
from app.models.part_revision import BASELINE_REASON, PartRevision
from app.services.audit_service import AuditService, AuditWriteError

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


def _part(db: Session, number: str = "UNIT-100-A", *, part_type: str = "manufactured", company_id: int = 1) -> Part:
    part = Part(
        part_number=number,
        name="Test bracket",
        part_type=part_type,
        unit_of_measure="each",
        revision="A",
        is_active=True,
        company_id=company_id,
    )
    db.add(part)
    db.commit()
    db.refresh(part)
    return part


def _customer(db: Session, name: str = "ACME Fabrication", *, code: str = "ACME", company_id: int = 1) -> Customer:
    customer = Customer(name=name, code=code, company_id=company_id, is_active=True)
    db.add(customer)
    db.commit()
    db.refresh(customer)
    return customer


def _ensure_company(db: Session, company_id: int) -> None:
    if not db.query(Company).filter(Company.id == company_id).first():
        db.add(Company(id=company_id, name=f"Other Co {company_id}", slug=f"other-co-{company_id}", is_active=True))
        db.commit()


class TestRevisionDoor:
    def test_bump_writes_seed_and_bump_rows_and_audit(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        res = client.post(
            f"/api/v1/parts/{part.id}/revision",
            json={"new_revision": "b", "reason": "Customer drawing rev B"},
            headers=admin_headers,
        )
        assert res.status_code == 200, res.text
        assert res.json()["revision"] == "B"
        rows = db_session.query(PartRevision).filter(PartRevision.part_id == part.id).order_by(PartRevision.id).all()
        assert [(r.revision, r.previous_revision, r.reason) for r in rows] == [
            ("A", None, BASELINE_REASON),
            ("B", "A", "Customer drawing rev B"),
        ]
        audit = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "part", AuditLog.resource_id == part.id, AuditLog.action == "UPDATE")
            .all()
        )
        assert any((a.extra_data or {}).get("event") == "part_revision_bump" for a in audit)

        history = client.get(f"/api/v1/parts/{part.id}/revisions", headers=admin_headers)
        assert history.status_code == 200
        assert [h["revision"] for h in history.json()] == ["B", "A"]

        # Second bump writes no second seed; a reused label and the same label are 409.
        assert (
            client.post(
                f"/api/v1/parts/{part.id}/revision",
                json={"new_revision": "C", "reason": "rev C"},
                headers=admin_headers,
            ).status_code
            == 200
        )
        assert db_session.query(PartRevision).filter(PartRevision.part_id == part.id).count() == 3
        for label in ("C", "a", "B"):
            again = client.post(
                f"/api/v1/parts/{part.id}/revision", json={"new_revision": label, "reason": "x"}, headers=admin_headers
            )
            assert again.status_code == 409, (label, again.text)

    def test_reason_required_and_query_fallback(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        missing = client.post(f"/api/v1/parts/{part.id}/revision?new_revision=B", headers=admin_headers)
        assert missing.status_code == 422
        assert "reason" in missing.json()["detail"]
        blank = client.post(
            f"/api/v1/parts/{part.id}/revision", json={"new_revision": "B", "reason": "   "}, headers=admin_headers
        )
        assert blank.status_code == 422
        bad_label = client.post(
            f"/api/v1/parts/{part.id}/revision", json={"new_revision": "B-1", "reason": "x"}, headers=admin_headers
        )
        assert bad_label.status_code == 422
        ok = client.post(f"/api/v1/parts/{part.id}/revision?new_revision=B&reason=legacy", headers=admin_headers)
        assert ok.status_code == 200, ok.text
        db_session.refresh(part)
        assert part.revision == "B"

    def test_supervisor_refused(self, client: TestClient, db_session: Session, supervisor_headers):
        part = _part(db_session)
        res = client.post(
            f"/api/v1/parts/{part.id}/revision", json={"new_revision": "B", "reason": "x"}, headers=supervisor_headers
        )
        assert res.status_code == 403

    def test_audit_failure_rolls_back_503(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        with patch.object(AuditService, "log_required", side_effect=AuditWriteError("boom")):
            res = client.post(
                f"/api/v1/parts/{part.id}/revision", json={"new_revision": "B", "reason": "x"}, headers=admin_headers
            )
        assert res.status_code == 503
        db_session.expire_all()
        assert db_session.query(Part).get(part.id).revision == "A"
        assert db_session.query(PartRevision).filter(PartRevision.part_id == part.id).count() == 0

    def test_deleted_part_404(self, client: TestClient, db_session: Session, admin_headers):
        part = _part(db_session)
        part.is_deleted = True
        db_session.commit()
        res = client.post(
            f"/api/v1/parts/{part.id}/revision", json={"new_revision": "B", "reason": "x"}, headers=admin_headers
        )
        assert res.status_code == 404

    def test_put_parts_and_materials_refuse_changed_revision_pass_unchanged(
        self, client: TestClient, db_session: Session, admin_headers
    ):
        part = _part(db_session)
        changed = client.put(f"/api/v1/parts/{part.id}", json={"version": 0, "revision": "B"}, headers=admin_headers)
        assert changed.status_code == 409
        assert "POST /parts/{id}/revision" in changed.json()["detail"]
        same = client.put(
            f"/api/v1/parts/{part.id}",
            json={"version": 0, "revision": "A", "name": "Renamed bracket"},
            headers=admin_headers,
        )
        assert same.status_code == 200, same.text
        assert same.json()["revision"] == "A" and same.json()["name"] == "Renamed bracket"

        material = _part(db_session, "MAT-100-A", part_type="raw_material")
        refused = client.put(
            f"/api/v1/materials/{material.id}", json={"version": 0, "revision": "C"}, headers=admin_headers
        )
        assert refused.status_code == 409
        ok = client.put(f"/api/v1/materials/{material.id}", json={"version": 0, "revision": "A"}, headers=admin_headers)
        assert ok.status_code == 200, ok.text
        db_session.refresh(material)
        assert material.revision == "A"


class TestCustomerLink:
    def test_link_writes_name_and_filters(self, client: TestClient, db_session: Session, admin_headers):
        customer = _customer(db_session)
        part = _part(db_session)
        res = client.put(
            f"/api/v1/parts/{part.id}", json={"version": 0, "customer_id": customer.id}, headers=admin_headers
        )
        assert res.status_code == 200, res.text
        assert res.json()["customer_id"] == customer.id
        assert res.json()["customer_name"] == "ACME Fabrication"
        listed = client.get(f"/api/v1/parts/?customer_id={customer.id}", headers=admin_headers)
        assert [p["id"] for p in listed.json()] == [part.id]

        # Re-sending the snapshot unchanged passes; changing it on a linked part is 422.
        assert (
            client.put(
                f"/api/v1/parts/{part.id}",
                json={"version": 0, "customer_name": "ACME Fabrication"},
                headers=admin_headers,
            ).status_code
            == 200
        )
        assert (
            client.put(
                f"/api/v1/parts/{part.id}", json={"version": 0, "customer_name": "Other"}, headers=admin_headers
            ).status_code
            == 422
        )

    def test_mismatching_name_422(self, client: TestClient, db_session: Session, admin_headers):
        customer = _customer(db_session)
        part = _part(db_session)
        res = client.put(
            f"/api/v1/parts/{part.id}",
            json={"version": 0, "customer_id": customer.id, "customer_name": "Someone Else"},
            headers=admin_headers,
        )
        assert res.status_code == 422

    def test_cross_tenant_and_deleted_customer_404(self, client: TestClient, db_session: Session, admin_headers):
        _ensure_company(db_session, 2)
        foreign = _customer(db_session, "Foreign Co", code="FOR", company_id=2)
        deleted = _customer(db_session, "Gone Co", code="GONE")
        deleted.is_deleted = True
        db_session.commit()
        part = _part(db_session)
        for customer_id in (foreign.id, deleted.id):
            res = client.put(
                f"/api/v1/parts/{part.id}", json={"version": 0, "customer_id": customer_id}, headers=admin_headers
            )
            assert res.status_code == 404, res.text
        create = client.post(
            "/api/v1/parts/",
            json={
                "part_number": "UNIT-200-A",
                "name": "New part",
                "part_type": "manufactured",
                "customer_id": foreign.id,
            },
            headers=admin_headers,
        )
        assert create.status_code == 404

    def test_create_links_customer(self, client: TestClient, db_session: Session, admin_headers):
        customer = _customer(db_session)
        create = client.post(
            "/api/v1/parts/",
            json={
                "part_number": "UNIT-300-A",
                "name": "New part",
                "part_type": "manufactured",
                "customer_id": customer.id,
            },
            headers=admin_headers,
        )
        assert create.status_code == 201, create.text
        assert create.json()["customer_name"] == "ACME Fabrication"

    def test_link_candidates(self, client: TestClient, db_session: Session, admin_headers):
        customer = _customer(db_session)
        by_name = _part(db_session, "UNIT-400-A")
        by_name.customer_name = "  acme fabrication "
        by_code = _part(db_session, "UNIT-401-A")
        by_code.customer_name = "acme"
        no_match = _part(db_session, "UNIT-402-A")
        no_match.customer_name = "Nobody"
        db_session.commit()
        res = client.get("/api/v1/parts/customer-link-candidates", headers=admin_headers)
        assert res.status_code == 200, res.text
        got = {(row["part_id"], row["customer_id"], row["matched_on"]) for row in res.json()}
        assert got == {(by_name.id, customer.id, "name"), (by_code.id, customer.id, "code")}


class TestReviewFollowUps:
    """Review findings on PR 1: physical deletes that must respect the new plain FKs, and the
    bump door's conflict answer when the row lock is not honored."""

    @staticmethod
    def _history(db: Session, part: Part) -> None:
        db.add(
            PartRevision(
                company_id=part.company_id,
                part_id=part.id,
                revision="B",
                previous_revision="A",
                reason="Customer drawing rev B",
            )
        )
        db.commit()

    @pytest.mark.parametrize("door,part_type", [("parts", "manufactured"), ("materials", "raw_material")])
    def test_hard_delete_refused_while_revision_history_exists(
        self, client: TestClient, db_session: Session, admin_headers, door, part_type
    ):
        part = _part(db_session, "UNIT-200-A", part_type=part_type)
        self._history(db_session, part)
        audit_before = db_session.query(AuditLog).count()

        res = client.delete(f"/api/v1/{door}/{part.id}?hard_delete=true", headers=admin_headers)

        assert res.status_code == 400, res.text
        assert "1 revision history row" in res.json()["detail"]
        db_session.expire_all()
        assert db_session.get(Part, part.id) is not None
        assert db_session.query(PartRevision).filter(PartRevision.part_id == part.id).count() == 1
        assert db_session.query(AuditLog).count() == audit_before

    @pytest.mark.parametrize("door,part_type", [("parts", "manufactured"), ("materials", "raw_material")])
    def test_hard_delete_without_history_still_works(
        self, client: TestClient, db_session: Session, admin_headers, door, part_type
    ):
        part = _part(db_session, "UNIT-201-A", part_type=part_type)
        res = client.delete(f"/api/v1/{door}/{part.id}?hard_delete=true", headers=admin_headers)
        assert res.status_code == 200, res.text

    def test_another_companys_history_does_not_block(self, client: TestClient, db_session: Session, admin_headers):
        _ensure_company(db_session, 2)
        part = _part(db_session, "UNIT-202-A")
        # A row only outside the app could create; the probe reads the active company's rows only.
        db_session.add(PartRevision(company_id=2, part_id=part.id, revision="B", reason="foreign"))
        db_session.commit()
        res = client.delete(f"/api/v1/parts/{part.id}?hard_delete=true", headers=admin_headers)
        assert res.status_code == 200, res.text

    def test_label_collision_at_the_unique_is_409_not_500(self, client: TestClient, db_session: Session, admin_headers):
        """Where FOR UPDATE is not honored (SQLite) a concurrent bump meets the unique instead."""
        part = _part(db_session, "UNIT-203-A")
        self._history(db_session, part)
        with patch("app.services.part_revision_service._history_labels", return_value=[]):
            res = client.post(
                f"/api/v1/parts/{part.id}/revision", json={"new_revision": "B", "reason": "x"}, headers=admin_headers
            )
        assert res.status_code == 409, res.text
        assert "another request" in res.json()["detail"]
        db_session.expire_all()
        assert db_session.get(Part, part.id).revision == "A"

    def test_customer_hard_delete_counts_linked_parts_after_rename(
        self, client: TestClient, db_session: Session, admin_headers
    ):
        customer = _customer(db_session, "ACME Fabrication", code="ACMEF")
        part = _part(db_session, "UNIT-204-A")
        linked = client.put(
            f"/api/v1/parts/{part.id}", json={"version": 0, "customer_id": customer.id}, headers=admin_headers
        )
        assert linked.status_code == 200, linked.text
        customer.name = "ACME Renamed"
        db_session.commit()

        res = client.delete(f"/api/v1/customers/{customer.id}?hard_delete=true", headers=admin_headers)

        assert res.status_code == 400, res.text
        assert "1 associated parts" in res.json()["detail"]
        db_session.expire_all()
        assert db_session.get(Part, part.id).customer_id == customer.id

    def test_unchanged_link_to_a_removed_customer_does_not_block_an_edit(
        self, client: TestClient, db_session: Session, admin_headers
    ):
        customer = _customer(db_session, "ACME Fabrication", code="ACMEG")
        part = _part(db_session, "UNIT-205-A")
        assert (
            client.put(
                f"/api/v1/parts/{part.id}", json={"version": 0, "customer_id": customer.id}, headers=admin_headers
            ).status_code
            == 200
        )
        customer.is_deleted = True
        db_session.commit()

        res = client.put(
            f"/api/v1/parts/{part.id}",
            json={"version": 1, "customer_id": customer.id, "name": "Renamed bracket"},
            headers=admin_headers,
        )
        assert res.status_code == 200, res.text
        assert res.json()["customer_id"] == customer.id
        assert res.json()["customer_name"] == "ACME Fabrication"

        # Choosing the removed customer for a NEW link still 404s.
        other = _part(db_session, "UNIT-206-A")
        refused = client.put(
            f"/api/v1/parts/{other.id}", json={"version": 0, "customer_id": customer.id}, headers=admin_headers
        )
        assert refused.status_code == 404
