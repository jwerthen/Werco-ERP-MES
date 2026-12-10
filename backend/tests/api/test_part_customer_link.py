"""The part -> customer link (``parts.customer_id``, migration 139).

Extends the smoke coverage in ``test_part_revision_door.py``. Pinned here, on every door that
writes a part (``POST``/``PUT /parts``, ``POST``/``PUT /materials``):

* ``customer_id`` resolves only to a LIVE customer of the ACTIVE company -- one 404 text for
  missing, another company's and soft-deleted (invariants 1 and 3), and a refusal writes nothing;
* the server writes ``customer_name`` from the record; a disagreeing client name is 422, a
  matching one (any case / surrounding whitespace) is replaced by the record's spelling;
* unlinking (``customer_id: null``) keeps the snapshot as free text; on a linked part the name
  alone may be re-sent unchanged but not changed;
* the link change is in the ``PUT``'s audit row;
* ``GET /parts/?customer_id=`` is tenant-scoped and matches the link, never the free text;
* ``GET /parts/customer-link-candidates`` proposes exact name/code matches only, skips linked,
  deleted and foreign rows, and writes nothing.

Fixture names are fictitious (public repo).
"""

from typing import Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.customer import Customer
from app.models.part import Part
from app.models.user import UserRole
from tests.api.kiosk_test_helpers import make_user, user_headers

pytestmark = [pytest.mark.api, pytest.mark.requires_db, pytest.mark.integration]

FOREIGN_COMPANY = 2
NOT_FOUND = "Customer not found"


def _part(
    db: Session,
    number: str = "UNIT-100-A",
    *,
    part_type: str = "manufactured",
    company_id: int = 1,
    customer_name: Optional[str] = None,
    customer_id: Optional[int] = None,
) -> Part:
    part = Part(
        part_number=number,
        name="Fictitious bracket",
        part_type=part_type,
        unit_of_measure="each",
        revision="A",
        is_active=True,
        company_id=company_id,
        customer_name=customer_name,
        customer_id=customer_id,
    )
    db.add(part)
    db.commit()
    db.refresh(part)
    return part


def _customer(db: Session, name: str, code: str, *, company_id: int = 1, deleted: bool = False) -> Customer:
    customer = Customer(name=name, code=code, company_id=company_id, is_active=True)
    if deleted:
        customer.is_deleted = True
    db.add(customer)
    db.commit()
    db.refresh(customer)
    return customer


def _fresh(db: Session, part_id: int) -> Part:
    db.expire_all()
    return db.get(Part, part_id)


def _foreign_company(db: Session) -> None:
    make_user(db, company_id=FOREIGN_COMPANY)  # ensures the company row exists


# ---------------------------------------------------------------------------
# resolution: live, same-company customers only
# ---------------------------------------------------------------------------


class TestResolution:
    def test_foreign_deleted_and_missing_customer_404_same_text_on_put(
        self, client: TestClient, db_session: Session, admin_headers
    ):
        _foreign_company(db_session)
        foreign = _customer(db_session, "Foreign Fab", "FFAB", company_id=FOREIGN_COMPANY)
        deleted = _customer(db_session, "Gone Fab", "GONE", deleted=True)
        part = _part(db_session, customer_name="Free text Co")
        for customer_id in (foreign.id, deleted.id, 987_654):
            res = client.put(
                f"/api/v1/parts/{part.id}",
                json={"version": 0, "customer_id": customer_id, "name": "Should not land"},
                headers=admin_headers,
            )
            assert res.status_code == 404, (customer_id, res.text)
            assert res.json()["detail"] == NOT_FOUND
        fresh = _fresh(db_session, part.id)
        assert (fresh.customer_id, fresh.customer_name, fresh.name) == (None, "Free text Co", "Fictitious bracket")

    @pytest.mark.parametrize("door", ["parts", "materials"])
    def test_create_refuses_foreign_and_deleted_and_creates_nothing(
        self, client: TestClient, db_session: Session, admin_headers, door
    ):
        _foreign_company(db_session)
        foreign = _customer(db_session, "Foreign Fab", "FFAB", company_id=FOREIGN_COMPANY)
        deleted = _customer(db_session, "Gone Fab", "GONE", deleted=True)
        part_type = "manufactured" if door == "parts" else "raw_material"
        for n, customer_id in enumerate((foreign.id, deleted.id)):
            number = f"UNIT-NEW-{door}-{n}"
            res = client.post(
                f"/api/v1/{door}/",
                json={"part_number": number, "name": "New", "part_type": part_type, "customer_id": customer_id},
                headers=admin_headers,
            )
            assert res.status_code == 404, res.text
            assert res.json()["detail"] == NOT_FOUND
            db_session.expire_all()
            assert db_session.query(Part).filter(Part.part_number == number).count() == 0

    def test_put_materials_refuses_foreign_customer(self, client: TestClient, db_session: Session, admin_headers):
        _foreign_company(db_session)
        foreign = _customer(db_session, "Foreign Fab", "FFAB", company_id=FOREIGN_COMPANY)
        material = _part(db_session, "MAT-100-A", part_type="raw_material")
        res = client.put(
            f"/api/v1/materials/{material.id}", json={"version": 0, "customer_id": foreign.id}, headers=admin_headers
        )
        assert res.status_code == 404
        assert _fresh(db_session, material.id).customer_id is None

    def test_foreign_admin_cannot_link_my_customer_to_their_part(
        self, client: TestClient, db_session: Session, admin_headers
    ):
        mine = _customer(db_session, "ACME Fabrication", "ACME")
        foreign_admin = make_user(db_session, company_id=FOREIGN_COMPANY, role=UserRole.ADMIN)
        theirs = _part(db_session, "UNIT-900-A", company_id=FOREIGN_COMPANY)
        res = client.put(
            f"/api/v1/parts/{theirs.id}",
            json={"version": 0, "customer_id": mine.id},
            headers=user_headers(foreign_admin),
        )
        assert res.status_code == 404
        assert _fresh(db_session, theirs.id).customer_id is None


# ---------------------------------------------------------------------------
# the name snapshot
# ---------------------------------------------------------------------------


class TestNameSnapshot:
    def test_server_writes_name_from_record_replacing_client_spelling(
        self, client: TestClient, db_session: Session, admin_headers
    ):
        customer = _customer(db_session, "ACME Fabrication", "ACME")
        res = client.post(
            "/api/v1/parts/",
            json={
                "part_number": "UNIT-300-A",
                "name": "New part",
                "part_type": "manufactured",
                "customer_id": customer.id,
                "customer_name": "  acme FABRICATION ",
            },
            headers=admin_headers,
        )
        assert res.status_code == 201, res.text
        assert (res.json()["customer_id"], res.json()["customer_name"]) == (customer.id, "ACME Fabrication")

    def test_create_with_mismatching_name_422_creates_nothing(
        self, client: TestClient, db_session: Session, admin_headers
    ):
        customer = _customer(db_session, "ACME Fabrication", "ACME")
        res = client.post(
            "/api/v1/parts/",
            json={
                "part_number": "UNIT-301-A",
                "name": "New part",
                "part_type": "manufactured",
                "customer_id": customer.id,
                "customer_name": "Someone Else",
            },
            headers=admin_headers,
        )
        assert res.status_code == 422
        assert "does not match" in res.json()["detail"]
        db_session.expire_all()
        assert db_session.query(Part).filter(Part.part_number == "UNIT-301-A").count() == 0

    def test_blank_client_name_with_id_is_filled_from_record(
        self, client: TestClient, db_session: Session, admin_headers
    ):
        customer = _customer(db_session, "ACME Fabrication", "ACME")
        part = _part(db_session)
        res = client.put(
            f"/api/v1/parts/{part.id}",
            json={"version": 0, "customer_id": customer.id, "customer_name": "  "},
            headers=admin_headers,
        )
        assert res.status_code == 200, res.text
        assert res.json()["customer_name"] == "ACME Fabrication"

    def test_put_mismatching_name_422_writes_nothing(self, client: TestClient, db_session: Session, admin_headers):
        customer = _customer(db_session, "ACME Fabrication", "ACME")
        part = _part(db_session, customer_name="Old text")
        res = client.put(
            f"/api/v1/parts/{part.id}",
            json={"version": 0, "customer_id": customer.id, "customer_name": "Someone Else", "name": "Nope"},
            headers=admin_headers,
        )
        assert res.status_code == 422
        fresh = _fresh(db_session, part.id)
        assert (fresh.customer_id, fresh.customer_name, fresh.name) == (None, "Old text", "Fictitious bracket")

    def test_unlink_keeps_snapshot_as_free_text(self, client: TestClient, db_session: Session, admin_headers):
        customer = _customer(db_session, "ACME Fabrication", "ACME")
        part = _part(db_session)
        assert (
            client.put(
                f"/api/v1/parts/{part.id}", json={"version": 0, "customer_id": customer.id}, headers=admin_headers
            ).status_code
            == 200
        )
        res = client.put(f"/api/v1/parts/{part.id}", json={"version": 0, "customer_id": None}, headers=admin_headers)
        assert res.status_code == 200, res.text
        assert (res.json()["customer_id"], res.json()["customer_name"]) == (None, "ACME Fabrication")
        # Once unlinked, the free text is editable again.
        edited = client.put(
            f"/api/v1/parts/{part.id}", json={"version": 0, "customer_name": "Hand typed"}, headers=admin_headers
        )
        assert edited.status_code == 200
        assert _fresh(db_session, part.id).customer_name == "Hand typed"

    def test_relink_to_another_customer_rewrites_name(self, client: TestClient, db_session: Session, admin_headers):
        first = _customer(db_session, "ACME Fabrication", "ACME")
        second = _customer(db_session, "Globex Machining", "GLOBEX")
        part = _part(db_session)
        client.put(f"/api/v1/parts/{part.id}", json={"version": 0, "customer_id": first.id}, headers=admin_headers)
        res = client.put(
            f"/api/v1/parts/{part.id}",
            json={"version": 0, "customer_id": second.id, "customer_name": "Globex Machining"},
            headers=admin_headers,
        )
        assert res.status_code == 200, res.text
        fresh = _fresh(db_session, part.id)
        assert (fresh.customer_id, fresh.customer_name) == (second.id, "Globex Machining")

    def test_linked_part_name_resend_passes_change_422(self, client: TestClient, db_session: Session, admin_headers):
        customer = _customer(db_session, "ACME Fabrication", "ACME")
        part = _part(db_session)
        client.put(f"/api/v1/parts/{part.id}", json={"version": 0, "customer_id": customer.id}, headers=admin_headers)

        resend = client.put(
            f"/api/v1/parts/{part.id}",
            json={"version": 0, "customer_name": " acme fabrication ", "name": "Renamed"},
            headers=admin_headers,
        )
        assert resend.status_code == 200, resend.text
        fresh = _fresh(db_session, part.id)
        assert (fresh.customer_name, fresh.name) == ("ACME Fabrication", "Renamed")  # record spelling kept

        changed = client.put(
            f"/api/v1/parts/{part.id}",
            json={"version": 0, "customer_name": "Drifted Name", "name": "Should not land"},
            headers=admin_headers,
        )
        assert changed.status_code == 422
        fresh = _fresh(db_session, part.id)
        assert (fresh.customer_id, fresh.customer_name, fresh.name) == (customer.id, "ACME Fabrication", "Renamed")

    def test_materials_doors_apply_the_same_rule(self, client: TestClient, db_session: Session, admin_headers):
        customer = _customer(db_session, "ACME Fabrication", "ACME")
        created = client.post(
            "/api/v1/materials/",
            json={
                "part_number": "MAT-300-A",
                "name": "Sheet",
                "part_type": "raw_material",
                "customer_id": customer.id,
            },
            headers=admin_headers,
        )
        assert created.status_code in (200, 201), created.text
        material_id = created.json()["id"]
        assert _fresh(db_session, material_id).customer_name == "ACME Fabrication"
        mismatch = client.put(
            f"/api/v1/materials/{material_id}",
            json={"version": 0, "customer_name": "Other"},
            headers=admin_headers,
        )
        assert mismatch.status_code == 422

    def test_link_change_is_in_the_put_audit_row(self, client: TestClient, db_session: Session, admin_headers):
        customer = _customer(db_session, "ACME Fabrication", "ACME")
        part = _part(db_session, customer_name="Old text")
        res = client.put(
            f"/api/v1/parts/{part.id}", json={"version": 0, "customer_id": customer.id}, headers=admin_headers
        )
        assert res.status_code == 200
        db_session.expire_all()
        audit = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "part", AuditLog.resource_id == part.id, AuditLog.action == "UPDATE")
            .order_by(AuditLog.id.desc())
            .first()
        )
        assert audit is not None
        assert audit.old_values["customer_id"] is None
        assert audit.new_values["customer_id"] == customer.id
        assert audit.new_values["customer_name"] == "ACME Fabrication"


# ---------------------------------------------------------------------------
# list filter
# ---------------------------------------------------------------------------


class TestListFilter:
    def test_filter_matches_link_not_free_text(self, client: TestClient, db_session: Session, admin_headers):
        customer = _customer(db_session, "ACME Fabrication", "ACME")
        linked = _part(db_session, "UNIT-600-A", customer_id=customer.id, customer_name="ACME Fabrication")
        _part(db_session, "UNIT-601-A", customer_name="ACME Fabrication")  # free text only
        res = client.get("/api/v1/parts/", params={"customer_id": customer.id}, headers=admin_headers)
        assert res.status_code == 200
        assert [p["id"] for p in res.json()] == [linked.id]
        assert res.json()[0]["customer_id"] == customer.id

    def test_foreign_customer_id_returns_nothing(self, client: TestClient, db_session: Session, admin_headers):
        foreign_admin = make_user(db_session, company_id=FOREIGN_COMPANY, role=UserRole.ADMIN)
        foreign = _customer(db_session, "Foreign Fab", "FFAB", company_id=FOREIGN_COMPANY)
        _part(db_session, "UNIT-700-A", company_id=FOREIGN_COMPANY, customer_id=foreign.id)
        mine = client.get("/api/v1/parts/", params={"customer_id": foreign.id}, headers=admin_headers)
        assert mine.status_code == 200
        assert mine.json() == []
        theirs = client.get("/api/v1/parts/", params={"customer_id": foreign.id}, headers=user_headers(foreign_admin))
        assert [p["part_number"] for p in theirs.json()] == ["UNIT-700-A"]

    def test_invalid_customer_id_422(self, client: TestClient, db_session: Session, admin_headers):
        assert client.get("/api/v1/parts/", params={"customer_id": 0}, headers=admin_headers).status_code == 422


# ---------------------------------------------------------------------------
# link candidates
# ---------------------------------------------------------------------------


class TestLinkCandidates:
    def test_exact_matches_only_and_skips_linked_deleted_foreign(
        self, client: TestClient, db_session: Session, admin_headers
    ):
        acme = _customer(db_session, "ACME Fabrication", "ACME")
        gone = _customer(db_session, "Gone Fab", "GONE", deleted=True)
        _foreign_company(db_session)
        foreign = _customer(db_session, "Foreign Fab", "FFAB", company_id=FOREIGN_COMPANY)

        by_name = _part(db_session, "UNIT-800-A", customer_name="ACME FABRICATION")
        by_code = _part(db_session, "UNIT-801-A", customer_name=" acme ")
        _part(db_session, "UNIT-802-A", customer_name="ACME Fab")  # partial: not proposed
        _part(db_session, "UNIT-803-A", customer_name="ACME Fabrication", customer_id=acme.id)  # already linked
        deleted_part = _part(db_session, "UNIT-804-A", customer_name="ACME")
        deleted_part.is_deleted = True
        _part(db_session, "UNIT-805-A", customer_name="Gone Fab")  # deleted customer
        _part(db_session, "UNIT-806-A", customer_name="Foreign Fab")  # other company's customer
        _part(db_session, "UNIT-807-A", customer_name="ACME", company_id=FOREIGN_COMPANY)  # other company's part
        _part(db_session, "UNIT-808-A", customer_name="   ")
        db_session.commit()

        res = client.get("/api/v1/parts/customer-link-candidates", headers=admin_headers)
        assert res.status_code == 200, res.text
        got = {(r["part_id"], r["customer_id"], r["matched_on"]) for r in res.json()}
        assert got == {(by_name.id, acme.id, "name"), (by_code.id, acme.id, "code")}
        assert all(r["customer_id"] not in (gone.id, foreign.id) for r in res.json())
        row = next(r for r in res.json() if r["part_id"] == by_name.id)
        assert row["part_customer_name"] == "ACME FABRICATION"
        assert (row["customer_name"], row["customer_code"]) == ("ACME Fabrication", "ACME")

    def test_foreign_company_sees_only_its_own(self, client: TestClient, db_session: Session):
        _customer(db_session, "ACME Fabrication", "ACME")
        _part(db_session, "UNIT-810-A", customer_name="ACME")
        foreign_admin = make_user(db_session, company_id=FOREIGN_COMPANY, role=UserRole.ADMIN)
        res = client.get("/api/v1/parts/customer-link-candidates", headers=user_headers(foreign_admin))
        assert res.status_code == 200
        assert res.json() == []

    def test_report_is_a_pure_read(self, client: TestClient, db_session: Session, admin_headers):
        _customer(db_session, "ACME Fabrication", "ACME")
        part = _part(db_session, "UNIT-820-A", customer_name="ACME")
        db_session.expire_all()
        audits_before = db_session.query(AuditLog).count()
        res = client.get("/api/v1/parts/customer-link-candidates", headers=admin_headers)
        assert res.status_code == 200 and len(res.json()) == 1
        assert _fresh(db_session, part.id).customer_id is None
        assert db_session.query(AuditLog).count() == audits_before

    def test_route_is_not_shadowed_by_part_id(self, client: TestClient, db_session: Session, operator_headers):
        """Registered before ``/{part_id}``: never parsed as a part id (that would be a 422)."""
        res = client.get("/api/v1/parts/customer-link-candidates", headers=operator_headers)
        assert res.status_code == 200, res.text
        assert res.json() == []
