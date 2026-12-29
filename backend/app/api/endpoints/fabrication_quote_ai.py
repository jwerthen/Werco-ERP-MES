"""Bounded AI PDF & blueprint extraction endpoints for Fabrication Quoting (PR F).

Sibling router mounted under /api/v1/fabrication-quotes:
- POST /{quote_id}/files/{file_id}/ai-extract — explicit human-triggered read-only extraction
  behind the quadruple fail-closed export-control gate; returns grounded fields, abstentions,
  CAD conflicts, and an HMAC-signed extract_token.
- POST /{quote_id}/files/{file_id}/ai-extract/apply — verifies HMAC token + AI egress +
  expected_revision and applies selected grounded sections onto a draft QuotePlan with
  evidence.reviewed=False and immutable audit snapshot.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_company_id, get_current_user
from app.db.database import atomic_transaction, get_db
from app.fabrication_quote.ai_completer import complete_quote_plan_with_ai
from app.fabrication_quote.intake_triage import evaluate_intake_triage
from app.fabrication_quote.schemas import QuotePlan, StrictModel
from app.models.fabrication_quote import FabricationQuoteFile
from app.models.part import Part, PartType
from app.models.user import User
from app.services import fabrication_quote_ai_extractor as extractor
from app.services import fabrication_quote_catalog_service as catalog_service
from app.services import fabrication_quote_service as service
from app.services import llm_client
from app.services.audit_service import AuditWriteError

router = APIRouter()


class AiDrawingExtractRequest(StrictModel):
    max_pages: int = Field(default=extractor.AI_MAX_PAGES, ge=1, le=extractor.AI_MAX_PAGES)
    confidence_threshold: float = Field(default=extractor.DEFAULT_CONFIDENCE_THRESHOLD, ge=0.5, le=0.99)
    escalate_reasoning: bool = False
    confirm_non_export_controlled: bool = False


class ApplyAiDrawingExtractRequest(StrictModel):
    expected_revision: int = Field(ge=1)
    extract_token: str = Field(min_length=16, max_length=extractor.TOKEN_MAX_CHARS)
    sections: Optional[list[extractor.ApplySection]] = None
    target_part_id: Optional[str] = Field(default=None, max_length=120)
    auto_complete: bool = False
    accept_reviewed: bool = False


class AiCompleteQuoteRequest(StrictModel):
    expected_revision: int = Field(ge=1)
    fill_missing_inputs: bool = True
    accept_reviewed: bool = True
    as_of: Optional[date] = None


def _resolve_rate_book_with_fallback(db: Session, company_id: int, as_of: date) -> dict:
    try:
        return catalog_service.resolve_active_rate_book(db, company_id, as_of=as_of)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        return catalog_service.industry_guardrail_rate_book_template()


def _hardware_inventory_price_map(db: Session, company_id: int) -> dict[str, Decimal]:
    rows = (
        db.query(Part.part_number, Part.standard_cost, Part.material_cost)
        .filter(
            Part.company_id == company_id,
            Part.part_type.in_((PartType.HARDWARE, PartType.PURCHASED)),
            Part.is_deleted.is_(False),
            Part.is_active.is_(True),
        )
        .all()
    )
    out: dict[str, Decimal] = {}
    for row in rows:
        raw_cost = row.standard_cost if row.standard_cost and row.standard_cost > 0 else row.material_cost
        if raw_cost and raw_cost > 0 and row.part_number:
            out[str(row.part_number).strip().upper()] = Decimal(str(raw_cost))
    return out


def _read_user(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
) -> User:
    service.require_access(db, user, company_id)
    return user


def _write_user(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
) -> User:
    service.require_access(db, user, company_id, write=True)
    return user


def _get_pdf_file(db: Session, company_id: int, quote_id: int, file_id: int) -> FabricationQuoteFile:
    file_row = (
        db.query(FabricationQuoteFile)
        .filter(
            FabricationQuoteFile.company_id == company_id,
            FabricationQuoteFile.quote_id == quote_id,
            FabricationQuoteFile.id == file_id,
        )
        .first()
    )
    if file_row is None:
        raise HTTPException(404, "Source file not found")
    kind = str((file_row.analysis_json or {}).get("kind") or "").lower()
    if kind != "pdf" and not (file_row.file_name or "").lower().endswith(".pdf"):
        raise HTTPException(422, extractor.NOT_PDF_DETAIL)
    return file_row


def _collect_cad_thicknesses_mm(files: list[dict]) -> list[float]:
    result: list[float] = []
    for f in files:
        analysis = f.get("analysis") or {}
        if analysis.get("kind") != "step":
            continue
        for defn in (analysis.get("geometry") or {}).get("definitions") or []:
            if not isinstance(defn, dict) or defn.get("is_assembly"):
                continue
            flat = defn.get("flat_pattern") or {}
            if flat.get("status") == "candidate" and flat.get("thickness_mm") is not None:
                try:
                    val = float(flat["thickness_mm"])
                    if val > 0:
                        result.append(val)
                except (TypeError, ValueError):
                    continue
    return result


@router.post("/{quote_id}/files/{file_id}/ai-extract")
async def extract_quote_drawing_with_ai(
    quote_id: int,
    file_id: int,
    body: AiDrawingExtractRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_read_user),
    company_id: int = Depends(get_current_company_id),
):
    """Run bounded native-PDF AI blueprint extraction behind the quadruple export-control gate.

    Writes nothing to the quote. Returns grounded fields, abstained claims, CAD conflicts,
    usage/cost telemetry, and an HMAC-signed extract_token for explicit review-gated apply.
    """
    quote = service.get_quote(db, company_id, quote_id)
    file_row = _get_pdf_file(db, company_id, quote_id, file_id)
    files = service.files_for(db, quote)
    plan = QuotePlan.model_validate(quote.plan_json)

    # Slice & extract native text BEFORE the gate so Gate 3 can inspect raw PDF text directly.
    bounded = await run_in_threadpool(extractor.slice_pdf_pages, file_row.content, max_pages=body.max_pages)

    gate_report = extractor.assert_drawing_ai_allowed(
        db,
        company_id=company_id,
        quote=quote,
        file_row=file_row,
        files=files,
        plan=plan,
        page_texts=bounded.page_texts,
        confirm_non_export_controlled=body.confirm_non_export_controlled,
    )

    reply = await run_in_threadpool(
        extractor.request_ai_drawing_extraction,
        bounded.pdf_bytes,
        company_id=company_id,
        escalate_reasoning=body.escalate_reasoning,
    )

    cad_thicknesses = _collect_cad_thicknesses_mm(files)
    grounded = extractor.ground_and_abstain_extraction(
        reply.extraction,
        page_texts=bounded.page_texts,
        pages_analyzed=bounded.pages_analyzed,
        cad_thicknesses_mm=cad_thicknesses,
        confidence_threshold=body.confidence_threshold,
    )
    if bounded.truncated_pages:
        grounded["warnings"].append(
            f"Only pages 1-{bounded.pages_analyzed} of {bounded.total_pages} were analyzed by AI; "
            "review remaining pages manually."
        )

    token = extractor.sign_drawing_extract(
        company_id=company_id,
        user_id=user.id,
        quote_id=quote.id,
        file_id=file_row.id,
        file_sha256=file_row.sha256,
        model=reply.model,
        prompt_version=reply.prompt_version,
        grounded=grounded,
    )

    return {
        "quote_id": quote.id,
        "file_id": file_row.id,
        "file_name": file_row.file_name,
        "file_sha256": file_row.sha256,
        "total_pages": bounded.total_pages,
        "pages_analyzed": bounded.pages_analyzed,
        "truncated_pages": bounded.truncated_pages,
        "export_control_gate": gate_report,
        "model": reply.model,
        "tier": reply.tier,
        "prompt_version": reply.prompt_version,
        "usage": {
            "input_tokens": reply.input_tokens,
            "output_tokens": reply.output_tokens,
            "cache_creation_tokens": reply.cache_creation_tokens,
            "cache_read_tokens": reply.cache_read_tokens,
            "estimated_cost_usd": reply.estimated_cost_usd,
            "latency_ms": reply.latency_ms,
        },
        "extraction": grounded,
        "extract_token": token,
    }


@router.post("/{quote_id}/files/{file_id}/ai-extract/apply")
def apply_quote_drawing_ai_extract(
    quote_id: int,
    file_id: int,
    body: ApplyAiDrawingExtractRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_write_user),
    company_id: int = Depends(get_current_company_id),
):
    """Apply estimator-selected grounded AI extraction sections onto a draft QuotePlan.

    Enforces owner ruling 3 (AI egress switch also guards Accept & apply), verifies HMAC
    extract_token, preserves all human-reviewed items, and writes an audited revision.
    """
    if not llm_client.ai_egress_allowed(company_id):
        raise HTTPException(403, extractor.AI_EGRESS_OFF_DETAIL)

    try:
        with atomic_transaction(db):
            quote = service.get_quote(db, company_id, quote_id)
            file_row = _get_pdf_file(db, company_id, quote_id, file_id)
            verified = extractor.verify_drawing_extract(
                body.extract_token,
                company_id=company_id,
                user_id=user.id,
                quote_id=quote.id,
                file_id=file_row.id,
                file_sha256=file_row.sha256,
            )
            service._claim(db, quote, body.expected_revision, ["draft"])
            current_plan = QuotePlan.model_validate(quote.plan_json)
            next_plan, applied_summary = extractor.apply_grounded_extract_to_plan(
                current_plan,
                verified.grounded,
                file_id=file_row.id,
                file_name=file_row.file_name,
                file_sha256=file_row.sha256,
                sections=body.sections,
                target_part_id=body.target_part_id,
                extractor_version=f"{extractor.AI_TASK}@{verified.prompt_version}",
            )
            files = service.files_for(db, quote)
            complete_summary = None
            if body.auto_complete or body.accept_reviewed:
                as_of_date = date.today()
                rate_book = _resolve_rate_book_with_fallback(db, company_id, as_of_date)
                mat_items = catalog_service.list_materials(db, company_id, as_of=as_of_date, page=1, per_page=200)[
                    "items"
                ]
                reviewer_name = f"{user.first_name or ''} {user.last_name or ''}".strip() or user.email
                next_plan, complete_summary = complete_quote_plan_with_ai(
                    next_plan,
                    files=files,
                    quote_title=quote.title,
                    rate_book=rate_book,
                    catalog_materials=mat_items,
                    as_of=as_of_date,
                    fill_missing_inputs=body.auto_complete,
                    accept_reviewed=body.accept_reviewed,
                    reviewer_label=f"AI Quote Assistant accepted by {reviewer_name}",
                    hardware_inventory_prices=_hardware_inventory_price_map(db, company_id),
                )
            quote.plan_json = next_plan.model_dump(mode="json")
            calculation = service.calculate(next_plan, files)
            quote.calculation_json = calculation
            note = (
                f"AI drawing extract ({verified.model}, {file_row.file_name}): "
                f"+{applied_summary['parts_added']} parts, "
                f"+{applied_summary['operations_added']} ops, "
                f"+{applied_summary['hardware_added']} hardware, "
                f"+{applied_summary['assumptions_added']} assumptions"
            )
            if complete_summary:
                note += (
                    f" | auto-completed ({complete_summary['operations_filled']} ops, "
                    f"{complete_summary['materials_filled']} mats, "
                    f"{complete_summary['reviews_cleared']} reviews cleared)"
                )
            service._snapshot(db, quote, "ai_drawing_extract", user, note)
            quote_payload = service.serialize(db, quote)
            triage = evaluate_intake_triage(
                files,
                next_plan,
                quote_title=quote.title,
                calculation=calculation,
            )
            return {
                "quote": quote_payload,
                "applied_summary": applied_summary,
                "complete_summary": complete_summary,
                "triage": triage,
            }
    except AuditWriteError as exc:
        raise HTTPException(
            503,
            "AI drawing extract was not saved because its audit record could not be recorded",
        ) from exc
    except IntegrityError as exc:
        raise HTTPException(
            409,
            "A concurrent change conflicts with this request. Reload and retry.",
        ) from exc


@router.post("/{quote_id}/ai-complete")
def ai_complete_quote_draft(
    quote_id: int,
    body: AiCompleteQuoteRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_write_user),
    company_id: int = Depends(get_current_company_id),
):
    """Fill missing costing inputs using RateBook, MaterialCatalog, and AI engineering baselines,
    and optionally clear review flags in a single audited revision."""
    as_of_date = body.as_of or date.today()
    try:
        with atomic_transaction(db):
            quote = service.get_quote(db, company_id, quote_id)
            service._claim(db, quote, body.expected_revision, ["draft"])
            files = service.files_for(db, quote)
            current_plan = QuotePlan.model_validate(quote.plan_json)
            rate_book = _resolve_rate_book_with_fallback(db, company_id, as_of_date)
            mat_items = catalog_service.list_materials(db, company_id, as_of=as_of_date, page=1, per_page=200)["items"]
            reviewer_name = f"{user.first_name or ''} {user.last_name or ''}".strip() or user.email
            next_plan, complete_summary = complete_quote_plan_with_ai(
                current_plan,
                files=files,
                quote_title=quote.title,
                rate_book=rate_book,
                catalog_materials=mat_items,
                as_of=as_of_date,
                fill_missing_inputs=body.fill_missing_inputs,
                accept_reviewed=body.accept_reviewed,
                reviewer_label=f"Bulk reviewed by {reviewer_name} via AI Quote Assistant",
                hardware_inventory_prices=_hardware_inventory_price_map(db, company_id),
            )
            quote.plan_json = next_plan.model_dump(mode="json")
            calculation = service.calculate(next_plan, files, as_of=as_of_date)
            quote.calculation_json = calculation
            note = (
                f"AI Quote Assistant ({'fill+review' if body.fill_missing_inputs and body.accept_reviewed else 'review-only' if body.accept_reviewed else 'fill-only'}): "
                f"{complete_summary['operations_filled']} ops filled, "
                f"{complete_summary['materials_filled']} mats filled, "
                f"{complete_summary['hardware_offers_filled']} hw offers, "
                f"{complete_summary['reviews_cleared']} review flags cleared"
            )
            service._snapshot(db, quote, "ai_quote_complete", user, note)
            quote_payload = service.serialize(db, quote)
            triage = evaluate_intake_triage(
                files,
                next_plan,
                quote_title=quote.title,
                calculation=calculation,
            )
            return {
                "quote": quote_payload,
                "complete_summary": complete_summary,
                "triage": triage,
            }
    except AuditWriteError as exc:
        raise HTTPException(
            503,
            "AI quote completion was not saved because its audit record could not be recorded",
        ) from exc
    except IntegrityError as exc:
        raise HTTPException(
            409,
            "A concurrent change conflicts with this request. Reload and retry.",
        ) from exc
