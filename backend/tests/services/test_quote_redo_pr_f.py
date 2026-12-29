"""Refusal, grounding, abstention, HMAC-apply, and model-routing evaluation harness
for Quoting Redo PR F (Bounded AI PDF & Blueprint Extractor).

Zero external network calls — all Anthropic invocations are mocked via monkeypatch.
"""

from __future__ import annotations

import io
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy.orm import Session

from app.models.customer import Customer
from app.models.governance import CustomerContract, DataClassification
from app.models.user import UserRole
from app.services import fabrication_quote_ai_extractor as extractor
from app.services import llm_client
from app.services.llm_model_router import LLMTaskContext, select_anthropic_model
from tests.api.kiosk_test_helpers import make_user, user_headers


def _make_pdf_bytes(page_texts: list[str]) -> bytes:
    """Create a real multi-page PDF with readable Helvetica text stream on each page."""
    writer = PdfWriter()
    for text in page_texts:
        page = writer.add_blank_page(width=612, height=792)
        font_dict = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font_dict)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        lines = safe.splitlines() or [""]
        commands = ["BT", "/F1 10 Tf", "50 740 Td"]
        for idx, line in enumerate(lines):
            if idx > 0:
                commands.append("0 -14 Td")
            commands.append(f"({line}) Tj")
        commands.append("ET")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(commands).encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _mock_llm_result(tool_payload: dict, *, model: str = "claude-sonnet-4-6", tier: str = "default"):
    block = SimpleNamespace(
        type="tool_use",
        name="record_drawing_quote_extraction",
        input=tool_payload,
    )
    return llm_client.LLMTaskResult(
        text="",
        model=model,
        tier=tier,
        model_selection_reason="test mock",
        prompt_version="1.0.0",
        input_tokens=1500,
        output_tokens=420,
        cache_creation_tokens=1200,
        cache_read_tokens=0,
        estimated_cost_usd=Decimal("0.015300"),
        latency_ms=850,
        raw_response=SimpleNamespace(content=[block]),
    )


# ---------------------------------------------------------------------------
# Pure unit tests: model routing, page slicing, grounding, abstention, HMAC
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_model_router_defaults_to_sonnet_and_escalates_to_opus():
    default_dec = select_anthropic_model(
        LLMTaskContext(task="fabrication_quote_drawing_extract", input_chars=0, has_pdf_document=True)
    )
    assert default_dec.model == "claude-sonnet-4-6"
    assert default_dec.tier.value == "default"

    opus_dec = select_anthropic_model(
        LLMTaskContext(
            task="fabrication_quote_drawing_extract",
            input_chars=0,
            has_pdf_document=True,
            metadata={"escalate_reasoning": True},
        )
    )
    assert opus_dec.model == "claude-opus-4-8"
    assert opus_dec.tier.value == "reasoning"


@pytest.mark.unit
def test_slice_pdf_analyzes_full_multi_page_packet_by_default_and_honors_explicit_cap():
    pdf = _make_pdf_bytes([f"Drawing Sheet {i} BRKT-100 6061-T6 0.125 IN" for i in range(1, 9)])
    assert extractor.AI_MAX_PAGES == 100

    # Default analyses all 8 pages with zero truncation
    full = extractor.slice_pdf_pages(pdf)
    assert full.total_pages == 8
    assert full.pages_analyzed == 8
    assert full.truncated_pages is False
    assert len(full.page_texts) == 8
    assert "Drawing Sheet 8" in full.page_texts[8]

    # Explicit smaller cap still slices deterministically when requested
    bounded = extractor.slice_pdf_pages(pdf, max_pages=5)
    assert bounded.total_pages == 8
    assert bounded.pages_analyzed == 5
    assert bounded.truncated_pages is True
    assert len(bounded.page_texts) == 5
    assert "Drawing Sheet 1" in bounded.page_texts[1]


@pytest.mark.unit
def test_grounding_abstains_ungrounded_low_confidence_and_cad_conflicts():
    raw = extractor.RawDrawingExtraction.model_validate(
        {
            "drawing_legible": True,
            "title_block": {
                "part_number": {
                    "value": "BRKT-900",
                    "confidence": 0.95,
                    "source_page": 1,
                    "verbatim_evidence": "PART NO: BRKT-900 REV B",
                },
                "part_name": {
                    "value": "Hallucinated Flange",
                    "confidence": 0.92,
                    "source_page": 1,
                    "verbatim_evidence": "COMPLETELY INVENTED TEXT NOT IN PDF",
                },
                "quantity": {
                    "value": 25,
                    "confidence": 0.62,
                    "source_page": 1,
                    "verbatim_evidence": "QTY 25",
                },
            },
            "material": {
                "material_family": "aluminum",
                "alloy": "6061-T6",
                "thickness_mm": 3.175,
                "thickness_raw": "0.125 IN",
                "confidence": 0.94,
                "source_page": 1,
                "verbatim_evidence": "MATL: 6061-T6 ALUM 0.125 IN",
            },
            "compliance_cues": [
                {"code": "itar_ear_cui", "source_page": 1, "verbatim_evidence": "ITAR CONTROLLED STAMP"}
            ],
        }
    )
    page_texts = {1: "TITLE BLOCK PART NO: BRKT-900 REV B MOUNTING BRACKET MATL: 6061-T6 ALUM 0.125 IN QTY 25"}
    grounded = extractor.ground_and_abstain_extraction(
        raw,
        page_texts=page_texts,
        pages_analyzed=1,
        cad_thicknesses_mm=[1.600],  # >10% mismatch vs 3.175 mm
        confidence_threshold=0.80,
    )

    # Grounded part number passes as proposed
    assert grounded["title_block"]["part_number"]["status"] == "proposed"
    # Hallucinated evidence is forced to abstained
    assert grounded["title_block"]["part_name"]["status"] == "abstained"
    assert "ungrounded_against_pdf_text" in grounded["title_block"]["part_name"]["abstention_reason"]
    # Below threshold quantity is forced to abstained
    assert grounded["title_block"]["quantity"]["status"] == "abstained"
    assert "low_confidence" in grounded["title_block"]["quantity"]["abstention_reason"]
    # CAD thickness conflict flags abstained + records conflict
    assert grounded["material"]["thickness_status"] == "abstained"
    assert len(grounded["cad_conflicts"]) == 1
    assert grounded["cad_conflicts"][0]["cad_value_mm"] == 1.6
    # Visual ITAR catch raises hard-stop warning
    assert grounded["visual_export_control_detected"] is True
    assert any("HARD STOP" in w for w in grounded["warnings"])


@pytest.mark.unit
def test_hmac_token_rejects_tamper_expiry_and_sha_mismatch():
    sha = "a" * 64
    token = extractor.sign_drawing_extract(
        company_id=1,
        user_id=7,
        quote_id=10,
        file_id=20,
        file_sha256=sha,
        model="claude-sonnet-4-6",
        prompt_version="1.0.0",
        grounded={"drawing_legible": True},
        now=1_000_000,
    )
    ok = extractor.verify_drawing_extract(
        token, company_id=1, user_id=7, quote_id=10, file_id=20, file_sha256=sha, now=1_000_100
    )
    assert ok.model == "claude-sonnet-4-6"

    # Tampered signature -> 400
    with pytest.raises(Exception) as tamper_exc:
        extractor.verify_drawing_extract(
            token[:-4] + "0000", company_id=1, user_id=7, quote_id=10, file_id=20, file_sha256=sha, now=1_000_100
        )
    assert tamper_exc.value.status_code == 400

    # Expired -> 409
    with pytest.raises(Exception) as exp_exc:
        extractor.verify_drawing_extract(
            token, company_id=1, user_id=7, quote_id=10, file_id=20, file_sha256=sha, now=1_000_000 + 99_999
        )
    assert exp_exc.value.status_code == 409

    # Different PDF SHA -> 409
    with pytest.raises(Exception) as sha_exc:
        extractor.verify_drawing_extract(
            token, company_id=1, user_id=7, quote_id=10, file_id=20, file_sha256="b" * 64, now=1_000_100
        )
    assert sha_exc.value.status_code == 409


# ---------------------------------------------------------------------------
# End-to-end API refusal gates & grounded apply harness
# ---------------------------------------------------------------------------


@pytest.mark.api
@pytest.mark.requires_db
def test_quadruple_export_control_refusal_gates_block_zero_egress(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    user = make_user(db_session, role=UserRole.ADMIN, first_name="Sec", last_name="Guard")
    headers = user_headers(user)
    llm_calls: list[dict] = []

    def _forbid_llm(*args, **kwargs):
        llm_calls.append({"args": args, "kwargs": kwargs})
        raise AssertionError("LLM must never be called when an export-control gate refuses")

    monkeypatch.setattr(llm_client, "run_llm_task", _forbid_llm)

    clean_pdf = _make_pdf_bytes(["PART NO: COM-100 BRACKET 6061-T6 0.063 IN ANODIZE CLEAR"])
    itar_pdf = _make_pdf_bytes(["PART NO: DEF-500 NOTICE: ITAR CONTROLLED 22 CFR 120 DISTRIBUTION STATEMENT D"])

    # Create quote + upload clean PDF
    q = client.post("/api/v1/fabrication-quotes", json={"title": "Commercial Bracket"}, headers=headers).json()
    q = client.post(
        f"/api/v1/fabrication-quotes/{q['id']}/files",
        data={"expected_revision": str(q["revision"])},
        files={"file": ("com-100.pdf", clean_pdf, "application/pdf")},
        headers=headers,
    ).json()
    fid = q["files"][0]["id"]

    # Gate 1: Company AI egress disabled -> 403
    monkeypatch.setattr(llm_client, "ai_egress_allowed", lambda cid: False)
    r1 = client.post(
        f"/api/v1/fabrication-quotes/{q['id']}/files/{fid}/ai-extract",
        json={"confirm_non_export_controlled": True},
        headers=headers,
    )
    assert r1.status_code == 403
    assert "egress is disabled" in r1.json()["detail"].lower()

    # Enable egress for Gates 2, 3, 4
    monkeypatch.setattr(llm_client, "ai_egress_allowed", lambda cid: True)

    # Gate 4: Unassigned customer without confirm_non_export_controlled=True -> 422
    r4 = client.post(
        f"/api/v1/fabrication-quotes/{q['id']}/files/{fid}/ai-extract",
        json={"confirm_non_export_controlled": False},
        headers=headers,
    )
    assert r4.status_code == 422

    # Gate 2: Quote linked to ITAR controlled customer -> 403
    itar_cust = Customer(company_id=user.company_id, name="Apex Defense Systems", code="APEXDEF")
    db_session.add(itar_cust)
    db_session.flush()
    db_session.add(
        CustomerContract(
            company_id=user.company_id,
            customer_id=itar_cust.id,
            contract_number="ITAR-2026-01",
            contract_name="Apex ITAR Defense Program",
            itar_controlled=True,
            default_data_classification=DataClassification.ITAR_EXPORT_CONTROLLED,
        )
    )
    db_session.commit()

    q_itar = client.post(
        "/api/v1/fabrication-quotes",
        json={"title": "Defense Housing", "customer_id": itar_cust.id},
        headers=headers,
    ).json()
    q_itar = client.post(
        f"/api/v1/fabrication-quotes/{q_itar['id']}/files",
        data={"expected_revision": str(q_itar["revision"])},
        files={"file": ("housing.pdf", clean_pdf, "application/pdf")},
        headers=headers,
    ).json()
    r2 = client.post(
        f"/api/v1/fabrication-quotes/{q_itar['id']}/files/{q_itar['files'][0]['id']}/ai-extract",
        json={"confirm_non_export_controlled": True},
        headers=headers,
    )
    assert r2.status_code == 403
    assert "controlled" in r2.json()["detail"].lower()

    # Gate 3: PDF containing ITAR text cue on an otherwise commercial quote -> 403
    q_cue = client.post("/api/v1/fabrication-quotes", json={"title": "Mystery Drawing"}, headers=headers).json()
    q_cue = client.post(
        f"/api/v1/fabrication-quotes/{q_cue['id']}/files",
        data={"expected_revision": str(q_cue["revision"])},
        files={"file": ("mystery.pdf", itar_pdf, "application/pdf")},
        headers=headers,
    ).json()
    r3 = client.post(
        f"/api/v1/fabrication-quotes/{q_cue['id']}/files/{q_cue['files'][0]['id']}/ai-extract",
        json={"confirm_non_export_controlled": True},
        headers=headers,
    )
    assert r3.status_code == 403
    assert "itar" in r3.json()["detail"].lower()
    assert llm_calls == []


@pytest.mark.api
@pytest.mark.requires_db
def test_ai_extract_and_apply_happy_path_with_grounding_and_egress_recheck(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    user = make_user(db_session, role=UserRole.ADMIN, first_name="Est", last_name="Vision")
    headers = user_headers(user)
    monkeypatch.setattr(llm_client, "ai_egress_allowed", lambda cid: True)

    cust = Customer(company_id=user.company_id, name="Commercial Robotics Inc", code="COMROB")
    db_session.add(cust)
    db_session.commit()

    pdf_text = (
        "PART NO: CR-4400 REV C CHASSIS BRACKET\n"
        "MATL: 5052-H32 ALUMINUM 0.063 IN\n"
        "FORMING: 4 BENDS 90 DEG R0.060\n"
        "WELD: TIG FILLET WELD 3MM X 80MM PER AWS D17.1\n"
        "HARDWARE: PEM CLS-632-2 QTY 4 PER PART\n"
        "FINISH: CLEAR CHEM FILM MIL-DTL-5541 CLASS 1A\n"
        "GD&T: TRUE POSITION 0.10MM DATUM A B"
    )
    pdf_bytes = _make_pdf_bytes([pdf_text])

    q = client.post(
        "/api/v1/fabrication-quotes",
        json={"title": "CR-4400 Chassis Bracket", "customer_id": cust.id},
        headers=headers,
    ).json()
    q = client.post(
        f"/api/v1/fabrication-quotes/{q['id']}/files",
        data={"expected_revision": str(q["revision"])},
        files={"file": ("CR-4400-RevC.pdf", pdf_bytes, "application/pdf")},
        headers=headers,
    ).json()
    qid = q["id"]
    fid = q["files"][0]["id"]
    rev = q["revision"]

    mock_payload = {
        "drawing_legible": True,
        "title_block": {
            "part_number": {
                "value": "CR-4400",
                "confidence": 0.98,
                "source_page": 1,
                "verbatim_evidence": "PART NO: CR-4400 REV C",
            },
            "part_name": {
                "value": "CHASSIS BRACKET",
                "confidence": 0.95,
                "source_page": 1,
                "verbatim_evidence": "CR-4400 REV C CHASSIS BRACKET",
            },
            "revision": {
                "value": "C",
                "confidence": 0.97,
                "source_page": 1,
                "verbatim_evidence": "REV C",
            },
        },
        "material": {
            "material_family": "aluminum",
            "alloy": "5052-H32",
            "thickness_mm": 1.6,
            "thickness_raw": "0.063 IN",
            "confidence": 0.95,
            "source_page": 1,
            "verbatim_evidence": "MATL: 5052-H32 ALUMINUM 0.063 IN",
        },
        "forming": {
            "bend_count": 4,
            "bend_notes": "4 BENDS 90 DEG R0.060",
            "confidence": 0.92,
            "source_page": 1,
            "verbatim_evidence": "FORMING: 4 BENDS 90 DEG R0.060",
        },
        "welds": [
            {
                "process": "TIG",
                "weld_size_mm": 3.0,
                "weld_length_mm": 80.0,
                "callout_text": "TIG FILLET WELD 3MM X 80MM PER AWS D17.1",
                "confidence": 0.91,
                "source_page": 1,
                "verbatim_evidence": "TIG FILLET WELD 3MM X 80MM PER AWS D17.1",
            }
        ],
        "hardware": [
            {
                "manufacturer": "PEM",
                "mpn": "CLS-632-2",
                "description": "Self-clinching nut 6-32",
                "quantity_per_part": 4,
                "confidence": 0.93,
                "source_page": 1,
                "verbatim_evidence": "PEM CLS-632-2 QTY 4 PER PART",
            }
        ],
        "outside_processes": [
            {
                "process_name": "Clear Chem Film",
                "spec": "MIL-DTL-5541 CLASS 1A",
                "nadcap_implied": True,
                "confidence": 0.94,
                "source_page": 1,
                "verbatim_evidence": "CLEAR CHEM FILM MIL-DTL-5541 CLASS 1A",
            }
        ],
        "gdt_and_tolerances": [
            {
                "callout_text": "TRUE POSITION 0.10MM DATUM A B",
                "tightest_tolerance_mm": 0.1,
                "confidence": 0.90,
                "source_page": 1,
                "verbatim_evidence": "TRUE POSITION 0.10MM DATUM A B",
            }
        ],
        "compliance_cues": [],
    }
    monkeypatch.setattr(llm_client, "run_llm_task", lambda *a, **kw: _mock_llm_result(mock_payload))

    # 1. Extract (read-only)
    ext_resp = client.post(
        f"/api/v1/fabrication-quotes/{qid}/files/{fid}/ai-extract",
        json={"max_pages": 5},
        headers=headers,
    )
    assert ext_resp.status_code == 200, ext_resp.text
    ext = ext_resp.json()
    assert ext["model"] == "claude-sonnet-4-6"
    assert ext["pages_analyzed"] == 1
    assert ext["extraction"]["abstained_fields"] == []
    assert ext["extract_token"]

    # 2. Owner ruling 3: turning AI egress off blocks Apply even with valid token
    monkeypatch.setattr(llm_client, "ai_egress_allowed", lambda cid: False)
    blocked_apply = client.post(
        f"/api/v1/fabrication-quotes/{qid}/files/{fid}/ai-extract/apply",
        json={"expected_revision": rev, "extract_token": ext["extract_token"]},
        headers=headers,
    )
    assert blocked_apply.status_code == 403

    # 3. Re-enable egress & Apply all grounded sections
    monkeypatch.setattr(llm_client, "ai_egress_allowed", lambda cid: True)
    app_resp = client.post(
        f"/api/v1/fabrication-quotes/{qid}/files/{fid}/ai-extract/apply",
        json={"expected_revision": rev, "extract_token": ext["extract_token"]},
        headers=headers,
    )
    assert app_resp.status_code == 200, app_resp.text
    applied = app_resp.json()
    summary = applied["applied_summary"]
    plan = applied["quote"]["plan"]

    assert summary["parts_added"] == 1
    assert summary["operations_added"] == 2  # Brake + TIG Weld
    assert summary["hardware_added"] == 1  # PEM CLS-632-2
    assert summary["assumptions_added"] == 3  # Material spec + Chem Film + GD&T
    assert applied["quote"]["calculation"]["can_approve"] is False

    # Every applied operation & hardware has reviewed=False and ai_extracted provenance pinned to file SHA
    for op in plan["operations"]:
        assert op["evidence"]["reviewed"] is False
        assert op["evidence"]["provenance"]["origin"] == "ai_extracted"
        assert op["evidence"]["provenance"]["source_sha256"] == ext["file_sha256"]
        if op["recipe"]["kind"] == "brake":
            assert op["recipe"]["hits"] == 4
            assert op["recipe"]["feasibility_reviewed"] is False

    assert plan["hardware"][0]["mpn"] == "CLS-632-2"
    assert plan["hardware"][0]["evidence"]["reviewed"] is False

    # Revision history records action='ai_drawing_extract'
    revs = client.get(f"/api/v1/fabrication-quotes/{qid}/revisions", headers=headers).json()["items"]
    assert revs[0]["action"] == "ai_drawing_extract"


@pytest.mark.unit
def test_sanitize_raw_tool_input_handles_large_multipage_weldment_quirks_and_fails_closed_on_nondict():
    messy_payload = {
        "drawing_legible": True,
        "title_block": {
            "part_number": {
                "value": "AIDVFDC060-SPC-SKID",
                "confidence": 98,
                "source_page": "1",
                "verbatim_evidence": "AIDVFDC060-SPC-SKID",
            },
            "quantity": {"value": "1", "confidence": None, "source_page": 0, "verbatim_evidence": ""},
        },
        "material": {
            "material_family": "Mild Steel / A36",
            "alloy": "ASTM A36 Steel (" + "C8X11.5, HSS 2X2X.25, 7GA HRPO, 11GA CRPO, " * 8 + ")",
            "spec": "ASTM A36 / A500 Gr B / " + "AWS D1.1 " * 40,
            "thickness_mm": 0,
            "thickness_raw": "Multiple: " + "7GA/11GA/12GA/0.250 " * 20,
            "confidence": 0.94,
            "source_page": 1,
            "verbatim_evidence": "A" * 900,
        },
        "forming": {"bend_count": 12.0, "bend_notes": "N" * 700, "confidence": None, "source_page": 6},
        "welds": [
            {
                "process": "GMAW",
                "weld_size_mm": 6.35,
                "weld_length_mm": 0,
                "callout_text": f"1/4 fillet #{i}",
                "confidence": 0.9,
                "source_page": 2,
            }
            for i in range(65)
        ]
        + [{"process": "TIG", "callout_text": "   ", "confidence": 0.9, "source_page": 2}],
        "hardware": None,
        "outside_processes": [
            {
                "process_name": "Powder Coat",
                "nadcap_implied": None,
                "confidence": 0.95,
                "source_page": 1,
                "verbatim_evidence": "POWDER COAT",
            }
        ],
        "gdt_and_tolerances": [
            {
                "callout_text": "Overall skid envelope",
                "tightest_tolerance_mm": 75.0,
                "confidence": 0.85,
                "source_page": 3,
            }
        ],
        "compliance_cues": [
            {"code": "AWS D1.1", "source_page": 1, "verbatim_evidence": "WELD PER AWS D1.1"},
            {"code": "ITAR", "source_page": 1, "verbatim_evidence": ""},
        ],
    }

    sanitized = extractor.sanitize_raw_tool_input(messy_payload)
    parsed = extractor.RawDrawingExtraction.model_validate(sanitized)

    assert parsed.drawing_legible is True
    assert parsed.title_block.part_number is not None
    assert parsed.title_block.part_number.confidence == 0.98
    assert parsed.title_block.part_number.source_page == 1
    assert parsed.title_block.quantity is not None
    assert parsed.title_block.quantity.source_page is None
    assert parsed.material is not None
    assert parsed.material.material_family == "carbon_steel"
    assert parsed.material.thickness_mm is None
    assert len(parsed.material.alloy or "") == 250
    assert len(parsed.welds) == 65
    assert parsed.welds[0].process == "MIG"
    assert parsed.hardware == []
    assert parsed.outside_processes[0].nadcap_implied is False
    assert parsed.gdt_and_tolerances[0].tightest_tolerance_mm is None
    assert len(parsed.compliance_cues) == 1
    assert parsed.compliance_cues[0].code == "other"

    # Non-dict replies still fail closed on validation
    with pytest.raises(Exception):
        extractor.RawDrawingExtraction.model_validate(extractor.sanitize_raw_tool_input(None))
