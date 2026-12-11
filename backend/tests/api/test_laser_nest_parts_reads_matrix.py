"""Laser nest parts reads (PR 6b), the brief's test matrix beyond the core read suite.

Covers the 6b rows of the PR 6 test matrix (kiosk, tenant isolation, pure reads) on every surface
the slice adds: the floor parts line on the operator shop-floor reads (not just the crew-station
queue), the part's Nests tab, the unmatched worklist and the change-log nest link as served by
``GET /parts/{id}/change-log``.

Fictitious data only (unit ZZ-100-TEST-A, parts TU-1000-*, CNC 99001). Fixtures come from the 6a
suite (synthetic reportlab PDFs).
"""

from types import SimpleNamespace

import pytest
from fastapi import status
from sqlalchemy.orm import Session

from app.api.endpoints.shop_floor import _laser_nest_payload
from app.models.document import Document
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart
from app.models.laser_nest_revision import LaserNestRevision
from app.models.part import Part
from app.models.user import UserRole
from app.models.work_order import WorkOrder, WorkOrderOperation, WorkOrderStatus
from app.schemas.laser_nest_part import FloorNestPartLine
from app.services.laser_nest_parts_read_service import change_entry_nest_links, floor_nest_part_lines
from tests.api.test_laser_nest_parts import (
    COMPANY_A,
    COMPANY_B,
    ROWS,
    Unit,
    headers_for,
    import_package,
    make_laser_work_center,
    make_parent,
    make_user,
    nest_pdf,
    row,
)
from tests.api.test_laser_nest_parts_reads import UNMATCHED_ROWS, _reimport, _write_counts

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

UNMATCHED = "/api/v1/laser-nests/parts/unmatched"
# The keys a floor line may carry -- controlled identity and printed quantities, nothing else.
FLOOR_LINE_KEYS = set(FloorNestPartLine.model_fields)


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))


def _job(client, db_session: Session, *, rows=ROWS, confirm=True, company_id=COMPANY_A):
    """A laser job; row 1 (find 7) CONFIRMED when ``confirm``, else the matcher's own answer only."""
    admin = make_user(db_session, company_id=company_id)
    unit = Unit(db_session, company_id=company_id)
    center = make_laser_work_center(db_session, company_id=company_id)
    parent = make_parent(db_session, company_id=company_id)
    decisions = [{"row_index": 1, "part_id": unit.part_for("7").id, "confirm": True}] if confirm else []
    resp = import_package(client, headers_for(admin), parent.id, rows=[row(parts=decisions)], pdf=nest_pdf(rows))
    assert resp.status_code == status.HTTP_200_OK, resp.text
    laser = db_session.query(WorkOrder).filter(WorkOrder.parent_work_order_id == parent.id).one()
    return SimpleNamespace(admin=admin, unit=unit, center=center, parent=parent, laser=laser)


def _nest(db_session: Session, job) -> LaserNest:
    return (
        db_session.query(LaserNest)
        .join(WorkOrderOperation, WorkOrderOperation.id == LaserNest.work_order_operation_id)
        .filter(WorkOrderOperation.work_order_id == job.laser.id)
        .one()
    )


def _restrict(db_session: Session, nest: LaserNest, level: str = "restricted") -> None:
    db_session.get(Document, nest.document_id).access_level = level
    db_session.commit()


# --------------------------------------------------------------------------- #
# Kiosk (owner decision Q1) on the operator shop-floor reads
# --------------------------------------------------------------------------- #
class TestFloorLineOnOperatorReads:
    def test_operation_detail_carries_confirmed_lines_only_and_no_unmatched_text(self, client, db_session):
        job = _job(client, db_session, rows=UNMATCHED_ROWS)
        nest = _nest(db_session, job)
        operator = make_user(db_session, role=UserRole.OPERATOR)
        before = _write_counts(db_session)
        resp = client.get(
            f"/api/v1/shop-floor/operations/{nest.work_order_operation_id}", headers=headers_for(operator)
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        parts = resp.json()["operation"]["laser_nest"]["parts"]
        assert [line["find_number"] for line in parts] == ["7"]
        assert set(parts[0]) == FLOOR_LINE_KEYS and "reference_raw" not in parts[0]
        # Neither the unmatched rows (finds 30 and 27) nor any raw reference text reaches the floor.
        for text in ("TEST-A_ITEM", "ZZ GUSSET", "ZZ SKIN", "QTY 2 PER UN"):
            assert text not in resp.text
        assert _write_counts(db_session) == before

    def test_operations_list_carries_the_same_lines(self, client, db_session):
        job = _job(client, db_session, rows=UNMATCHED_ROWS)
        operator = make_user(db_session, role=UserRole.OPERATOR)
        resp = client.get(
            f"/api/v1/shop-floor/operations?work_center_id={job.center.id}", headers=headers_for(operator)
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        body = resp.json()
        items = body["operations"]
        [card] = [item for item in items if item.get("laser_nest")]
        assert [line["find_number"] for line in card["laser_nest"]["parts"]] == ["7"]
        assert "TEST-A_ITEM" not in resp.text

    def test_an_operator_gets_no_lines_for_a_restricted_pdf(self, client, db_session):
        job = _job(client, db_session)
        nest = _nest(db_session, job)
        _restrict(db_session, nest)
        operator = make_user(db_session, role=UserRole.OPERATOR)
        resp = client.get(
            f"/api/v1/shop-floor/operations/{nest.work_order_operation_id}", headers=headers_for(operator)
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        payload = resp.json()["operation"]["laser_nest"]
        assert payload["has_document"] is False and payload["parts"] == []

    def test_an_export_controlled_pdf_hides_the_lines_even_from_an_admin(self, client, db_session):
        job = _job(client, db_session)
        nest = _nest(db_session, job)
        _restrict(db_session, nest, "export_controlled")
        operation = db_session.get(WorkOrderOperation, nest.work_order_operation_id)
        assert _laser_nest_payload(operation, job.admin)["parts"] == []

    def test_a_nest_with_proposals_only_shows_no_lines(self, client, db_session):
        job = _job(client, db_session, confirm=False)
        nest = _nest(db_session, job)
        assert db_session.query(LaserNestPart).filter_by(laser_nest_id=nest.id, status="proposed").count() >= 1
        operation = db_session.get(WorkOrderOperation, nest.work_order_operation_id)
        assert _laser_nest_payload(operation, job.admin)["parts"] == []

    def test_a_confirmed_link_to_a_soft_deleted_part_is_dropped(self, client, db_session):
        job = _job(client, db_session)
        nest = _nest(db_session, job)
        part = db_session.get(Part, job.unit.part_for("7").id)
        part.is_deleted = True
        db_session.commit()
        db_session.expire_all()
        operation = db_session.get(WorkOrderOperation, nest.work_order_operation_id)
        assert _laser_nest_payload(operation, job.admin)["parts"] == []

    def test_a_row_or_part_of_another_company_never_reaches_the_line(self):
        def link(company_id, part_company_id):
            part = SimpleNamespace(
                id=5, part_number="TU-1000-7", name="Part", is_deleted=False, company_id=part_company_id
            )
            return SimpleNamespace(
                status="confirmed",
                company_id=company_id,
                part=part,
                find_number="7",
                sheet_qty=6,
                runs_at_parse=3,
                total_qty=12,
            )

        nest = SimpleNamespace(company_id=COMPANY_A, parts=[link(COMPANY_B, COMPANY_A), link(COMPANY_A, COMPANY_B)])
        assert floor_nest_part_lines(nest, document_visible=True) == []
        nest.parts.append(link(COMPANY_A, COMPANY_A))
        assert [line["part_number"] for line in floor_nest_part_lines(nest, document_visible=True)] == ["TU-1000-7"]


# --------------------------------------------------------------------------- #
# GET /parts/{part_id}/nests
# --------------------------------------------------------------------------- #
class TestPartNestsMatrix:
    def test_each_company_sees_only_its_own_links(self, client, db_session):
        a = _job(client, db_session)
        b = _job(client, db_session, company_id=COMPANY_B)
        body_a = client.get(f"/api/v1/parts/{a.unit.part_for('7').id}/nests", headers=headers_for(a.admin)).json()
        body_b = client.get(f"/api/v1/parts/{b.unit.part_for('7').id}/nests", headers=headers_for(b.admin)).json()
        assert [item["work_order_id"] for item in body_a["items"]] == [a.laser.id]
        assert [item["work_order_id"] for item in body_b["items"]] == [b.laser.id]
        # B's admin cannot read A's part at all.
        cross = client.get(f"/api/v1/parts/{a.unit.part_for('7').id}/nests", headers=headers_for(b.admin))
        assert cross.status_code == status.HTTP_404_NOT_FOUND

    def test_a_soft_deleted_part_is_still_readable(self, client, db_session):
        job = _job(client, db_session)
        db_session.get(Part, job.unit.part_for("7").id).is_deleted = True
        db_session.commit()
        resp = client.get(f"/api/v1/parts/{job.unit.part_for('7').id}/nests", headers=headers_for(job.admin))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert resp.json()["live_count"] == 1

    def test_a_hard_deleted_job_leaves_a_work_order_deleted_record(self, client, db_session):
        job = _job(client, db_session)
        job.laser.status = WorkOrderStatus.CANCELLED
        db_session.commit()
        resp = client.delete(f"/api/v1/work-orders/{job.laser.id}?hard_delete=true", headers=headers_for(job.admin))
        assert resp.status_code == status.HTTP_204_NO_CONTENT, resp.text
        body = client.get(f"/api/v1/parts/{job.unit.part_for('7').id}/nests", headers=headers_for(job.admin)).json()
        [entry] = body["items"]
        assert (entry["source"], entry["event"], entry["nest_exists"]) == ("record", "work_order_deleted", False)
        assert entry["work_order_number"] == job.laser.work_order_number

    def test_an_export_controlled_pdf_on_a_record_is_withheld(self, client, db_session):
        job = _job(client, db_session)
        nest = _nest(db_session, job)
        _restrict(db_session, nest, "export_controlled")
        _reimport(client, db_session, job.admin, job.parent)
        body = client.get(f"/api/v1/parts/{job.unit.part_for('7').id}/nests", headers=headers_for(job.admin)).json()
        [record] = [item for item in body["items"] if item["source"] == "record"]
        assert record["document_id"] is None and record["has_document"] is False
        assert record["reference_raw"] is None

    def test_an_unmatched_row_never_lists_on_a_part(self, client, db_session):
        job = _job(client, db_session, rows=UNMATCHED_ROWS)
        for find in ("30", "27-1", "27-2"):
            body = client.get(
                f"/api/v1/parts/{job.unit.part_for(find).id}/nests", headers=headers_for(job.admin)
            ).json()
            assert body["total"] == 0, find


# --------------------------------------------------------------------------- #
# GET /laser-nests/parts/unmatched
# --------------------------------------------------------------------------- #
class TestUnmatchedWorklistMatrix:
    def test_unit_nest_and_paging_filters(self, client, db_session):
        job = _job(client, db_session, rows=UNMATCHED_ROWS)
        nest = _nest(db_session, job)
        headers = headers_for(job.admin)
        assert client.get(f"{UNMATCHED}?unit_part_id={job.unit.part.id}", headers=headers).json()["total"] == 2
        assert client.get(f"{UNMATCHED}?unit_part_id={job.unit.decoy.id}", headers=headers).json()["total"] == 0
        assert client.get(f"{UNMATCHED}?laser_nest_id={nest.id}", headers=headers).json()["total"] == 2
        assert client.get(f"{UNMATCHED}?laser_nest_id={nest.id + 1000}", headers=headers).json()["total"] == 0
        assert client.get(f"{UNMATCHED}?work_order_id={job.laser.id}", headers=headers).json()["total"] == 2
        pages = [client.get(f"{UNMATCHED}?limit=1&offset={n}", headers=headers).json() for n in range(3)]
        assert [len(page["items"]) for page in pages] == [1, 1, 0]
        assert {page["total"] for page in pages} == {2}
        assert pages[0]["items"][0]["id"] != pages[1]["items"][0]["id"]

    def test_a_soft_deleted_job_or_nest_drops_its_rows(self, client, db_session):
        job = _job(client, db_session, rows=UNMATCHED_ROWS)
        headers = headers_for(job.admin)
        job.laser.is_deleted = True
        db_session.commit()
        assert client.get(UNMATCHED, headers=headers).json()["total"] == 0
        job.laser.is_deleted = False
        _nest(db_session, job).is_deleted = True
        db_session.commit()
        assert client.get(UNMATCHED, headers=headers).json()["total"] == 0

    def test_a_pdf_the_caller_may_not_open_withholds_the_reference(self, client, db_session):
        job = _job(client, db_session, rows=UNMATCHED_ROWS)
        _restrict(db_session, _nest(db_session, job), "export_controlled")
        body = client.get(UNMATCHED, headers=headers_for(job.admin)).json()
        assert body["total"] == 2
        assert all(item["reference_raw"] is None and item["has_document"] is False for item in body["items"])
        assert "ZZ GUSSET" not in str(body)

    @pytest.mark.parametrize("role", [UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])
    def test_the_office_trio_may_read(self, client, db_session, role):
        _job(client, db_session, rows=UNMATCHED_ROWS)
        resp = client.get(UNMATCHED, headers=headers_for(make_user(db_session, role=role)))
        assert resp.status_code == status.HTTP_200_OK and resp.json()["total"] == 2

    @pytest.mark.parametrize("role", [UserRole.OPERATOR, UserRole.QUALITY, UserRole.VIEWER, UserRole.SHIPPING])
    def test_everyone_else_is_refused(self, client, db_session, role):
        _job(client, db_session, rows=UNMATCHED_ROWS)
        resp = client.get(UNMATCHED, headers=headers_for(make_user(db_session, role=role)))
        assert resp.status_code == status.HTTP_403_FORBIDDEN

    def test_another_companys_filters_find_nothing(self, client, db_session):
        a = _job(client, db_session, rows=UNMATCHED_ROWS)
        b_admin = make_user(db_session, company_id=COMPANY_B)
        headers = headers_for(b_admin)
        for query in (
            f"work_order_id={a.parent.id}",
            f"unit_part_id={a.unit.part.id}",
            f"laser_nest_id={_nest(db_session, a).id}",
        ):
            body = client.get(f"{UNMATCHED}?{query}", headers=headers).json()
            assert body["total"] == 0 and body["unit_lines"] == {}, query


# --------------------------------------------------------------------------- #
# Change-log nest link, as GET /parts/{id}/change-log serves it
# --------------------------------------------------------------------------- #
class TestChangeLogNestLinkOverHttp:
    def _record(self, client, job, **links) -> dict:
        resp = client.post(
            "/api/v1/part-change-log",
            headers=headers_for(job.admin),
            json={
                "kind": "engineering_change",
                "part_id": job.unit.part_for("7").id,
                "description": "Trim the ZZ bracket tab on the nest.",
                **links,
            },
        )
        assert resp.status_code == status.HTTP_201_CREATED, resp.text
        return resp.json()

    def _link(self, client, job, entry_id):
        resp = client.get(f"/api/v1/parts/{job.unit.part_for('7').id}/change-log", headers=headers_for(job.admin))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        [entry] = [item for item in resp.json()["items"] if item["id"] == entry_id]
        return entry["laser_nest_link"]

    def test_a_live_nest_link_then_the_revision_after_a_reimport(self, client, db_session):
        job = _job(client, db_session)
        nest = _nest(db_session, job)
        replaced = client.post(
            f"/api/v1/laser-nests/{nest.id}/replace",
            headers=headers_for(job.admin),
            data={"reason_code": "part_change", "change_notes": "Parts added."},
            files={"file": ("99001-b.pdf", nest_pdf(), "application/pdf")},
        )
        assert replaced.status_code == status.HTTP_200_OK, replaced.text
        revision = db_session.query(LaserNestRevision).filter(LaserNestRevision.laser_nest_id == nest.id).one()
        entry = self._record(client, job, laser_nest_revision_id=revision.id)

        link = self._link(client, job, entry["id"])
        assert link["laser_nest_id"] == nest.id and link["nest_exists"] is True
        assert link["revision_label"] == revision.revision_label

        _reimport(client, db_session, job.admin, job.parent)  # physically deletes the nest
        link = self._link(client, job, entry["id"])
        assert link["laser_nest_id"] is None and link["nest_exists"] is False
        assert link["resolved_via"] == "revision" and link["nest_label"] == revision.nest_label

    def test_a_soft_deleted_job_keeps_the_label_but_drops_the_id(self, client, db_session):
        job = _job(client, db_session)
        nest = _nest(db_session, job)
        entry = self._record(client, job, laser_nest_id=nest.id)
        job.laser.is_deleted = True
        db_session.commit()
        link = self._link(client, job, entry["id"])
        assert link["laser_nest_id"] is None and link["nest_exists"] is False
        assert link["resolved_via"] == "nest" and link["cnc_number"] == nest.cnc_number

    def test_the_link_read_is_pure(self, client, db_session):
        job = _job(client, db_session)
        entry = self._record(client, job, laser_nest_id=_nest(db_session, job).id)
        before = _write_counts(db_session)
        assert self._link(client, job, entry["id"])["nest_exists"] is True
        assert _write_counts(db_session) == before

    def test_another_companys_nest_resolves_nothing(self, client, db_session):
        job = _job(client, db_session)
        nest = _nest(db_session, job)
        probe = SimpleNamespace(id=1, laser_nest_id=nest.id, laser_nest_revision_id=None)
        assert change_entry_nest_links(db_session, COMPANY_B, [probe]) == {}
