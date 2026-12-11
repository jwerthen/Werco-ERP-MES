"""Laser nest parts: the worklist's write verb and the nest's own parts read (PR 6b review fixes).

* ``PUT /laser-nests/parts/{nest_part_id}`` -- assign / confirm / clear one stored row. Refused
  before any write: API token 403, wrong role 403, another company's row or part 404, a confirmed
  row 409, a stale version 409; a confirmation writes a ``confirmed`` ledger record and a REQUIRED
  audit row (503 + rollback when it cannot be written).
* ``GET /laser-nests/{laser_nest_id}/parts`` -- the Replace dialog's current parts.
* The raw reference text is withheld when the nest has no PDF, and the PDF of a nest with a parts
  table can no longer be swapped or detached underneath it (Replace Nest is the door).
* ``POST /laser-nests/extract`` now carries the replacement PDF's parts table.

Fictitious data only (unit ZZ-100-TEST-A, parts TU-1000-*, CNC 99001).
"""

from datetime import datetime

import pytest
from fastapi import status
from sqlalchemy.orm import Session

from app.api.endpoints import laser_nests as laser_nests_endpoint
from app.models.audit_log import AuditLog
from app.models.document import Document
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart, LaserNestPartRecord
from app.models.user import UserRole
from app.services.audit_service import AuditService, AuditWriteError
from app.services.laser_nest_parts_service import (
    NEST_PART_AUDIT_RESOURCE,
    NEST_PART_CONFIRMED_DETAIL,
    NEST_PART_STALE_DETAIL,
)
from app.services.operation_action_gates import API_TOKEN_NEST_PART_ASSIGN
from tests.api.test_laser_nest_parts import COMPANY_B, ROWS, Unit, _part, api_token_headers, headers_for, make_user
from tests.api.test_laser_nest_parts_reads import UNMATCHED_ROWS, _confirmed_job, _write_counts

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))


def _row(db_session: Session, find: str) -> LaserNestPart:
    db_session.expire_all()
    return db_session.query(LaserNestPart).filter(LaserNestPart.find_number == find).one()


def _put(client, user_headers, link: LaserNestPart, **body):
    payload = {"version": link.version, **body}
    return client.put(f"/api/v1/laser-nests/parts/{link.id}", json=payload, headers=user_headers)


def _nest_part_audits(db_session: Session):
    db_session.expire_all()
    return (
        db_session.query(AuditLog)
        .filter(AuditLog.resource_type == NEST_PART_AUDIT_RESOURCE, AuditLog.action == "UPDATE")
        .all()
    )


class TestAssign:
    def test_confirming_an_unmatched_row_stamps_records_and_audits(self, client, db_session):
        admin, unit, _parent, _ = _confirmed_job(client, db_session, rows=UNMATCHED_ROWS)
        link = _row(db_session, "30")
        assert link.status == "unmatched"
        picked = unit.components["30"][0][0]
        before_records = db_session.query(LaserNestPartRecord).count()
        version = link.version

        resp = _put(client, headers_for(admin), link, part_id=picked.id, confirm=True)
        assert resp.status_code == status.HTTP_200_OK, resp.text
        body = resp.json()
        assert body["status"] == "confirmed" and body["part_id"] == picked.id
        assert body["match_source"] == "manual" and body["version"] == version + 1
        assert body["confirmed_by"] == admin.id and body["confirmed_at"].endswith("Z")
        # Find "30" is on the unit BOM twice, but the picked PART is on exactly one of those lines.
        assert body["bom_item_id"] == unit.components["30"][0][1].id
        assert body["part_number"] == picked.part_number

        link = _row(db_session, "30")
        assert (link.status, link.confirmed_by) == ("confirmed", admin.id)
        assert db_session.query(LaserNestPartRecord).count() == before_records + 1
        record = db_session.query(LaserNestPartRecord).order_by(LaserNestPartRecord.id.desc()).first()
        assert (record.event, record.part_id, record.laser_nest_id) == ("confirmed", picked.id, link.laser_nest_id)
        [audit] = _nest_part_audits(db_session)
        assert audit.resource_id == link.id
        assert audit.old_values["status"] == "unmatched" and audit.new_values["status"] == "confirmed"

    def test_a_pick_on_the_unit_bom_names_its_line(self, client, db_session):
        admin, unit, _parent, _ = _confirmed_job(client, db_session, rows=UNMATCHED_ROWS)
        link = _row(db_session, "27")
        component, line = unit.components["27-1"][0]
        resp = _put(client, headers_for(admin), link, part_id=component.id, confirm=False)
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert resp.json()["status"] == "proposed" and resp.json()["bom_item_id"] == line.id
        # A proposal is not a link anyone committed to: no ledger record.
        assert db_session.query(LaserNestPartRecord).filter(LaserNestPartRecord.part_id == component.id).count() == 0

    def test_confirming_a_proposed_match_keeps_its_source(self, client, db_session):
        admin, unit, _parent, _ = _confirmed_job(client, db_session)
        link = _row(db_session, "12")
        assert (link.status, link.match_source) == ("proposed", "parsed")
        resp = _put(client, headers_for(admin), link, part_id=link.part_id, confirm=True)
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert (resp.json()["status"], resp.json()["match_source"]) == ("confirmed", "parsed")
        assert resp.json()["bom_item_id"] == link.bom_item_id

    def test_clearing_a_proposal_leaves_it_unmatched(self, client, db_session):
        admin, _unit, _parent, _ = _confirmed_job(client, db_session)
        link = _row(db_session, "12")
        resp = _put(client, headers_for(admin), link, part_id=None, confirm=False)
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert (resp.json()["status"], resp.json()["part_id"], resp.json()["bom_item_id"]) == ("unmatched", None, None)

    def test_an_unchanged_decision_writes_nothing(self, client, db_session):
        admin, _unit, _parent, _ = _confirmed_job(client, db_session)
        link = _row(db_session, "12")
        before = _write_counts(db_session)
        resp = _put(client, headers_for(admin), link, part_id=link.part_id, confirm=False)
        assert resp.status_code == status.HTTP_200_OK
        assert resp.json()["version"] == link.version
        assert _write_counts(db_session) == before

    def test_confirm_needs_a_part(self, client, db_session):
        admin, _unit, _parent, _ = _confirmed_job(client, db_session)
        resp = _put(client, headers_for(admin), _row(db_session, "12"), part_id=None, confirm=True)
        assert resp.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


class TestRefusals:
    def test_a_stale_version_is_409_and_writes_nothing(self, client, db_session):
        admin, _unit, _parent, _ = _confirmed_job(client, db_session)
        link = _row(db_session, "12")
        before = _write_counts(db_session)
        resp = client.put(
            f"/api/v1/laser-nests/parts/{link.id}",
            json={"part_id": link.part_id, "confirm": True, "version": link.version + 5},
            headers=headers_for(admin),
        )
        assert resp.status_code == status.HTTP_409_CONFLICT
        assert resp.json()["detail"] == NEST_PART_STALE_DETAIL
        assert _write_counts(db_session) == before

    def test_a_confirmed_row_is_409(self, client, db_session):
        admin, unit, _parent, _ = _confirmed_job(client, db_session)
        link = _row(db_session, "7")
        assert link.status == "confirmed"
        before = _write_counts(db_session)
        resp = _put(client, headers_for(admin), link, part_id=None, confirm=False)
        assert resp.status_code == status.HTTP_409_CONFLICT
        assert resp.json()["detail"] == NEST_PART_CONFIRMED_DETAIL
        assert _write_counts(db_session) == before

    def test_an_api_token_is_refused_even_for_a_proposal(self, client, db_session):
        admin, unit, _parent, _ = _confirmed_job(client, db_session, rows=UNMATCHED_ROWS)
        token_headers = api_token_headers(client, admin)
        link = _row(db_session, "30")
        before = _write_counts(db_session)
        for confirm in (True, False):
            resp = _put(client, token_headers, link, part_id=unit.components["30"][0][0].id, confirm=confirm)
            assert resp.status_code == status.HTTP_403_FORBIDDEN
            assert resp.json()["detail"] == API_TOKEN_NEST_PART_ASSIGN
        assert _write_counts(db_session) == before

    @pytest.mark.parametrize("role", [UserRole.OPERATOR, UserRole.VIEWER, UserRole.QUALITY])
    def test_office_trio_only(self, client, db_session, role):
        _admin, _unit, _parent, _ = _confirmed_job(client, db_session)
        user = make_user(db_session, role=role)
        link = _row(db_session, "12")
        resp = _put(client, headers_for(user), link, part_id=link.part_id, confirm=True)
        assert resp.status_code == status.HTTP_403_FORBIDDEN

    def test_another_companys_row_is_404(self, client, db_session):
        _admin, _unit, _parent, _ = _confirmed_job(client, db_session)
        outsider = make_user(db_session, company_id=COMPANY_B)
        Unit(db_session, company_id=COMPANY_B)
        link = _row(db_session, "12")
        before = _write_counts(db_session)
        resp = _put(client, headers_for(outsider), link, part_id=None, confirm=False)
        assert resp.status_code == status.HTTP_404_NOT_FOUND
        assert _write_counts(db_session) == before

    def test_another_companys_or_a_deleted_part_is_404(self, client, db_session):
        admin, _unit, _parent, _ = _confirmed_job(client, db_session, rows=UNMATCHED_ROWS)
        foreign = Unit(db_session, company_id=COMPANY_B).part_for("7")
        gone = _part(db_session, "TU-1000-GONE")
        gone.is_deleted = True
        db_session.commit()
        link = _row(db_session, "30")
        for part in (foreign, gone):
            resp = _put(client, headers_for(admin), link, part_id=part.id, confirm=True)
            assert resp.status_code == status.HTTP_404_NOT_FOUND, part.part_number
        assert _row(db_session, "30").status == "unmatched"

    def test_a_row_on_a_soft_deleted_nest_is_404(self, client, db_session):
        admin, _unit, _parent, _ = _confirmed_job(client, db_session)
        link = _row(db_session, "12")
        db_session.get(LaserNest, link.laser_nest_id).is_deleted = True
        db_session.commit()
        resp = _put(client, headers_for(admin), link, part_id=link.part_id, confirm=True)
        assert resp.status_code == status.HTTP_404_NOT_FOUND

    def test_an_audit_failure_rolls_everything_back(self, client, db_session, monkeypatch):
        admin, _unit, _parent, _ = _confirmed_job(client, db_session)
        link = _row(db_session, "12")
        before = _write_counts(db_session)

        def _refuse(self, *args, **kwargs):
            raise AuditWriteError("forced")

        monkeypatch.setattr(AuditService, "log_required", _refuse)
        resp = _put(client, headers_for(admin), link, part_id=link.part_id, confirm=True)
        assert resp.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert resp.json()["detail"] == laser_nests_endpoint.NEST_PART_AUDIT_UNAVAILABLE_DETAIL
        assert _write_counts(db_session) == before
        link = _row(db_session, "12")
        assert (link.status, link.confirmed_by) == ("proposed", None)


class TestNestPartsRead:
    def test_lists_every_row_in_printed_order(self, client, db_session):
        admin, unit, _parent, _ = _confirmed_job(client, db_session)
        nest = db_session.query(LaserNest).one()
        before = _write_counts(db_session)
        resp = client.get(f"/api/v1/laser-nests/{nest.id}/parts", headers=headers_for(admin))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        rows = resp.json()
        assert [row["row_index"] for row in rows] == [1, 2, 3]
        assert [row["status"] for row in rows] == ["confirmed", "proposed", "proposed"]
        assert rows[0]["part_number"] == unit.part_for("7").part_number
        assert rows[0]["reference_raw"].startswith("TEST-A_ITEM") and rows[0]["confirmed_by_name"]
        assert _write_counts(db_session) == before

    def test_role_tenant_and_liveness(self, client, db_session):
        _admin, _unit, _parent, _ = _confirmed_job(client, db_session)
        nest = db_session.query(LaserNest).one()
        operator = make_user(db_session, role=UserRole.OPERATOR)
        assert client.get(f"/api/v1/laser-nests/{nest.id}/parts", headers=headers_for(operator)).status_code == 403
        outsider = make_user(db_session, company_id=COMPANY_B)
        assert client.get(f"/api/v1/laser-nests/{nest.id}/parts", headers=headers_for(outsider)).status_code == 404
        nest.is_deleted = True
        db_session.commit()
        admin = make_user(db_session)
        assert client.get(f"/api/v1/laser-nests/{nest.id}/parts", headers=headers_for(admin)).status_code == 404


class TestReferenceNeedsAPdf:
    def test_a_nest_without_a_pdf_withholds_the_reference_on_both_office_reads(self, client, db_session):
        admin, unit, _parent, _ = _confirmed_job(client, db_session, rows=UNMATCHED_ROWS)
        nest = db_session.query(LaserNest).one()
        nest.document_id = None  # a nest that lost its PDF some other way (pre-6b detach)
        db_session.commit()
        nests = client.get(f"/api/v1/parts/{unit.part_for('7').id}/nests", headers=headers_for(admin)).json()
        assert [item["reference_raw"] for item in nests["items"]] == [None]
        worklist = client.get("/api/v1/laser-nests/parts/unmatched", headers=headers_for(admin)).json()
        assert worklist["items"] and all(item["reference_raw"] is None for item in worklist["items"])
        rows = client.get(f"/api/v1/laser-nests/{nest.id}/parts", headers=headers_for(admin)).json()
        assert rows and all(row["reference_raw"] is None for row in rows)

    def test_a_ledger_record_with_no_nest_id_is_still_listed(self, client, db_session):
        """``laser_nest_id`` is a nullable plain int: such records group by their own id and are
        never dropped by the live-nest NOT IN, even while the part has a live link."""
        admin, unit, _parent, _ = _confirmed_job(client, db_session)
        part = unit.part_for("7")
        for n in range(2):
            db_session.add(
                LaserNestPartRecord(
                    company_id=admin.company_id,
                    event="work_order_deleted",
                    laser_nest_id=None,
                    nest_label=f"99009-{n}",
                    part_id=part.id,
                    created_at=datetime.utcnow(),
                )
            )
        db_session.commit()
        body = client.get(f"/api/v1/parts/{part.id}/nests", headers=headers_for(admin)).json()
        assert (body["live_count"], body["record_count"]) == (1, 2)
        assert sorted(item["nest_label"] for item in body["items"] if item["source"] == "record") == [
            "99009-0",
            "99009-1",
        ]


class TestPdfChangeOnANestWithParts:
    def _pdf(self, db_session: Session, admin) -> Document:
        source = db_session.get(Document, db_session.query(LaserNest).one().document_id)
        other = Document(
            document_number=f"ZZ-NEST-{source.id}-B",
            title="ZZ replacement nest",
            revision="A",
            document_type=source.document_type,
            status=source.status,
            access_level="standard",
            file_name="99001-other.pdf",
            file_path=source.file_path,
            file_size=source.file_size,
            mime_type="application/pdf",
            company_id=admin.company_id,
        )
        db_session.add(other)
        db_session.commit()
        return other

    def test_attaching_a_different_pdf_or_detaching_is_409(self, client, db_session):
        admin, _unit, _parent, _ = _confirmed_job(client, db_session)
        nest = db_session.query(LaserNest).one()
        original = nest.document_id
        other = self._pdf(db_session, admin)
        resp = client.post(
            f"/api/v1/laser-nests/{nest.id}/attach-document", json={"document_id": other.id}, headers=headers_for(admin)
        )
        assert resp.status_code == status.HTTP_409_CONFLICT
        assert resp.json()["detail"] == laser_nests_endpoint.NEST_PARTS_PDF_CHANGE_DETAIL
        resp = client.delete(f"/api/v1/laser-nests/{nest.id}/document", headers=headers_for(admin))
        assert resp.status_code == status.HTTP_409_CONFLICT
        db_session.expire_all()
        assert db_session.get(LaserNest, nest.id).document_id == original
        # Re-attaching the SAME PDF changes nothing the rows depend on.
        resp = client.post(
            f"/api/v1/laser-nests/{nest.id}/attach-document", json={"document_id": original}, headers=headers_for(admin)
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text

    def test_a_nest_with_no_parts_table_still_swaps_freely(self, client, db_session):
        admin, _unit, _parent, _ = _confirmed_job(client, db_session)
        nest = db_session.query(LaserNest).one()
        for link in db_session.query(LaserNestPart).all():
            db_session.delete(link)
        db_session.commit()
        other = self._pdf(db_session, admin)
        resp = client.post(
            f"/api/v1/laser-nests/{nest.id}/attach-document", json={"document_id": other.id}, headers=headers_for(admin)
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert client.delete(f"/api/v1/laser-nests/{nest.id}/document", headers=headers_for(admin)).status_code == 200


def test_extract_returns_the_pdfs_parts_table(client, db_session, monkeypatch):
    from tests.api.test_laser_nest_parts import nest_pdf

    admin = make_user(db_session)
    monkeypatch.setattr(
        laser_nests_endpoint,
        "extract_nest_fields_from_pdf",
        lambda *args, **kwargs: {"cnc_number": "99001", "source": "ai", "planned_runs": 3},
    )
    resp = client.post(
        "/api/v1/laser-nests/extract",
        headers=headers_for(admin),
        files={"file": ("99001-b.pdf", nest_pdf(ROWS), "application/pdf")},
        data={"filename_is_cnc_hint": "false"},
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    table = resp.json()["parts_table"]
    assert table["table_found"] is True and table["cnc_mismatch"] is False
    assert [row["find_number"] for row in table["rows"]] == ["7", "120-1", "12"]
    # Nothing is matched here (no unit is known): every row is advisory and unmatched.
    assert all(row["part_id"] is None for row in table["rows"])
