"""Laser nest parts (PR 6a, migration 143): parser, matcher, import, ledger, carry.

Every PDF here is SYNTHETIC: built in-test with reportlab from fictitious values (unit drawing
ZZ-100-TEST-A, parts TU-1000-*, CNC 99001). Nothing reads a real nest report.

The rules under test:
* the parts table is read deterministically from the PDF's text layer -- never AI;
* only an exact, unique find number on the unit's live BOM is ever PROPOSED;
* the import stores the PDF's rows plus the planner's decisions; a confirmed row is a person's
  (an API token is refused 403), writes a ``confirmed`` ledger row and REQUIRED audit (503 and
  nothing imported when it cannot be written);
* a confirmed link is never destroyed without a ledger row (re-import, replace, hard delete);
* a token may not re-import over confirmed links (owner decision Q4);
* the ledger keeps the nest PDF from being deleted;
* a duplicate carries a confirmation only when the PDF and the BOM are unchanged (Q3).
"""

import io
import json
import zipfile

import pytest
from fastapi import status
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from sqlalchemy.orm import Session

import app.api.endpoints.work_orders as work_orders_endpoint
from app.api.endpoints.documents import _retained_record_refusal
from app.core.security import create_access_token
from app.models.bom import BOM, BOMItem
from app.models.company import Company
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart, LaserNestPartRecord
from app.models.part import Part
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.schemas.work_order_plan_snapshot import PlanLaserNest
from app.services.audit_service import AuditService, AuditWriteError
from app.services.laser_nest_parts_matcher import (
    REASON_AMBIGUOUS,
    REASON_NO_FIND,
    REASON_SPLICE,
    REASON_TRUNCATED,
    NestMatchInput,
    match_nests,
    quantity_warnings,
    unit_candidates_for_job,
)
from app.services.laser_nest_parts_table import (
    FLAG_AMBIGUOUS,
    FLAG_DASH,
    FLAG_NO_FIND,
    FLAG_TRUNCATED,
    REFERENCE_PRINT_WIDTH,
    parse_find_number,
    parse_nest_report_text,
    read_nest_report,
)
from app.services.operation_action_gates import API_TOKEN_NEST_PART_CONFIRM, API_TOKEN_NEST_PART_REIMPORT

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

COMPANY_A = 1
COMPANY_B = 2
TEST_PASSWORD_HASH = "$2b$12$abcdefghijklmnopqrstuv"
JOB = "ZZ-100-TEST-A-JOB000001"
CNC = "99001"
_seq = {"n": 0}

ROWS = [
    # label, reference, sheet, total, missing
    ("1", "TEST-A_ITEM -7_ZZ BRACKET", "6", "12", "0"),
    ("2", "ANGLE _ITEM 120-1_QTY 2 PER UN-TEST-A", "9", "18", "0"),
    ("3", "TEST-A_ITEM 12_ZZ PLATE END 4", "3", "6", "0"),
]


def _next() -> int:
    _seq["n"] += 1
    return _seq["n"]


def nest_pdf(rows=ROWS, *, job: str = JOB, cnc: str = CNC, runs: int = 3) -> bytes:
    """A one-page synthetic nest report, laid out like the real one (fictitious values)."""
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=letter)
    pdf.setFont("Helvetica", 9)
    y = [740]

    def line(*cols):
        for x, text in cols:
            pdf.drawString(x, y[0], text)
        y[0] -= 14

    line((40, "Job"), (90, job))
    line((40, "Ref"), (90, "R-1"), (300, "Quantity"), (360, str(runs)))
    line((40, "CNC"), (90, cnc), (150, "120.000 x 60.000 x 0.250"), (330, "12/01/2026"))
    y[0] -= 10
    line(
        (40, "#"),
        (60, "Reference"),
        (300, "Sheet"),
        (340, "Total"),
        (380, "Missing"),
        (430, "Weight"),
        (480, "Dimensions"),
    )
    for label, reference, sheet, total, missing in rows:
        line(
            (40, label),
            (60, reference),
            (300, sheet),
            (340, total),
            (380, missing),
            (430, "1.25"),
            (480, "4.000"),
            (510, "x"),
            (520, "2.000"),
        )
    pdf.showPage()
    pdf.save()
    return buf.getvalue()


def _zip(**files: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buf.getvalue()


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))


def _company(db: Session, company_id: int) -> None:
    if not db.query(Company).filter(Company.id == company_id).first():
        db.add(Company(id=company_id, name=f"Company {company_id}", slug=f"company-{company_id}", is_active=True))
        db.commit()


def make_user(db: Session, *, role: UserRole = UserRole.ADMIN, company_id: int = COMPANY_A) -> User:
    _company(db, company_id)
    n = _next()
    user = User(
        email=f"nestparts-{n}@co{company_id}.test",
        employee_id=f"NP-{n:05d}",
        first_name="Xyz",
        last_name=f"Co{company_id}",
        hashed_password=TEST_PASSWORD_HASH,
        role=role,
        is_active=True,
        company_id=company_id,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def headers_for(user: User) -> dict:
    token = create_access_token(subject=user.id, company_id=user.company_id)
    return {"Authorization": f"Bearer {token}", "X-Requested-With": "XMLHttpRequest"}


def api_token_headers(client, admin: User) -> dict:
    response = client.post(
        "/api/v1/api-tokens/", json={"user_id": admin.id, "label": "bot"}, headers=headers_for(admin)
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['token']}", "X-Requested-With": "XMLHttpRequest"}


def _part(db: Session, number: str, *, company_id: int = COMPANY_A, drawing: str = None, **extra) -> Part:
    part = Part(
        part_number=f"{number}-{_next()}",
        name=f"Part {number}",
        part_type=extra.pop("part_type", "manufactured"),
        unit_of_measure="each",
        is_active=True,
        drawing_number=drawing,
        company_id=company_id,
        **extra,
    )
    db.add(part)
    db.flush()
    return part


class Unit:
    """A fictitious unit with a BOM exercising every match rule."""

    def __init__(self, db: Session, *, company_id: int = COMPANY_A):
        _company(db, company_id)
        self.part = _part(db, "ZZ-100-TEST-A", company_id=company_id, drawing="ZZ-100-TEST-A", part_type="assembly")
        # A decoy whose drawing is a SHORTER prefix of the job: the longest prefix must win.
        self.decoy = _part(db, "ZZ-100", company_id=company_id, drawing="ZZ-100", part_type="assembly")
        self.bom = BOM(part_id=self.part.id, company_id=company_id, status="released")
        db.add(self.bom)
        db.flush()
        self.components = {}
        item = 10
        for find, kwargs in [
            ("7", {}),
            ("120-1", {}),
            ("12", {}),
            ("30", {}),
            ("30", {}),  # a duplicate find number -- never picked
            ("27-1", {"splice_group": "27"}),
            ("27-2", {"splice_group": "27"}),
            ("40", {"line_type": "hardware"}),
        ]:
            component = _part(db, f"TU-1000-{find}", company_id=company_id)
            line = BOMItem(
                bom_id=self.bom.id,
                component_part_id=component.id,
                item_number=item,
                quantity=kwargs.pop("quantity", 4.0),
                item_type="make",
                line_type=kwargs.pop("line_type", "component"),
                find_number=find,
                company_id=company_id,
                **kwargs,
            )
            item += 10
            db.add(line)
            db.flush()
            self.components.setdefault(find, []).append((component, line))
        db.commit()

    def part_for(self, find: str) -> Part:
        return self.components[find][0][0]


def make_laser_work_center(db: Session, company_id: int = COMPANY_A) -> WorkCenter:
    n = _next()
    center = WorkCenter(
        name=f"Laser {n}",
        code=f"LASER-NP-{n}",
        work_center_type="laser",
        hourly_rate=100,
        is_active=True,
        company_id=company_id,
    )
    db.add(center)
    db.commit()
    return center


def make_parent(db: Session, company_id: int = COMPANY_A) -> WorkOrder:
    part = _part(db, "ASM-NP", company_id=company_id, part_type="assembly")
    work_order = WorkOrder(
        work_order_number=f"WO-NP-{_next()}",
        part_id=part.id,
        quantity_ordered=1,
        status=WorkOrderStatus.RELEASED,
        priority=3,
        company_id=company_id,
    )
    db.add(work_order)
    db.commit()
    return work_order


def import_package(client, headers, work_order_id, *, rows, pdf: bytes = None, name="99001.pdf"):
    return client.post(
        f"/api/v1/work-orders/{work_order_id}/laser-nest-packages/import",
        headers=headers,
        data={"rows": json.dumps(rows), "release": "true"},
        files={"file": ("nests.zip", io.BytesIO(_zip(**{name: pdf or nest_pdf()})), "application/zip")},
    )


def row(*, parts=None, unit_part_id=None, units=None, source_file="99001.pdf"):
    body = {"source_file": source_file, "nest_name": CNC, "cnc_number": CNC, "planned_runs": 3}
    if parts is not None:
        body["parts"] = parts
    if unit_part_id is not None:
        body["unit_part_id"] = unit_part_id
    if units is not None:
        body["units"] = units
    return body


# --------------------------------------------------------------------------- #
# Parser (pure)
# --------------------------------------------------------------------------- #
class TestParser:
    def test_find_numbers(self):
        assert parse_find_number("TEST-A_ITEM -7_ZZ BRACKET") == ("7", (FLAG_DASH,))
        assert parse_find_number("ANGLE _ITEM 120-1_QTY 2 PER UN") == ("120-1", ())
        assert parse_find_number("TEST-A_ITEM 12A_ZZ PLATE")[0] == "12A"
        assert parse_find_number("TEST-A_NO FIND") == (None, (FLAG_NO_FIND,))
        assert parse_find_number("TEST-A_ITEM 3_ITEM 4") == (None, (FLAG_AMBIGUOUS,))

    def test_a_reference_cut_at_the_print_width_on_its_find_number_is_never_trusted(self):
        reference = "ZZ-100-TEST-A_LONG PLATE".ljust(REFERENCE_PRINT_WIDTH - len("_ITEM 1"), "X") + "_ITEM 1"
        assert len(reference) == REFERENCE_PRINT_WIDTH
        number, flags = parse_find_number(reference)
        assert number == "1" and FLAG_TRUNCATED in flags

    def test_plain_text_rows_quantities_and_warnings(self):
        text = "\n".join(
            [
                f"Job {JOB}",
                "Ref R-1 Quantity 3",
                f"CNC {CNC} 120.000 x 60.000 x 0.250 12/01/2026",
                "# Reference Sheet Total Missing Weight Dimensions",
                "1 TEST-A_ITEM -7_ZZ BRACKET 6 12 0 1.25 4.000 2.000x",
                "2 TEST-A_ITEM 30_ZZ GUSSET 4 12 1 0.5 1.000 2.000x",
            ]
        )
        parse = parse_nest_report_text([text])
        assert (parse.job, parse.cnc_number, parse.runs) == (JOB, CNC, 3)
        first, second = parse.rows
        assert (first.find_number, first.sheet_qty, first.total_qty, first.qty_per_run) == ("7", 6, 12, 2)
        assert second.qty_per_run is None  # 4 over 3 runs is not exact -- never rounded
        assert any("do not divide evenly" in warning for warning in parse.warnings)
        assert any("Missing" in warning for warning in parse.warnings)

    def test_a_synthetic_pdf_reads_end_to_end(self):
        parse = read_nest_report(nest_pdf())
        assert parse.text_found and parse.table_found
        assert (parse.job, parse.cnc_number, parse.runs) == (JOB, CNC, 3)
        assert [row.find_number for row in parse.rows] == ["7", "120-1", "12"]
        assert parse.rows[1].stated_qty_per_unit == 2

    def test_unreadable_bytes_are_a_warning_never_a_raise(self):
        parse = read_nest_report(b"%PDF-1.4\nnot really a pdf\n")
        assert parse.rows == [] and parse.warnings


# --------------------------------------------------------------------------- #
# Matcher (reads)
# --------------------------------------------------------------------------- #
def _rows(*lines: str):
    header = "# Reference Sheet Total Missing Weight Dimensions"
    body = [f"Job {JOB}", "Ref R-1 Quantity 3", header]
    body += [f"{index} {reference} 3 6 0 0.5 1.000 2.000x" for index, reference in enumerate(lines, start=1)]
    return parse_nest_report_text(["\n".join(body)]).rows


class TestMatcher:
    def test_the_longest_drawing_prefix_names_the_unit(self, db_session):
        unit = Unit(db_session)
        assert [part.id for part in unit_candidates_for_job(db_session, COMPANY_A, JOB)] == [unit.part.id]

    def test_another_companys_unit_is_never_found(self, db_session):
        Unit(db_session, company_id=COMPANY_B)
        assert unit_candidates_for_job(db_session, COMPANY_A, JOB) == []

    def test_only_an_exact_unique_find_number_is_proposed(self, db_session):
        unit = Unit(db_session)
        truncated = "ZZ-100-TEST-A_LONG PLATE".ljust(REFERENCE_PRINT_WIDTH - len("_ITEM 7"), "X") + "_ITEM 7"
        rows = _rows(
            "TEST-A_ITEM -7_ZZ BRACKET",
            "TEST-A_ITEM 30_ZZ GUSSET",
            "TEST-A_ITEM 27_ZZ SPLICE",
            truncated,
            "TEST-A_NO FIND NUMBER",
            "TEST-A_ITEM 40_ZZ BOLT",
            "TEST-A_ITEM 99_ZZ NOT ON BOM",
        )
        result = match_nests(db_session, company_id=COMPANY_A, nests=[NestMatchInput("n", JOB, rows)])
        matches = {match.row_index: match for match in result["nests"]["n"]["_matches"]}
        assert matches[1].status == "proposed" and matches[1].part_id == unit.part_for("7").id
        assert (matches[2].status, matches[2].reason, len(matches[2].candidates)) == ("unmatched", REASON_AMBIGUOUS, 2)
        assert (matches[3].status, matches[3].reason) == ("unmatched", REASON_SPLICE)
        assert {c["find_number"] for c in matches[3].candidates} == {"27-1", "27-2"}
        assert (matches[4].status, matches[4].reason) == ("unmatched", REASON_TRUNCATED)
        assert (matches[5].status, matches[5].reason) == ("unmatched", REASON_NO_FIND)
        assert matches[6].status == "proposed" and "not_laser_cut" in matches[6].flags
        assert matches[7].status == "unmatched" and matches[7].candidates == []

    def test_quantity_cross_check_runs_only_with_a_unit_count(self, db_session):
        Unit(db_session)
        rows = _rows("TEST-A_ITEM 12_ZZ PLATE")  # total 6; the BOM says 4 per unit
        result = match_nests(db_session, company_id=COMPANY_A, nests=[NestMatchInput("n", JOB, rows)])
        group = [("n", rows, result["nests"]["n"]["_matches"])]
        assert quantity_warnings(group, None) == []
        assert any("the BOM says 4" in warning for warning in quantity_warnings(group, 3))


# --------------------------------------------------------------------------- #
# Import
# --------------------------------------------------------------------------- #
class TestImport:
    def test_no_parts_key_reads_nothing_and_stores_nothing(self, client, db_session):
        admin = make_user(db_session)
        Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        resp = import_package(client, headers_for(admin), parent.id, rows=[row()])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert db_session.query(LaserNestPart).count() == 0

    def test_rows_come_from_the_pdf_and_a_confirmation_writes_the_ledger_and_audit(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        resp = import_package(
            client,
            headers_for(admin),
            parent.id,
            rows=[row(parts=[{"row_index": 1, "part_id": unit.part_for("7").id, "confirm": True}], units=3)],
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        links = db_session.query(LaserNestPart).order_by(LaserNestPart.row_index).all()
        assert [link.row_index for link in links] == [1, 2, 3]
        assert links[0].status == "confirmed" and links[0].confirmed_by == admin.id
        assert links[0].bom_item_id == unit.components["7"][0][1].id
        assert links[1].status == "proposed" and links[1].part_id == unit.part_for("120-1").id
        records = db_session.query(LaserNestPartRecord).all()
        assert [(record.event, record.part_id) for record in records] == [("confirmed", unit.part_for("7").id)]

    def test_a_decision_on_a_row_the_pdf_does_not_have_is_400_and_nothing_imported(self, client, db_session):
        admin = make_user(db_session)
        Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        resp = import_package(
            client, headers_for(admin), parent.id, rows=[row(parts=[{"row_index": 9, "part_id": None}])]
        )
        assert resp.status_code == status.HTTP_400_BAD_REQUEST, resp.text
        assert db_session.query(LaserNest).count() == 0

    def test_another_companys_part_is_404(self, client, db_session):
        admin = make_user(db_session)
        Unit(db_session)
        other = Unit(db_session, company_id=COMPANY_B)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        resp = import_package(
            client,
            headers_for(admin),
            parent.id,
            rows=[row(parts=[{"row_index": 1, "part_id": other.part_for("7").id, "confirm": True}])],
        )
        assert resp.status_code == status.HTTP_404_NOT_FOUND, resp.text
        assert db_session.query(LaserNestPart).count() == 0

    def test_an_api_token_may_not_confirm(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        resp = import_package(
            client,
            api_token_headers(client, admin),
            parent.id,
            rows=[row(parts=[{"row_index": 1, "part_id": unit.part_for("7").id, "confirm": True}])],
        )
        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["detail"] == API_TOKEN_NEST_PART_CONFIRM
        assert db_session.query(LaserNest).count() == 0

    def test_a_lost_required_audit_row_imports_nothing(self, client, db_session, monkeypatch):
        admin = make_user(db_session)
        unit = Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        original = AuditService.log_required

        def failing(self, *args, **kwargs):
            if kwargs.get("resource_type") == "laser_nest_parts":
                raise AuditWriteError("simulated")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(AuditService, "log_required", failing)
        resp = import_package(
            client,
            headers_for(admin),
            parent.id,
            rows=[row(parts=[{"row_index": 1, "part_id": unit.part_for("7").id, "confirm": True}])],
        )
        assert resp.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, resp.text
        db_session.expire_all()
        assert db_session.query(LaserNest).count() == 0
        assert db_session.query(LaserNestPartRecord).count() == 0


# --------------------------------------------------------------------------- #
# Ledger: re-import, token re-import (Q4), document guard
# --------------------------------------------------------------------------- #
def _confirmed_import(client, db_session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    make_laser_work_center(db_session)
    parent = make_parent(db_session)
    resp = import_package(
        client,
        headers_for(admin),
        parent.id,
        rows=[row(parts=[{"row_index": 1, "part_id": unit.part_for("7").id, "confirm": True}])],
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    return admin, unit, parent


class TestLedger:
    def test_a_reimport_keeps_confirmed_links_as_records_and_drops_proposals(self, client, db_session):
        admin, unit, parent = _confirmed_import(client, db_session)
        old_document_id = db_session.query(LaserNest).one().document_id
        resp = import_package(client, headers_for(admin), parent.id, rows=[row(parts=[])])
        assert resp.status_code == status.HTTP_200_OK, resp.text
        db_session.expire_all()
        events = sorted(record.event for record in db_session.query(LaserNestPartRecord).all())
        assert events == ["confirmed", "superseded_by_import"]
        superseded = db_session.query(LaserNestPartRecord).filter_by(event="superseded_by_import").one()
        assert superseded.document_id == old_document_id and superseded.cnc_number == CNC
        assert db_session.query(LaserNestPart).filter_by(status="confirmed").count() == 0
        assert db_session.query(LaserNestPart).count() == 3  # the new nest's fresh proposals
        # The ledger keeps the superseded nest PDF from being deleted.
        refusal = _retained_record_refusal(db_session, COMPANY_A, old_document_id)
        assert refusal is not None and "append-only" in refusal

    def test_an_api_token_may_not_reimport_over_confirmed_links(self, client, db_session):
        admin, _unit, parent = _confirmed_import(client, db_session)
        resp = import_package(client, api_token_headers(client, admin), parent.id, rows=[row()])
        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["detail"] == API_TOKEN_NEST_PART_REIMPORT
        assert db_session.query(LaserNestPartRecord).filter_by(event="superseded_by_import").count() == 0

    def test_hard_deleting_the_job_records_confirmed_links(self, client, db_session):
        admin, _unit, parent = _confirmed_import(client, db_session)
        laser = db_session.query(WorkOrder).filter(WorkOrder.parent_work_order_id == parent.id).one()
        laser.status = WorkOrderStatus.CANCELLED
        db_session.commit()
        resp = client.delete(f"/api/v1/work-orders/{laser.id}?hard_delete=true", headers=headers_for(admin))
        assert resp.status_code == status.HTTP_204_NO_CONTENT, resp.text
        record = db_session.query(LaserNestPartRecord).filter_by(event="work_order_deleted").one()
        assert record.work_order_number == laser.work_order_number


# --------------------------------------------------------------------------- #
# Snapshot carry (owner decision Q3)
# --------------------------------------------------------------------------- #
class TestCarry:
    def test_an_old_snapshot_reads_as_a_nest_with_no_parts(self):
        nest = PlanLaserNest.model_validate({"source_nest_id": 1, "source_operation_id": 2})
        assert nest.parts == []

    def test_an_unchanged_confirmation_carries_and_a_changed_bom_downgrades_it(self, client, db_session):
        admin, unit, _parent = _confirmed_import(client, db_session)
        laser = db_session.query(WorkOrder).filter(WorkOrder.parent_work_order_id.isnot(None)).one()

        resp = client.post(
            f"/api/v1/work-orders/{laser.id}/duplicate", json={"quantity_ordered": 3}, headers=headers_for(admin)
        )
        assert resp.status_code == status.HTTP_201_CREATED, resp.text
        assert resp.json()["nest_part_changes"] == []
        new_nest_id = db_session.query(LaserNest).order_by(LaserNest.id.desc()).first().id
        carried = db_session.query(LaserNestPart).filter_by(laser_nest_id=new_nest_id, row_index=1).one()
        assert (carried.status, carried.match_source) == ("confirmed", "copied")

        # The find number now names a different component: the confirmation must not carry.
        unit.components["7"][0][1].find_number = "7-OLD"
        db_session.commit()
        resp = client.post(
            f"/api/v1/work-orders/{laser.id}/duplicate", json={"quantity_ordered": 3}, headers=headers_for(admin)
        )
        assert resp.status_code == status.HTTP_201_CREATED, resp.text
        changes = resp.json()["nest_part_changes"]
        assert [(c["row_index"], c["status"], c["reason"]) for c in changes] == [(1, "proposed", "bom_changed")]


def test_the_match_endpoint_is_a_pure_read(client, db_session):
    admin = make_user(db_session)
    unit = Unit(db_session)
    before = db_session.query(LaserNestPartRecord).count()
    resp = client.post(
        "/api/v1/laser-nests/parts/match",
        headers=headers_for(admin),
        json={
            "units": 3,
            "nests": [
                {
                    "key": "a",
                    "job": JOB,
                    "runs": 3,
                    "rows": [
                        {"row_index": 1, "reference_raw": "TEST-A_ITEM 12_ZZ PLATE", "sheet_qty": 3, "total_qty": 6}
                    ],
                }
            ],
        },
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    body = resp.json()
    assert body["nests"][0]["unit"]["part_id"] == unit.part.id
    assert body["nests"][0]["rows"][0]["part_id"] == unit.part_for("12").id
    assert body["quantity_warnings"]
    assert db_session.query(LaserNestPartRecord).count() == before


def test_the_match_endpoint_refuses_another_companys_unit(client, db_session):
    admin = make_user(db_session)
    other = Unit(db_session, company_id=COMPANY_B)
    resp = client.post(
        "/api/v1/laser-nests/parts/match",
        headers=headers_for(admin),
        json={"unit_part_id": other.part.id, "nests": [{"key": "a", "rows": []}]},
    )
    assert resp.status_code == status.HTTP_404_NOT_FOUND


def test_work_orders_module_still_exports_the_extractor_seam():
    # The preview tests monkeypatch this name; the parts read must not have moved it.
    assert hasattr(work_orders_endpoint, "extract_nest_fields_from_pdf")


# --------------------------------------------------------------------------- #
# Replace, preview
# --------------------------------------------------------------------------- #
def test_replacing_a_nest_records_its_confirmed_links_and_reproposes(client, db_session):
    admin, unit, _parent = _confirmed_import(client, db_session)
    nest = db_session.query(LaserNest).one()
    old_document_id = nest.document_id
    resp = client.post(
        f"/api/v1/laser-nests/{nest.id}/replace",
        headers=headers_for(admin),
        data={"reason_code": "program_optimized", "change_notes": "Tighter spacing."},
        files={"file": ("99001-b.pdf", nest_pdf(ROWS[:2]), "application/pdf")},
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    db_session.expire_all()
    replaced = db_session.query(LaserNestPartRecord).filter_by(event="replaced").one()
    assert replaced.document_id == old_document_id and replaced.part_id == unit.part_for("7").id
    rows = db_session.query(LaserNestPart).filter_by(laser_nest_id=nest.id).order_by(LaserNestPart.row_index).all()
    assert [(link.row_index, link.status) for link in rows] == [(1, "proposed"), (2, "proposed")]
    assert any("parts list" in warning for warning in resp.json().get("warnings", []))


def test_the_preview_reads_the_parts_table_and_flags_a_cnc_mismatch(client, db_session, monkeypatch):
    admin = make_user(db_session)
    unit = Unit(db_session)
    parent = make_parent(db_session)

    def fake_extract(pdf_path, file_name, company_id=None, **kwargs):
        # The AI read a different CNC number than the one printed in the parts table.
        return {"cnc_number": "99002", "planned_runs": 3, "extraction_confidence": "high", "source": "ai"}

    monkeypatch.setattr(work_orders_endpoint, "extract_nest_fields_from_pdf", fake_extract)
    monkeypatch.setattr(work_orders_endpoint, "match_sheet_parts", lambda *a, **k: None)
    resp = client.post(
        f"/api/v1/work-orders/{parent.id}/laser-nest-packages/preview",
        headers=headers_for(admin),
        files={"file": ("nests.zip", io.BytesIO(_zip(**{"99001.pdf": nest_pdf()})), "application/zip")},
    )
    assert resp.status_code == status.HTTP_200_OK, resp.text
    table = resp.json()["nests"][0]["parts_table"]
    assert table["cnc_mismatch"] is True and "99002" in table["warnings"][0]
    assert table["unit"]["part_id"] == unit.part.id
    assert [row["status"] for row in table["rows"]] == ["proposed", "proposed", "proposed"]
    assert table["rows"][0]["part_id"] == unit.part_for("7").id
