"""Laser nest parts backfill (PR 6c, no migration): re-read STORED nest PDFs, record what a planner accepted.

Every PDF here is SYNTHETIC (reportlab, fictitious values: unit drawing ZZ-100-TEST-A, parts
TU-1000-*, CNC 99001). A "legacy" nest is made the way production has them: a package import whose
rows carry no ``parts`` key stores the nest and its PDF as a document, and writes no parts rows.

The rules under test:
* the preview writes nothing, lists only live nests with no parts rows whose PDF the caller may
  open, and proposes only exact, unique find-number hits;
* the commit takes accepted rows only (confirmed, ``backfill``); every other row is stored
  unmatched, never as an unreviewed proposal;
* compare-and-swap: a nest that already has parts rows, or carries a different PDF, is 409;
* all or nothing, REQUIRED audit ``source: backfill`` (503, nothing saved when it cannot be written);
* API tokens and crew-station badges are refused 403; other tenants' nests are 404;
* neither route is an MCP tool.
"""

import io

import pytest
from fastapi import status
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from sqlalchemy.orm import Session

import app.api.endpoints.laser_nests as laser_nests_endpoint
from app.core.security import create_access_token
from app.mcp.catalog import EXCLUDED_OPERATIONS, LASER_NEST_PART_BACKFILL_OPERATIONS
from app.models.audit_log import AuditLog
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart, LaserNestPartRecord
from app.models.user import UserRole
from app.services.audit_service import AuditService, AuditWriteError
from app.services.operation_action_gates import API_TOKEN_NEST_PART_BACKFILL
from tests.api.test_laser_nest_parts import (
    COMPANY_A,
    COMPANY_B,
    Unit,
    api_token_headers,
    headers_for,
    import_package,
    make_laser_work_center,
    make_parent,
    make_user,
    nest_pdf,
    row,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

PREVIEW = "/api/v1/laser-nests/parts/backfill/preview"
COMMIT = "/api/v1/laser-nests/parts/backfill/commit"
COMMIT_UNIT = "/api/v1/laser-nests/parts/backfill/commit-unit"


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))


def blank_pdf() -> bytes:
    """A PDF with no text layer at all (a scanned report)."""
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=letter)
    pdf.rect(100, 100, 200, 200)
    pdf.showPage()
    pdf.save()
    return buf.getvalue()


def legacy_nest(client, db: Session, admin, *, company_id: int = COMPANY_A, pdf: bytes = None) -> LaserNest:
    """A nest imported the pre-PR-6 way: stored PDF, no parts rows."""
    make_laser_work_center(db, company_id)
    parent = make_parent(db, company_id)
    resp = import_package(client, headers_for(admin), parent.id, rows=[row()], pdf=pdf)
    assert resp.status_code == status.HTTP_200_OK, resp.text
    nest = db.query(LaserNest).filter(LaserNest.company_id == company_id).order_by(LaserNest.id.desc()).first()
    assert nest is not None and nest.document_id is not None
    assert db.query(LaserNestPart).filter(LaserNestPart.laser_nest_id == nest.id).count() == 0
    return nest


def commit_body(nest: LaserNest, accepted=(), **extra) -> dict:
    return {
        "nests": [
            {
                "laser_nest_id": nest.id,
                "document_id": nest.document_id,
                "accepted": [{"row_index": index, "part_id": part_id} for index, part_id in accepted],
                **extra,
            }
        ]
    }


def _counts(db: Session) -> tuple:
    return (
        db.query(LaserNestPart).count(),
        db.query(LaserNestPartRecord).count(),
        db.query(AuditLog).filter(AuditLog.resource_type == "laser_nest_parts").count(),
    )


# --------------------------------------------------------------------------- #
# Preview
# --------------------------------------------------------------------------- #
class TestPreview:
    def test_lists_a_legacy_nest_with_proposals_and_writes_nothing(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        before = _counts(db_session)
        resp = client.post(PREVIEW, json={}, headers=headers_for(admin))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        body = resp.json()
        assert body["total"] == 1 and [n["laser_nest_id"] for n in body["nests"]] == [nest.id]
        item = body["nests"][0]
        assert item["document_id"] == nest.document_id and item["can_commit"] is True
        table = item["parts_table"]
        assert table["unit"]["part_id"] == unit.part.id and table["cnc_mismatch"] is False
        rows = {r["row_index"]: r for r in table["rows"]}
        assert rows[1]["status"] == "proposed" and rows[1]["part_id"] == unit.part_for("7").id
        assert rows[2]["status"] == "proposed" and rows[2]["part_id"] == unit.part_for("120-1").id
        assert rows[3]["status"] == "proposed" and rows[3]["part_id"] == unit.part_for("12").id
        assert _counts(db_session) == before == (0, 0, before[2])

    def test_the_unit_count_runs_the_quantity_check_and_blank_skips_it(self, client, db_session):
        admin = make_user(db_session)
        Unit(db_session)
        legacy_nest(client, db_session, admin)
        blank = client.post(PREVIEW, json={}, headers=headers_for(admin)).json()["quantity_warnings"]
        assert not [warning for warning in blank if "units" in warning]  # only the stated per-unit cross-check
        warned = client.post(PREVIEW, json={"units": 5}, headers=headers_for(admin)).json()["quantity_warnings"]
        assert [warning for warning in warned if "over 5 units" in warning]  # 12 / 18 / 6 do not divide by 5

    def test_nests_with_parts_hidden_pdfs_deleted_nests_and_other_tenants_are_not_listed(self, client, db_session):
        admin = make_user(db_session)
        Unit(db_session)
        kept = legacy_nest(client, db_session, admin)
        with_parts = legacy_nest(client, db_session, admin)
        hidden = legacy_nest(client, db_session, admin)
        deleted = legacy_nest(client, db_session, admin)
        db_session.add(
            LaserNestPart(
                company_id=COMPANY_A,
                laser_nest_id=with_parts.id,
                row_index=1,
                reference_raw="TEST-A_ITEM 99_ZZ",
                match_source="manual",
                status="unmatched",
                find_flags=[],
            )
        )
        hidden.document.access_level = "export_controlled"
        deleted.is_deleted = True
        db_session.commit()
        other_admin = make_user(db_session, company_id=COMPANY_B)
        legacy_nest(client, db_session, other_admin, company_id=COMPANY_B)

        body = client.post(PREVIEW, json={}, headers=headers_for(admin)).json()
        assert [n["laser_nest_id"] for n in body["nests"]] == [kept.id] and body["total"] == 1
        other = client.post(PREVIEW, json={}, headers=headers_for(other_admin)).json()
        assert kept.id not in [n["laser_nest_id"] for n in other["nests"]] and other["total"] == 1

    def test_work_order_filter_and_paging(self, client, db_session):
        admin = make_user(db_session)
        Unit(db_session)
        first = legacy_nest(client, db_session, admin)
        second = legacy_nest(client, db_session, admin)
        page = client.post(PREVIEW, json={"limit": 1, "offset": 1}, headers=headers_for(admin)).json()
        assert page["total"] == 2 and [n["laser_nest_id"] for n in page["nests"]] == [second.id]
        work_order_id = first.operation.work_order_id
        only = client.post(PREVIEW, json={"work_order_id": work_order_id}, headers=headers_for(admin)).json()
        assert [n["laser_nest_id"] for n in only["nests"]] == [first.id]
        assert client.post(PREVIEW, json={"limit": 26}, headers=headers_for(admin)).status_code == 422

    def test_a_text_less_pdf_cannot_be_committed_and_never_reaches_ai(self, client, db_session, monkeypatch):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin, pdf=blank_pdf())

        def no_ai(*args, **kwargs):  # pragma: no cover - must never run
            raise AssertionError("the backfill must never call an LLM")

        monkeypatch.setattr("app.services.llm_client.run_llm_task", no_ai)
        item = client.post(PREVIEW, json={}, headers=headers_for(admin)).json()["nests"][0]
        assert item["laser_nest_id"] == nest.id and item["can_commit"] is False
        assert item["parts_table"]["rows"] == []
        resp = client.post(COMMIT, json=commit_body(nest), headers=headers_for(admin))
        assert resp.status_code == status.HTTP_409_CONFLICT
        assert "manual" in resp.json()["detail"]

    def test_an_unknown_unit_is_404(self, client, db_session):
        admin = make_user(db_session)
        resp = client.post(PREVIEW, json={"unit_part_id": 987654}, headers=headers_for(admin))
        assert resp.status_code == status.HTTP_404_NOT_FOUND


# --------------------------------------------------------------------------- #
# Commit
# --------------------------------------------------------------------------- #
class TestCommit:
    def test_accepted_rows_are_confirmed_and_every_other_row_is_unmatched(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        resp = client.post(
            COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)], units=3), headers=headers_for(admin)
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert resp.json()["nests"] == [
            {"laser_nest_id": nest.id, "rows_written": 3, "confirmed": 1, "proposed": 0, "unmatched": 2}
        ]
        db_session.expire_all()
        links = (
            db_session.query(LaserNestPart)
            .filter(LaserNestPart.laser_nest_id == nest.id)
            .order_by(LaserNestPart.row_index)
            .all()
        )
        assert [(link.status, link.match_source) for link in links] == [
            ("confirmed", "backfill"),
            ("unmatched", "backfill"),
            ("unmatched", "backfill"),
        ]
        assert links[0].part_id == unit.part_for("7").id and links[0].confirmed_by == admin.id
        assert links[0].bom_item_id == unit.components["7"][0][1].id
        # The matcher proposed rows 2 and 3, but nobody accepted them: no part is stored.
        assert links[1].part_id is None and links[2].part_id is None
        assert [link.reference_raw for link in links][0] == "TEST-A_ITEM -7_ZZ BRACKET"  # read from the PDF
        records = db_session.query(LaserNestPartRecord).all()
        assert [(r.event, r.part_id, r.document_id) for r in records] == [
            ("confirmed", unit.part_for("7").id, nest.document_id)
        ]
        audit = db_session.query(AuditLog).filter(AuditLog.resource_type == "laser_nest_parts").all()
        assert len(audit) == 1 and audit[0].extra_data["source"] == "backfill"
        assert audit[0].extra_data["document_id"] == nest.document_id and audit[0].extra_data["units"] == 3

    def test_a_nest_with_nothing_accepted_stores_its_rows_unmatched_with_required_audit(
        self, client, db_session, monkeypatch
    ):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        calls = []
        original = AuditService.log_required

        def spy(self, *args, **kwargs):
            calls.append(kwargs.get("resource_type"))
            return original(self, *args, **kwargs)

        monkeypatch.setattr(AuditService, "log_required", spy)
        resp = client.post(COMMIT, json=commit_body(nest), headers=headers_for(admin))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert "laser_nest_parts" in calls  # required even with no confirmation
        statuses = [link.status for link in db_session.query(LaserNestPart).all()]
        assert statuses == ["unmatched"] * 3
        assert db_session.query(LaserNestPartRecord).count() == 0

    def test_a_second_backfill_of_the_same_nest_is_409(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        body = commit_body(nest, [(1, unit.part_for("7").id)])
        assert client.post(COMMIT, json=body, headers=headers_for(admin)).status_code == 200
        before = _counts(db_session)
        resp = client.post(COMMIT, json=body, headers=headers_for(admin))
        assert resp.status_code == status.HTTP_409_CONFLICT
        assert "already has parts rows" in resp.json()["detail"]
        assert _counts(db_session) == before

    def test_parts_written_after_the_plan_lose_the_race_with_409(self, client, db_session, monkeypatch):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        real_plan = laser_nests_endpoint.plan_backfill

        def plan_then_race(db, **kwargs):
            planned = real_plan(db, **kwargs)
            db.add(
                LaserNestPart(
                    company_id=COMPANY_A,
                    laser_nest_id=nest.id,
                    row_index=1,
                    reference_raw="TEST-A_ITEM 7_ZZ",
                    match_source="manual",
                    status="unmatched",
                    find_flags=[],
                )
            )
            db.flush()
            return planned

        monkeypatch.setattr(laser_nests_endpoint, "plan_backfill", plan_then_race)
        resp = client.post(COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)]), headers=headers_for(admin))
        assert resp.status_code == status.HTTP_409_CONFLICT
        db_session.expire_all()
        assert db_session.query(LaserNestPartRecord).count() == 0
        assert db_session.query(LaserNestPart).count() == 0  # the racing row rolled back with the request

    def test_a_different_pdf_than_previewed_is_409(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        body = commit_body(nest, [(1, unit.part_for("7").id)])
        body["nests"][0]["document_id"] = nest.document_id + 1000
        resp = client.post(COMMIT, json=body, headers=headers_for(admin))
        assert resp.status_code == status.HTTP_409_CONFLICT
        assert "different PDF" in resp.json()["detail"]
        assert _counts(db_session)[:2] == (0, 0)

    def test_all_or_nothing_across_nests(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        good = legacy_nest(client, db_session, admin)
        bad = legacy_nest(client, db_session, admin)
        body = {
            "nests": [
                commit_body(good, [(1, unit.part_for("7").id)])["nests"][0],
                commit_body(bad, [(9, unit.part_for("7").id)])["nests"][0],  # the PDF has no row 9
            ]
        }
        resp = client.post(COMMIT, json=body, headers=headers_for(admin))
        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert _counts(db_session)[:2] == (0, 0)

    def test_a_part_of_another_company_is_404(self, client, db_session):
        admin = make_user(db_session)
        Unit(db_session)
        foreign = Unit(db_session, company_id=COMPANY_B)
        nest = legacy_nest(client, db_session, admin)
        resp = client.post(COMMIT, json=commit_body(nest, [(1, foreign.part_for("7").id)]), headers=headers_for(admin))
        assert resp.status_code == status.HTTP_404_NOT_FOUND
        assert _counts(db_session)[:2] == (0, 0)

    def test_a_lost_required_audit_row_saves_nothing(self, client, db_session, monkeypatch):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        original = AuditService.log_required

        def failing(self, *args, **kwargs):
            if kwargs.get("resource_type") == "laser_nest_parts":
                raise AuditWriteError("simulated")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(AuditService, "log_required", failing)
        resp = client.post(COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)]), headers=headers_for(admin))
        assert resp.status_code == 503
        db_session.expire_all()
        assert _counts(db_session)[:2] == (0, 0)

    def test_duplicate_nests_or_rows_in_the_request_are_422(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        doubled = commit_body(nest, [(1, unit.part_for("7").id), (1, unit.part_for("12").id)])
        assert client.post(COMMIT, json=doubled, headers=headers_for(admin)).status_code == 422
        twice = commit_body(nest)
        twice["nests"] = twice["nests"] * 2
        assert client.post(COMMIT, json=twice, headers=headers_for(admin)).status_code == 422


# --------------------------------------------------------------------------- #
# Who may
# --------------------------------------------------------------------------- #
class TestAccess:
    def test_api_tokens_are_refused_before_anything_is_read(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        token = api_token_headers(client, admin)
        preview = client.post(PREVIEW, json={}, headers=token)
        assert preview.status_code == status.HTTP_403_FORBIDDEN
        assert preview.json()["detail"] == API_TOKEN_NEST_PART_BACKFILL
        commit = client.post(COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)]), headers=token)
        assert commit.status_code == status.HTTP_403_FORBIDDEN
        assert commit.json()["detail"] == API_TOKEN_NEST_PART_BACKFILL
        assert _counts(db_session)[:2] == (0, 0)

    def test_a_crew_station_badge_is_refused(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        supervisor = make_user(db_session, role=UserRole.SUPERVISOR)
        token = create_access_token(subject=supervisor.id, company_id=COMPANY_A, scope="kiosk")
        badge = {"Authorization": f"Bearer {token}", "X-Requested-With": "XMLHttpRequest"}
        assert client.post(PREVIEW, json={}, headers=badge).status_code == status.HTTP_403_FORBIDDEN
        resp = client.post(COMMIT, json=commit_body(nest, [(1, unit.part_for("7").id)]), headers=badge)
        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert _counts(db_session)[:2] == (0, 0)

    def test_the_badge_refusal_holds_even_past_the_path_fence(self):
        from types import SimpleNamespace

        from fastapi import HTTPException

        badge = SimpleNamespace(_api_token_id=None, _token_scope="kiosk")
        with pytest.raises(HTTPException) as caught:
            laser_nests_endpoint.refuse_non_person_nest_part_backfill(badge)
        assert caught.value.status_code == 403
        laser_nests_endpoint.refuse_non_person_nest_part_backfill(SimpleNamespace(_api_token_id=None))

    def test_an_operator_is_refused(self, client, db_session):
        operator = make_user(db_session, role=UserRole.OPERATOR)
        assert client.post(PREVIEW, json={}, headers=headers_for(operator)).status_code == 403

    def test_another_tenants_nest_is_404_and_a_hidden_pdf_is_404(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        other_admin = make_user(db_session, company_id=COMPANY_B)
        body = commit_body(nest, [(1, unit.part_for("7").id)])
        assert client.post(COMMIT, json=body, headers=headers_for(other_admin)).status_code == 404
        nest.document.access_level = "export_controlled"
        db_session.commit()
        assert client.post(COMMIT, json=body, headers=headers_for(admin)).status_code == 404
        assert _counts(db_session)[:2] == (0, 0)

    def test_neither_route_is_an_mcp_tool(self):
        assert LASER_NEST_PART_BACKFILL_OPERATIONS == {
            ("POST", "/api/v1/laser-nests/parts/backfill/preview"),
            ("POST", "/api/v1/laser-nests/parts/backfill/commit"),
            ("POST", "/api/v1/laser-nests/parts/backfill/commit-unit"),
        }
        assert LASER_NEST_PART_BACKFILL_OPERATIONS <= set(EXCLUDED_OPERATIONS)


class TestCommitUnit:
    def test_tags_the_unit_and_leaves_every_row_unmatched(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        resp = client.post(
            COMMIT_UNIT,
            json={"nests": [{"laser_nest_id": nest.id, "document_id": nest.document_id, "unit_part_id": unit.part.id}]},
            headers=headers_for(admin),
        )
        assert resp.status_code == status.HTTP_200_OK, resp.text
        body = resp.json()["nests"][0]
        assert body["confirmed"] == 0 and body["unmatched"] == body["rows_written"] > 0
        assert body["unit_part_id"] == unit.part.id
        rows = db_session.query(LaserNestPart).filter(LaserNestPart.laser_nest_id == nest.id).all()
        assert rows and all(row.status == "unmatched" and row.part_id is None for row in rows)
        assert all(row.unit_part_id == unit.part.id for row in rows)
        assert db_session.query(LaserNestPartRecord).count() == 0
        audit = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "laser_nest_parts")
            .order_by(AuditLog.id.desc())
            .first()
        )
        assert audit is not None and audit.extra_data.get("source") == "backfill_unit"
        listed = client.post(PREVIEW, json={}, headers=headers_for(admin)).json()
        assert nest.id not in [item["laser_nest_id"] for item in listed["nests"]]
        detail = client.get(f"/api/v1/work-orders/{nest.operation.work_order_id}", headers=headers_for(admin)).json()
        assert detail["nest_units"][0]["part_id"] == unit.part.id

    def test_cas_visibility_and_token_refusals(self, client, db_session):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        body = {"nests": [{"laser_nest_id": nest.id, "document_id": nest.document_id, "unit_part_id": unit.part.id}]}
        other_admin = make_user(db_session, company_id=COMPANY_B)
        assert client.post(COMMIT_UNIT, json=body, headers=headers_for(other_admin)).status_code == 404
        nest.document.access_level = "export_controlled"
        db_session.commit()
        assert client.post(COMMIT_UNIT, json=body, headers=headers_for(admin)).status_code == 404
        nest.document.access_level = "standard"
        db_session.commit()
        first = client.post(COMMIT_UNIT, json=body, headers=headers_for(admin))
        assert first.status_code == status.HTTP_200_OK, first.text
        again = client.post(COMMIT_UNIT, json=body, headers=headers_for(admin))
        assert again.status_code == status.HTTP_409_CONFLICT
        token_headers = api_token_headers(client, admin)
        fresh = legacy_nest(client, db_session, admin)
        refused = client.post(
            COMMIT_UNIT,
            json={
                "nests": [{"laser_nest_id": fresh.id, "document_id": fresh.document_id, "unit_part_id": unit.part.id}]
            },
            headers=token_headers,
        )
        assert refused.status_code == 403
        assert refused.json()["detail"] == API_TOKEN_NEST_PART_BACKFILL


def test_reads_the_synthetic_fixture():
    assert nest_pdf()[:4] == b"%PDF"
