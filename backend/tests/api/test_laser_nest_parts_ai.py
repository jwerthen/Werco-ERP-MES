"""AI fallback for nest PDFs with no text layer (PR 6d, no migration).

Every PDF here is SYNTHETIC (reportlab; fictitious unit ZZ-100-TEST-A, parts TU-1000-*, CNC 99001)
and ``run_llm_task`` is always mocked: no test reaches Anthropic. The "scanned" PDF is a page with
a drawn box and no text layer.

The rules under test:
* explicit action only; egress off -> 403 and no model call; a PDF whose text layer gives a table
  -> 409 and no model call;
* the AI transcribes text only: the find number is derived on the server and the 6a matcher
  proposes a part only on an exact, unique find number (duplicate / truncated -> unmatched);
* the read writes nothing; rows reach a nest only through a commit carrying a VERIFIED token, and
  are always stored proposed / unmatched with ``match_source = ai`` (never confirmed);
* the store and the later confirmation are audited ``source: ai``;
* API tokens, crew-station badges and badge-only sign-ins 403; other tenants / hidden PDFs 404;
* neither route is an MCP tool.
"""

import dataclasses
import io
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, status
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from sqlalchemy.orm import Session

import app.services.llm_client as llm_client
from app.api.endpoints import work_orders as work_orders_endpoint
from app.core.security import create_access_token
from app.mcp.catalog import EXCLUDED_OPERATIONS, LASER_NEST_PART_AI_READ_OPERATIONS
from app.models.audit_log import AuditLog
from app.models.laser_nest import LaserNest
from app.models.laser_nest_part import LaserNestPart, LaserNestPartRecord
from app.models.user import UserRole
from app.services import laser_nest_parts_ai_service as ai_service
from app.services.operation_action_gates import API_TOKEN_NEST_PART_AI_READ
from app.services.part_change_service import BADGE_ONLY_DETAIL
from app.services.prompts import PROMPT_REGISTRY
from tests.api.test_laser_nest_parts import (
    COMPANY_A,
    COMPANY_B,
    Unit,
    _zip,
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

COMMIT = "/api/v1/laser-nests/parts/backfill/commit"
PACKAGE_READ = "/api/v1/laser-nests/parts/ai-read"
TRUNCATED_REFERENCE = "TEST-A_LONG NAME FOR A PART OF ZZ ITEM 1"  # 40 chars, find token at the very end


def stored_read(nest_id: int) -> str:
    return f"/api/v1/laser-nests/{nest_id}/parts/ai-read"


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))


def scanned_pdf() -> bytes:
    """A one-page PDF with no text layer (a scanned nest report)."""
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=letter)
    pdf.rect(100, 100, 200, 200)
    pdf.showPage()
    pdf.save()
    return buf.getvalue()


def text_pdf_without_table() -> bytes:
    """A one-page PDF WITH a text layer but no parts table (a cover note, say)."""
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=letter)
    pdf.drawString(72, 720, "Cover note for nest package xyz -- see attached drawings.")
    pdf.showPage()
    pdf.save()
    return buf.getvalue()


def ai_table(rows=None, **header) -> dict:
    return {
        "table_legible": True,
        "job": header.get("job", "ZZ-100-TEST-A-JOB000001"),
        "cnc_number": header.get("cnc_number", "99001"),
        "runs": header.get("runs", 3),
        "rows": (
            rows
            if rows is not None
            else [
                {"label_no": 1, "reference": "TEST-A_ITEM -7_ZZ BRACKET", "sheet": 6, "total": 12, "missing": 0},
                {"label_no": 2, "reference": "TEST-A_ITEM 30_ZZ GUSSET", "sheet": 3, "total": 6, "missing": 0},
                {"label_no": 3, "reference": TRUNCATED_REFERENCE, "sheet": 3, "total": 6, "missing": 0},
            ]
        ),
    }


class FakeLLM:
    """Stands in for ``llm_client.run_llm_task``; records every call."""

    def __init__(self, table=None, *, raw=None, raises=None):
        self.calls = []
        self.table = table if table is not None else ai_table()
        self.raw = raw
        self.raises = raises

    def __call__(self, ctx, **kwargs):
        self.calls.append((ctx, kwargs))
        if self.raises is not None:
            raise self.raises
        block = SimpleNamespace(
            type="tool_use",
            name="record_nest_parts_table",
            input=self.raw if self.raw is not None else self.table,
        )
        return SimpleNamespace(raw_response=SimpleNamespace(content=[block]), model="claude-sonnet-4-6")


@pytest.fixture
def llm(monkeypatch):
    fake = FakeLLM()
    monkeypatch.setattr(llm_client, "run_llm_task", fake)
    return fake


def legacy_nest(client, db: Session, admin, *, company_id: int = COMPANY_A, pdf: bytes = None) -> LaserNest:
    make_laser_work_center(db, company_id)
    parent = make_parent(db, company_id)
    resp = import_package(client, headers_for(admin), parent.id, rows=[row()], pdf=pdf or scanned_pdf())
    assert resp.status_code == status.HTTP_200_OK, resp.text
    nest = db.query(LaserNest).filter(LaserNest.company_id == company_id).order_by(LaserNest.id.desc()).first()
    assert nest is not None and nest.document_id is not None
    return nest


def _counts(db: Session) -> tuple:
    return (
        db.query(LaserNestPart).count(),
        db.query(LaserNestPartRecord).count(),
        db.query(AuditLog).filter(AuditLog.resource_type == "laser_nest_parts").count(),
    )


def _rows(body: dict) -> dict:
    return {r["row_index"]: r for r in body["parts_table"]["rows"]}


# --------------------------------------------------------------------------- #
# Backfill screen: read a stored scanned PDF, then commit the token
# --------------------------------------------------------------------------- #
class TestBackfillScreen:
    def test_read_proposes_only_exact_unique_hits_and_writes_nothing(self, client, db_session, llm):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        before = _counts(db_session)
        resp = client.post(stored_read(nest.id), json={}, headers=headers_for(admin))
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["read_by"] == "ai" and body["laser_nest_id"] == nest.id and body["ai_read_token"]
        assert body["prompt_version"] == PROMPT_REGISTRY["laser_nest_parts_ai_read"].version
        rows = _rows(body)
        assert rows[1]["status"] == "proposed" and rows[1]["part_id"] == unit.part_for("7").id
        assert "dash_prefixed" in rows[1]["flags"]
        assert rows[2]["status"] == "unmatched" and rows[2]["reason"] == "ambiguous"  # duplicate find 30
        assert rows[3]["status"] == "unmatched" and rows[3]["reason"] == "maybe_truncated"
        assert ai_service.AI_READ_WARNING in body["parts_table"]["warnings"]
        assert _counts(db_session) == before
        # One call, routed through run_llm_task with the versioned prompt and the tenant's id.
        ((ctx, kwargs),) = llm.calls
        assert ctx.task == "laser_nest_parts_ai_read" and ctx.has_pdf_document
        assert kwargs["company_id"] == COMPANY_A and kwargs["feature"] == "laser_nest_parts_ai_read"
        assert kwargs["prompt_version"] == "1.0.0"
        assert kwargs["tool_choice"] == {"type": "tool", "name": "record_nest_parts_table"}
        assert kwargs["system"][0]["cache_control"] == {"type": "ephemeral"}

    def test_commit_stores_proposals_with_match_source_ai_and_audits_source_ai(self, client, db_session, llm):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        token = client.post(stored_read(nest.id), json={}, headers=headers_for(admin)).json()["ai_read_token"]
        body = {"nests": [{"laser_nest_id": nest.id, "document_id": nest.document_id, "ai_read_token": token}]}
        resp = client.post(COMMIT, json=body, headers=headers_for(admin))
        assert resp.status_code == 200, resp.text
        assert resp.json()["nests"][0] == {
            "laser_nest_id": nest.id,
            "rows_written": 3,
            "confirmed": 0,
            "proposed": 1,
            "unmatched": 2,
        }
        rows = {
            r.row_index: r for r in db_session.query(LaserNestPart).filter(LaserNestPart.laser_nest_id == nest.id).all()
        }
        assert {r.match_source for r in rows.values()} == {"ai"}
        assert rows[1].status == "proposed" and rows[1].part_id == unit.part_for("7").id
        assert rows[1].confirmed_by is None
        assert rows[2].status == "unmatched" and rows[3].status == "unmatched"
        assert db_session.query(LaserNestPartRecord).count() == 0  # nothing confirmed, nothing in the ledger
        audit = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "laser_nest_parts", AuditLog.resource_id == nest.id)
            .one()
        )
        assert audit.extra_data["source"] == "ai" and audit.extra_data["read_by"] == "ai"
        assert audit.extra_data["ai_prompt_version"] == "1.0.0"

        # The person confirms as with any proposal; the confirmation is audited source ai.
        confirm = client.put(
            f"/api/v1/laser-nests/parts/{rows[1].id}",
            json={"part_id": unit.part_for("7").id, "confirm": True, "version": rows[1].version},
            headers=headers_for(admin),
        )
        assert confirm.status_code == 200, confirm.text
        db_session.expire_all()
        confirmed = db_session.get(LaserNestPart, rows[1].id)
        assert confirmed.status == "confirmed" and confirmed.match_source == "ai"
        update = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "laser_nest_parts", AuditLog.action == "UPDATE")
            .one()
        )
        assert update.extra_data["source"] == "ai" and update.extra_data["decided_in"] == "worklist"

    def test_commit_refuses_accepted_rows_with_an_ai_read(self, client, db_session, llm):
        admin = make_user(db_session)
        unit = Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        token = client.post(stored_read(nest.id), json={}, headers=headers_for(admin)).json()["ai_read_token"]
        body = {
            "nests": [
                {
                    "laser_nest_id": nest.id,
                    "document_id": nest.document_id,
                    "ai_read_token": token,
                    "accepted": [{"row_index": 1, "part_id": unit.part_for("7").id}],
                }
            ]
        }
        resp = client.post(COMMIT, json=body, headers=headers_for(admin))
        assert resp.status_code == 400 and resp.json()["detail"] == ai_service.AI_ROWS_PROPOSED_ONLY_DETAIL
        assert _counts(db_session)[:2] == (0, 0)

    def test_commit_refuses_a_forged_a_foreign_or_another_nests_token(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        other = legacy_nest(client, db_session, admin)
        token = client.post(stored_read(nest.id), json={}, headers=headers_for(admin)).json()["ai_read_token"]
        payload, signature = token.split(".")
        forged = ai_service._b64(json.dumps({**json.loads(ai_service._unb64(payload)), "user_id": 999}).encode())

        def commit(target, tok, headers=None):
            body = {"nests": [{"laser_nest_id": target.id, "document_id": target.document_id, "ai_read_token": tok}]}
            return client.post(COMMIT, json=body, headers=headers or headers_for(admin))

        assert commit(nest, f"{forged}.{signature}").status_code == 400
        assert commit(other, token).status_code == 409  # read of a different nest / PDF
        colleague = make_user(db_session)
        assert commit(nest, token, headers_for(colleague)).status_code == 400  # bound to the reader
        assert _counts(db_session)[:2] == (0, 0)

    def test_a_nest_with_parts_rows_is_409(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        token = client.post(stored_read(nest.id), json={}, headers=headers_for(admin)).json()["ai_read_token"]
        body = {"nests": [{"laser_nest_id": nest.id, "document_id": nest.document_id, "ai_read_token": token}]}
        assert client.post(COMMIT, json=body, headers=headers_for(admin)).status_code == 200
        assert client.post(stored_read(nest.id), json={}, headers=headers_for(admin)).status_code == 409


# --------------------------------------------------------------------------- #
# Gates: egress, text layer, credentials, visibility
# --------------------------------------------------------------------------- #
class TestGates:
    def test_egress_off_makes_no_call_and_says_so(self, client, db_session, llm, monkeypatch):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        monkeypatch.setattr(llm_client, "_ai_egress_allowed", lambda company_id=None: False)
        resp = client.post(stored_read(nest.id), json={}, headers=headers_for(admin))
        assert resp.status_code == 403 and resp.json()["detail"] == ai_service.AI_EGRESS_OFF_DETAIL
        files = {"file": ("nests.zip", io.BytesIO(_zip(**{"99001.pdf": scanned_pdf()})), "application/zip")}
        resp = client.post(PACKAGE_READ, data={"source_file": "99001.pdf"}, files=files, headers=headers_for(admin))
        assert resp.status_code == 403 and resp.json()["detail"] == ai_service.AI_EGRESS_OFF_DETAIL
        assert llm.calls == []

    def test_a_text_pdf_never_calls_the_ai(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin, pdf=nest_pdf())
        resp = client.post(stored_read(nest.id), json={}, headers=headers_for(admin))
        assert resp.status_code == 409 and resp.json()["detail"] == ai_service.TEXT_LAYER_DETAIL
        files = {"file": ("nests.zip", io.BytesIO(_zip(**{"99001.pdf": nest_pdf()})), "application/zip")}
        resp = client.post(PACKAGE_READ, data={"source_file": "99001.pdf"}, files=files, headers=headers_for(admin))
        assert resp.status_code == 409 and resp.json()["detail"] == ai_service.TEXT_LAYER_DETAIL
        assert llm.calls == []

    def test_a_text_layer_with_no_parseable_table_is_never_sent(self, client, db_session, llm):
        """The server holds the UI's rule (``canOfferAiRead`` needs ``!text_found``): a PDF whose text
        reads but whose table the 6a reader misses is refused too, on both routes and at the seam."""
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin, pdf=text_pdf_without_table())
        resp = client.post(stored_read(nest.id), json={}, headers=headers_for(admin))
        assert resp.status_code == 409 and resp.json()["detail"] == ai_service.TEXT_LAYER_NO_TABLE_DETAIL
        files = {"file": ("nests.zip", io.BytesIO(_zip(**{"99001.pdf": text_pdf_without_table()})), "application/zip")}
        resp = client.post(PACKAGE_READ, data={"source_file": "99001.pdf"}, files=files, headers=headers_for(admin))
        assert resp.status_code == 409 and resp.json()["detail"] == ai_service.TEXT_LAYER_NO_TABLE_DETAIL
        with pytest.raises(HTTPException) as caught:
            ai_service.read_parts_table_with_ai(text_pdf_without_table(), company_id=COMPANY_A)
        assert caught.value.status_code == 409 and caught.value.detail == ai_service.TEXT_LAYER_NO_TABLE_DETAIL
        assert llm.calls == []

    def test_an_api_token_a_kiosk_badge_and_a_badge_only_sign_in_are_refused(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        token = api_token_headers(client, admin)
        resp = client.post(stored_read(nest.id), json={}, headers=token)
        assert resp.status_code == 403 and resp.json()["detail"] == API_TOKEN_NEST_PART_AI_READ
        kiosk = create_access_token(subject=admin.id, company_id=COMPANY_A, scope="kiosk")
        resp = client.post(
            stored_read(nest.id), json={}, headers={"Authorization": f"Bearer {kiosk}", "X-Requested-With": "x"}
        )
        assert resp.status_code == 403
        badge_only = create_access_token(subject=admin.id, company_id=COMPANY_A, auth_methods=["badge"])
        resp = client.post(
            stored_read(nest.id),
            json={},
            headers={"Authorization": f"Bearer {badge_only}", "X-Requested-With": "XMLHttpRequest"},
        )
        assert resp.status_code == 403 and resp.json()["detail"] == BADGE_ONLY_DETAIL
        assert llm.calls == []

    def test_the_badge_refusal_holds_past_the_path_fence(self):
        from app.api.endpoints import laser_nests as endpoint

        with pytest.raises(HTTPException) as caught:
            endpoint.refuse_non_person_nest_part_ai_read(SimpleNamespace(_api_token_id=None, _token_scope="kiosk"))
        assert caught.value.status_code == 403

    def test_an_operator_is_refused(self, client, db_session, llm):
        operator = make_user(db_session, role=UserRole.OPERATOR)
        assert client.post(stored_read(1), json={}, headers=headers_for(operator)).status_code == 403

    def test_another_tenants_nest_and_a_hidden_pdf_are_404(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        other_admin = make_user(db_session, company_id=COMPANY_B)
        assert client.post(stored_read(nest.id), json={}, headers=headers_for(other_admin)).status_code == 404
        nest.document.access_level = "export_controlled"
        db_session.commit()
        assert client.post(stored_read(nest.id), json={}, headers=headers_for(admin)).status_code == 404
        assert llm.calls == []

    def test_a_bad_reply_is_502_and_never_trusted(self, client, db_session, monkeypatch):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        bad = FakeLLM(raw={"table_legible": True, "rows": [{"label_no": 1, "reference": "X", "sheet": -4}]})
        monkeypatch.setattr(llm_client, "run_llm_task", bad)
        resp = client.post(stored_read(nest.id), json={}, headers=headers_for(admin))
        assert resp.status_code == 502 and resp.json()["detail"] == ai_service.AI_BAD_REPLY_DETAIL

    def test_an_api_failure_is_502(self, client, db_session, monkeypatch):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        monkeypatch.setattr(llm_client, "run_llm_task", FakeLLM(raises=RuntimeError("boom")))
        assert client.post(stored_read(nest.id), json={}, headers=headers_for(admin)).status_code == 502

    def test_an_illegible_table_returns_no_token(self, client, db_session, monkeypatch):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        monkeypatch.setattr(llm_client, "run_llm_task", FakeLLM({"table_legible": False, "rows": []}))
        resp = client.post(stored_read(nest.id), json={}, headers=headers_for(admin))
        assert resp.status_code == 200 and resp.json()["ai_read_token"] is None
        assert ai_service.AI_NO_TABLE_WARNING in resp.json()["parts_table"]["warnings"]

    def test_neither_route_is_an_mcp_tool(self):
        assert LASER_NEST_PART_AI_READ_OPERATIONS == {
            ("POST", "/api/v1/laser-nests/parts/ai-read"),
            ("POST", "/api/v1/laser-nests/{laser_nest_id}/parts/ai-read"),
        }
        assert LASER_NEST_PART_AI_READ_OPERATIONS <= set(EXCLUDED_OPERATIONS)


# --------------------------------------------------------------------------- #
# Import review: read a package row, then import with the token
# --------------------------------------------------------------------------- #
class TestImportReview:
    def _package(self) -> bytes:
        return _zip(**{"99001.pdf": scanned_pdf()})

    def _read(self, client, admin, package: bytes):
        files = {"file": ("nests.zip", io.BytesIO(package), "application/zip")}
        return client.post(PACKAGE_READ, data={"source_file": "99001.pdf"}, files=files, headers=headers_for(admin))

    def _import(self, client, headers, parent_id, package: bytes, row_body: dict):
        return client.post(
            f"/api/v1/work-orders/{parent_id}/laser-nest-packages/import",
            headers=headers,
            data={"rows": json.dumps([row_body]), "release": "true"},
            files={"file": ("nests.zip", io.BytesIO(package), "application/zip")},
        )

    def test_read_then_import_stores_proposals_with_match_source_ai(self, client, db_session, llm):
        admin = make_user(db_session)
        unit = Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        package = self._package()
        read = self._read(client, admin, package)
        assert read.status_code == 200, read.text
        assert read.json()["source_file"] == "99001.pdf" and _rows(read.json())[1]["status"] == "proposed"
        assert _counts(db_session)[:2] == (0, 0)  # the read wrote nothing
        body = {**row(parts=[]), "ai_read_token": read.json()["ai_read_token"]}
        resp = self._import(client, headers_for(admin), parent.id, package, body)
        assert resp.status_code == 200, resp.text
        stored = db_session.query(LaserNestPart).order_by(LaserNestPart.row_index).all()
        assert [(r.status, r.match_source) for r in stored] == [
            ("proposed", "ai"),
            ("unmatched", "ai"),
            ("unmatched", "ai"),
        ]
        assert stored[0].part_id == unit.part_for("7").id
        audit = db_session.query(AuditLog).filter(AuditLog.resource_type == "laser_nest_parts").one()
        assert audit.extra_data["source"] == "ai" and audit.extra_data["import_source"] == "pdf_import"

    def test_an_ai_row_cannot_be_confirmed_at_import(self, client, db_session, llm):
        admin = make_user(db_session)
        unit = Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        package = self._package()
        token = self._read(client, admin, package).json()["ai_read_token"]
        body = {
            **row(parts=[{"row_index": 1, "part_id": unit.part_for("7").id, "confirm": True}]),
            "ai_read_token": token,
        }
        resp = self._import(client, headers_for(admin), parent.id, package, body)
        assert resp.status_code == 400 and resp.json()["detail"] == ai_service.AI_ROWS_PROPOSED_ONLY_DETAIL
        assert _counts(db_session)[0] == 0

    def test_a_token_from_another_package_is_409(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        token = self._read(client, admin, self._package()).json()["ai_read_token"]
        other = _zip(**{"99001.pdf": scanned_pdf(), "readme.txt": b"different bytes"})
        resp = self._import(client, headers_for(admin), parent.id, other, {**row(parts=[]), "ai_read_token": token})
        assert resp.status_code == 409 and resp.json()["detail"] == ai_service.TOKEN_MISMATCH_DETAIL

    def test_an_api_token_import_carrying_an_ai_read_is_403(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        package = self._package()
        token = self._read(client, admin, package).json()["ai_read_token"]
        resp = self._import(
            client, api_token_headers(client, admin), parent.id, package, {**row(parts=[]), "ai_read_token": token}
        )
        assert resp.status_code == 403 and resp.json()["detail"] == API_TOKEN_NEST_PART_AI_READ

    def test_an_ai_row_whose_nest_has_no_stored_pdf_is_400_not_silently_dropped(
        self, client, db_session, llm, monkeypatch
    ):
        admin = make_user(db_session)
        Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        package = self._package()
        token = self._read(client, admin, package).json()["ai_read_token"]
        real_build = work_orders_endpoint._build_confirmed_pdf_nests

        def build_without_pdf(package_dir, rows):
            return [dataclasses.replace(nest, pdf_source_path=None) for nest in real_build(package_dir, rows)]

        monkeypatch.setattr(work_orders_endpoint, "_build_confirmed_pdf_nests", build_without_pdf)
        resp = self._import(client, headers_for(admin), parent.id, package, {**row(parts=[]), "ai_read_token": token})
        assert resp.status_code == 400, resp.text
        assert resp.json()["detail"] == work_orders_endpoint.AI_READ_NO_PDF_DETAIL.format(label="99001")
        assert _counts(db_session)[:2] == (0, 0)

    def test_a_row_not_in_the_package_is_400(self, client, db_session, llm):
        admin = make_user(db_session)
        files = {"file": ("nests.zip", io.BytesIO(self._package()), "application/zip")}
        resp = client.post(PACKAGE_READ, data={"source_file": "../99002.pdf"}, files=files, headers=headers_for(admin))
        assert resp.status_code == 400
        assert llm.calls == []


# --------------------------------------------------------------------------- #
# Pure pieces
# --------------------------------------------------------------------------- #
class TestPure:
    def test_find_numbers_come_from_the_server_rules_not_the_model(self):
        table = ai_service.AiPartsTable.model_validate(ai_table())
        parse = ai_service.parse_from_ai_table(table)
        assert [r.find_number for r in parse.rows] == ["7", "30", "1"]
        assert "maybe_truncated" in parse.rows[2].flags and not parse.rows[2].proposable
        assert parse.rows[0].qty_per_run == 2 and parse.text_found is False

    def test_the_token_round_trips_and_expires(self):
        reply = ai_service.AiTableReply(
            table=ai_service.AiPartsTable.model_validate(ai_table()), model="m", prompt_version="1.0.0"
        )
        binding = ai_service.backfill_binding(laser_nest_id=1, document_id=2, document_sha256="ab")
        token = ai_service.sign_ai_read(reply, binding=binding, company_id=1, user_id=5, now=1000.0)
        verified = ai_service.verify_ai_read(token, company_id=1, user_id=5, binding=binding, now=1001.0)
        assert verified.table == reply.table and verified.prompt_version == "1.0.0"
        with pytest.raises(HTTPException) as expired:
            ai_service.verify_ai_read(token, company_id=1, user_id=5, binding=binding, now=1000.0 + 3 * 3600)
        assert expired.value.status_code == 409
        with pytest.raises(HTTPException) as other_company:
            ai_service.verify_ai_read(token, company_id=2, user_id=5, binding=binding, now=1001.0)
        assert other_company.value.status_code == 400

    def test_too_many_rows_is_an_unusable_reply(self):
        rows = [
            {"label_no": n, "reference": f"ZZ ITEM {n}", "sheet": 1, "total": 1, "missing": 0}
            for n in range(1, ai_service.AI_MAX_ROWS + 2)
        ]
        with pytest.raises(Exception):
            ai_service.AiPartsTable.model_validate(ai_table(rows))

    def test_the_prompt_is_registered_and_routed_to_sonnet(self):
        from app.services.llm_model_router import LLMModelTier, LLMTaskContext, select_anthropic_model

        assert PROMPT_REGISTRY["laser_nest_parts_ai_read"].version == "1.0.0"
        decision = select_anthropic_model(
            LLMTaskContext(task="laser_nest_parts_ai_read", input_chars=0, has_pdf_document=True)
        )
        assert decision.tier == LLMModelTier.DEFAULT
