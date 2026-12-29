"""Auto-price endpoints wiring active RateBooks, MaterialCatalog, and T0/T1 nesting
into review-gated fabrication quote drafts (Quoting Redo PR E).

Sibling router mounted under /api/v1/fabrication-quotes. Never fabricates unflagged
shop rates, never mutates reviewed lines, and persists nested stock evidence atomically.
"""

from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_company_id, get_current_user
from app.db.database import atomic_transaction, get_db
from app.fabrication_quote.auto_pricer import (
    MaterialFamily,
    apply_rate_book_and_materials,
    build_nest_payload_from_candidates,
    infer_material_spec_from_files,
    select_material_catalog_item,
)
from app.fabrication_quote.intake_triage import build_auto_draft_plan, evaluate_intake_triage
from app.fabrication_quote.nesting_autofeed import extract_nest_candidates
from app.fabrication_quote.schemas import Positive, QuotePlan, StrictModel
from app.fabrication_quote.worker import nest_in_worker
from app.models.fabrication_quote import FabricationQuoteFile
from app.models.user import User
from app.services import fabrication_quote_catalog_service as catalog_service
from app.services import fabrication_quote_service as service
from app.services.audit_service import AuditWriteError

router = APIRouter()


class AutoPricePreviewRequest(StrictModel):
    run_auto_draft: bool = True
    default_quantity: Positive = Decimal("1")
    include_assumptions: bool = True
    mode: Literal["merge", "replace_unreviewed"] = "merge"
    allow_guardrail_template: bool = False
    run_nesting: bool = True
    solver_tier: Literal["auto", "T0", "T1"] = "auto"
    remnant_credit_enabled: bool = True
    spacing_mm: float = Field(default=5.0, ge=0.0, le=50.0)
    edge_margin_mm: float = Field(default=10.0, ge=0.0, le=100.0)
    material_family: MaterialFamily | None = None
    alloy: str | None = Field(default=None, max_length=64)
    thickness_mm: Positive | None = None
    use_inventory_pricing: bool = True
    as_of: date | None = None


class ApplyAutoPriceRequest(AutoPricePreviewRequest):
    expected_revision: int = Field(ge=1)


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


def _resolve_rate_book_or_guardrail(
    db: Session,
    company_id: int,
    *,
    as_of: date,
    allow_guardrail_template: bool,
) -> dict[str, Any]:
    try:
        return catalog_service.resolve_active_rate_book(db, company_id, as_of=as_of)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        if not allow_guardrail_template:
            raise HTTPException(
                422,
                "No active RateBook is configured for this company. Save a RateBook in Rates & Catalog, "
                "or enable allow_guardrail_template to price with uncalibrated industry guardrails.",
            ) from exc
        return catalog_service.industry_guardrail_rate_book_template()


def _prepare_auto_price_inputs(
    db: Session,
    company_id: int,
    quote_id: int,
    body: AutoPricePreviewRequest,
) -> dict[str, Any]:
    row = service.get_quote(db, company_id, quote_id)
    files = service.files_for(db, row)
    base_plan = QuotePlan.model_validate(row.plan_json)
    as_of = body.as_of or date.today()

    rate_book = _resolve_rate_book_or_guardrail(
        db,
        company_id,
        as_of=as_of,
        allow_guardrail_template=body.allow_guardrail_template,
    )

    draft_summary: dict[str, Any] | None = None
    working_plan = base_plan
    if body.run_auto_draft:
        working_plan, draft_summary = build_auto_draft_plan(
            base_plan,
            files,
            quote_title=row.title,
            default_quantity=body.default_quantity,
            include_assumptions=body.include_assumptions,
            mode=body.mode,
        )

    inferred = infer_material_spec_from_files(files, quote_title=row.title)
    eff_family = body.material_family or inferred.get("material_family")
    eff_alloy = body.alloy.strip() if body.alloy and body.alloy.strip() else inferred.get("alloy")
    eff_thickness = body.thickness_mm if body.thickness_mm is not None else inferred.get("thickness_mm_decimal")

    # Compute demand map for candidate extraction & sizing
    prelim_calc = service.calculate(working_plan, files, as_of=as_of)
    demand_int: dict[str, int] = {}
    for item in prelim_calc.get("demand") or []:
        if item.get("make_or_buy") != "make":
            continue
        try:
            qty_d = Decimal(str(item.get("quantity", "0")))
            if qty_d > 0 and qty_d == int(qty_d):
                demand_int[str(item["part_id"])] = int(qty_d)
        except Exception:
            continue

    plan_parts_dicts = [p.model_dump(mode="json") for p in working_plan.parts]
    cand_resp = extract_nest_candidates(files, demand_by_part_id=demand_int, plan_parts=plan_parts_dicts)
    candidates = cand_resp.get("candidates") or []
    max_w = max((float(c.get("width_mm") or 0.0) for c in candidates), default=0.0)
    max_h = max((float(c.get("height_mm") or 0.0) for c in candidates), default=0.0)

    mat_list = catalog_service.list_materials(
        db,
        company_id,
        as_of=as_of,
        use_inventory_pricing=body.use_inventory_pricing,
        page=1,
        per_page=200,
    )["items"]
    matched_material, mat_warnings = select_material_catalog_item(
        mat_list,
        currency=working_plan.currency,
        material_family=eff_family,
        alloy=eff_alloy,
        thickness_mm=eff_thickness,
        min_part_width_mm=max_w,
        min_part_height_mm=max_h,
        edge_margin_mm=body.edge_margin_mm,
    )

    nest_input: dict[str, Any] | None = None
    if body.run_nesting and matched_material is not None and candidates and demand_int:
        nest_input = build_nest_payload_from_candidates(
            candidates,
            matched_material,
            demand_by_part_id=demand_int,
            currency=working_plan.currency,
            spacing_mm=body.spacing_mm,
            edge_margin_mm=body.edge_margin_mm,
            solver_tier=body.solver_tier,
            remnant_credit_enabled=body.remnant_credit_enabled,
        )

    return {
        "row": row,
        "files": files,
        "working_plan": working_plan,
        "draft_summary": draft_summary,
        "rate_book": rate_book,
        "inferred": inferred,
        "eff_family": eff_family,
        "eff_thickness": eff_thickness,
        "matched_material": matched_material,
        "mat_warnings": mat_warnings,
        "nest_input": nest_input,
        "as_of": as_of,
    }


async def _run_optional_nest(nest_input: dict[str, Any] | None) -> tuple[dict[str, Any] | None, str | None]:
    if nest_input is None:
        return None, None
    try:
        result = await run_in_threadpool(nest_in_worker, nest_input)
        if result.get("status") == "error":
            return None, f"Auto-nest skipped: {result.get('message', 'invalid nesting geometry')}"
        return result, None
    except ValueError as exc:
        return None, f"Auto-nest skipped: {str(exc)[:200]}"


@router.post("/{quote_id}/auto-price/preview")
async def preview_quote_auto_price(
    quote_id: int,
    body: AutoPricePreviewRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_read_user),
    company_id: int = Depends(get_current_company_id),
):
    """Preview an end-to-end priced draft (auto-draft + RateBook + MaterialCatalog + T0/T1 nest)
    without saving changes. Returns P50/P80 bands, pricing provenance, and review tasks."""
    ctx = _prepare_auto_price_inputs(db, company_id, quote_id, body)
    nest_result, nest_err = await _run_optional_nest(ctx["nest_input"])
    warnings = list(ctx["mat_warnings"])
    if nest_err:
        warnings.append(nest_err)

    proposed_plan, pricing_summary = apply_rate_book_and_materials(
        ctx["working_plan"],
        rate_book=ctx["rate_book"],
        material_item=ctx["matched_material"],
        files=ctx["files"],
        inferred_spec=ctx["inferred"],
        material_family=ctx["eff_family"],
        thickness_mm=ctx["eff_thickness"],
        mode=body.mode,
        nest_result=nest_result,
        nest_file_id=None,
        material_warnings=warnings,
    )
    calculation = service.calculate(proposed_plan, ctx["files"], as_of=ctx["as_of"])
    triage = evaluate_intake_triage(
        ctx["files"],
        proposed_plan,
        quote_title=ctx["row"].title,
        calculation=calculation,
    )
    return {
        "quote_id": ctx["row"].id,
        "revision": ctx["row"].revision,
        "draft_summary": ctx["draft_summary"],
        "pricing_summary": pricing_summary,
        "proposed_plan": proposed_plan.model_dump(mode="json"),
        "calculation": calculation,
        "triage": triage,
    }


@router.post("/{quote_id}/auto-price")
async def apply_quote_auto_price(
    quote_id: int,
    body: ApplyAutoPriceRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_write_user),
    company_id: int = Depends(get_current_company_id),
):
    """Apply end-to-end auto-pricing (auto-draft + active RateBook + MaterialCatalog +
    persisted T0/T1 nest evidence) atomically onto a draft quote revision."""
    # Pre-check concurrency before running isolated nesting worker.
    current = service.get_quote(db, company_id, quote_id)
    if current.revision != body.expected_revision or current.status != "draft":
        raise HTTPException(409, "Reload the draft before applying auto-pricing")

    ctx = _prepare_auto_price_inputs(db, company_id, quote_id, body)
    nest_result, nest_err = await _run_optional_nest(ctx["nest_input"])
    warnings = list(ctx["mat_warnings"])
    if nest_err:
        warnings.append(nest_err)

    def _commit() -> dict[str, Any]:
        with atomic_transaction(db):
            row = service.get_quote(db, company_id, quote_id)
            service._claim(db, row, body.expected_revision, ["draft"])

            nest_file_id: int | None = None
            if (
                nest_result
                and ctx["nest_input"]
                and nest_result.get("status") == "complete"
                and nest_result.get("fully_priced")
            ):
                content = service.canonical(ctx["nest_input"]).encode()
                sha = hashlib.sha256(content).hexdigest()
                existing_nest = (
                    db.query(FabricationQuoteFile)
                    .filter(
                        FabricationQuoteFile.company_id == company_id,
                        FabricationQuoteFile.quote_id == quote_id,
                        FabricationQuoteFile.sha256 == sha,
                    )
                    .first()
                )
                if existing_nest is not None:
                    nest_file_id = existing_nest.id
                else:
                    analysis = {
                        "kind": "nest",
                        "status": nest_result["status"],
                        "parser": nest_result["solver"],
                        "units": "mm",
                        "geometry": nest_result,
                        "nest_input": ctx["nest_input"],
                        "observations": [],
                        "pages": [],
                        "issues": nest_result.get("issues", []),
                    }
                    nest_row = FabricationQuoteFile(
                        company_id=company_id,
                        quote_id=quote_id,
                        file_name=f"auto-nest-{sha[:12]}.json",
                        sha256=sha,
                        byte_count=len(content),
                        units_override="",
                        content_type="application/json",
                        content=content,
                        analysis_json=analysis,
                        created_by=user.id,
                    )
                    db.add(nest_row)
                    db.flush()
                    nest_file_id = nest_row.id

            files_now = service.files_for(db, row)
            proposed_plan, pricing_summary = apply_rate_book_and_materials(
                ctx["working_plan"],
                rate_book=ctx["rate_book"],
                material_item=ctx["matched_material"],
                files=files_now,
                inferred_spec=ctx["inferred"],
                material_family=ctx["eff_family"],
                thickness_mm=ctx["eff_thickness"],
                mode=body.mode,
                nest_result=nest_result,
                nest_file_id=nest_file_id,
                material_warnings=warnings,
            )

            row.plan_json = proposed_plan.model_dump(mode="json")
            calculation = service.calculate(proposed_plan, files_now, as_of=ctx["as_of"])
            row.calculation_json = calculation
            note = (
                f"Auto-price ({pricing_summary['rate_book']['calibration_status']}, "
                f"ops={pricing_summary['operations_priced']}, "
                f"mat={pricing_summary['material_allocation_mode']})"
            )
            service._snapshot(db, row, "auto_price", user, note)
            quote_payload = service.serialize(db, row)
            triage = evaluate_intake_triage(
                files_now,
                proposed_plan,
                quote_title=row.title,
                calculation=calculation,
            )
            return {
                "quote": quote_payload,
                "draft_summary": ctx["draft_summary"],
                "pricing_summary": pricing_summary,
                "triage": triage,
            }

    try:
        return await run_in_threadpool(_commit)
    except AuditWriteError as exc:
        raise HTTPException(
            503,
            "Auto-pricing was not saved because its audit record could not be recorded",
        ) from exc
    except IntegrityError as exc:
        raise HTTPException(
            409,
            "A concurrent change conflicts with this request. Reload and retry.",
        ) from exc
