"""Commercial lifecycle service for fabrication quotes: persisted quantity and
lead-time tiers, RFQ type, win/loss disposition, live load-aware + contingent
RFQ due-date promising, and tenant-scoped commercial analytics."""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from app.fabrication_quote.due_date_promising import (
    compute_due_date_promise,
    extract_quote_process_hours,
    normalize_process_family,
)
from app.fabrication_quote.schemas import Positive, QuotePlan, RootDemand
from app.models.fabrication_quote import FabricationQuote
from app.models.fabrication_quote_commercial import FabricationQuoteCommercial
from app.models.user import User
from app.models.work_center import WorkCenter
from app.models.work_order import (
    TERMINAL_WORK_ORDER_STATUSES,
    OperationStatus,
    WorkOrder,
    WorkOrderOperation,
)
from app.services import fabrication_quote_service as quote_service
from app.services.audit_service import AuditService

RfqTypeLiteral = Literal["firm", "budgetary", "repeat", "expedite", "engineering_change"]
DispositionLiteral = Literal["open", "won", "lost", "no_bid", "expired"]
LossReasonLiteral = Literal[
    "price",
    "lead_time",
    "capability",
    "quality_cert",
    "customer_cancelled",
    "no_response",
    "other",
]


class QuantityTier(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quantity: str = Field(min_length=1, max_length=32)
    total_cost: str | None = None
    selling_price: str | None = None
    unit_price: str | None = None
    can_approve: bool = False
    blocking_issue_count: int = Field(default=0, ge=0)
    currency: str = Field(default="USD", min_length=3, max_length=3)


class LeadTimeTier(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tier_code: Literal["standard", "expedite", "rush"]
    label: str = Field(min_length=1, max_length=120)
    business_days: int = Field(ge=1, le=365)
    promised_date: str = Field(min_length=10, max_length=10)
    rush_surcharge_pct: str = Field(default="0", max_length=16)
    selling_price: str | None = None
    currency: str = Field(default="USD", min_length=3, max_length=3)
    capacity_status: str = Field(default="normal", max_length=40)


class SaveCommercialTerms(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int | None = Field(default=None, ge=1)
    rfq_type: RfqTypeLiteral = "firm"
    win_probability: float = Field(default=0.35, ge=0.0, le=1.0)
    disposition: DispositionLiteral = "open"
    loss_reason: LossReasonLiteral | None = None
    competitor_name: str | None = Field(default=None, max_length=150)
    price_delta_pct: float | None = Field(default=None, ge=-100.0, le=1000.0)
    disposition_note: str = Field(default="", max_length=2000)
    payment_terms: str = Field(default="Net 30", min_length=1, max_length=100)
    valid_days: int = Field(default=30, ge=1, le=365)
    quantity_tiers: list[QuantityTier] = Field(default_factory=list, max_length=10)
    lead_time_tiers: list[LeadTimeTier] = Field(default_factory=list, max_length=5)
    promised_lead_time_days: int | None = Field(default=None, ge=1, le=365)
    promised_due_date: date | None = None
    due_date_snapshot: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _validate_loss_reason(self) -> "SaveCommercialTerms":
        if self.disposition == "lost" and not self.loss_reason:
            raise ValueError("loss_reason is required when disposition is 'lost'")
        if self.disposition != "lost":
            self.loss_reason = None
        return self


class ComputeQuantityTiersRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quantities: list[Positive] = Field(min_length=1, max_length=6)


class DueDatePromiseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engineering_days: int | None = Field(default=None, ge=0, le=60)
    material_procurement_days: int | None = Field(default=None, ge=0, le=180)
    outside_service_days: int | None = Field(default=None, ge=0, le=180)
    include_contingent_rfq: bool = True
    buffer_factor: float = Field(default=1.15, ge=1.0, le=2.0)
    as_of: date | None = None


def _serialize_commercial(quote_id: int, row: FabricationQuoteCommercial | None) -> dict[str, Any]:
    if row is None:
        return {
            "quote_id": quote_id,
            "persisted": False,
            "version": 0,
            "rfq_type": "firm",
            "win_probability": 0.35,
            "disposition": "open",
            "loss_reason": None,
            "competitor_name": None,
            "price_delta_pct": None,
            "disposition_note": "",
            "disposition_at": None,
            "payment_terms": "Net 30",
            "valid_days": 30,
            "quantity_tiers": [],
            "lead_time_tiers": [],
            "promised_lead_time_days": None,
            "promised_due_date": None,
            "due_date_snapshot": None,
            "updated_at": None,
        }
    return {
        "quote_id": quote_id,
        "persisted": True,
        "version": row.version,
        "rfq_type": row.rfq_type,
        "win_probability": row.win_probability,
        "disposition": row.disposition,
        "loss_reason": row.loss_reason,
        "competitor_name": row.competitor_name,
        "price_delta_pct": row.price_delta_pct,
        "disposition_note": row.disposition_note,
        "disposition_at": quote_service.iso(row.disposition_at),
        "payment_terms": row.payment_terms,
        "valid_days": row.valid_days,
        "quantity_tiers": row.quantity_tiers_json or [],
        "lead_time_tiers": row.lead_time_tiers_json or [],
        "promised_lead_time_days": row.promised_lead_time_days,
        "promised_due_date": row.promised_due_date.isoformat() if row.promised_due_date else None,
        "due_date_snapshot": row.due_date_snapshot_json,
        "updated_at": quote_service.iso(row.updated_at),
    }


def get_commercial(db: Session, company_id: int, quote_id: int) -> dict[str, Any]:
    quote_service.get_quote(db, company_id, quote_id)
    row = (
        db.query(FabricationQuoteCommercial)
        .filter(
            FabricationQuoteCommercial.company_id == company_id,
            FabricationQuoteCommercial.quote_id == quote_id,
        )
        .first()
    )
    return _serialize_commercial(quote_id, row)


def save_commercial(
    db: Session,
    company_id: int,
    user: User,
    quote_id: int,
    body: SaveCommercialTerms,
) -> dict[str, Any]:
    quote = quote_service.get_quote(db, company_id, quote_id)
    row = (
        db.query(FabricationQuoteCommercial)
        .filter(
            FabricationQuoteCommercial.company_id == company_id,
            FabricationQuoteCommercial.quote_id == quote_id,
        )
        .first()
    )
    now = datetime.utcnow()
    if row is None:
        if body.expected_version is not None:
            raise HTTPException(409, "Commercial terms do not exist yet; reload and retry.")
        row = FabricationQuoteCommercial(
            company_id=company_id,
            quote_id=quote_id,
            version=1,
            updated_by=user.id,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
    else:
        if body.expected_version is not None and row.version != body.expected_version:
            raise HTTPException(409, "Commercial terms changed on the server; reload before saving.")
        row.version += 1
        row.updated_by = user.id
        row.updated_at = now

    prev_disposition = row.disposition if row.id else "open"
    row.rfq_type = body.rfq_type
    row.win_probability = body.win_probability
    row.disposition = body.disposition
    row.loss_reason = body.loss_reason
    row.competitor_name = body.competitor_name.strip() if body.competitor_name else None
    row.price_delta_pct = body.price_delta_pct
    row.disposition_note = body.disposition_note.strip()
    if body.disposition != "open" and (prev_disposition != body.disposition or row.disposition_at is None):
        row.disposition_at = now
    elif body.disposition == "open":
        row.disposition_at = None

    row.payment_terms = body.payment_terms.strip()
    row.valid_days = body.valid_days
    row.quantity_tiers_json = [t.model_dump(mode="json") for t in body.quantity_tiers]
    row.lead_time_tiers_json = [t.model_dump(mode="json") for t in body.lead_time_tiers]
    row.promised_lead_time_days = body.promised_lead_time_days
    row.promised_due_date = body.promised_due_date
    row.due_date_snapshot_json = body.due_date_snapshot

    db.flush()
    AuditService(db, user).log_required(
        action="UPDATE",
        resource_type="fabrication_quote_commercial",
        resource_id=quote.id,
        resource_identifier=quote.title,
        company_id=company_id,
        description=f"Updated commercial terms (rfq_type={row.rfq_type}, disposition={row.disposition})",
        new_values={
            "version": row.version,
            "rfq_type": row.rfq_type,
            "disposition": row.disposition,
            "loss_reason": row.loss_reason,
            "win_probability": row.win_probability,
            "promised_lead_time_days": row.promised_lead_time_days,
            "quantity_tier_count": len(row.quantity_tiers_json),
            "lead_time_tier_count": len(row.lead_time_tiers_json),
        },
    )
    return _serialize_commercial(quote_id, row)


def compute_quantity_tiers(
    db: Session,
    company_id: int,
    quote_id: int,
    body: ComputeQuantityTiersRequest,
) -> dict[str, Any]:
    quote = quote_service.get_quote(db, company_id, quote_id)
    plan = QuotePlan.model_validate(quote.plan_json)
    if len(plan.roots) != 1:
        raise HTTPException(
            422,
            "Specify exactly one top-level root assembly demand to compute quantity break tiers.",
        )
    files = quote_service.files_for(db, quote)
    root_part_id = plan.roots[0].part_id
    tiers: list[dict[str, Any]] = []
    seen_qty: set[Decimal] = set()
    for qty in sorted(body.quantities):
        if qty in seen_qty:
            continue
        seen_qty.add(qty)
        scenario_plan = plan.model_copy(update={"roots": [RootDemand(part_id=root_part_id, quantity=qty)]})
        calc = quote_service.calculate(scenario_plan, files)
        totals = calc.get("totals") or {}
        selling = totals.get("selling_price")
        unit_price = None
        if selling is not None:
            unit_val = (Decimal(selling) / qty).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
            unit_price = format(unit_val, "f")
        blockers = sum(1 for i in (calc.get("issues") or []) if i.get("severity") == "blocking")
        tiers.append(
            {
                "quantity": format(qty.normalize(), "f"),
                "total_cost": totals.get("total_cost"),
                "selling_price": selling,
                "unit_price": unit_price,
                "can_approve": bool(calc.get("can_approve")),
                "blocking_issue_count": blockers,
                "currency": plan.currency,
            }
        )
    return {"quote_id": quote_id, "currency": plan.currency, "quantity_tiers": tiers}


def _shop_capacity_and_backlog(
    db: Session,
    company_id: int,
    exclude_quote_id: int,
) -> tuple[dict[str, float], dict[str, float], dict[str, float], int]:
    """Load tenant-scoped daily capacity, active WO backlog, and open contingent-RFQ hours."""
    daily_capacity: dict[str, float] = {}
    wc_family_by_id: dict[int, str] = {}
    work_centers = (
        db.query(WorkCenter).filter(WorkCenter.company_id == company_id, WorkCenter.is_active.is_(True)).all()
    )
    for wc in work_centers:
        family = normalize_process_family(wc.work_center_type or wc.name)
        wc_family_by_id[wc.id] = family
        eff_day = max(
            0.0,
            float(wc.capacity_hours_per_day or 8.0)
            * float(wc.efficiency_factor or 1.0)
            * (float(wc.availability_rate or 100.0) / 100.0),
        )
        if eff_day > 0:
            daily_capacity[family] = round(daily_capacity.get(family, 0.0) + eff_day, 3)

    # Committed shop backlog from active non-terminal work order operations
    committed_backlog: dict[str, float] = {}
    active_ops = (
        db.query(WorkOrderOperation)
        .join(WorkOrder, WorkOrderOperation.work_order_id == WorkOrder.id)
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted.is_(False),
            ~WorkOrder.status.in_(TERMINAL_WORK_ORDER_STATUSES),
            WorkOrderOperation.status.in_(
                (OperationStatus.PENDING, OperationStatus.READY, OperationStatus.IN_PROGRESS, OperationStatus.ON_HOLD)
            ),
        )
        .all()
    )
    for op in active_ops:
        family = wc_family_by_id.get(op.work_center_id) or normalize_process_family(op.operation_group or op.name)
        planned_h = float(op.setup_time_hours or 0.0) + float(op.run_time_hours or 0.0)
        actual_h = float(op.actual_setup_hours or 0.0) + float(op.actual_run_hours or 0.0)
        rem_h = max(0.0, planned_h - actual_h)
        if rem_h > 0:
            committed_backlog[family] = round(committed_backlog.get(family, 0.0) + rem_h, 3)

    # Contingent-RFQ expected load from OTHER open fabrication quotes in the same company
    contingent_rfq: dict[str, float] = {}
    open_quotes = (
        db.query(FabricationQuote, FabricationQuoteCommercial)
        .outerjoin(
            FabricationQuoteCommercial,
            (FabricationQuoteCommercial.quote_id == FabricationQuote.id)
            & (FabricationQuoteCommercial.company_id == FabricationQuote.company_id),
        )
        .filter(
            FabricationQuote.company_id == company_id,
            FabricationQuote.id != exclude_quote_id,
        )
        .all()
    )
    contingent_quote_count = 0
    for other_quote, comm in open_quotes:
        disposition = comm.disposition if comm is not None else "open"
        if disposition != "open":
            continue
        win_prob = float(comm.win_probability) if comm is not None else 0.35
        if win_prob <= 0:
            continue
        q_hours, _ = extract_quote_process_hours(other_quote.plan_json, other_quote.calculation_json)
        if not q_hours:
            continue
        contingent_quote_count += 1
        for family, hrs in q_hours.items():
            if family == "outside":
                continue
            contingent_rfq[family] = round(contingent_rfq.get(family, 0.0) + hrs * win_prob, 3)

    return daily_capacity, committed_backlog, contingent_rfq, contingent_quote_count


def compute_live_due_date_promise(
    db: Session,
    company_id: int,
    quote_id: int,
    body: DueDatePromiseRequest,
) -> dict[str, Any]:
    quote = quote_service.get_quote(db, company_id, quote_id)
    plan = quote.plan_json or {}
    calc = quote.calculation_json or {}

    quote_hours, has_outside = extract_quote_process_hours(plan, calc)
    daily_capacity, committed_backlog, contingent_rfq, contingent_count = _shop_capacity_and_backlog(
        db, company_id, exclude_quote_id=quote.id
    )

    eng_days = (
        body.engineering_days if body.engineering_days is not None else (2 if len(plan.get("parts") or []) > 1 else 1)
    )
    mat_days = (
        body.material_procurement_days
        if body.material_procurement_days is not None
        else (2 if (plan.get("materials") or plan.get("hardware")) else 1)
    )
    out_days = body.outside_service_days if body.outside_service_days is not None else (5 if has_outside else 0)

    selling_raw = (calc.get("totals") or {}).get("selling_price")
    base_price = Decimal(str(selling_raw)) if selling_raw is not None else None
    currency = str(plan.get("currency") or "USD")

    result = compute_due_date_promise(
        quote_process_hours=quote_hours,
        committed_backlog_hours=committed_backlog,
        contingent_rfq_hours=contingent_rfq,
        daily_capacity_by_family=daily_capacity,
        as_of=body.as_of or date.today(),
        engineering_days=eng_days,
        material_procurement_days=mat_days,
        outside_service_days=out_days,
        include_contingent_rfq=body.include_contingent_rfq,
        buffer_factor=body.buffer_factor,
        base_selling_price=base_price,
        currency=currency,
    )
    result["quote_id"] = quote_id
    result["contingent_open_rfq_count"] = contingent_count
    return result


def commercial_analytics_summary(db: Session, company_id: int) -> dict[str, Any]:
    """Tenant-scoped commercial pipeline, win/loss disposition, and contingent load summary."""
    rows = (
        db.query(FabricationQuote, FabricationQuoteCommercial)
        .outerjoin(
            FabricationQuoteCommercial,
            (FabricationQuoteCommercial.quote_id == FabricationQuote.id)
            & (FabricationQuoteCommercial.company_id == FabricationQuote.company_id),
        )
        .filter(FabricationQuote.company_id == company_id)
        .all()
    )

    by_disposition: dict[str, int] = {"open": 0, "won": 0, "lost": 0, "no_bid": 0, "expired": 0}
    by_rfq_type: dict[str, dict[str, int]] = {}
    loss_reasons: dict[str, int] = {}
    price_deltas: list[float] = []
    weighted_open_pipeline = Decimal("0")
    contingent_hours_total = 0.0

    for quote, comm in rows:
        disp = comm.disposition if comm is not None else "open"
        rfq_type = comm.rfq_type if comm is not None else "firm"
        win_prob = float(comm.win_probability) if comm is not None else 0.35

        by_disposition[disp] = by_disposition.get(disp, 0) + 1
        bucket = by_rfq_type.setdefault(rfq_type, {"total": 0, "won": 0, "lost": 0, "open": 0})
        bucket["total"] += 1
        if disp in ("won", "lost", "open"):
            bucket[disp] += 1

        if disp == "lost" and comm is not None:
            if comm.loss_reason:
                loss_reasons[comm.loss_reason] = loss_reasons.get(comm.loss_reason, 0) + 1
            if comm.price_delta_pct is not None:
                price_deltas.append(float(comm.price_delta_pct))

        if disp == "open":
            selling = ((quote.calculation_json or {}).get("totals") or {}).get("selling_price")
            if selling is not None:
                try:
                    weighted_open_pipeline += Decimal(str(selling)) * Decimal(str(win_prob))
                except Exception:
                    pass
            q_hours, _ = extract_quote_process_hours(quote.plan_json, quote.calculation_json)
            contingent_hours_total += sum(v for k, v in q_hours.items() if k != "outside") * win_prob

    decided = by_disposition["won"] + by_disposition["lost"]
    win_rate_pct = round((by_disposition["won"] / decided) * 100.0, 2) if decided > 0 else None
    avg_loss_delta = round(sum(price_deltas) / len(price_deltas), 2) if price_deltas else None

    return {
        "total_quotes": len(rows),
        "by_disposition": by_disposition,
        "decided_quote_count": decided,
        "win_rate_pct": win_rate_pct,
        "by_rfq_type": by_rfq_type,
        "loss_reason_counts": loss_reasons,
        "avg_lost_price_delta_pct": avg_loss_delta,
        "weighted_open_pipeline_value": format(
            weighted_open_pipeline.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f"
        ),
        "total_contingent_rfq_hours": round(contingent_hours_total, 2),
    }
