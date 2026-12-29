"""Effective-dated RateBooks and normalized MaterialCatalog API for Fabrication Quoting."""

from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_company_id
from app.api.endpoints.fabrication_quotes import mutate, read_user, write_user
from app.db.database import get_db
from app.models.user import User
from app.schemas.fabrication_quote_catalog import (
    ApplyPrecisionFabStarterPack,
    SaveFabricationMaterialCatalogItem,
    SaveFabricationRateBook,
    SyncInventoryPricingRequest,
)
from app.services import fabrication_quote_catalog_service as catalog_service

router = APIRouter()


@router.get("/rate-books/industry-guardrail-template")
def get_industry_guardrail_template(user: User = Depends(read_user)):
    """Read-only starter template explicitly tagged uncalibrated_guardrail (never auto-saved)."""
    return catalog_service.industry_guardrail_rate_book_template()


@router.get("/presets/precision-fab")
def get_precision_fab_starter_pack(user: User = Depends(read_user)):
    """Read-only precision aerospace/sheet-metal fab RateBook + 20-SKU MaterialCatalog starter pack."""
    return catalog_service.precision_fab_starter_pack_template()


@router.post("/presets/precision-fab/apply")
def apply_precision_fab_starter_pack(
    value: ApplyPrecisionFabStarterPack,
    db: Session = Depends(get_db),
    user: User = Depends(write_user),
    company_id: int = Depends(get_current_company_id),
):
    """Atomically install the Precision Fab RateBook and/or 20-SKU sheet MaterialCatalog with full audit trail."""
    return mutate(db, catalog_service.apply_precision_fab_starter_pack, company_id, user, value)


@router.get("/rate-books/active")
def get_active_rate_book(
    as_of: date | None = Query(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(read_user),
    company_id: int = Depends(get_current_company_id),
):
    return catalog_service.resolve_active_rate_book(db, company_id, as_of=as_of)


@router.get("/rate-books")
def list_rate_books(
    as_of: date | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=100, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(read_user),
    company_id: int = Depends(get_current_company_id),
):
    return catalog_service.list_rate_books(db, company_id, as_of=as_of, page=page, per_page=per_page)


@router.get("/rate-books/{key}/revisions")
def list_rate_book_revisions(
    key: UUID,
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=100, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(read_user),
    company_id: int = Depends(get_current_company_id),
):
    return catalog_service.list_rate_book_revisions(db, company_id, str(key), page=page, per_page=per_page)


@router.post("/rate-books")
def save_rate_book(
    value: SaveFabricationRateBook,
    db: Session = Depends(get_db),
    user: User = Depends(write_user),
    company_id: int = Depends(get_current_company_id),
):
    return mutate(db, catalog_service.append_rate_book, company_id, user, value)


@router.get("/materials")
def list_quote_catalog_materials(
    material_family: str | None = Query(default=None, max_length=64),
    alloy: str | None = Query(default=None, max_length=64),
    stocked_only: bool = Query(default=False),
    as_of: date | None = Query(default=None),
    use_inventory_pricing: bool = Query(default=True),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=100, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(read_user),
    company_id: int = Depends(get_current_company_id),
):
    return catalog_service.list_materials(
        db,
        company_id,
        material_family=material_family,
        alloy=alloy,
        stocked_only=stocked_only,
        as_of=as_of,
        use_inventory_pricing=use_inventory_pricing,
        page=page,
        per_page=per_page,
    )


@router.post("/materials/sync-inventory-pricing")
def sync_quote_catalog_inventory_pricing(
    value: SyncInventoryPricingRequest,
    db: Session = Depends(get_db),
    user: User = Depends(write_user),
    company_id: int = Depends(get_current_company_id),
):
    """Snapshot live ERP inventory material prices into MaterialCatalog revisions and optionally
    import stocked sheet/plate Parts not yet in the quoting catalog."""
    if value.dry_run:
        return catalog_service.sync_inventory_pricing(db, company_id, user, value)
    return mutate(db, catalog_service.sync_inventory_pricing, company_id, user, value)


@router.get("/materials/{key}/revisions")
def list_quote_catalog_material_revisions(
    key: UUID,
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=100, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(read_user),
    company_id: int = Depends(get_current_company_id),
):
    return catalog_service.list_material_revisions(db, company_id, str(key), page=page, per_page=per_page)


@router.post("/materials")
def save_quote_catalog_material(
    value: SaveFabricationMaterialCatalogItem,
    db: Session = Depends(get_db),
    user: User = Depends(write_user),
    company_id: int = Depends(get_current_company_id),
):
    return mutate(db, catalog_service.append_material, company_id, user, value)
