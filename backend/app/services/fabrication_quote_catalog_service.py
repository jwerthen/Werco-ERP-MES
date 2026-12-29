"""Tenant-scoped, append-only service for effective-dated RateBooks and MaterialCatalog items."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Dict, Optional
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import and_, func
from sqlalchemy.orm import Session

from app.models.fabrication_quote_catalog import FabricationMaterialCatalog, FabricationRateBook
from app.models.user import User
from app.schemas.fabrication_quote_catalog import (
    SaveFabricationMaterialCatalogItem,
    SaveFabricationRateBook,
    SyncInventoryPricingRequest,
)
from app.services.audit_service import AuditService
from app.services.fabrication_quote_inventory_pricing import (
    overlay_inventory_pricing,
    sync_inventory_pricing_to_catalog,
)
from app.services.fabrication_quote_service import digest, iso


def _dec_str(val: Optional[Decimal]) -> Optional[str]:
    if val is None:
        return None
    d = Decimal(str(val))
    return format(d.normalize(), "f") if d != 0 else "0"


def serialize_rate_book(row: FabricationRateBook, *, as_of: Optional[date] = None) -> Dict[str, Any]:
    check_date = as_of or date.today()
    is_expired = row.valid_until is not None and check_date > row.valid_until
    is_effective = row.effective_from <= check_date and not is_expired
    return {
        "id": row.id,
        "key": row.key,
        "revision": row.revision,
        "name": row.name,
        "currency": row.currency,
        "effective_from": row.effective_from.isoformat(),
        "valid_until": row.valid_until.isoformat() if row.valid_until else None,
        "is_effective": is_effective,
        "is_expired": is_expired,
        "calibration_status": row.calibration_status,
        "rates": row.rates_json,
        "evidence_note": row.evidence_note,
        "content_sha256": row.content_sha256,
        "created_at": iso(row.created_at),
        "created_by": row.created_by,
    }


def serialize_material_item(row: FabricationMaterialCatalog, *, as_of: Optional[date] = None) -> Dict[str, Any]:
    check_date = as_of or date.today()
    is_expired = row.valid_until is not None and check_date > row.valid_until
    is_effective = row.effective_from <= check_date and not is_expired
    base = Decimal(str(row.base_unit_price))
    surcharge = Decimal(str(row.alloy_surcharge))
    freight = Decimal(str(row.freight_per_unit))
    effective_unit_cost = base + surcharge + freight
    return {
        "id": row.id,
        "key": row.key,
        "revision": row.revision,
        "sku_code": row.sku_code,
        "material_family": row.material_family,
        "alloy": row.alloy,
        "spec": row.spec,
        "form": row.form,
        "gauge_label": row.gauge_label,
        "nominal_thickness_mm": _dec_str(row.nominal_thickness_mm),
        "thickness_tolerance_mm": _dec_str(row.thickness_tolerance_mm),
        "sheet_width_mm": _dec_str(row.sheet_width_mm),
        "sheet_height_mm": _dec_str(row.sheet_height_mm),
        "density_kg_m3": _dec_str(row.density_kg_m3),
        "currency": row.currency,
        "base_unit_price": _dec_str(base),
        "alloy_surcharge": _dec_str(surcharge),
        "freight_per_unit": _dec_str(freight),
        "effective_unit_cost": _dec_str(effective_unit_cost),
        "catalog_effective_unit_cost": _dec_str(effective_unit_cost),
        "scrap_credit_pct": _dec_str(row.scrap_credit_pct),
        "price_unit": row.price_unit,
        "catalog_price_unit": row.price_unit,
        "pricing_source": "catalog",
        "inventory_pricing": None,
        "effective_from": row.effective_from.isoformat(),
        "valid_until": row.valid_until.isoformat() if row.valid_until else None,
        "is_effective": is_effective,
        "is_expired": is_expired,
        "supplier_name": row.supplier_name,
        "is_stocked": bool(row.is_stocked),
        "grain_restricted": bool(row.grain_restricted),
        "evidence_note": row.evidence_note,
        "content_sha256": row.content_sha256,
        "created_at": iso(row.created_at),
        "created_by": row.created_by,
    }


def list_rate_books(
    db: Session,
    company_id: int,
    *,
    as_of: Optional[date] = None,
    page: int = 1,
    per_page: int = 100,
) -> Dict[str, Any]:
    latest = (
        db.query(
            FabricationRateBook.key.label("key"),
            func.max(FabricationRateBook.revision).label("revision"),
        )
        .filter(FabricationRateBook.company_id == company_id)
        .group_by(FabricationRateBook.key)
        .subquery()
    )
    query = (
        db.query(FabricationRateBook)
        .join(
            latest,
            and_(
                FabricationRateBook.key == latest.c.key,
                FabricationRateBook.revision == latest.c.revision,
            ),
        )
        .filter(FabricationRateBook.company_id == company_id)
    )
    total = query.count()
    rows = (
        query.order_by(FabricationRateBook.effective_from.desc(), FabricationRateBook.name)
        .offset((page - 1) * per_page)
        .limit(per_page)
        .all()
    )
    return {"items": [serialize_rate_book(r, as_of=as_of) for r in rows], "total": total}


def resolve_active_rate_book(db: Session, company_id: int, *, as_of: Optional[date] = None) -> Dict[str, Any]:
    """Return the latest effective rate book for `as_of` (404 if none active on that date)."""
    target = as_of or date.today()
    latest = (
        db.query(
            FabricationRateBook.key.label("key"),
            func.max(FabricationRateBook.revision).label("revision"),
        )
        .filter(FabricationRateBook.company_id == company_id)
        .group_by(FabricationRateBook.key)
        .subquery()
    )
    row = (
        db.query(FabricationRateBook)
        .join(
            latest,
            and_(
                FabricationRateBook.key == latest.c.key,
                FabricationRateBook.revision == latest.c.revision,
            ),
        )
        .filter(
            FabricationRateBook.company_id == company_id,
            FabricationRateBook.effective_from <= target,
            (FabricationRateBook.valid_until.is_(None)) | (FabricationRateBook.valid_until >= target),
        )
        .order_by(FabricationRateBook.effective_from.desc(), FabricationRateBook.id.desc())
        .first()
    )
    if row is None:
        raise HTTPException(404, f"No active rate book found for {target.isoformat()}")
    return serialize_rate_book(row, as_of=target)


def list_rate_book_revisions(
    db: Session, company_id: int, key: str, *, page: int = 1, per_page: int = 100
) -> Dict[str, Any]:
    query = db.query(FabricationRateBook).filter(
        FabricationRateBook.company_id == company_id,
        FabricationRateBook.key == key,
    )
    total = query.count()
    if not total:
        raise HTTPException(404, "Rate book not found")
    rows = query.order_by(FabricationRateBook.revision.desc()).offset((page - 1) * per_page).limit(per_page).all()
    return {"items": [serialize_rate_book(r) for r in rows], "total": total}


def append_rate_book(db: Session, company_id: int, user: User, value: SaveFabricationRateBook) -> Dict[str, Any]:
    key = str(value.key) if value.key else str(uuid4())
    revision = 1
    if value.key:
        current = (
            db.query(FabricationRateBook)
            .filter(FabricationRateBook.company_id == company_id, FabricationRateBook.key == key)
            .order_by(FabricationRateBook.revision.desc())
            .first()
        )
        if current is None:
            raise HTTPException(404, "Rate book not found")
        if current.revision != value.expected_revision:
            raise HTTPException(409, "This rate book has changed. Reload before saving a new revision.")
        revision = current.revision + 1

    rates_dict = value.rates.model_dump(mode="json")
    basis = {
        "key": key,
        "revision": revision,
        "name": value.name,
        "currency": value.currency,
        "effective_from": value.effective_from.isoformat(),
        "valid_until": value.valid_until.isoformat() if value.valid_until else None,
        "calibration_status": value.calibration_status,
        "rates": rates_dict,
        "evidence_note": value.evidence_note,
    }
    row = FabricationRateBook(
        company_id=company_id,
        key=key,
        revision=revision,
        name=value.name,
        currency=value.currency,
        effective_from=value.effective_from,
        valid_until=value.valid_until,
        calibration_status=value.calibration_status,
        rates_json=rates_dict,
        evidence_note=value.evidence_note,
        content_sha256=digest(basis),
        created_by=user.id,
    )
    db.add(row)
    db.flush()
    AuditService(db, user).log_required(
        action="CREATE",
        resource_type="fabrication_rate_book",
        resource_id=row.id,
        resource_identifier=row.name,
        company_id=company_id,
        description=f"Saved fabrication rate book revision {revision} ({row.calibration_status})",
        new_values={
            "key": key,
            "revision": revision,
            "effective_from": row.effective_from.isoformat(),
            "valid_until": row.valid_until.isoformat() if row.valid_until else None,
            "calibration_status": row.calibration_status,
            "content_sha256": row.content_sha256,
        },
    )
    return serialize_rate_book(row)


def list_materials(
    db: Session,
    company_id: int,
    *,
    material_family: Optional[str] = None,
    alloy: Optional[str] = None,
    stocked_only: bool = False,
    as_of: Optional[date] = None,
    use_inventory_pricing: bool = True,
    page: int = 1,
    per_page: int = 100,
) -> Dict[str, Any]:
    latest = (
        db.query(
            FabricationMaterialCatalog.key.label("key"),
            func.max(FabricationMaterialCatalog.revision).label("revision"),
        )
        .filter(FabricationMaterialCatalog.company_id == company_id)
        .group_by(FabricationMaterialCatalog.key)
        .subquery()
    )
    query = (
        db.query(FabricationMaterialCatalog)
        .join(
            latest,
            and_(
                FabricationMaterialCatalog.key == latest.c.key,
                FabricationMaterialCatalog.revision == latest.c.revision,
            ),
        )
        .filter(FabricationMaterialCatalog.company_id == company_id)
    )
    if material_family:
        query = query.filter(FabricationMaterialCatalog.material_family == material_family)
    if alloy:
        query = query.filter(FabricationMaterialCatalog.alloy == alloy)
    if stocked_only:
        query = query.filter(FabricationMaterialCatalog.is_stocked.is_(True))
    total = query.count()
    rows = (
        query.order_by(
            FabricationMaterialCatalog.material_family,
            FabricationMaterialCatalog.alloy,
            FabricationMaterialCatalog.nominal_thickness_mm,
        )
        .offset((page - 1) * per_page)
        .limit(per_page)
        .all()
    )
    items = [serialize_material_item(r, as_of=as_of) for r in rows]
    if use_inventory_pricing:
        items, inv_summary = overlay_inventory_pricing(db, company_id, items)
    else:
        inv_summary = {
            "enabled": False,
            "total_catalog_items": len(items),
            "matched_count": 0,
            "on_hand_count": 0,
            "latest_po_count": 0,
            "standard_cost_count": 0,
            "catalog_fallback_count": len(items),
            "unimported_inventory_sheet_count": 0,
        }
    return {"items": items, "total": total, "inventory_pricing_summary": inv_summary}


def sync_inventory_pricing(
    db: Session,
    company_id: int,
    user: User,
    value: SyncInventoryPricingRequest,
) -> Dict[str, Any]:
    return sync_inventory_pricing_to_catalog(
        db,
        company_id,
        user,
        effective_from=value.effective_from,
        import_missing_sheets=value.import_missing_sheets,
        dry_run=value.dry_run,
    )


def list_material_revisions(
    db: Session, company_id: int, key: str, *, page: int = 1, per_page: int = 100
) -> Dict[str, Any]:
    query = db.query(FabricationMaterialCatalog).filter(
        FabricationMaterialCatalog.company_id == company_id,
        FabricationMaterialCatalog.key == key,
    )
    total = query.count()
    if not total:
        raise HTTPException(404, "Material catalog entry not found")
    rows = (
        query.order_by(FabricationMaterialCatalog.revision.desc()).offset((page - 1) * per_page).limit(per_page).all()
    )
    return {"items": [serialize_material_item(r) for r in rows], "total": total}


def append_material(
    db: Session, company_id: int, user: User, value: SaveFabricationMaterialCatalogItem
) -> Dict[str, Any]:
    key = str(value.key) if value.key else str(uuid4())
    revision = 1
    if value.key:
        current = (
            db.query(FabricationMaterialCatalog)
            .filter(FabricationMaterialCatalog.company_id == company_id, FabricationMaterialCatalog.key == key)
            .order_by(FabricationMaterialCatalog.revision.desc())
            .first()
        )
        if current is None:
            raise HTTPException(404, "Material catalog entry not found")
        if current.revision != value.expected_revision:
            raise HTTPException(409, "This material catalog entry has changed. Reload before saving a new revision.")
        revision = current.revision + 1

    basis = {
        **value.model_dump(mode="json", exclude={"key", "expected_revision"}),
        "key": key,
        "revision": revision,
    }
    row = FabricationMaterialCatalog(
        company_id=company_id,
        key=key,
        revision=revision,
        sku_code=value.sku_code,
        material_family=value.material_family,
        alloy=value.alloy,
        spec=value.spec,
        form=value.form,
        gauge_label=value.gauge_label,
        nominal_thickness_mm=value.nominal_thickness_mm,
        thickness_tolerance_mm=value.thickness_tolerance_mm,
        sheet_width_mm=value.sheet_width_mm,
        sheet_height_mm=value.sheet_height_mm,
        density_kg_m3=value.density_kg_m3,
        currency=value.currency,
        base_unit_price=value.base_unit_price,
        alloy_surcharge=value.alloy_surcharge,
        freight_per_unit=value.freight_per_unit,
        scrap_credit_pct=value.scrap_credit_pct,
        price_unit=value.price_unit,
        effective_from=value.effective_from,
        valid_until=value.valid_until,
        supplier_name=value.supplier_name,
        is_stocked=value.is_stocked,
        grain_restricted=value.grain_restricted,
        evidence_note=value.evidence_note,
        content_sha256=digest(basis),
        created_by=user.id,
    )
    db.add(row)
    db.flush()
    AuditService(db, user).log_required(
        action="CREATE",
        resource_type="fabrication_material_catalog",
        resource_id=row.id,
        resource_identifier=row.sku_code,
        company_id=company_id,
        description=f"Saved material catalog revision {revision} ({row.sku_code})",
        new_values={
            "key": key,
            "revision": revision,
            "sku_code": row.sku_code,
            "effective_from": row.effective_from.isoformat(),
            "valid_until": row.valid_until.isoformat() if row.valid_until else None,
            "content_sha256": row.content_sha256,
        },
    )
    return serialize_material_item(row)


def industry_guardrail_rate_book_template() -> Dict[str, Any]:
    """Read-only starter template grounded in Q-J/DFMA/BLS ranges, explicitly marked uncalibrated.

    Never auto-saved and never presented as measured Werco shop rates; estimators review,
    adjust to real shop cost pools, and explicitly save a versioned RateBook revision.
    """
    return {
        "name": "Starter Sheet-Metal Rate Book (Uncalibrated Industry Guardrail)",
        "currency": "USD",
        "calibration_status": "uncalibrated_guardrail",
        "evidence_note": (
            "Uncalibrated industry guardrail ranges (BLS May 2025 + DFMA/Q-J benchmarks at 60% practical "
            "utilization). Review against Werco's real machine cost pools and labor burden before production quoting."
        ),
        "rates": {
            "work_centers": [
                {
                    "work_center_code": "LASER",
                    "process": "laser",
                    "labor_rate_per_hour": "42.00",
                    "machine_rate_per_hour": "125.00",
                    "setup_rate_per_hour": "65.00",
                    "practical_utilization_pct": "60.00",
                },
                {
                    "work_center_code": "BRAKE",
                    "process": "brake",
                    "labor_rate_per_hour": "40.00",
                    "machine_rate_per_hour": "95.00",
                    "setup_rate_per_hour": "65.00",
                    "practical_utilization_pct": "60.00",
                },
                {
                    "work_center_code": "WELD",
                    "process": "weld",
                    "labor_rate_per_hour": "48.00",
                    "machine_rate_per_hour": "55.00",
                    "setup_rate_per_hour": "55.00",
                    "practical_utilization_pct": "60.00",
                },
                {
                    "work_center_code": "DEBURR",
                    "process": "deburr",
                    "labor_rate_per_hour": "35.00",
                    "machine_rate_per_hour": "20.00",
                    "setup_rate_per_hour": "35.00",
                    "practical_utilization_pct": "65.00",
                },
            ],
            "laser_speeds": [
                {
                    "material_family": "aluminum",
                    "thickness_mm": "1.6",
                    "speed_mm_per_second": "150",
                    "pierce_seconds": "0.35",
                    "assist_gas_cost_per_hour": "18.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "10",
                },
                {
                    "material_family": "aluminum",
                    "thickness_mm": "3.175",
                    "speed_mm_per_second": "85",
                    "pierce_seconds": "0.60",
                    "assist_gas_cost_per_hour": "22.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "12",
                },
                {
                    "material_family": "carbon_steel",
                    "thickness_mm": "1.5",
                    "speed_mm_per_second": "135",
                    "pierce_seconds": "0.30",
                    "assist_gas_cost_per_hour": "14.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "10",
                },
                {
                    "material_family": "stainless_steel",
                    "thickness_mm": "1.5",
                    "speed_mm_per_second": "115",
                    "pierce_seconds": "0.45",
                    "assist_gas_cost_per_hour": "24.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "10",
                },
            ],
            "brake_defaults": {
                "seconds_per_hit": "8.5",
                "handling_seconds": "15",
                "inspection_seconds": "10",
                "setup_seconds": "1200",
                "machine_seconds_per_hit": "6.0",
            },
            "weld_defaults": [
                {
                    "process": "TIG",
                    "travel_speed_mm_per_second": "2.0",
                    "arc_on_factor": "0.35",
                    "fitup_seconds_per_part": "180",
                    "nonweld_labor_seconds": "60",
                    "nonweld_machine_seconds": "30",
                },
                {
                    "process": "MIG",
                    "travel_speed_mm_per_second": "3.5",
                    "arc_on_factor": "0.45",
                    "fitup_seconds_per_part": "120",
                    "nonweld_labor_seconds": "45",
                    "nonweld_machine_seconds": "20",
                },
            ],
            "secondary_defaults": {
                "deburr_seconds_per_part": "90",
                "hardware_insert_seconds": "7",
                "outside_service_lot_min_p50": "150",
                "outside_service_lot_min_p80": "275",
            },
        },
    }
