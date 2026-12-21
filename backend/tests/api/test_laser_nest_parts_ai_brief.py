"""PR 6d brief, Tests section, row by row (the AI fallback for nest PDFs with no text layer).

Companion to ``test_laser_nest_parts_ai.py``: that file walks the happy paths and the token; this one
holds each line of the brief's Tests section to its own class so a regression names the rule it broke.

1. ``TestEgressOff``     -- run_llm_task mocked; egress off -> no call (asserted) + the clear 403 text,
                            read from the REAL ``Company.allow_ai_egress`` column, not a stubbed seam.
2. ``TestTextPdfAndCaps`` -- a text PDF never calls the AI; nor does an upload, a preview or a GET;
                            byte / page / unreadable caps refuse before the call.
   ``TestMatcherRules``  -- AI rows are proposed only, and the 6a matcher's rules still apply.
3. ``TestPromptVersion`` -- the prompt is registered, locked, changelogged and recorded per call
                            (``tests/test_prompt_drift_guard.py`` holds the rendered bytes).
4. ``TestCredentialsAndVisibility`` -- token 403, badge-only 403, cross-tenant 404, no-visibility 404,
                            on BOTH read routes.

Fictitious data only (unit ZZ-100-TEST-A, parts TU-1000-*, CNC 99001, initials xyz); every PDF is a
synthetic reportlab page and ``run_llm_task`` is always mocked -- no test reaches Anthropic.
"""

import io
import json
from pathlib import Path

import pytest
from fastapi import status
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from sqlalchemy.orm import Session

import app.services.llm_client as llm_client
from app.api.endpoints import work_orders as work_orders_endpoint
from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.company import Company
from app.models.laser_nest_part import LaserNestPart, LaserNestPartRecord
from app.models.user import UserRole
from app.models.work_order import WorkOrder
from app.services import laser_nest_parts_ai_service as ai_service
from app.services.laser_nest_parts_service import UNIT_NOT_FOUND_DETAIL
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
    make_laser_work_center,
    make_parent,
    make_user,
    nest_pdf,
    row,
)
from tests.api.test_laser_nest_parts_ai import (
    PACKAGE_READ,
    TRUNCATED_REFERENCE,
    FakeLLM,
    ai_table,
    legacy_nest,
    scanned_pdf,
    stored_read,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

COMMIT = "/api/v1/laser-nests/parts/backfill/commit"
BACKFILL_PREVIEW = "/api/v1/laser-nests/parts/backfill/preview"
UNMATCHED = "/api/v1/laser-nests/parts/unmatched"
PROMPTS_DIR = Path(ai_service.__file__).resolve().parent / "prompts"

# Captured at import, BEFORE conftest's autouse fixture stubs the seam to "allowed": the egress tests
# put the real company-column read back so the switch itself is what is under test.
_REAL_EGRESS_CHECK = llm_client._ai_egress_allowed


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))


@pytest.fixture
def llm(monkeypatch):
    fake = FakeLLM()
    monkeypatch.setattr(llm_client, "run_llm_task", fake)
    return fake


def scanned_pages(pages: int) -> bytes:
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=letter)
    for _ in range(pages):
        pdf.rect(100, 100, 200, 200)
        pdf.showPage()
    pdf.save()
    return buf.getvalue()


def package_read(client, headers, pdf: bytes = None, **form):
    files = {"file": ("nests.zip", io.BytesIO(_zip(**{"99001.pdf": pdf or scanned_pdf()})), "application/zip")}
    return client.post(PACKAGE_READ, data={"source_file": "99001.pdf", **form}, files=files, headers=headers)


def ai_calls(fake: FakeLLM) -> list:
    return [call for call in fake.calls if call[1].get("feature") == ai_service.AI_FEATURE]


def _rows(body: dict) -> dict:
    return {r["row_index"]: r for r in body["parts_table"]["rows"]}


def _written(db: Session) -> tuple:
    return (
        db.query(LaserNestPart).count(),
        db.query(LaserNestPartRecord).count(),
        db.query(AuditLog).filter(AuditLog.resource_type == "laser_nest_parts").count(),
    )


def _real_egress(monkeypatch, db: Session, company_id: int, allowed: bool) -> None:
    """Set the company's own switch and route the egress check through the real column read."""
    company = db.get(Company, company_id)
    company.allow_ai_egress = allowed
    db.commit()
    bind = db.get_bind()
    monkeypatch.setattr(llm_client, "_usage_session_factory", lambda: Session(bind=bind))
    monkeypatch.setattr(llm_client, "_ai_egress_allowed", _REAL_EGRESS_CHECK)


# --------------------------------------------------------------------------- #
# 1. Egress off -> no call + a clear refusal
# --------------------------------------------------------------------------- #
class TestEgressOff:
    def test_the_company_switch_off_refuses_both_reads_and_never_calls(self, client, db_session, llm, monkeypatch):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        _real_egress(monkeypatch, db_session, COMPANY_A, allowed=False)
        before = _written(db_session)

        stored = client.post(stored_read(nest.id), json={}, headers=headers_for(admin))
        package = package_read(client, headers_for(admin))

        for resp in (stored, package):
            assert resp.status_code == status.HTTP_403_FORBIDDEN, resp.text
            assert resp.json()["detail"] == ai_service.AI_EGRESS_OFF_DETAIL
        assert "AI reading is turned off" in ai_service.AI_EGRESS_OFF_DETAIL  # the UI shows it verbatim
        assert llm.calls == []
        assert _written(db_session) == before

    def test_the_same_switch_on_lets_the_read_through(self, client, db_session, llm, monkeypatch):
        """The control for the test above: the real column read, flipped on, reaches the model once."""
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        _real_egress(monkeypatch, db_session, COMPANY_A, allowed=True)
        resp = client.post(stored_read(nest.id), json={}, headers=headers_for(admin))
        assert resp.status_code == status.HTTP_200_OK, resp.text
        assert len(ai_calls(llm)) == 1

    def test_egress_is_checked_before_the_package_is_even_opened(self, client, db_session, llm, monkeypatch):
        """Gate order: an egress-off company gets the egress text even for a garbage upload or a TEXT
        PDF -- nothing is unpacked, read or parsed first."""
        admin = make_user(db_session)
        _real_egress(monkeypatch, db_session, COMPANY_A, allowed=False)
        opened = []
        monkeypatch.setattr(ai_service, "nest_pdf_from_package", lambda *a, **k: opened.append(1))
        for pdf in (nest_pdf(), b"%PDF-not really"):
            resp = package_read(client, headers_for(admin), pdf=pdf)
            assert resp.status_code == 403 and resp.json()["detail"] == ai_service.AI_EGRESS_OFF_DETAIL
        assert opened == [] and llm.calls == []

    def test_an_unknown_company_fails_closed(self, db_session, monkeypatch):
        monkeypatch.setattr(llm_client, "_ai_egress_allowed", _REAL_EGRESS_CHECK)
        bind = db_session.get_bind()
        monkeypatch.setattr(llm_client, "_usage_session_factory", lambda: Session(bind=bind))
        with pytest.raises(Exception) as caught:
            ai_service.assert_ai_egress_allowed(987654)
        assert getattr(caught.value, "status_code", None) == 403

    def test_egress_off_at_the_service_seam_never_reaches_the_reader(self, monkeypatch, llm):
        monkeypatch.setattr(llm_client, "_ai_egress_allowed", lambda company_id=None: False)
        read = []
        monkeypatch.setattr(ai_service, "text_layer_parse", lambda content: read.append(content))
        with pytest.raises(Exception) as caught:
            ai_service.read_parts_table_with_ai(scanned_pdf(), company_id=COMPANY_A)
        assert caught.value.status_code == 403 and caught.value.detail == ai_service.AI_EGRESS_OFF_DETAIL
        assert read == [] and llm.calls == []


# --------------------------------------------------------------------------- #
# 2a. A text PDF never calls the AI -- and neither does an upload, a preview or a GET
# --------------------------------------------------------------------------- #
class TestTextPdfAndCaps:
    def test_a_text_pdf_is_409_with_the_clear_text_on_both_routes(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin, pdf=nest_pdf())
        stored = client.post(stored_read(nest.id), json={}, headers=headers_for(admin))
        package = package_read(client, headers_for(admin), pdf=nest_pdf())
        for resp in (stored, package):
            assert resp.status_code == status.HTTP_409_CONFLICT, resp.text
            assert resp.json()["detail"] == ai_service.TEXT_LAYER_DETAIL
        assert llm.calls == []

    def test_a_text_pdf_is_refused_at_the_service_seam_too(self, llm):
        with pytest.raises(Exception) as caught:
            ai_service.read_parts_table_with_ai(nest_pdf(), company_id=COMPANY_A)
        assert caught.value.status_code == 409 and caught.value.detail == ai_service.TEXT_LAYER_DETAIL
        assert llm.calls == []

    def test_uploading_previewing_and_listing_a_scanned_nest_never_reads_with_ai(
        self, client, db_session, llm, monkeypatch
    ):
        """Explicit action only: the upload preview, the import, the backfill preview and the
        worklist GET all leave a scanned PDF alone."""
        admin = make_user(db_session)
        Unit(db_session)
        make_laser_work_center(db_session)
        parent = make_parent(db_session)
        monkeypatch.setattr(
            work_orders_endpoint,
            "extract_nest_fields_from_pdf",
            lambda *a, **k: {"cnc_number": "99001", "planned_runs": 3, "extraction_confidence": "high"},
        )
        monkeypatch.setattr(work_orders_endpoint, "match_sheet_parts", lambda *a, **k: None)
        package = _zip(**{"99001.pdf": scanned_pdf()})

        preview = client.post(
            f"/api/v1/work-orders/{parent.id}/laser-nest-packages/preview",
            headers=headers_for(admin),
            files={"file": ("nests.zip", io.BytesIO(package), "application/zip")},
        )
        assert preview.status_code == 200, preview.text
        imported = client.post(
            f"/api/v1/work-orders/{parent.id}/laser-nest-packages/import",
            headers=headers_for(admin),
            data={"rows": json.dumps([row(parts=[])]), "release": "true"},
            files={"file": ("nests.zip", io.BytesIO(package), "application/zip")},
        )
        assert imported.status_code == 200, imported.text
        backfill = client.post(BACKFILL_PREVIEW, json={}, headers=headers_for(admin))
        assert backfill.status_code == 200, backfill.text
        assert all(not nest["can_commit"] for nest in backfill.json()["nests"])
        assert client.get(UNMATCHED, headers=headers_for(admin)).status_code == 200
        assert ai_calls(llm) == []
        assert db_session.query(LaserNestPart).count() == 0

    def test_an_oversized_pdf_is_409_before_the_reader_or_the_model(self, client, db_session, llm, monkeypatch):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        monkeypatch.setattr(ai_service, "AI_MAX_PDF_BYTES", 64)
        read = []
        monkeypatch.setattr(ai_service, "text_layer_parse", lambda content: read.append(content))
        resp = client.post(stored_read(nest.id), json={}, headers=headers_for(admin))
        assert resp.status_code == 409 and "larger than" in resp.json()["detail"]
        assert read == [] and llm.calls == []

    def test_more_pages_than_the_cap_is_409_and_never_sent(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin, pdf=scanned_pages(ai_service.AI_MAX_PAGES + 1))
        resp = client.post(stored_read(nest.id), json={}, headers=headers_for(admin))
        assert resp.status_code == 409, resp.text
        assert resp.json()["detail"] == ai_service.TOO_MANY_PAGES_DETAIL.format(
            pages=ai_service.AI_MAX_PAGES + 1, cap=ai_service.AI_MAX_PAGES
        )
        assert llm.calls == []

    def test_a_pdf_at_the_page_cap_is_sent(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin, pdf=scanned_pages(ai_service.AI_MAX_PAGES))
        resp = client.post(stored_read(nest.id), json={}, headers=headers_for(admin))
        assert resp.status_code == 200, resp.text
        assert len(ai_calls(llm)) == 1

    def test_the_text_layer_runs_through_the_bounded_child_in_layout_mode(self, monkeypatch, llm):
        from app.services import pdf_text_reader

        seen = []
        real = pdf_text_reader.read_pdf_pages

        def spy(content, limits, *, layout=False):
            seen.append((limits.max_bytes, limits.max_pages, layout))
            return real(content, limits, layout=layout)

        monkeypatch.setattr(pdf_text_reader, "read_pdf_pages", spy)
        ai_service.read_parts_table_with_ai(scanned_pdf(), company_id=COMPANY_A)
        assert seen == [(ai_service.AI_MAX_PDF_BYTES, ai_service.AI_MAX_PAGES, True)]

    def test_a_pdf_the_reader_cannot_open_is_409_and_never_sent(self, monkeypatch, llm):
        from app.services import pdf_text_reader

        def boom(content, limits, *, layout=False):
            raise pdf_text_reader.PdfReadError("encrypted", reason="unreadable")

        monkeypatch.setattr(pdf_text_reader, "read_pdf_pages", boom)
        with pytest.raises(Exception) as caught:
            ai_service.read_parts_table_with_ai(scanned_pdf(), company_id=COMPANY_A)
        assert caught.value.status_code == 409 and caught.value.detail == ai_service.UNREADABLE_DETAIL
        assert llm.calls == []


# --------------------------------------------------------------------------- #
# 2b. AI rows are proposed only; the 6a matcher's rules still apply
# --------------------------------------------------------------------------- #
class TestMatcherRules:
    ROWS = [
        {"label_no": 1, "reference": "TEST-A_ITEM -7_ZZ BRACKET", "sheet": 6, "total": 12, "missing": 0},
        {"label_no": 2, "reference": "TEST-A_ITEM 30_ZZ GUSSET", "sheet": 3, "total": 6, "missing": 0},
        {"label_no": 3, "reference": TRUNCATED_REFERENCE, "sheet": 3, "total": 6, "missing": 0},
        {"label_no": 4, "reference": "TEST-A_ITEM 99_ZZ NOT ON THE BOM", "sheet": 1, "total": 2, "missing": 0},
        {"label_no": 5, "reference": "TEST-A_ITEM 27_ZZ SPLICED", "sheet": 1, "total": 2, "missing": 0},
        {"label_no": 6, "reference": "TEST-A_ITEM 12_ZZ PLATE END", "sheet": 1, "total": 2, "missing": 0},
    ]

    def _read(self, client, db_session, monkeypatch, rows=None, *, unit=None, **body):
        admin = make_user(db_session)
        unit = unit or Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        fake = FakeLLM(ai_table(rows if rows is not None else self.ROWS))
        monkeypatch.setattr(llm_client, "run_llm_task", fake)
        resp = client.post(stored_read(nest.id), json=body, headers=headers_for(admin))
        assert resp.status_code == 200, resp.text
        return admin, unit, nest, resp.json()

    def test_only_an_exact_unique_live_find_number_is_proposed(self, client, db_session, monkeypatch):
        _, unit, _, body = self._read(client, db_session, monkeypatch)
        rows = _rows(body)
        assert rows[1]["status"] == "proposed" and rows[1]["part_id"] == unit.part_for("7").id
        assert rows[6]["status"] == "proposed" and rows[6]["part_id"] == unit.part_for("12").id
        expected = {2: "ambiguous", 3: "maybe_truncated", 4: "not_on_bom", 5: "splice_pieces"}
        for index, reason in expected.items():
            assert rows[index]["status"] == "unmatched" and rows[index]["part_id"] is None, rows[index]
            assert rows[index]["reason"] == reason
        assert all(r["status"] in {"proposed", "unmatched"} for r in rows.values())  # never confirmed

    def test_a_soft_deleted_component_is_not_proposed(self, client, db_session, monkeypatch):
        unit = Unit(db_session)
        unit.part_for("7").soft_delete(None)
        db_session.commit()
        _, _, _, body = self._read(client, db_session, monkeypatch, self.ROWS[:1], unit=unit)
        only = _rows(body)[1]
        assert only["status"] == "unmatched" and only["part_id"] is None

    def test_the_model_cannot_pick_a_part_or_a_find_number(self, client, db_session, monkeypatch):
        """Extra keys in the tool reply (a part id, a find number, a status) are dropped: the find
        number is derived on the server from the transcribed Reference, and the part from the BOM."""
        unit = Unit(db_session)
        planted = [
            {
                **self.ROWS[1],  # find 30: a duplicate on the BOM
                "part_id": unit.part_for("30").id,
                "find_number": "7",
                "status": "confirmed",
                "match_source": "manual",
            }
        ]
        _, _, nest, body = self._read(client, db_session, monkeypatch, planted, unit=unit)
        only = _rows(body)[1]
        assert only["find_number"] == "30"
        assert only["status"] == "unmatched" and only["reason"] == "ambiguous" and only["part_id"] is None

    def test_the_committed_rows_are_proposed_or_unmatched_never_confirmed(self, client, db_session, monkeypatch):
        admin, unit, nest, body = self._read(client, db_session, monkeypatch)
        commit = {
            "nests": [
                {"laser_nest_id": nest.id, "document_id": nest.document_id, "ai_read_token": body["ai_read_token"]}
            ]
        }
        resp = client.post(COMMIT, json=commit, headers=headers_for(admin))
        assert resp.status_code == 200, resp.text
        stored = {
            r.row_index: r for r in db_session.query(LaserNestPart).filter(LaserNestPart.laser_nest_id == nest.id).all()
        }
        assert {r.match_source for r in stored.values()} == {"ai"}
        assert {r.status for r in stored.values()} == {"proposed", "unmatched"}
        assert all(r.confirmed_by is None for r in stored.values())
        assert {i for i, r in stored.items() if r.status == "proposed"} == {1, 6}
        assert stored[1].part_id == unit.part_for("7").id
        assert db_session.query(LaserNestPartRecord).count() == 0

    def test_another_companys_bom_is_never_matched(self, client, db_session, monkeypatch):
        """Company B has the same unit drawing and find numbers; company A's read matches nothing of B's."""
        foreign = Unit(db_session, company_id=COMPANY_B)
        _, local, _, body = self._read(client, db_session, monkeypatch, self.ROWS[:1])
        only = _rows(body)[1]
        assert only["part_id"] == local.part_for("7").id
        assert only["part_id"] != foreign.part_for("7").id


# --------------------------------------------------------------------------- #
# 3. Prompt drift guard + the prompt version recorded
# --------------------------------------------------------------------------- #
class TestPromptVersion:
    def test_the_prompt_is_registered_and_locked_at_the_same_version(self):
        prompt = PROMPT_REGISTRY[ai_service.AI_TASK]
        lock = json.loads((PROMPTS_DIR / "prompt_lock.json").read_text())
        history = lock["prompts"][ai_service.AI_TASK]
        assert history[-1]["version"] == prompt.version
        assert len(history[-1]["sha256"]) == 64

    def test_the_changelog_names_the_version(self):
        prompt = PROMPT_REGISTRY[ai_service.AI_TASK]
        changelog = (PROMPTS_DIR / "CHANGELOG.md").read_text()
        assert f"`{ai_service.AI_TASK}` {prompt.version}" in changelog

    def test_every_call_and_every_store_records_the_prompt_version(self, client, db_session, llm):
        version = PROMPT_REGISTRY[ai_service.AI_TASK].version
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        read = client.post(stored_read(nest.id), json={}, headers=headers_for(admin))
        assert read.status_code == 200, read.text
        assert read.json()["prompt_version"] == version
        ((_, kwargs),) = llm.calls
        assert kwargs["prompt_version"] == version and kwargs["feature"] == ai_service.AI_FEATURE
        assert kwargs["company_id"] == COMPANY_A  # telemetry lands on the caller's tenant

        token = read.json()["ai_read_token"]
        commit = {"nests": [{"laser_nest_id": nest.id, "document_id": nest.document_id, "ai_read_token": token}]}
        assert client.post(COMMIT, json=commit, headers=headers_for(admin)).status_code == 200
        audit = db_session.query(AuditLog).filter(AuditLog.resource_type == "laser_nest_parts").one()
        assert audit.extra_data["ai_prompt_version"] == version and audit.extra_data["source"] == "ai"

    def test_the_drift_guard_covers_this_prompt(self):
        from tests import test_prompt_drift_guard as guard

        assert ai_service.AI_TASK in guard.RENDER_CASES


# --------------------------------------------------------------------------- #
# 4. Credentials and visibility
# --------------------------------------------------------------------------- #
def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "X-Requested-With": "XMLHttpRequest"}


class TestCredentialsAndVisibility:
    def test_an_api_token_is_403_on_both_reads(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        token = api_token_headers(client, admin)
        for resp in (
            client.post(stored_read(nest.id), json={}, headers=token),
            package_read(client, token),
        ):
            assert resp.status_code == 403, resp.text
            assert resp.json()["detail"] == API_TOKEN_NEST_PART_AI_READ
        assert llm.calls == []

    def test_a_badge_only_sign_in_is_403_on_both_reads(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        badge = _bearer(create_access_token(subject=admin.id, company_id=COMPANY_A, auth_methods=["badge"]))
        for resp in (
            client.post(stored_read(nest.id), json={}, headers=badge),
            package_read(client, badge),
        ):
            assert resp.status_code == 403, resp.text
            assert resp.json()["detail"] == BADGE_ONLY_DETAIL
        assert llm.calls == []

    def test_a_kiosk_badge_token_is_403_on_both_reads(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        kiosk = _bearer(create_access_token(subject=admin.id, company_id=COMPANY_A, scope="kiosk"))
        assert client.post(stored_read(nest.id), json={}, headers=kiosk).status_code == 403
        assert package_read(client, kiosk).status_code == 403
        assert llm.calls == []

    @pytest.mark.parametrize("role", [UserRole.MANAGER, UserRole.SUPERVISOR])
    def test_managers_and_supervisors_may_read(self, client, db_session, llm, role):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        person = make_user(db_session, role=role)
        assert client.post(stored_read(nest.id), json={}, headers=headers_for(person)).status_code == 200

    @pytest.mark.parametrize("role", [UserRole.OPERATOR, UserRole.QUALITY, UserRole.VIEWER])
    def test_other_roles_are_refused_on_both_reads(self, client, db_session, llm, role):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        person = make_user(db_session, role=role)
        assert client.post(stored_read(nest.id), json={}, headers=headers_for(person)).status_code == 403
        assert package_read(client, headers_for(person)).status_code == 403
        assert llm.calls == []

    def test_another_tenants_nest_is_404_on_read_and_on_commit(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        token = client.post(stored_read(nest.id), json={}, headers=headers_for(admin)).json()["ai_read_token"]
        llm.calls.clear()
        outsider = make_user(db_session, company_id=COMPANY_B)
        read = client.post(stored_read(nest.id), json={}, headers=headers_for(outsider))
        assert read.status_code == 404, read.text
        commit = {"nests": [{"laser_nest_id": nest.id, "document_id": nest.document_id, "ai_read_token": token}]}
        resp = client.post(COMMIT, json=commit, headers=headers_for(outsider))
        assert resp.status_code == 404, resp.text
        assert llm.calls == []
        assert db_session.query(LaserNestPart).count() == 0

    def test_another_tenants_unit_is_404_on_both_reads(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        foreign = Unit(db_session, company_id=COMPANY_B)
        nest = legacy_nest(client, db_session, admin)
        stored = client.post(stored_read(nest.id), json={"unit_part_id": foreign.part.id}, headers=headers_for(admin))
        package = package_read(client, headers_for(admin), unit_part_id=str(foreign.part.id))
        for resp in (stored, package):
            assert resp.status_code == 404, resp.text
            assert resp.json()["detail"] == UNIT_NOT_FOUND_DETAIL
        assert llm.calls == []

    def test_a_pdf_the_caller_may_not_open_is_404(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        nest.document.access_level = "export_controlled"
        db_session.commit()
        assert client.post(stored_read(nest.id), json={}, headers=headers_for(admin)).status_code == 404
        assert llm.calls == []

    def test_a_deleted_nest_is_404(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        nest.soft_delete(admin.id)
        db_session.commit()
        assert client.post(stored_read(nest.id), json={}, headers=headers_for(admin)).status_code == 404
        assert llm.calls == []

    def test_a_nest_on_a_deleted_work_order_is_404(self, client, db_session, llm):
        admin = make_user(db_session)
        Unit(db_session)
        nest = legacy_nest(client, db_session, admin)
        work_order = db_session.get(WorkOrder, nest.operation.work_order_id)
        work_order.soft_delete(admin.id)
        db_session.commit()
        assert client.post(stored_read(nest.id), json={}, headers=headers_for(admin)).status_code == 404
        assert llm.calls == []

    def test_an_unknown_nest_is_404(self, client, db_session, llm):
        admin = make_user(db_session)
        assert client.post(stored_read(987654), json={}, headers=headers_for(admin)).status_code == 404
        assert llm.calls == []
