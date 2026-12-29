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
    ApplyPrecisionFabStarterPack,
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


def precision_fab_starter_pack_template() -> Dict[str, Any]:
    """Industry-standard starter RateBook + 20-SKU sheet MaterialCatalog calibrated to
    upper-tier precision / aerospace sheet-metal fabrication job shops (6kW fiber laser,
    CNC hydraulic/electric brake, AS9100D TIG/MIG weld, Haeger PEM insertion, Timesaver/deburr,
    3/5-axis secondary machining, CMM inspection).

    Explicitly tagged ``uncalibrated_guardrail`` until reviewed against measured shop cost pools.
    """
    rate_book = {
        "name": "Precision Aerospace & Sheet-Metal Fab RateBook (Industry Standard)",
        "currency": "USD",
        "calibration_status": "uncalibrated_guardrail",
        "evidence_note": (
            "Precision/AS9100D sheet-metal fabrication shop industry-standard baseline "
            "(6kW fiber laser, CNC brake, TIG/MIG weld, Haeger hardware, Timesaver deburr, CNC mill, CMM QA; "
            "60–65% practical utilization). Review against Werco's actual machine/labor burden and upgrade to "
            "'shop_reviewed' or 'calibrated'."
        ),
        "rates": {
            "work_centers": [
                {
                    "work_center_code": "LASER",
                    "process": "laser",
                    "labor_rate_per_hour": "48.00",
                    "machine_rate_per_hour": "165.00",
                    "setup_rate_per_hour": "75.00",
                    "practical_utilization_pct": "62.00",
                },
                {
                    "work_center_code": "BRAKE",
                    "process": "brake",
                    "labor_rate_per_hour": "46.00",
                    "machine_rate_per_hour": "115.00",
                    "setup_rate_per_hour": "72.00",
                    "practical_utilization_pct": "60.00",
                },
                {
                    "work_center_code": "WELD",
                    "process": "weld",
                    "labor_rate_per_hour": "58.00",
                    "machine_rate_per_hour": "68.00",
                    "setup_rate_per_hour": "68.00",
                    "practical_utilization_pct": "60.00",
                },
                {
                    "work_center_code": "HARDWARE",
                    "process": "hardware",
                    "labor_rate_per_hour": "42.00",
                    "machine_rate_per_hour": "55.00",
                    "setup_rate_per_hour": "58.00",
                    "practical_utilization_pct": "65.00",
                },
                {
                    "work_center_code": "DEBURR",
                    "process": "deburr",
                    "labor_rate_per_hour": "38.00",
                    "machine_rate_per_hour": "35.00",
                    "setup_rate_per_hour": "42.00",
                    "practical_utilization_pct": "65.00",
                },
                {
                    "work_center_code": "CNC_MILL",
                    "process": "machining",
                    "labor_rate_per_hour": "54.00",
                    "machine_rate_per_hour": "135.00",
                    "setup_rate_per_hour": "85.00",
                    "practical_utilization_pct": "62.00",
                },
                {
                    "work_center_code": "INSPECT",
                    "process": "inspection",
                    "labor_rate_per_hour": "56.00",
                    "machine_rate_per_hour": "75.00",
                    "setup_rate_per_hour": "60.00",
                    "practical_utilization_pct": "65.00",
                },
            ],
            "laser_speeds": [
                # Aluminum (6kW N2)
                {
                    "material_family": "aluminum",
                    "thickness_mm": "1.016",
                    "speed_mm_per_second": "260",
                    "pierce_seconds": "0.20",
                    "assist_gas_cost_per_hour": "18.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "8",
                },
                {
                    "material_family": "aluminum",
                    "thickness_mm": "1.6",
                    "speed_mm_per_second": "185",
                    "pierce_seconds": "0.30",
                    "assist_gas_cost_per_hour": "20.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "10",
                },
                {
                    "material_family": "aluminum",
                    "thickness_mm": "2.286",
                    "speed_mm_per_second": "135",
                    "pierce_seconds": "0.45",
                    "assist_gas_cost_per_hour": "22.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "11",
                },
                {
                    "material_family": "aluminum",
                    "thickness_mm": "3.175",
                    "speed_mm_per_second": "95",
                    "pierce_seconds": "0.60",
                    "assist_gas_cost_per_hour": "24.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "12",
                },
                {
                    "material_family": "aluminum",
                    "thickness_mm": "4.763",
                    "speed_mm_per_second": "58",
                    "pierce_seconds": "0.95",
                    "assist_gas_cost_per_hour": "28.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "14",
                },
                {
                    "material_family": "aluminum",
                    "thickness_mm": "6.35",
                    "speed_mm_per_second": "38",
                    "pierce_seconds": "1.35",
                    "assist_gas_cost_per_hour": "32.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "16",
                },
                # Carbon Steel (6kW N2/O2)
                {
                    "material_family": "carbon_steel",
                    "thickness_mm": "1.214",
                    "speed_mm_per_second": "230",
                    "pierce_seconds": "0.22",
                    "assist_gas_cost_per_hour": "14.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "8",
                },
                {
                    "material_family": "carbon_steel",
                    "thickness_mm": "1.519",
                    "speed_mm_per_second": "185",
                    "pierce_seconds": "0.28",
                    "assist_gas_cost_per_hour": "15.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "10",
                },
                {
                    "material_family": "carbon_steel",
                    "thickness_mm": "1.897",
                    "speed_mm_per_second": "150",
                    "pierce_seconds": "0.35",
                    "assist_gas_cost_per_hour": "16.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "10",
                },
                {
                    "material_family": "carbon_steel",
                    "thickness_mm": "3.048",
                    "speed_mm_per_second": "95",
                    "pierce_seconds": "0.55",
                    "assist_gas_cost_per_hour": "18.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "12",
                },
                {
                    "material_family": "carbon_steel",
                    "thickness_mm": "4.763",
                    "speed_mm_per_second": "62",
                    "pierce_seconds": "0.85",
                    "assist_gas_cost_per_hour": "16.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "14",
                },
                {
                    "material_family": "carbon_steel",
                    "thickness_mm": "6.35",
                    "speed_mm_per_second": "46",
                    "pierce_seconds": "1.20",
                    "assist_gas_cost_per_hour": "16.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "16",
                },
                # Stainless Steel (6kW high-pressure N2)
                {
                    "material_family": "stainless_steel",
                    "thickness_mm": "1.214",
                    "speed_mm_per_second": "205",
                    "pierce_seconds": "0.32",
                    "assist_gas_cost_per_hour": "22.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "9",
                },
                {
                    "material_family": "stainless_steel",
                    "thickness_mm": "1.519",
                    "speed_mm_per_second": "160",
                    "pierce_seconds": "0.42",
                    "assist_gas_cost_per_hour": "24.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "10",
                },
                {
                    "material_family": "stainless_steel",
                    "thickness_mm": "1.897",
                    "speed_mm_per_second": "125",
                    "pierce_seconds": "0.55",
                    "assist_gas_cost_per_hour": "26.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "11",
                },
                {
                    "material_family": "stainless_steel",
                    "thickness_mm": "3.048",
                    "speed_mm_per_second": "74",
                    "pierce_seconds": "0.85",
                    "assist_gas_cost_per_hour": "30.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "13",
                },
                {
                    "material_family": "stainless_steel",
                    "thickness_mm": "4.763",
                    "speed_mm_per_second": "42",
                    "pierce_seconds": "1.30",
                    "assist_gas_cost_per_hour": "36.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "15",
                },
                # Titanium (6kW Argon/N2)
                {
                    "material_family": "titanium",
                    "thickness_mm": "1.016",
                    "speed_mm_per_second": "115",
                    "pierce_seconds": "0.45",
                    "assist_gas_cost_per_hour": "42.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "12",
                },
                {
                    "material_family": "titanium",
                    "thickness_mm": "1.6",
                    "speed_mm_per_second": "78",
                    "pierce_seconds": "0.65",
                    "assist_gas_cost_per_hour": "46.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "14",
                },
                {
                    "material_family": "titanium",
                    "thickness_mm": "3.175",
                    "speed_mm_per_second": "42",
                    "pierce_seconds": "1.15",
                    "assist_gas_cost_per_hour": "52.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "16",
                },
                # Copper / Brass (6kW Fiber)
                {
                    "material_family": "copper_brass",
                    "thickness_mm": "1.016",
                    "speed_mm_per_second": "145",
                    "pierce_seconds": "0.50",
                    "assist_gas_cost_per_hour": "26.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "10",
                },
                {
                    "material_family": "copper_brass",
                    "thickness_mm": "1.6",
                    "speed_mm_per_second": "95",
                    "pierce_seconds": "0.75",
                    "assist_gas_cost_per_hour": "28.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "12",
                },
                {
                    "material_family": "copper_brass",
                    "thickness_mm": "3.175",
                    "speed_mm_per_second": "45",
                    "pierce_seconds": "1.30",
                    "assist_gas_cost_per_hour": "34.00",
                    "speed_includes_dynamics": False,
                    "dynamics_allowance_seconds": "15",
                },
            ],
            "brake_defaults": {
                "seconds_per_hit": "9.5",
                "handling_seconds": "18",
                "inspection_seconds": "15",
                "setup_seconds": "1500",
                "machine_seconds_per_hit": "6.5",
            },
            "weld_defaults": [
                {
                    "process": "TIG",
                    "travel_speed_mm_per_second": "1.8",
                    "arc_on_factor": "0.35",
                    "fitup_seconds_per_part": "210",
                    "nonweld_labor_seconds": "75",
                    "nonweld_machine_seconds": "35",
                },
                {
                    "process": "MIG",
                    "travel_speed_mm_per_second": "3.5",
                    "arc_on_factor": "0.45",
                    "fitup_seconds_per_part": "135",
                    "nonweld_labor_seconds": "50",
                    "nonweld_machine_seconds": "25",
                },
                {
                    "process": "fiber_laser",
                    "travel_speed_mm_per_second": "12.0",
                    "arc_on_factor": "0.55",
                    "fitup_seconds_per_part": "90",
                    "nonweld_labor_seconds": "35",
                    "nonweld_machine_seconds": "20",
                },
            ],
            "secondary_defaults": {
                "deburr_seconds_per_part": "105",
                "hardware_insert_seconds": "8",
                "outside_service_lot_min_p50": "225",
                "outside_service_lot_min_p80": "375",
            },
        },
    }

    materials = [
        # Aluminum 5052-H32 & 6061-T6 (48x120 = 1219.2 x 3048 mm)
        {
            "sku_code": "AL-5052-040-48X120",
            "material_family": "aluminum",
            "alloy": "5052-H32",
            "spec": "AMS 4016 / ASTM B209",
            "form": "sheet",
            "gauge_label": '0.040"',
            "nominal_thickness_mm": "1.016",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "2680",
            "base_unit_price": "98.00",
            "freight_per_unit": "6.00",
            "scrap_credit_pct": "0.10",
            "is_stocked": True,
            "grain_restricted": False,
        },
        {
            "sku_code": "AL-5052-063-48X120",
            "material_family": "aluminum",
            "alloy": "5052-H32",
            "spec": "AMS 4016 / ASTM B209",
            "form": "sheet",
            "gauge_label": '0.063"',
            "nominal_thickness_mm": "1.6",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "2680",
            "base_unit_price": "138.00",
            "freight_per_unit": "8.00",
            "scrap_credit_pct": "0.10",
            "is_stocked": True,
            "grain_restricted": False,
        },
        {
            "sku_code": "AL-5052-090-48X120",
            "material_family": "aluminum",
            "alloy": "5052-H32",
            "spec": "AMS 4016 / ASTM B209",
            "form": "sheet",
            "gauge_label": '0.090"',
            "nominal_thickness_mm": "2.286",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "2680",
            "base_unit_price": "188.00",
            "freight_per_unit": "10.00",
            "scrap_credit_pct": "0.10",
            "is_stocked": True,
            "grain_restricted": False,
        },
        {
            "sku_code": "AL-5052-125-48X120",
            "material_family": "aluminum",
            "alloy": "5052-H32",
            "spec": "AMS 4016 / ASTM B209",
            "form": "sheet",
            "gauge_label": '0.125"',
            "nominal_thickness_mm": "3.175",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "2680",
            "base_unit_price": "248.00",
            "freight_per_unit": "12.00",
            "scrap_credit_pct": "0.10",
            "is_stocked": True,
            "grain_restricted": False,
        },
        {
            "sku_code": "AL-6061-063-48X120",
            "material_family": "aluminum",
            "alloy": "6061-T6",
            "spec": "AMS 4027 / ASTM B209",
            "form": "sheet",
            "gauge_label": '0.063"',
            "nominal_thickness_mm": "1.6",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "2700",
            "base_unit_price": "155.00",
            "freight_per_unit": "8.00",
            "scrap_credit_pct": "0.10",
            "is_stocked": True,
            "grain_restricted": False,
        },
        {
            "sku_code": "AL-6061-125-48X120",
            "material_family": "aluminum",
            "alloy": "6061-T6",
            "spec": "AMS 4027 / ASTM B209",
            "form": "sheet",
            "gauge_label": '0.125"',
            "nominal_thickness_mm": "3.175",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "2700",
            "base_unit_price": "285.00",
            "freight_per_unit": "12.00",
            "scrap_credit_pct": "0.10",
            "is_stocked": True,
            "grain_restricted": False,
        },
        {
            "sku_code": "AL-6061-188-48X120",
            "material_family": "aluminum",
            "alloy": "6061-T6",
            "spec": "AMS 4027 / ASTM B209",
            "form": "sheet",
            "gauge_label": '0.188"',
            "nominal_thickness_mm": "4.763",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "2700",
            "base_unit_price": "425.00",
            "freight_per_unit": "15.00",
            "scrap_credit_pct": "0.10",
            "is_stocked": True,
            "grain_restricted": False,
        },
        {
            "sku_code": "AL-6061-250-48X120",
            "material_family": "aluminum",
            "alloy": "6061-T6",
            "spec": "AMS 4027 / ASTM B209",
            "form": "plate",
            "gauge_label": '0.250"',
            "nominal_thickness_mm": "6.35",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "2700",
            "base_unit_price": "565.00",
            "freight_per_unit": "18.00",
            "scrap_credit_pct": "0.10",
            "is_stocked": True,
            "grain_restricted": False,
        },
        # Stainless Steel 304 & 316L (48x120)
        {
            "sku_code": "SS-304-18GA-48X120",
            "material_family": "stainless_steel",
            "alloy": "304 2B",
            "spec": "ASTM A240 / AMS 5513",
            "form": "sheet",
            "gauge_label": "18 GA",
            "nominal_thickness_mm": "1.214",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "8000",
            "base_unit_price": "245.00",
            "freight_per_unit": "12.00",
            "scrap_credit_pct": "0.08",
            "is_stocked": True,
            "grain_restricted": False,
        },
        {
            "sku_code": "SS-304-16GA-48X120",
            "material_family": "stainless_steel",
            "alloy": "304 2B",
            "spec": "ASTM A240 / AMS 5513",
            "form": "sheet",
            "gauge_label": "16 GA",
            "nominal_thickness_mm": "1.519",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "8000",
            "base_unit_price": "298.00",
            "freight_per_unit": "14.00",
            "scrap_credit_pct": "0.08",
            "is_stocked": True,
            "grain_restricted": False,
        },
        {
            "sku_code": "SS-304-14GA-48X120",
            "material_family": "stainless_steel",
            "alloy": "304 2B",
            "spec": "ASTM A240 / AMS 5513",
            "form": "sheet",
            "gauge_label": "14 GA",
            "nominal_thickness_mm": "1.897",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "8000",
            "base_unit_price": "368.00",
            "freight_per_unit": "16.00",
            "scrap_credit_pct": "0.08",
            "is_stocked": True,
            "grain_restricted": False,
        },
        {
            "sku_code": "SS-304-11GA-48X120",
            "material_family": "stainless_steel",
            "alloy": "304 2B",
            "spec": "ASTM A240 / AMS 5513",
            "form": "sheet",
            "gauge_label": "11 GA",
            "nominal_thickness_mm": "3.048",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "8000",
            "base_unit_price": "575.00",
            "freight_per_unit": "22.00",
            "scrap_credit_pct": "0.08",
            "is_stocked": True,
            "grain_restricted": False,
        },
        {
            "sku_code": "SS-316L-16GA-48X120",
            "material_family": "stainless_steel",
            "alloy": "316L 2B",
            "spec": "ASTM A240 / AMS 5507",
            "form": "sheet",
            "gauge_label": "16 GA",
            "nominal_thickness_mm": "1.519",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "8000",
            "base_unit_price": "395.00",
            "freight_per_unit": "14.00",
            "scrap_credit_pct": "0.08",
            "is_stocked": True,
            "grain_restricted": False,
        },
        # Carbon Steel A1008 CRS & A36 HRPO (48x120)
        {
            "sku_code": "CS-A1008-18GA-48X120",
            "material_family": "carbon_steel",
            "alloy": "A1008 CRS",
            "spec": "ASTM A1008",
            "form": "sheet",
            "gauge_label": "18 GA",
            "nominal_thickness_mm": "1.214",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "7850",
            "base_unit_price": "88.00",
            "freight_per_unit": "10.00",
            "scrap_credit_pct": "0.05",
            "is_stocked": True,
            "grain_restricted": False,
        },
        {
            "sku_code": "CS-A1008-16GA-48X120",
            "material_family": "carbon_steel",
            "alloy": "A1008 CRS",
            "spec": "ASTM A1008",
            "form": "sheet",
            "gauge_label": "16 GA",
            "nominal_thickness_mm": "1.519",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "7850",
            "base_unit_price": "104.00",
            "freight_per_unit": "12.00",
            "scrap_credit_pct": "0.05",
            "is_stocked": True,
            "grain_restricted": False,
        },
        {
            "sku_code": "CS-A1008-14GA-48X120",
            "material_family": "carbon_steel",
            "alloy": "A1008 CRS",
            "spec": "ASTM A1008",
            "form": "sheet",
            "gauge_label": "14 GA",
            "nominal_thickness_mm": "1.897",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "7850",
            "base_unit_price": "126.00",
            "freight_per_unit": "14.00",
            "scrap_credit_pct": "0.05",
            "is_stocked": True,
            "grain_restricted": False,
        },
        {
            "sku_code": "CS-A36-11GA-48X120",
            "material_family": "carbon_steel",
            "alloy": "A36 HRPO",
            "spec": "ASTM A36 / A1011",
            "form": "sheet",
            "gauge_label": "11 GA",
            "nominal_thickness_mm": "3.048",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "7850",
            "base_unit_price": "178.00",
            "freight_per_unit": "18.00",
            "scrap_credit_pct": "0.05",
            "is_stocked": True,
            "grain_restricted": False,
        },
        {
            "sku_code": "CS-A36-250-48X120",
            "material_family": "carbon_steel",
            "alloy": "A36 HRPO",
            "spec": "ASTM A36",
            "form": "plate",
            "gauge_label": '0.250"',
            "nominal_thickness_mm": "6.35",
            "sheet_width_mm": "1219.2",
            "sheet_height_mm": "3048",
            "density_kg_m3": "7850",
            "base_unit_price": "345.00",
            "freight_per_unit": "28.00",
            "scrap_credit_pct": "0.05",
            "is_stocked": True,
            "grain_restricted": False,
        },
        # Specialty Aerospace (36x96 = 914.4 x 2438.4 mm)
        {
            "sku_code": "TI-6AL4V-063-36X96",
            "material_family": "titanium",
            "alloy": "Ti-6Al-4V Gr5",
            "spec": "AMS 4911",
            "form": "sheet",
            "gauge_label": '0.063"',
            "nominal_thickness_mm": "1.6",
            "sheet_width_mm": "914.4",
            "sheet_height_mm": "2438.4",
            "density_kg_m3": "4430",
            "base_unit_price": "1480.00",
            "freight_per_unit": "45.00",
            "scrap_credit_pct": "0.05",
            "is_stocked": False,
            "grain_restricted": True,
        },
        {
            "sku_code": "CU-C110-063-36X96",
            "material_family": "copper_brass",
            "alloy": "C110 ETP",
            "spec": "ASTM B152",
            "form": "sheet",
            "gauge_label": '0.063"',
            "nominal_thickness_mm": "1.6",
            "sheet_width_mm": "914.4",
            "sheet_height_mm": "2438.4",
            "density_kg_m3": "8940",
            "base_unit_price": "640.00",
            "freight_per_unit": "25.00",
            "scrap_credit_pct": "0.15",
            "is_stocked": False,
            "grain_restricted": False,
        },
    ]

    return {
        "preset_id": "precision_fab_v1",
        "label": "Precision Aerospace & Sheet-Metal Fab Starter Pack",
        "description": (
            "Complete upper-tier precision sheet-metal shop RateBook (7 work centers, 23 laser speed curve anchors, "
            "AS9100D brake/weld/secondary defaults) + 20 stocked & specialty sheet SKUs across Aluminum, Stainless, "
            "Carbon Steel, Titanium, and Copper."
        ),
        "rate_book": rate_book,
        "materials": materials,
    }


def apply_precision_fab_starter_pack(
    db: Session,
    company_id: int,
    user: User,
    options: ApplyPrecisionFabStarterPack,
) -> Dict[str, Any]:
    """Install the Precision Fab RateBook and/or 20-SKU MaterialCatalog atomically with
    full required audit trail. Existing SKU codes are preserved unless ``overwrite_existing_skus`` is True."""
    pack = precision_fab_starter_pack_template()
    eff_date = options.effective_from or date.today()

    saved_rate_book: Optional[Dict[str, Any]] = None
    if options.install_rate_book:
        rb_data = pack["rate_book"]
        rb_payload = SaveFabricationRateBook(
            name=rb_data["name"],
            currency=rb_data["currency"],
            effective_from=eff_date,
            valid_until=None,
            calibration_status=options.calibration_status,
            rates=rb_data["rates"],
            evidence_note=rb_data["evidence_note"],
        )
        saved_rate_book = append_rate_book(db, company_id, user, rb_payload)

    created_materials: list[Dict[str, Any]] = []
    skipped_existing_skus: list[str] = []

    if options.install_materials:
        existing_latest = list_materials(db, company_id, page=1, per_page=500)["items"]
        existing_by_sku = {m["sku_code"].upper(): m for m in existing_latest}

        for m in pack["materials"]:
            sku_key = m["sku_code"].upper()
            existing = existing_by_sku.get(sku_key)
            if existing and not options.overwrite_existing_skus:
                skipped_existing_skus.append(m["sku_code"])
                continue
            mat_payload = SaveFabricationMaterialCatalogItem(
                key=existing["key"] if existing else None,
                expected_revision=existing["revision"] if existing else None,
                sku_code=m["sku_code"],
                material_family=m["material_family"],
                alloy=m["alloy"],
                spec=m["spec"],
                form=m["form"],
                gauge_label=m["gauge_label"],
                nominal_thickness_mm=Decimal(m["nominal_thickness_mm"]),
                sheet_width_mm=Decimal(m["sheet_width_mm"]),
                sheet_height_mm=Decimal(m["sheet_height_mm"]),
                density_kg_m3=Decimal(m["density_kg_m3"]),
                currency="USD",
                base_unit_price=Decimal(m["base_unit_price"]),
                alloy_surcharge=Decimal("0"),
                freight_per_unit=Decimal(m["freight_per_unit"]),
                scrap_credit_pct=Decimal(m["scrap_credit_pct"]),
                price_unit="sheet",
                effective_from=eff_date,
                supplier_name="US Metal Service Center Baseline",
                is_stocked=m["is_stocked"],
                grain_restricted=m["grain_restricted"],
                evidence_note=(
                    "Precision Fab Starter Pack (industry-standard US service-center sheet baseline; "
                    "verify against current distributor mill quotes)."
                ),
            )
            created_materials.append(append_material(db, company_id, user, mat_payload))

    return {
        "preset_id": pack["preset_id"],
        "effective_from": eff_date.isoformat(),
        "rate_book": saved_rate_book,
        "created_material_count": len(created_materials),
        "skipped_existing_sku_count": len(skipped_existing_skus),
        "skipped_existing_skus": skipped_existing_skus,
        "created_materials": created_materials,
    }
