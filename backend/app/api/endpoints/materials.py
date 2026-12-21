from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ValidationError
from sqlalchemy import or_
from sqlalchemy.orm import Session, selectinload

from app.api.deps import get_current_company_id, get_current_user, require_role
from app.api.endpoints.parts import (
    PartCsvImportError,
    _parse_bool,
    _parse_float,
    _parse_int,
    _part_to_response,
    assert_backflush_change_allowed,
)
from app.db.database import get_db
from app.models.bom import BOM, BOMItem
from app.models.part import MATERIAL_SUPPLY_PART_TYPES, Part, PartType, UnitOfMeasure, is_material_supply_part_type
from app.models.user import User, UserRole
from app.schemas.master_data_guardrails import (
    MaterialSkuBuildRequest,
    MaterialSkuBuildResponse,
    NearDuplicateResponse,
    SkuMatchResponse,
    SkuMatchRow,
)
from app.schemas.part import PartCreate, PartResponse, PartUpdate
from app.services.audit_service import AuditService
from app.services.import_service import ImportFileError, parse_import_file
from app.services.material_sku_builder import build_material_sku
from app.services.part_customer_link_service import apply_customer_link
from app.services.part_number_resolver import find_part_number_conflict
from app.services.part_revision_service import assert_revision_unchanged, hard_delete_history_refusal
from app.services.sku_matcher import near_duplicates, rank_sku_matches
from app.services.supplier_approval_service import parse_scope

router = APIRouter()


class MaterialCsvImportResponse(BaseModel):
    imported_count: int
    skipped_count: int
    total_rows: int
    created_ids: List[int]
    errors: List[PartCsvImportError]
    dry_run: bool = False


def _require_material_type(part_type) -> None:
    if not is_material_supply_part_type(part_type):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Materials must be purchased, raw_material, hardware, or consumable.",
        )


@router.get("/", response_model=List[PartResponse], summary="List materials and supplies")
def list_materials(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    search: Optional[str] = Query(
        None, description="Search in item number, name, description, or supplier/customer number"
    ),
    part_type: Optional[PartType] = Query(None, description="Filter by material/supply type"),
    active_only: bool = Query(True),
    include_deleted: bool = Query(False, description="Include soft-deleted items (admin only)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    query = (
        db.query(Part)
        .filter(Part.company_id == company_id, Part.part_type.in_(MATERIAL_SUPPLY_PART_TYPES))
        .options(selectinload(Part.inventory_items))
    )

    if not (include_deleted and current_user.role == UserRole.ADMIN):
        query = query.filter(Part.is_deleted == False)
    if active_only:
        query = query.filter(Part.is_active == True)
    if part_type:
        _require_material_type(part_type)
        query = query.filter(Part.part_type == part_type)
    if search:
        search_filter = f"%{search}%"
        query = query.filter(
            or_(
                Part.part_number.ilike(search_filter),
                Part.name.ilike(search_filter),
                Part.description.ilike(search_filter),
                Part.customer_part_number.ilike(search_filter),
            )
        )

    parts = query.order_by(Part.part_number).offset(skip).limit(limit).all()
    return [response for part in parts if (response := _part_to_response(part))]


def _material_candidates(db: Session, company_id: int, *, include_inactive: bool = True):
    query = db.query(Part).filter(
        Part.company_id == company_id,
        Part.part_type.in_(MATERIAL_SUPPLY_PART_TYPES),
        Part.is_deleted == False,  # noqa: E712
    )
    if not include_inactive:
        query = query.filter(Part.is_active == True)  # noqa: E712
    return query.all()


def _match_rows(matches) -> List[SkuMatchRow]:
    return [
        SkuMatchRow(
            part_id=match.part_id,
            part_number=match.part_number,
            name=match.name,
            score=match.score,
            reason=match.reason,
        )
        for match in matches
    ]


@router.get("/sku-match", response_model=SkuMatchResponse, summary="Fuzzy-match a material SKU")
def match_material_sku(
    q: str = Query(..., min_length=1, max_length=100, description="SKU or name fragment to match"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Rank this company's live material SKUs against a typed fragment. Pure read."""
    matches = rank_sku_matches(
        query_sku=q,
        query_name=q,
        candidates=_material_candidates(db, company_id),
        limit=12,
    )
    return SkuMatchResponse(query=q, matches=_match_rows(matches))


@router.get("/near-duplicates", response_model=NearDuplicateResponse, summary="Warn on near-duplicate material SKUs")
def material_near_duplicates(
    part_number: str = Query(..., min_length=1, max_length=100),
    name: str = Query("", max_length=255),
    exclude_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Near-duplicate warning for create and edit. Does not refuse the write."""
    matches = near_duplicates(
        query_sku=part_number,
        query_name=name,
        candidates=_material_candidates(db, company_id),
        exclude_id=exclude_id,
    )
    return NearDuplicateResponse(part_number=part_number, name=name, matches=_match_rows(matches))


@router.post("/sku-builder", response_model=MaterialSkuBuildResponse, summary="Build a suggested material SKU")
def preview_material_sku(
    payload: MaterialSkuBuildRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Suggest a part number and name from stock fields. Writes nothing."""
    try:
        built = build_material_sku(
            stock_form=payload.stock_form,
            alloy=payload.alloy,
            thickness=payload.thickness,
            width=payload.width,
            length=payload.length,
            size=payload.size,
            finish=payload.finish,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    matches = near_duplicates(
        query_sku=built.part_number,
        query_name=built.name,
        candidates=_material_candidates(db, company_id),
    )
    return MaterialSkuBuildResponse(
        part_number=built.part_number,
        name=built.name,
        part_type=built.part_type,
        unit_of_measure=built.unit_of_measure,
        description=built.description,
        near_duplicates=_match_rows(matches),
    )


@router.post("/", response_model=PartResponse, status_code=status.HTTP_201_CREATED, summary="Create material or supply")
def create_material(
    material_in: PartCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    _require_material_type(material_in.part_type)
    # The SAME availability gate POST /parts/ uses -- these two doors mint rows in the
    # same `parts` table under the same unique constraint, so a check either one lacks
    # is a hole in both. Covers a live holder, a SOFT-DELETED one (the constraint has no
    # partial predicate, so a tombstone still owns its number and a live-only probe used
    # to fall through to a 500), and a RETIRED number from a renumber -- re-issuing one
    # of those would make old paperwork resolve to the wrong physical article.
    conflict = find_part_number_conflict(db, company_id, material_in.part_number)
    if conflict:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=conflict.detail)

    data = material_in.model_dump()
    part_type_val = data.get("part_type")
    data["part_type"] = part_type_val.value if hasattr(part_type_val, "value") else str(part_type_val).strip().lower()
    uom_val = data.get("unit_of_measure")
    data["unit_of_measure"] = uom_val.value if hasattr(uom_val, "value") else str(uom_val).strip().lower()
    # Same customer-link rule as POST /parts/ (same table): a live same-company customer (404),
    # customer_name written from it (422 on a mismatch).
    apply_customer_link(db, company_id, data)

    material = Part(**data, created_by=current_user.id)
    material.company_id = company_id
    db.add(material)
    db.flush()  # assign PK without committing so the audit row carries resource_id

    AuditService(db, current_user, request).log_create(
        "material", material.id, material.part_number, new_values=material
    )
    db.commit()
    db.refresh(material)
    return material


@router.post("/import-csv", response_model=MaterialCsvImportResponse)
async def import_materials_csv(
    request: Request,
    file: UploadFile = File(...),
    dry_run: bool = Query(False, description="Validate only; no rows are written"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Import material/supply master records from CSV or XLSX with row-level errors."""
    content = await file.read()
    # Parse + import are CPU/DB-bound sync work; run them in the threadpool so a
    # large upload can't stall the event loop (the request-scoped Session/audit
    # are used sequentially from one worker thread — same as a sync endpoint).
    try:
        table = await run_in_threadpool(
            parse_import_file, file.filename, content, required_columns={"part_number", "name", "part_type"}
        )
    except ImportFileError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _run_import() -> MaterialCsvImportResponse:
        existing_part_numbers = {
            (value or "").strip().upper()
            for (value,) in db.query(Part.part_number).filter(Part.company_id == company_id).all()
        }

        audit = AuditService(db, current_user, request)
        errors: List[PartCsvImportError] = []
        created_ids: List[int] = []
        total_rows = 0
        accepted_count = 0

        for row_number, row in table.iter_rows():
            total_rows += 1
            part_number = row.get("part_number", "").upper()
            part_type = (row.get("part_type", "") or "").strip().lower()

            try:
                if not part_number:
                    raise ValueError("part_number is required")
                if part_number in existing_part_numbers:
                    raise ValueError("Material number already exists")
                if not is_material_supply_part_type(part_type):
                    raise ValueError("part_type must be purchased, raw_material, hardware, or consumable")

                material_in = PartCreate(
                    part_number=part_number,
                    revision=row.get("revision") or "A",
                    name=row.get("name", ""),
                    description=row.get("description") or None,
                    part_type=part_type,
                    unit_of_measure=row.get("unit_of_measure") or row.get("uom") or UnitOfMeasure.EACH.value,
                    standard_cost=_parse_float(row.get("standard_cost", ""), "standard_cost"),
                    material_cost=_parse_float(row.get("material_cost", ""), "material_cost"),
                    labor_cost=_parse_float(row.get("labor_cost", ""), "labor_cost"),
                    overhead_cost=_parse_float(row.get("overhead_cost", ""), "overhead_cost"),
                    lead_time_days=_parse_int(row.get("lead_time_days", ""), "lead_time_days"),
                    safety_stock=_parse_float(row.get("safety_stock", ""), "safety_stock"),
                    reorder_point=_parse_float(row.get("reorder_point", ""), "reorder_point"),
                    reorder_quantity=_parse_float(row.get("reorder_quantity", ""), "reorder_quantity"),
                    is_critical=_parse_bool(row.get("is_critical", ""), False),
                    requires_inspection=_parse_bool(row.get("requires_inspection", ""), True),
                    inspection_requirements=row.get("inspection_requirements") or None,
                    customer_name=row.get("customer_name") or None,
                    customer_part_number=row.get("customer_part_number") or None,
                    drawing_number=row.get("drawing_number") or None,
                )
                is_active = _parse_bool(row.get("is_active", ""), True)
                # Optional ASL scope column (slug or QL 7.4 label). Not on PartCreate -- set on
                # the row below -- so it stays a materials-import / PUT-only field.
                supply_scope = parse_scope(row.get("supply_scope"))
            except (ValueError, ValidationError) as exc:
                errors.append(PartCsvImportError(row=row_number, part_number=part_number or None, reason=str(exc)))
                continue

            if dry_run:
                existing_part_numbers.add(part_number)
                accepted_count += 1
                continue

            try:
                material = Part(**material_in.model_dump(), created_by=current_user.id)
                material.company_id = company_id
                material.is_active = is_active
                material.supply_scope = supply_scope
                material.status = row.get("status") or "active"
                db.add(material)
                db.flush()
                audit.log_create(
                    "material", material.id, material.part_number, new_values=material, extra_data={"source": "import"}
                )
                db.commit()
                db.refresh(material)
            except Exception as exc:
                db.rollback()
                errors.append(PartCsvImportError(row=row_number, part_number=part_number, reason=str(exc)))
                continue

            existing_part_numbers.add(material.part_number.upper())
            created_ids.append(material.id)
            accepted_count += 1

        return MaterialCsvImportResponse(
            imported_count=accepted_count,
            skipped_count=len(errors),
            total_rows=total_rows,
            created_ids=created_ids,
            errors=errors,
            dry_run=dry_run,
        )

    return await run_in_threadpool(_run_import)


@router.get("/{material_id}", response_model=PartResponse)
def get_material(
    material_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    material = (
        db.query(Part)
        .filter(Part.id == material_id, Part.company_id == company_id, Part.part_type.in_(MATERIAL_SUPPLY_PART_TYPES))
        .first()
    )
    if not material:
        raise HTTPException(status_code=404, detail="Material not found")
    return material


@router.put("/{material_id}", response_model=PartResponse)
def update_material(
    material_id: int,
    material_in: PartUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Update a material or supply.

    This handler writes the SAME ``parts`` table as ``PUT /parts/{part_id}`` through the
    SAME ``PartUpdate`` schema, so it runs the SAME shared backflush refusal gate —
    imported, not re-implemented. A gate in one of the two files would not be a gate.
    The two doors OVERLAP on rows and that is deliberate: this lookup is scoped to
    ``MATERIAL_SUPPLY_PART_TYPES``, while ``update_part`` resolves any part in the company
    (a BOM component drill-through lands on the parts page for a ``purchased`` row, and
    that page has to be able to save). What each door refuses is the CLASS CHANGE, not the
    edit — here, ``_require_material_type`` **400**s any engineering ``part_type``, so this
    handler can never convert a material row into a produced one. ``update_part`` reaches
    the same rows and permits that conversion, but only through the shared
    ``material_tie_part_gate.assert_part_type_change_allowed``, which refuses **409** while
    OPEN work-order material ties on UNFINISHED work orders still stand against the part.

    For the same reason the audit row is logged as ``resource_type="part"``, not
    ``"material"``: it is a ``parts`` row, and an auditor asking "who armed automatic BOM
    backflush" filters ONE resource type. Splitting one table's control-change trail
    across two type values by which URL was used is a query nobody would think to write.
    ``create_material`` / ``delete_material`` still log ``"material"`` — only the door that
    can carry this flag was normalised.
    """
    material = (
        db.query(Part)
        .filter(Part.id == material_id, Part.company_id == company_id, Part.part_type.in_(MATERIAL_SUPPLY_PART_TYPES))
        .first()
    )
    if not material:
        raise HTTPException(status_code=404, detail="Material not found")

    audit = AuditService(db, current_user, request)
    old_values = {c.key: getattr(material, c.key) for c in material.__table__.columns}

    update_data = material_in.model_dump(exclude_unset=True)
    # The SAME two gates as ``parts.update_part``, imported, because this door writes the same
    # rows: a CHANGED revision is 409 (POST /parts/{id}/revision is the one door; an unchanged one
    # is dropped from the payload), and the customer link is validated like the parts door's.
    assert_revision_unchanged(material, update_data)
    apply_customer_link(db, company_id, update_data, part=material)
    # BEFORE the first setattr: a refusal must leave the row untouched. See the identical
    # call in ``parts.update_part`` for why that order is sound today and what would break
    # it (a ``PartUpdate`` field that readiness reads off the SUBJECT part).
    backflush_extra = assert_backflush_change_allowed(db, material, update_data, company_id=company_id)
    for field, value in update_data.items():
        if field == "part_type":
            if hasattr(value, "value"):
                value = str(value.value).strip().lower()
            elif isinstance(value, str):
                value = value.strip().lower()
            _require_material_type(value)
        if field == "unit_of_measure":
            if hasattr(value, "value"):
                value = str(value.value).strip().lower()
            elif isinstance(value, str):
                value = value.strip().lower()
        setattr(material, field, value)

    audit.log_update(
        # "part", not "material": same table, same shared gate — see the docstring.
        "part",
        material.id,
        material.part_number,
        old_values=old_values,
        new_values=material,
        extra_data=backflush_extra,
    )
    db.commit()
    db.refresh(material)
    return material


@router.delete("/{material_id}")
def delete_material(
    material_id: int,
    request: Request,
    hard_delete: bool = Query(False, description="Permanently delete the record (admin only, use with caution)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
):
    material = (
        db.query(Part)
        .filter(Part.id == material_id, Part.company_id == company_id, Part.part_type.in_(MATERIAL_SUPPLY_PART_TYPES))
        .first()
    )
    if not material:
        raise HTTPException(status_code=404, detail="Material not found")

    audit = AuditService(db, current_user, request)

    if hard_delete:
        from app.models.work_order import WorkOrder

        wo_count = db.query(WorkOrder).filter(WorkOrder.part_id == material_id).count()
        # DELIBERATELY blind to ``BOM.is_deleted`` (and to ``is_active``): this is a
        # referential-integrity probe for a PHYSICAL delete, not a business read. A
        # soft-deleted BOM row still exists and still holds a real foreign key to this
        # part, and ``delete_bom`` retains its lines on purpose, so hard-deleting the
        # part underneath it would orphan both. Filtering here would make the guard
        # weaker, not more correct.
        bom_count = db.query(BOM).filter(BOM.part_id == material_id).count()
        bom_item_count = db.query(BOMItem).filter(BOMItem.component_part_id == material_id).count()

        if wo_count > 0 or bom_count > 0 or bom_item_count > 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot hard delete: Material has {wo_count} work orders, {bom_count} BOMs, {bom_item_count} BOM references",
            )

        from app.services.quality_record_service import car_reference_count, car_reference_refusal

        car_refusal = car_reference_refusal(car_reference_count(db, company_id, part_id=material_id), "Material")
        if car_refusal is not None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=car_refusal)

        history_refusal = hard_delete_history_refusal(db, company_id, material_id, "Material")
        if history_refusal is not None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=history_refusal)

        audit.log_delete("material", material.id, material.part_number)
        db.delete(material)
        db.commit()
        return {"message": "Material permanently deleted"}

    # Record the pre-delete activity BEFORE the mask write, exactly as ``delete_part``
    # does -- reversed, this always records False. ``parts`` has TWO soft-delete doors
    # (this one and ``DELETE /parts/{id}``) writing the same rows, and only ONE restore
    # door (``POST /parts/{id}/restore``, since ``materials.py`` has no restore verb of
    # its own). So a material deleted here is restored by code that reads this sidecar:
    # if this door did not write it, every material would restore INACTIVE regardless of
    # how it was switched at delete time -- safe in direction, but a silent behaviour
    # change and a lie about what the record said. Both doors must agree.
    #
    # ``is_active = False`` stays a deliberate SECOND layer over the ``is_deleted``
    # tombstone (invariant 3). The tempting shortcut -- stop writing the mask so the
    # restore has nothing to put back -- is a security regression, not a simplification.
    material.is_active_before_delete = material.is_active
    material.soft_delete(current_user.id)
    material.is_active = False
    material.status = "obsolete"
    audit.log_delete("material", material.id, material.part_number, soft_delete=True)
    db.commit()
    return {"message": "Material marked as deleted (soft delete)", "can_restore": True}
