"""Laser nest parts reads (PR 6b): the part's Nests tab, the unmatched worklist, the floor line and
the change-log nest link.

Fictitious data only (unit ZZ-100-TEST-A, parts TU-1000-*, CNC 99001). Every read here is pure:
the tests assert nothing is written. Fixtures come from the 6a suite (synthetic reportlab PDFs).
"""

import io
import json

import pytest
from fastapi import status
from sqlalchemy.orm import Session

from app.api.endpoints.shop_floor import _laser_nest_payload
from app.models.audit_log import AuditLog
from app.models.document import Document
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart, LaserNestPartRecord
from app.models.laser_nest_revision import LaserNestRevision
from app.models.part_change import PartChangeEntry
from app.models.user import UserRole
from app.models.work_order import WorkOrder, WorkOrderOperation
from app.services.laser_nest_parts_matcher import REASON_AMBIGUOUS, REASON_SPLICE
from app.services.laser_nest_parts_read_service import change_entry_nest_links, floor_nest_part_lines, qty_per_run
from tests.api.kiosk_test_helpers import bearer, kiosk_token_for, make_kiosk_station, queue_url
from tests.api.test_laser_nest_parts import (
    CNC,
    COMPANY_A,
    COMPANY_B,
    ROWS,
    Unit,
    _zip,
    headers_for,
    import_package,
    make_laser_work_center,
    make_parent,
    make_user,
    nest_pdf,
    row,
)
from tests.api.test_material_tie_kiosk_surface import statements_during

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

# Row 4 has a duplicate find number on the unit BOM (ambiguous), row 5 a bare splice number.
UNMATCHED_ROWS = ROWS + [
    ("4", "TEST-A_ITEM 30_ZZ GUSSET", "3", "6", "0"),
    ("5", "TEST-A_ITEM 27_ZZ SKIN", "3", "6", "0"),
]


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))


def _confirmed_job(client, db_session: Session, *, rows=ROWS):
    """A laser job whose nest's row 1 (find 7) is CONFIRMED; the rest are the matcher's own answer."""
    admin = make_user(db_session)
    unit = Unit(db_session)
    center = make_laser_work_center(db_session)
    parent = make_parent(db_session)
    resp = import_package(
        client,
        headers_for(admin),
        parent.id,
        rows=[row(parts=[{"row_index": 1, "part_id": unit.part_for("7").id, "confirm": True}])],
        pdf=nest_pdf(rows),
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    return admin, unit, parent, center


def _reimport(client, db_session: Session, admin, parent):
    """Re-import ``parent``'s package with no decisions. A second job's nest is imported first so
    the deleted nest is not the highest id: SQLite reuses a freed max rowid, Postgres never does."""
    other = make_parent(db_session)
    assert import_package(client, headers_for(admin), other.id, rows=[row(parts=[])]).status_code == 200
    resp = import_package(client, headers_for(admin), parent.id, rows=[row(parts=[])])
    assert resp.status_code == status.HTTP_200_OK, resp.text


def _write_counts(db_session: Session):
    db_session.expire_all()
    return (
        db_session.query(AuditLog).count(),
        db_session.query(LaserNestPartRecord).count(),
        db_session.query(LaserNestPart).count(),
    )


# --------------------------------------------------------------------------- #
# GET /parts/{part_id}/nests
# --------------------------------------------------------------------------- #
class TestPartNests:
    def test_a_confirmed_link_is_listed_live_with_the_printed_quantities(self, client, db_session):
        admin, unit, parent, _ = _confirmed_job(client, db_session)
        before = _write_counts(db_session)
        resp = client.get(f"/api/v1/parts/{unit.part_for('7').id}/nests", headers=headers_for(admin))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        body = resp.json()
        assert (body["total"], body["live_count"], body["record_count"]) == (1, 1, 0)
        [entry] = body["items"]
        laser = db_session.query(WorkOrder).filter(WorkOrder.parent_work_order_id == parent.id).one()
        assert entry["source"] == "live" and entry["status"] == "confirmed" and entry["nest_exists"] is True
        assert entry["cnc_number"] == CNC and entry["find_number"] == "7"
        assert (entry["sheet_qty"], entry["qty_per_run"], entry["total_qty"]) == (6, 2, 12)
        assert entry["work_order_id"] == laser.id and entry["work_order_number"] == laser.work_order_number
        assert entry["confirmed_by"] == admin.id and entry["confirmed_by_name"]
        assert entry["has_document"] is True and entry["reference_raw"].startswith("TEST-A_ITEM")
        assert _write_counts(db_session) == before  # pure read

    def test_a_reimport_moves_the_old_nest_to_history_and_lists_the_new_proposal(self, client, db_session):
        admin, unit, parent, _ = _confirmed_job(client, db_session)
        old_nest_id = db_session.query(LaserNest).one().id
        _reimport(client, db_session, admin, parent)
        body = client.get(f"/api/v1/parts/{unit.part_for('7').id}/nests", headers=headers_for(admin)).json()
        # The other job's nest proposes find 7 too (same unit, same PDF).
        assert (body["total"], body["live_count"], body["record_count"]) == (3, 2, 1)
        live = [item for item in body["items"] if item["source"] == "live"]
        [record] = [item for item in body["items"] if item["source"] == "record"]
        assert body["items"][-1] == record  # live first, then history
        laser = db_session.query(WorkOrder).filter(WorkOrder.parent_work_order_id == parent.id).one()
        [live] = [item for item in live if item["work_order_id"] == laser.id]
        assert live["source"] == "live" and live["status"] == "proposed" and live["laser_nest_id"] != old_nest_id
        assert record["source"] == "record" and record["event"] == "superseded_by_import"
        assert record["laser_nest_id"] == old_nest_id and record["nest_exists"] is False
        assert record["recorded_at"].endswith("Z") and record["cnc_number"] == CNC

    def test_a_replaced_nest_shows_its_live_row_not_the_record(self, client, db_session):
        admin, unit, _parent, _ = _confirmed_job(client, db_session)
        nest = db_session.query(LaserNest).one()
        resp = client.post(
            f"/api/v1/laser-nests/{nest.id}/replace",
            headers=headers_for(admin),
            data={"reason_code": "program_optimized", "change_notes": "Tighter spacing."},
            files={"file": ("99001-b.pdf", nest_pdf(ROWS[:2]), "application/pdf")},
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        body = client.get(f"/api/v1/parts/{unit.part_for('7').id}/nests", headers=headers_for(admin)).json()
        # Deduped by nest: the live (re-proposed) row wins over the "replaced" record of the same nest.
        assert [(item["source"], item["status"]) for item in body["items"]] == [("live", "proposed")]
        # A part the replacement dropped (find 12, row 3) was only ever PROPOSED: not history, so gone.
        dropped = client.get(f"/api/v1/parts/{unit.part_for('12').id}/nests", headers=headers_for(admin)).json()
        assert dropped["items"] == []

    def test_a_restricted_pdf_withholds_the_document_and_the_reference_text(self, client, db_session):
        _admin, unit, _parent, _ = _confirmed_job(client, db_session)
        document = db_session.get(Document, db_session.query(LaserNest).one().document_id)
        document.access_level = "restricted"
        db_session.commit()
        operator = make_user(db_session, role=UserRole.OPERATOR)
        body = client.get(f"/api/v1/parts/{unit.part_for('7').id}/nests", headers=headers_for(operator)).json()
        [entry] = body["items"]
        assert entry["document_id"] is None and entry["has_document"] is False
        assert entry["reference_raw"] is None
        assert entry["sheet_qty"] == 6  # the link itself is still listed

    def test_another_companys_part_is_404_and_its_rows_never_leak(self, client, db_session):
        _admin, unit, _parent, _ = _confirmed_job(client, db_session)
        outsider = make_user(db_session, company_id=COMPANY_B)
        resp = client.get(f"/api/v1/parts/{unit.part_for('7').id}/nests", headers=headers_for(outsider))
        assert resp.status_code == status.HTTP_404_NOT_FOUND

    def test_a_soft_deleted_work_order_drops_the_live_row(self, client, db_session):
        admin, unit, parent, _ = _confirmed_job(client, db_session)
        laser = db_session.query(WorkOrder).filter(WorkOrder.parent_work_order_id == parent.id).one()
        laser.is_deleted = True
        db_session.commit()
        body = client.get(f"/api/v1/parts/{unit.part_for('7').id}/nests", headers=headers_for(admin)).json()
        # No live row any more; the confirmed record survives as history.
        assert [(item["source"], item["event"], item["nest_exists"]) for item in body["items"]] == [
            ("record", "confirmed", False)
        ]

    def test_paging(self, client, db_session):
        admin, unit, parent, _ = _confirmed_job(client, db_session)
        _reimport(client, db_session, admin, parent)
        url = f"/api/v1/parts/{unit.part_for('7').id}/nests"
        pages = [client.get(f"{url}?limit=1&offset={n}", headers=headers_for(admin)).json() for n in range(3)]
        assert {page["total"] for page in pages} == {3}
        assert [page["items"][0]["source"] for page in pages] == ["live", "live", "record"]


# --------------------------------------------------------------------------- #
# GET /laser-nests/parts/unmatched
# --------------------------------------------------------------------------- #
class TestUnmatchedWorklist:
    def test_unmatched_rows_carry_the_matcher_reason_and_candidates_but_no_pick(self, client, db_session):
        admin, unit, parent, _ = _confirmed_job(client, db_session, rows=UNMATCHED_ROWS)
        before = _write_counts(db_session)
        resp = client.get("/api/v1/laser-nests/parts/unmatched", headers=headers_for(admin))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        body = resp.json()
        assert body["total"] == 2
        by_find = {item["find_number"]: item for item in body["items"]}
        assert by_find["30"]["reason"] == REASON_AMBIGUOUS and len(by_find["30"]["candidates"]) == 2
        assert by_find["27"]["reason"] == REASON_SPLICE
        assert {c["find_number"] for c in by_find["27"]["candidates"]} == {"27-1", "27-2"}
        assert all(item["part_id"] is None and item["status"] == "unmatched" for item in body["items"])
        assert by_find["30"]["unit_part_id"] == unit.part.id
        assert str(unit.part.id) in body["unit_lines"] and len(body["unit_lines"][str(unit.part.id)]) == 8
        assert by_find["30"]["version"] >= 1 and by_find["30"]["cnc_number"] == CNC
        assert _write_counts(db_session) == before  # pure read

    def test_the_proposed_filter_and_the_work_order_filter(self, client, db_session):
        admin, _unit, parent, _ = _confirmed_job(client, db_session, rows=UNMATCHED_ROWS)
        proposed = client.get("/api/v1/laser-nests/parts/unmatched?status=proposed", headers=headers_for(admin))
        assert {item["find_number"] for item in proposed.json()["items"]} == {"120-1", "12"}
        scoped = client.get(
            f"/api/v1/laser-nests/parts/unmatched?work_order_id={parent.id}", headers=headers_for(admin)
        )
        assert scoped.json()["total"] == 2
        other = client.get("/api/v1/laser-nests/parts/unmatched?work_order_id=999999", headers=headers_for(admin))
        assert other.json()["total"] == 0
        bad = client.get("/api/v1/laser-nests/parts/unmatched?status=confirmed", headers=headers_for(admin))
        assert bad.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    def test_office_trio_only_and_tenant_scoped(self, client, db_session):
        _confirmed_job(client, db_session, rows=UNMATCHED_ROWS)
        operator = make_user(db_session, role=UserRole.OPERATOR)
        resp = client.get("/api/v1/laser-nests/parts/unmatched", headers=headers_for(operator))
        assert resp.status_code == status.HTTP_403_FORBIDDEN
        outsider = make_user(db_session, company_id=COMPANY_B)
        resp = client.get("/api/v1/laser-nests/parts/unmatched", headers=headers_for(outsider))
        assert resp.status_code == status.HTTP_200_OK and resp.json()["total"] == 0


# --------------------------------------------------------------------------- #
# The floor line (owner decision Q1)
# --------------------------------------------------------------------------- #
class TestFloorLine:
    def test_crew_station_gets_confirmed_lines_only_and_never_the_reference(self, client, db_session):
        _admin, unit, _parent, center = _confirmed_job(client, db_session)
        station = make_kiosk_station(db_session, company_id=COMPANY_A, work_center=center)
        resp = client.get(queue_url(center.id), headers=bearer(kiosk_token_for(station)))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        [card] = [item for item in resp.json()["queue"] if item.get("laser_nest")]
        parts = card["laser_nest"]["parts"]
        # Only the CONFIRMED row: the two proposals (finds 120-1 and 12) are not shown.
        assert [line["find_number"] for line in parts] == ["7"]
        [line] = parts
        assert line["part_id"] == unit.part_for("7").id and line["part_number"] == unit.part_for("7").part_number
        assert (line["sheet_qty"], line["qty_per_run"], line["total_qty"]) == (6, 2, 12)
        assert "reference_raw" not in line and "TEST-A_ITEM" not in resp.text

    def test_crew_station_gets_no_lines_for_a_restricted_pdf(self, client, db_session):
        _admin, _unit, _parent, center = _confirmed_job(client, db_session)
        document = db_session.get(Document, db_session.query(LaserNest).one().document_id)
        document.access_level = "restricted"
        db_session.commit()
        station = make_kiosk_station(db_session, company_id=COMPANY_A, work_center=center)
        resp = client.get(queue_url(center.id), headers=bearer(kiosk_token_for(station)))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        [card] = [item for item in resp.json()["queue"] if item.get("laser_nest")]
        assert card["laser_nest"]["has_document"] is False and card["laser_nest"]["parts"] == []

    def test_a_person_who_may_open_the_restricted_pdf_sees_the_lines(self, client, db_session):
        admin, _unit, _parent, _center = _confirmed_job(client, db_session)
        nest = db_session.query(LaserNest).one()
        db_session.get(Document, nest.document_id).access_level = "restricted"
        db_session.commit()
        operation = db_session.get(WorkOrderOperation, nest.work_order_operation_id)
        assert [line["find_number"] for line in _laser_nest_payload(operation, admin)["parts"]] == ["7"]
        assert _laser_nest_payload(operation, None)["parts"] == []

    def test_the_station_queue_loads_nest_parts_in_one_batch(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        center = make_laser_work_center(db_session)
        parent = make_parent(db_session)
        decision = [{"row_index": 1, "part_id": unit.part_for("7").id, "confirm": True}]
        resp = client.post(
            f"/api/v1/work-orders/{parent.id}/laser-nest-packages/import",
            headers=headers_for(admin),
            data={
                "rows": json.dumps(
                    [
                        {**row(parts=decision, source_file=f"{cnc}.pdf"), "nest_name": cnc, "cnc_number": cnc}
                        for cnc in ("99001", "99002", "99003")
                    ]
                ),
                "release": "true",
            },
            files={
                "file": (
                    "nests.zip",
                    io.BytesIO(_zip(**{f"{cnc}.pdf": nest_pdf(cnc=cnc) for cnc in ("99001", "99002", "99003")})),
                    "application/zip",
                )
            },
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        station = make_kiosk_station(db_session, company_id=COMPANY_A, work_center=center)
        headers = bearer(kiosk_token_for(station))
        responses = []
        statements = statements_during(
            db_session, lambda: responses.append(client.get(queue_url(center.id), headers=headers))
        )
        cards = [item for item in responses[0].json()["queue"] if item.get("laser_nest")]
        assert len(cards) == 3 and all(len(card["laser_nest"]["parts"]) == 1 for card in cards)
        assert all(card["laser_nest"]["nest_units"] for card in cards)
        assert sum("FROM laser_nest_parts" in statement for statement in statements) == 1

    def test_no_pdf_means_no_lines(self, client, db_session):
        _confirmed_job(client, db_session)
        nest = db_session.query(LaserNest).one()
        assert floor_nest_part_lines(nest, document_visible=False) == []
        assert len(floor_nest_part_lines(nest, document_visible=True)) == 1

    def test_qty_per_run_only_when_exact(self):
        assert qty_per_run(6, 3) == 2
        assert qty_per_run(7, 3) is None
        assert qty_per_run(6, None) is None and qty_per_run(None, 3) is None and qty_per_run(6, 0) is None


# --------------------------------------------------------------------------- #
# Change-log nest link (reads 4a's laser_nest_revision_id)
# --------------------------------------------------------------------------- #
class TestChangeLogNestLink:
    def _revision(self, db_session: Session, nest_id, **extra) -> LaserNestRevision:
        revision = LaserNestRevision(
            company_id=COMPANY_A,
            subject_type="work_order_nest",
            laser_nest_id=nest_id,
            work_order_number="WO-ZZ-1",
            nest_label=CNC,
            cnc_number_at_replacement=CNC,
            previous_revision_label="A",
            revision_label="B",
            reason_code="part_change",
            change_notes="Parts added.",
            changed_fields={},
            **extra,
        )
        db_session.add(revision)
        db_session.flush()
        return revision

    def test_a_live_nest_resolves_directly(self, client, db_session):
        _confirmed_job(client, db_session)
        nest = db_session.query(LaserNest).one()
        entry = PartChangeEntry(id=91001, laser_nest_id=nest.id, laser_nest_revision_id=None)
        [link] = change_entry_nest_links(db_session, COMPANY_A, [entry]).values()
        assert link["laser_nest_id"] == nest.id and link["nest_exists"] is True and link["resolved_via"] == "nest"

    def test_a_deleted_nest_is_found_again_through_its_revision(self, client, db_session):
        revision = self._revision(db_session, 424242)  # a nest id that no longer exists
        entry = PartChangeEntry(id=91002, laser_nest_id=None, laser_nest_revision_id=revision.id)
        links = change_entry_nest_links(db_session, COMPANY_A, [entry])
        assert links[91002] == {
            "laser_nest_id": None,
            "nest_exists": False,
            "resolved_via": "revision",
            "nest_label": CNC,
            "cnc_number": CNC,
            "current_revision": None,
            "revision_label": "B",
            "work_order_number": "WO-ZZ-1",
            "template_id": None,
        }

    def test_the_revision_leads_back_to_a_live_nest(self, client, db_session):
        _confirmed_job(client, db_session)
        nest = db_session.query(LaserNest).one()
        revision = self._revision(db_session, nest.id)
        entry = PartChangeEntry(id=91003, laser_nest_id=None, laser_nest_revision_id=revision.id)
        link = change_entry_nest_links(db_session, COMPANY_A, [entry])[91003]
        assert link["laser_nest_id"] == nest.id and link["nest_exists"] is True and link["resolved_via"] == "revision"

    def test_another_companys_revision_resolves_nothing(self, client, db_session):
        revision = self._revision(db_session, 424242)
        entry = PartChangeEntry(id=91004, laser_nest_id=None, laser_nest_revision_id=revision.id)
        assert change_entry_nest_links(db_session, COMPANY_B, [entry]) == {}

    def test_an_entry_with_no_nest_has_no_link(self, db_session):
        assert change_entry_nest_links(db_session, COMPANY_A, [PartChangeEntry(id=1)]) == {}
