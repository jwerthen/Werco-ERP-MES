import enum
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ValidationError
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.exc import StaleDataError

from app.api.audit_guard import required_audit
from app.api.deps import (
    get_audit_service,
    get_current_active_user,
    get_current_company_id,
    get_current_user,
    require_role,
    require_role_or_engineering,
)
from app.core.time_utils import to_utc_iso
from app.db.database import atomic_transaction, get_db
from app.db.tenant_filter import tenant_query
from app.models.part import ENGINEERING_PART_TYPES, Part, PartType, UnitOfMeasure, is_engineering_part_type
from app.models.user import User, UserRole
from app.schemas.backflush_preview import BackflushDiagnostic, PartBackflushReadinessResponse
from app.schemas.bom_revision import (
    BOMRevisionCopyRequest,
    BOMRevisionCopyResponse,
    CustomerRevisionRequest,
    CustomerRevisionResponse,
)
from app.schemas.laser_nest_part import PartNestListResponse
from app.schemas.part import PartCreate, PartResponse, PartUpdate
from app.schemas.part_activation import PartActivateRequest, PartActivationResponse, PartDeactivateRequest
from app.schemas.part_history import PartHistoryCategory, PartHistoryResponse
from app.schemas.part_renumber import (
    PartRenumberImpactResponse,
    PartRenumberRequest,
    PartRenumberResponse,
    RenumberDiagnosticSchema,
    SheetSpecDeltaSchema,
)
from app.schemas.part_revision import (
    PartCustomerLinkCandidate,
    PartRevisionBumpRequest,
    PartRevisionBumpResponse,
    PartRevisionCarryPreviewResponse,
    PartRevisionResponse,
)
from app.schemas.part_where_used import PartWhereUsedResponse, PartWhereUsedRow
from app.services import bom_revision_service, part_same_as_service
from app.services.audit_service import AuditService
from app.services.bom_component_scope import active_bom_component_part_ids
from app.services.completion_inventory_service import (
    BACKFLUSH_BLOCKING,
    backflush_readiness_for_part,
    backflush_refusal_sentence,
)
from app.services.import_service import ImportFileError, parse_import_file
from app.services.inventory_combine_service import ACTIVE_PART_STATUS, OBSOLETE_PART_STATUS, part_total_on_hand
from app.services.laser_nest_parts_read_service import list_part_nests
from app.services.material_tie_part_gate import assert_part_type_change_allowed
from app.services.part_customer_link_service import apply_customer_link, customer_link_candidates
from app.services.part_history_service import list_part_history
from app.services.part_number_resolver import find_part_number_conflict, resolve_part_by_number
from app.services.part_number_service import generate_werco_part_number, normalize_description
from app.services.part_renumber_service import audit_extra_data, build_renumber_impact, renumber_part
from app.services.part_revision_service import REQUIRED_AUDIT_DETAIL as REVISION_REQUIRED_AUDIT_DETAIL
from app.services.part_revision_service import (
    assert_revision_unchanged,
    bump_part_revision,
    hard_delete_history_refusal,
    list_part_revisions,
    lock_live_part_or_404,
    revision_carry_preview,
)
from app.services.part_where_used import live_where_used_parent_numbers, live_where_used_rows

router = APIRouter()


def assert_backflush_change_allowed(
    db: Session,
    part: Part,
    update_data: Dict[str, Any],
    *,
    company_id: int,
) -> Optional[Dict[str, Any]]:
    """THE refusal gate behind ``Part.backflush_components``. Shared by parts AND materials.

    ``PUT /materials/{id}`` is a byte-identical ``setattr`` loop over the SAME
    ``PartUpdate`` schema, writing the SAME ``parts`` rows, so a gate implemented in only
    one of the two files is not a gate at all. It lives here and is imported there, the
    way ``_part_to_response`` already is.

    Turning this flag on is a permanent, shop-wide policy change: from then on, completing
    a work order for the part moves its BOM components out of stock automatically, forever,
    and writes the lots it drew onto the as-built record. If the BOM or routing cannot be
    resolved cleanly, that automation issues the WRONG material -- so the flip is refused
    (**409**) while any BLOCKING readiness diagnostic stands.

    ``detail`` is a **plain string**: the blocker sentences joined with a space. The Axios
    interceptor renders a server ``detail`` verbatim, and the whole point of the refusal is
    that a human reads it and goes and fixes a BOM line. The STRUCTURED list lives on
    ``GET /parts/{id}/backflush-readiness``, which the UI calls first.

    **The gate runs only when the request actually turns the flag ON.** Turning it OFF is
    always allowed (stopping automatic consumption can never issue wrong material), and a
    request that re-states the flag's current value changes nothing and is not gated.

    Returns the ``extra_data`` to hang on the part-update audit row when the flag really
    moved, else ``None``. The flag itself already lands in that row's ``changes`` map
    (both sides of the diff enumerate model columns, and ``backflush_components`` is one);
    what this adds is the READINESS VERDICT that authorised the flip, which is not
    otherwise reconstructable after the BOM has since been edited.

    **The audit trail of a flip is queried as ``resource_type='part'``, from BOTH doors.**
    ``update_material`` logs this row under ``resource_type="part"`` rather than
    ``"material"`` for exactly that reason: the two handlers write the same ``parts`` rows
    through the same gate, and an auditor asking "who armed automatic stock movement, and
    when" must not have to know which URL was used. The recipe is: ``resource_type='part'``
    AND ``action='UPDATE'`` AND ``extra_data->>'backflush_readiness' IS NOT NULL``.

    ACCEPTED RESIDUALS -- recorded here rather than designed around, because the owner
    chose the ordinary part-edit field over a dedicated reasoned verb:

    * **Supervisor-tier.** The gate on ``PUT /parts/{id}`` and ``PUT /materials/{id}`` is
      ``[ADMIN, MANAGER, SUPERVISOR]`` -- the same permission as editing a description.
    * **No reason is captured.** Every other control change in this series (RETURN, untie,
      receiving void) requires a written reason; this one records the readiness verdict
      instead.
    * **Concurrent flips never 409.** ``Part`` maps NO ``version`` column (migration 004
      versioned the table, the model never mapped it), ``PartUpdate.version`` is required
      but written onto an unmapped attribute by the setattr loop, and
      ``_part_to_response`` returns a hard-coded ``0``. Optimistic locking on parts is
      cosmetic; last write wins.
    * **``scripts/seed_data.py`` splats ``Part(**data)``** and can therefore set the column
      with no code change, bypassing this gate. Not a production path.
    * **The create/delete rows on the materials router still log ``"material"``.** Only
      the UPDATE door was normalised, because only it can carry this flag; reconstructing
      a material record's FULL history still means querying both resource types, exactly
      as it did before.

    NOT a residual, closed rather than accepted: a SOFT-DELETED part cannot be armed. The
    ``PUT`` lookups filter ``company_id`` only, so a deleted part is still reachable by id,
    but ``backflush_readiness_for_part`` raises a blocking ``deleted_part`` diagnostic and
    this gate refuses on it -- through both doors, with no change to a lookup four other
    handlers share.
    """
    if "backflush_components" not in update_data:
        return None
    requested = bool(update_data["backflush_components"])
    if requested == bool(part.backflush_components):
        # No state change -> nothing to gate and nothing to record. (Re-stating the
        # current value must not be able to fail: a client PUTting a whole form back
        # would otherwise be refused for a BOM defect it is not introducing.)
        return None

    checked_at = to_utc_iso(datetime.utcnow())
    if not requested:
        return {
            "backflush_components": False,
            "backflush_readiness": "not_evaluated_disable",
            "backflush_readiness_checked_at": checked_at,
        }

    diagnostics = backflush_readiness_for_part(db, part, company_id=company_id)
    blockers = [d for d in diagnostics if d.severity == BACKFLUSH_BLOCKING]
    if blockers:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=" ".join(backflush_refusal_sentence(part.part_number, d) for d in blockers),
        )
    return {
        "backflush_components": True,
        "backflush_readiness": "clean",
        "backflush_readiness_checked_at": checked_at,
        # Blockers cannot be present (we would have raised), but filter on severity
        # anyway so the key means what it says regardless of what runs above it.
        "backflush_readiness_advisories": [d.code for d in diagnostics if d.severity != BACKFLUSH_BLOCKING],
    }


class PartItemGroup(str, enum.Enum):
    ENGINEERING = "engineering"
    MATERIALS = "materials"
    ALL = "all"


class PartCsvImportError(BaseModel):
    row: int
    part_number: Optional[str] = None
    reason: str


class PartCsvImportResponse(BaseModel):
    imported_count: int
    skipped_count: int
    total_rows: int
    created_ids: List[int]
    errors: List[PartCsvImportError]
    dry_run: bool = False


def _parse_bool(value: str, default: bool = False) -> bool:
    if value == "":
        return default
    normalized = value.strip().lower()
    if normalized in {"true", "1", "yes", "y", "active"}:
        return True
    if normalized in {"false", "0", "no", "n", "inactive"}:
        return False
    raise ValueError(f"Invalid boolean value '{value}'")


def _parse_float(value: str, field_name: str, default: float = 0.0) -> float:
    if value == "":
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a number") from exc


def _parse_int(value: str, field_name: str, default: int = 0) -> int:
    if value == "":
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be an integer") from exc


def _normalize_enum(value, fallback):
    if hasattr(value, "value"):
        return str(value.value).strip().lower()
    if isinstance(value, str):
        return value.strip().lower()
    return fallback


logger = logging.getLogger(__name__)


def _part_to_response(part: Part) -> Optional[PartResponse]:
    """Serialize a part for a list endpoint, or ``None`` if it cannot be represented.

    The ``None`` is not cosmetic: both list endpoints FILTER it out, so a part that
    fails here silently disappears from ``GET /parts/`` and ``GET /materials/`` --
    from every picker and search built on them -- while ``GET /parts/{id}`` still
    returns it. Real stock went missing this way (sheet/plate rows whose numbers carry
    spaces and inch marks, refused by an over-strict read contract until
    ``PartResponse`` relaxed ``part_number``).

    So the swallow stays -- one unrepresentable row must not 500 a whole catalog page
    -- but it no longer stays QUIET. Anything that lands in this log is a part the shop
    cannot see, and that is the only signal there will be.
    """
    try:
        part_type_val = _normalize_enum(part.part_type, PartType.MANUFACTURED.value)
        uom_val = _normalize_enum(part.unit_of_measure, UnitOfMeasure.EACH.value)
        return PartResponse(
            id=part.id,
            part_number=part.part_number or "",
            revision=part.revision or "A",
            name=part.name or "",
            description=part.description,
            part_type=PartType(part_type_val),
            unit_of_measure=UnitOfMeasure(uom_val),
            standard_cost=part.standard_cost or 0.0,
            material_cost=part.material_cost or 0.0,
            labor_cost=part.labor_cost or 0.0,
            overhead_cost=part.overhead_cost or 0.0,
            lead_time_days=part.lead_time_days or 0,
            safety_stock=part.safety_stock or 0.0,
            reorder_point=part.reorder_point or 0.0,
            reorder_quantity=part.reorder_quantity or 0.0,
            is_critical=part.is_critical or False,
            requires_inspection=part.requires_inspection if part.requires_inspection is not None else True,
            inspection_requirements=part.inspection_requirements,
            customer_id=part.customer_id,
            customer_name=part.customer_name,
            customer_part_number=part.customer_part_number,
            drawing_number=part.drawing_number,
            # LOAD-BEARING, not a field like the others. This helper hand-builds every
            # kwarg and is wrapped in ``except Exception: return None`` with the callers
            # filtering the ``None``s out -- so omitting a field here does not raise, it
            # makes the LIST endpoints report a stale default while ``GET /parts/{id}``
            # (which serialises the ORM object directly) reports the truth. Two endpoints
            # disagreeing about whether a part auto-consumes its BOM is exactly the kind
            # of divergence nobody notices until material has moved.
            backflush_components=bool(part.backflush_components),
            # Same load-bearing reason: a list that reported a stale ``False`` here would show a
            # customer-supplied part as one MRP plans purchases for.
            customer_supplied=bool(part.customer_supplied),
            supply_scope=part.supply_scope,
            is_active=part.is_active if part.is_active is not None else True,
            status=part.status or "active",
            created_at=part.created_at,
            updated_at=part.updated_at,
            version=0,
        )
    except Exception:
        logger.warning(
            "part_to_response failed; part is HIDDEN from list endpoints "
            "(part_id=%s, company_id=%s, part_number=%r)",
            getattr(part, "id", None),
            getattr(part, "company_id", None),
            getattr(part, "part_number", None),
            exc_info=True,
        )
        return None


@router.get("/", response_model=List[PartResponse], summary="List all parts")
def list_parts(
    skip: int = Query(0, ge=0, description="Number of records to skip for pagination"),
    limit: int = Query(100, ge=1, le=500, description="Maximum number of records to return"),
    search: Optional[str] = Query(
        None, description="Search in part number, name, description, or customer part number"
    ),
    part_type: Optional[PartType] = Query(
        None, description="Filter by part type (manufactured, purchased, assembly, raw_material)"
    ),
    item_group: PartItemGroup = Query(
        PartItemGroup.ENGINEERING,
        description="Catalog group to list: engineering, materials, or all",
    ),
    active_only: bool = Query(True, description="Only return active parts"),
    include_bom_components: bool = Query(True, description="Include parts used as active BOM components"),
    top_level_only: bool = Query(
        False,
        description=(
            "When true, omit parts referenced as component_part_id on any active, "
            "non-deleted BOM of this company. Same exclusion as include_bom_components=false."
        ),
    ),
    include_deleted: bool = Query(False, description="Include soft-deleted parts (admin only)"),
    customer_id: Optional[int] = Query(None, ge=1, description="Only parts linked to this customer record"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """
    Retrieve a list of parts with optional filtering and pagination.

    - **skip**: Number of records to skip (for pagination)
    - **limit**: Maximum number of records to return (max 500)
    - **search**: Text search across part number, name, description, and customer part number
    - **part_type**: Filter by type (manufactured, purchased, assembly, raw_material)
    - **active_only**: When true, only returns active parts (default: true)
    - **include_bom_components**: When false, omit parts used as components of an active,
      non-deleted BOM (default: true)
    - **top_level_only**: When true, omit those same BOM-component parts (default: false).
      Laser nest assembly pickers pass this with ``part_type=assembly`` so only main
      assemblies are offered.
    - **include_deleted**: Include soft-deleted parts (admin only, default: false)
    - **customer_id**: Only parts linked to this customer record (``parts.customer_id``). Free-text
      ``customer_name`` alone does not match; see ``GET /parts/customer-link-candidates``.

    Returns parts ordered by part number.
    """
    # ``Part.boms`` is deliberately NOT eager-loaded: nothing in the response reads it, and a part
    # can hold one BOM per revision (migration 144).
    query = db.query(Part).filter(Part.company_id == company_id).options(selectinload(Part.inventory_items))

    # Filter out soft-deleted unless explicitly requested by admin
    if not (include_deleted and current_user.role == UserRole.ADMIN):
        query = query.filter(Part.is_deleted == False)

    if active_only:
        query = query.filter(Part.is_active == True)

    if item_group == PartItemGroup.ENGINEERING:
        query = query.filter(Part.part_type.in_(ENGINEERING_PART_TYPES))
    elif item_group == PartItemGroup.MATERIALS:
        from app.models.part import MATERIAL_SUPPLY_PART_TYPES

        query = query.filter(Part.part_type.in_(MATERIAL_SUPPLY_PART_TYPES))

    if part_type:
        query = query.filter(Part.part_type == part_type)

    if customer_id is not None:
        # The query is already scoped to ``company_id``, so another company's customer id
        # simply matches nothing.
        query = query.filter(Part.customer_id == customer_id)

    if top_level_only or not include_bom_components:
        query = query.filter(~Part.id.in_(active_bom_component_part_ids(db, company_id)))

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

    # Also filter out parts with NULL part_type to prevent serialization errors
    query = query.filter(Part.part_type.isnot(None))

    parts = query.order_by(Part.part_number).offset(skip).limit(limit).all()

    return [response for part in parts if (response := _part_to_response(part))]


@router.post("/", response_model=PartResponse, status_code=status.HTTP_201_CREATED, summary="Create a new part")
def create_part(
    part_in: PartCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """
    Create a new part in the system.

    **Required roles**: Admin, Manager, or Supervisor

    The part number must be unique and will be automatically converted to uppercase.

    **Returns**: The created part with system-generated ID and timestamps.

    **Raises**:
    - 400: Part number already exists, belongs to a deleted part, or is a RETIRED number

    The availability check covers three holders, not one. The obvious live-part case;
    a SOFT-DELETED part, which still owns its number because
    ``uq_parts_company_part_number`` has no partial predicate (probing live rows only
    passed here and then died on the constraint -- and ``main.py`` has no
    ``IntegrityError`` handler, so that was a 500); and a RETIRED number from a
    renumber, which is the dangerous one. Re-issuing a retired number to a different
    article makes every old traveler and MTR bearing it resolve to the WRONG physical
    part, and resolution precedence works perfectly against you -- both answers look
    legitimate, so it is undetectable afterwards.

    It is also case-INSENSITIVE now (it was ``==``), matching the constraint's real
    reach once ``PartBase.uppercase_part_number`` has normalized the input.
    """
    conflict = find_part_number_conflict(db, company_id, part_in.part_number)
    if conflict:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=conflict.detail)

    data = part_in.model_dump()
    # Normalize enum inputs in case clients send uppercase values or enum objects.
    part_type_val = data.get("part_type")
    if hasattr(part_type_val, "value"):
        data["part_type"] = str(part_type_val.value).strip().lower()
    elif isinstance(part_type_val, str):
        data["part_type"] = part_type_val.strip().lower()

    if not is_engineering_part_type(data.get("part_type")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Engineering parts must be manufactured or assembly. Use the materials endpoint for supplies.",
        )

    uom_val = data.get("unit_of_measure")
    if hasattr(uom_val, "value"):
        data["unit_of_measure"] = str(uom_val.value).strip().lower()
    elif isinstance(uom_val, str):
        data["unit_of_measure"] = uom_val.strip().lower()

    # ``customer_id``: a live customer of this company (404), and the server writes
    # ``customer_name`` from it (a disagreeing client name is 422). Before the row exists.
    apply_customer_link(db, company_id, data)

    part = Part(**data, created_by=current_user.id)
    part.company_id = company_id
    db.add(part)
    db.flush()  # assign PK without committing so the audit row carries resource_id

    # Audit log (before the terminal commit so it persists atomically)
    audit = AuditService(db, current_user, request)
    audit.log_create("part", part.id, part.part_number, new_values=part)

    db.commit()
    db.refresh(part)

    return part


@router.post("/import-csv", response_model=PartCsvImportResponse)
async def import_parts_csv(
    request: Request,
    file: UploadFile = File(...),
    dry_run: bool = Query(False, description="Validate only; no rows are written"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Import part master records from CSV or XLSX with row-level errors."""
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

    def _run_import() -> PartCsvImportResponse:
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

            try:
                if not part_number:
                    raise ValueError("part_number is required")
                if part_number in existing_part_numbers:
                    raise ValueError("Part number already exists")
                if not is_engineering_part_type(row.get("part_type", "")):
                    raise ValueError("part_type must be manufactured or assembly")

                part_in = PartCreate(
                    part_number=part_number,
                    revision=row.get("revision") or "A",
                    name=row.get("name", ""),
                    description=row.get("description") or None,
                    part_type=row.get("part_type", ""),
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
            except (ValueError, ValidationError) as exc:
                errors.append(PartCsvImportError(row=row_number, part_number=part_number or None, reason=str(exc)))
                continue

            if dry_run:
                existing_part_numbers.add(part_number)
                accepted_count += 1
                continue

            try:
                part = Part(**part_in.model_dump(), created_by=current_user.id)
                part.company_id = company_id
                part.is_active = is_active
                part.status = row.get("status") or "active"
                db.add(part)
                db.flush()
                audit.log_create("part", part.id, part.part_number, new_values=part, extra_data={"source": "import"})
                db.commit()
                db.refresh(part)
            except Exception as exc:
                db.rollback()
                errors.append(PartCsvImportError(row=row_number, part_number=part_number, reason=str(exc)))
                continue

            existing_part_numbers.add(part.part_number.upper())
            created_ids.append(part.id)
            accepted_count += 1

        return PartCsvImportResponse(
            imported_count=accepted_count,
            skipped_count=len(errors),
            total_rows=total_rows,
            created_ids=created_ids,
            errors=errors,
            dry_run=dry_run,
        )

    return await run_in_threadpool(_run_import)


@router.get(
    "/customer-link-candidates",
    response_model=List[PartCustomerLinkCandidate],
    summary="Propose customer-record links for parts with free-text customer names",
)
def list_customer_link_candidates(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Unlinked parts whose free-text ``customer_name`` exactly matches a customer's name or code.

    A one-off report for linking pre-139 parts to their customer records: every live part of
    the active company with no ``customer_id`` whose ``customer_name`` equals a live customer's
    ``name`` or ``code``, ignoring case and surrounding whitespace. ``matched_on`` says which.
    Pure read: nothing is linked. Link a row with ``PUT /parts/{part_id}`` and ``customer_id``,
    which is audited like any other part edit.
    """
    return customer_link_candidates(db, company_id)


@router.get("/generate-number", summary="Generate Werco part number for raw material or hardware")
def generate_part_number(
    description: str = Query(..., min_length=3, description="Part description"),
    part_type: PartType = Query(..., description="Part type"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    if part_type not in [PartType.RAW_MATERIAL, PartType.HARDWARE, PartType.CONSUMABLE]:
        return {"suggested_part_number": None, "existing": False}

    normalized = " ".join(normalize_description(description).lower().split())
    existing = (
        db.query(Part)
        .filter(
            Part.company_id == company_id,
            Part.part_type == part_type,
            func.lower(func.trim(Part.description)) == normalized,
        )
        .first()
    )
    if existing:
        return {"suggested_part_number": existing.part_number, "existing": True}

    suggested = generate_werco_part_number(description, part_type.value)
    return {"suggested_part_number": suggested, "existing": False}


@router.get("/by-number/{part_number}", response_model=PartResponse)
def get_part_by_number(
    part_number: str,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get a part by part number, including a number the part used to carry.

    This endpoint's NAME is the promise the renumber feature makes -- "the old
    number still finds the part" -- so it resolves retired numbers
    (``part_number_aliases``) after live ones. Live always wins; see
    ``part_number_resolver``.

    A hit reached through a retired number sets the response header
    ``X-Resolved-From-Alias: <the number you asked for>``. A header rather than a
    response field so ``PartResponse`` stays exactly the shape every other parts
    endpoint returns -- an integration reading this endpoint can notice its
    spreadsheet is stale without any client needing to change to keep working.

    The lookup is now case-insensitive on both tiers (it was ``==``): mixed-case
    rows exist, because ``bom.py`` and ``po_upload.py`` construct ``Part(...)``
    directly and bypass ``PartBase.uppercase_part_number``.
    """
    resolution = resolve_part_by_number(db, company_id, part_number)
    if not resolution:
        raise HTTPException(status_code=404, detail="Part not found")
    if resolution.matched_alias:
        response.headers["X-Resolved-From-Alias"] = resolution.matched_alias
    return resolution.part


@router.get("/{part_id}", response_model=PartResponse)
def get_part(
    part_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get a specific part"""
    part = db.query(Part).filter(Part.id == part_id, Part.company_id == company_id).first()
    if not part:
        raise HTTPException(status_code=404, detail="Part not found")
    return part


@router.put("/{part_id}", response_model=PartResponse)
def update_part(
    part_id: int,
    part_in: PartUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR])),
    company_id: int = Depends(get_current_company_id),
):
    """Update a part.

    **Resolves ANY part in the company, engineering or material/supply** — deliberately.
    The BOM tab drills through to a component's part page, and BOM components are
    routinely ``purchased`` / ``raw_material``, so this is the edit door those pages
    reach; narrowing it to ``ENGINEERING_PART_TYPES`` would 404 every such save behind a
    "Part not found" that is not true, and would leave the Materials screen — which
    force-sends ``revision`` and ``is_critical`` on every save — as the only editor for a
    material row, quietly resetting revisions and clearing critical-characteristic flags
    (invariant 5). ``PUT /materials/{material_id}`` stays the material-shaped door; the
    two overlap on rows, and that is fine because what needed gating was never the EDIT.

    **What is gated is the CLASS CHANGE.** Reclassifying a material part that still
    carries OPEN work-order material ties **on an unfinished work order** into a produced
    one is refused **409** by the shared ``assert_part_type_change_allowed`` — the second
    half of the tie-time part-type gate, since the hazard (a tie whose part is something
    the shop produces, depleting finished goods at completion) is reachable by tying first
    and reclassifying after just as easily as by tying a produced part outright. Ties held
    by COMPLETE / CLOSED / CANCELLED work orders do **not** refuse it: they carry no live
    demand, and since nothing ever closes a tie at completion, counting them would block
    this edit forever on any part the shop has consumed. A ``part_type`` outside
    ``ENGINEERING_PART_TYPES`` is still refused **400** by this endpoint's own rule below.

    Turning ``backflush_components`` ON is refused with **409** (plain-string ``detail``:
    the blocker sentences joined) while this part's backflush readiness check reports any
    blocking diagnostic — see ``assert_backflush_change_allowed``, which is shared with
    ``PUT /materials/{material_id}`` because that endpoint writes the same rows.
    """
    # ``tenant_query`` rather than a hand-rolled ``company_id`` predicate — invariant 1's
    # helper, same rows, no behavior change.
    #
    # NO ``is_deleted == False`` FILTER, and that is the deliberate half of invariant 3's
    # "filter, or carry a comment saying why not". A soft-deleted part stays editable here
    # for two reasons. (1) The one edit on this handler that could do harm on a tombstoned
    # row — arming ``backflush_components`` — is ALREADY refused, by
    # ``assert_backflush_change_allowed``'s ``deleted_part`` diagnostic, with a 409 that
    # says so; swapping that for a 404 would replace an explanatory refusal with an opaque
    # one and lose the diagnostic on this door entirely. (2) ``PUT /materials/{id}`` writes
    # the same ``parts`` rows and has never filtered it either, so filtering one door only
    # would re-open the split-behavior gap this pair keeps closing. Every list, picker and
    # search DOES filter ``is_deleted``, so a tombstoned part cannot be SELECTED into
    # anything; what remains reachable is an audited edit to a record already withdrawn
    # from use. Changing this is a decision about the parts/materials pair as a whole, not
    # a line to tighten here in passing.
    part = tenant_query(db, Part, company_id).filter(Part.id == part_id).first()
    if not part:
        raise HTTPException(status_code=404, detail="Part not found")

    # Capture old values for audit
    audit = AuditService(db, current_user, request)
    old_values = {c.key: getattr(part, c.key) for c in part.__table__.columns}

    update_data = part_in.model_dump(exclude_unset=True)
    # BEFORE the first setattr, like every gate below: a CHANGED revision is 409 (the revision
    # moves only through ``POST /parts/{id}/revision``); an unchanged one is dropped from the
    # payload, so this handler never writes ``parts.revision``. Then the customer link: a live
    # same-company customer (404), with ``customer_name`` written from it (422 on a mismatch).
    assert_revision_unchanged(part, update_data)
    apply_customer_link(db, company_id, update_data, part=part)
    # BEFORE the first setattr: a refusal must leave the row untouched, and the readiness
    # check reads the part it is judging.
    #
    # THAT ORDER IS ONLY SAFE WHILE READINESS READS NO MUTABLE FIELD OF THE SUBJECT PART.
    # It reads ``part.id`` (immutable within a request), ``part.is_deleted``, and
    # ``part.part_number`` for message text; the unit of measure it compares is the
    # COMPONENT's, not the subject's. So a same-request "change a field that would break
    # readiness, and arm in the same PUT" is not currently constructible. If a future
    # ``PartUpdate`` field ever becomes an input to ``backflush_readiness_for_part``
    # (a subject-part UoM comparison, a part_type rule, a status rule), this call must move
    # AFTER the setattr loop and before the flush -- or the gate silently starts judging
    # the pre-request part while the request rewrites it.
    backflush_extra = assert_backflush_change_allowed(db, part, update_data, company_id=company_id)
    # Also before the first setattr: the conversion gate. It reads the part's CURRENT type
    # and this company's LIVE ties (OPEN, on a non-terminal work order), so it has to run
    # while the row still holds its old class. Refuses 409 only for material -> produced on
    # a part that live demand is still standing against; every other direction, any untied
    # part, and a part whose only ties belong to finished jobs all pass untouched.
    if "part_type" in update_data:
        assert_part_type_change_allowed(db, part, update_data["part_type"], company_id=company_id)
    for field, value in update_data.items():
        if field == "part_type":
            if hasattr(value, "value"):
                value = str(value.value).strip().lower()
            elif isinstance(value, str):
                value = value.strip().lower()
            if not is_engineering_part_type(value):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Engineering parts must be manufactured or assembly. Use the materials endpoint for supplies.",
                )
        if field == "unit_of_measure":
            if hasattr(value, "value"):
                value = str(value.value).strip().lower()
            elif isinstance(value, str):
                value = value.strip().lower()
        setattr(part, field, value)

    # Audit log (before the terminal commit so it persists atomically). ``extra_data``
    # carries the backflush readiness verdict that authorised a flag flip -- the flip
    # itself is already in the row's ``changes`` map (both sides enumerate model columns),
    # but the verdict is not reconstructable later once the BOM has been edited.
    audit.log_update(
        "part", part.id, part.part_number, old_values=old_values, new_values=part, extra_data=backflush_extra
    )

    db.commit()
    db.refresh(part)

    return part


@router.get(
    "/{part_id}/renumber-impact",
    response_model=PartRenumberImpactResponse,
    summary="What would renumbering this part do?",
)
def get_part_renumber_impact(
    part_id: int,
    new_part_number: Optional[str] = Query(
        None,
        max_length=100,
        description=(
            "The candidate new number. Optional -- omit it to read the part's current state and its "
            "retired numbers without proposing a change."
        ),
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    company_id: int = Depends(get_current_company_id),
):
    """The structured form of the refusal (and the disclosures) the write would produce.

    **Pure read -- writes nothing.** No audit row, no ledger row, no event. That is
    structural, not conventional: the service function takes no ``AuditService`` and no
    actor, so it could not write one by accident. Same rule the backflush readiness
    companion follows -- a poll is not an actor and records no reason.

    ``new_part_number`` is a plain ``str`` query param, deliberately NOT the strict
    ``PartNumber`` type the write body uses. A ``PartNumber``-typed param would 422 before
    the handler ran, so an operator could not ask "what would happen if I used this?" and
    the READ would fail earlier and differently than the WRITE -- the screen would then be
    unable to explain the very refusal it exists to preview.

    ``eligible`` is a snapshot, not authorisation: every input is mutable by other people,
    so the identical probes re-run server-side on the write.

    **The sheet block is the reason this endpoint exists at all.** For sheet and plate the
    part number IS the material spec, so a renumber can silently stop the laser-nest
    matcher recognizing a sheet -- after which it simply stops being suggested, with no
    error anywhere. ``sheet`` reports what the matcher reads before and after so the
    confirm screen can say so in the planner's own words.
    """
    impact = build_renumber_impact(db, company_id, part_id, new_part_number)
    return PartRenumberImpactResponse(
        part_id=part_id,
        current_part_number=impact.current_part_number,
        normalized_new_part_number=impact.normalized_new_part_number,
        eligible=impact.eligible,
        blockers=[RenumberDiagnosticSchema(code=d.code, detail=d.detail) for d in impact.blockers],
        advisories=[RenumberDiagnosticSchema(code=d.code, detail=d.detail) for d in impact.advisories],
        open_work_order_count=impact.open_work_order_count,
        operations_with_stale_prefix=impact.operations_with_stale_prefix,
        operations_needing_repair=impact.operations_needing_repair,
        existing_aliases=impact.existing_aliases,
        sheet=SheetSpecDeltaSchema(
            is_sheet_like_before=impact.sheet.is_sheet_like_before,
            is_sheet_like_after=impact.sheet.is_sheet_like_after,
            thickness_before=impact.sheet.thickness_before,
            thickness_after=impact.sheet.thickness_after,
            sheet_size_before=impact.sheet.sheet_size_before,
            sheet_size_after=impact.sheet.sheet_size_after,
            alloy_before=impact.sheet.alloy_before,
            alloy_after=impact.sheet.alloy_after,
        ),
    )


@router.post(
    "/{part_id}/renumber",
    response_model=PartRenumberResponse,
    summary="Change a part's number in place, retiring the old one",
)
def renumber_part_endpoint(
    part_id: int,
    payload: PartRenumberRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
):
    """Renumber a part in place. The old number is RETIRED, not deleted.

    Everything that points at this part follows automatically -- stock, open work orders,
    BOM lines, POs, material ties and lots are all FKs on ``part_id``, not copies of the
    string. The old number keeps resolving through ``part_number_aliases``, so a traveler
    in the rack, an MTR in the cabinet, a customer PO or a shop spreadsheet still finds
    the part it always named.

    **Role: ADMIN / MANAGER -- deliberately NOT Supervisor.** Renumbering is a controlled
    change to article identity under AS9100D 8.5.2, so it sits with ``POST
    /parts/{id}/revision`` (its sibling identity verb on this router), not with the
    ``PUT /parts/{id}`` edit tier that reaches Supervisor.

    **Refusals, all raised before any write** so a refused request leaves the row
    untouched:

    * **404** -- no such part in this company (or it is soft-deleted).
    * **409** -- ``expected_part_number`` no longer matches: somebody renumbered this part
      while the dialog was open. ``Part`` maps no optimistic-lock version column, so that
      string IS the concurrency control, applied as a compare-and-swap.
    * **409** -- the target number is held by a live part, by a SOFT-DELETED one (the
      unique constraint has no partial predicate, so a tombstone still owns its number),
      or is a RETIRED number of a different part. That last one is the dangerous case:
      re-issuing a retired number would make every historical document bearing it resolve
      to the wrong physical article, undetectably.
    * **409** -- the number being retired is already a retired number of another part.
    * **422** -- the new number is not a valid part number.

    Re-stating the part's current number returns **200** and writes nothing (``no_op``),
    matching the rule the backflush gate follows: a request that changes nothing must not
    fail.

    **What it does NOT do, deliberately.** Operation names on assembly work orders carry
    the component's number baked into their text. Those are NOT rewritten -- an operation
    name on a released work order is part of the released quality plan. Instead the links
    those strings stand in for are REPAIRED FIRST, while the old number still matches, so
    the string stops being load-bearing before it goes stale. ``work_orders_repaired``
    reports that; ``operations_with_stale_prefix`` reports what still reads the old number
    as text.

    Certificates of conformance, closed POs, received lots and posted stock movements keep
    the old number permanently. That is correct -- a record must say what it said.
    """
    with atomic_transaction(db):
        result = renumber_part(
            db,
            company_id,
            part_id,
            new_part_number=payload.new_part_number,
            expected_part_number=payload.expected_part_number,
            reason=payload.reason,
            actor_user_id=current_user.id,
        )

        if not result.no_op:
            audit = AuditService(db, current_user, request)
            audit.log_update(
                resource_type="part",
                resource_id=result.part.id,
                # Filed under the OLD number, on purpose. ``log_update`` would
                # otherwise read the attribute AFTER the swap and file the row under
                # the NEW one -- and searching the OLD number is exactly the search
                # anyone investigating a renumber performs.
                resource_identifier=result.previous_part_number,
                old_values={"part_number": result.previous_part_number},
                new_values={"part_number": result.part.part_number},
                description=(
                    f"Renumbered part {result.previous_part_number} -> {result.part.part_number} "
                    f"(reason: {payload.reason})"
                ),
                extra_data=audit_extra_data(result, payload.reason),
            )

    db.refresh(result.part)
    return PartRenumberResponse(
        part_id=result.part.id,
        part_number=result.part.part_number,
        previous_part_number=result.previous_part_number,
        alias_id=result.alias_id,
        alias_created=result.alias_created,
        alias_reclaimed=result.alias_reclaimed,
        no_op=result.no_op,
        work_orders_repaired=result.work_orders_repaired,
        operations_with_stale_prefix=result.operations_with_stale_prefix,
        sheet_spec_changed=result.sheet_spec_changed,
    )


@router.get(
    "/{part_id}/backflush-readiness",
    response_model=PartBackflushReadinessResponse,
    summary="Can this part opt into automatic BOM component backflush?",
)
def get_part_backflush_readiness(
    part_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    company_id: int = Depends(get_current_company_id),
):
    """The structured form of the refusal that ``PUT /parts/{part_id}`` would return.

    Open to any authenticated tenant user, like the other material reads: it discloses
    facts about this company's own BOM, and a UI that could not show them would be asking
    for a decision nobody could make.

    **Pure read — writes nothing.** No ledger row, no audit row, no operational event; a
    poll is not an actor and records no reason.

    ``eligible`` is a snapshot, not authorisation: BOM lines are mutable by other people,
    so the identical check re-runs server-side on the write that sets the flag.

    Only the BOM half is answerable at part scope. Routing conditions (an operation naming
    the work order's own part, two operations disagreeing on a component, routing demand
    the BOM excludes) need a work order and appear on
    ``GET /work-orders/{id}/backflush-preview``.
    """
    part = db.query(Part).filter(Part.id == part_id, Part.company_id == company_id).first()
    if not part:
        raise HTTPException(status_code=404, detail="Part not found")

    diagnostics = backflush_readiness_for_part(db, part, company_id=company_id)
    blockers = [BackflushDiagnostic.model_validate(d) for d in diagnostics if d.severity == BACKFLUSH_BLOCKING]
    advisories = [BackflushDiagnostic.model_validate(d) for d in diagnostics if d.severity != BACKFLUSH_BLOCKING]
    return PartBackflushReadinessResponse(
        part_id=part.id,
        part_number=part.part_number,
        backflush_components=bool(part.backflush_components),
        eligible=not blockers,
        blockers=blockers,
        advisories=advisories,
    )


@router.get("/{part_id}/revision-carry-preview", response_model=PartRevisionCarryPreviewResponse)
def get_revision_carry_preview(
    part_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    company_id: int = Depends(get_current_company_id),
):
    """Which open engineering changes the NEXT revision change of this part would send back for re-confirmation.
    Pure read. ``token_would_be_refused`` true means that revision change would answer 403 for you (an
    API token): ask a person to make it.

    Every revision change (``POST /parts/{part_id}/revision``, a new customer revision, a unit change
    log component bump) moves the part's open all-units engineering changes -- ``status = recorded``,
    whatever revision they were recorded at -- to ``needs_reconfirmation``; until engineering answers
    each one, its floor "changed -- verify" badge stays only on jobs released before the change (until
    verified on one of them) and is not shown on newer work. This returns that set (``entry_ids``,
    ``count``, display ``labels``) using the exact query the change runs, so ask it before the change.

    ``token_would_be_refused`` is true when you are an API token and ``count`` is above zero: the
    revision change would then answer **403** (only a person may send those changes back); ask a
    person to make it. **Pure read** -- writes nothing. **404**: no such live part in your company.
    A snapshot, not a promise: the change re-selects under its own locks.
    """
    return revision_carry_preview(db, company_id, part_id, current_user)


@router.post("/{part_id}/revision", response_model=PartRevisionBumpResponse)
def create_new_revision(
    part_id: int,
    payload: Optional[PartRevisionBumpRequest] = Body(None),
    new_revision: Optional[str] = Query(
        None,
        deprecated=True,
        description="Deprecated: send new_revision in the JSON body. Accepted only when there is no body.",
    ),
    reason: Optional[str] = Query(
        None,
        deprecated=True,
        description="Deprecated: send reason in the JSON body. Required with the new_revision query parameter.",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role_or_engineering([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Move a part to a new revision, with a required reason (AS9100D revision control).
    It also sends every open all-units engineering change on the part back to
    ``needs_reconfirmation``; ``GET /parts/{part_id}/revision-carry-preview`` lists them first.
    An API token is refused 403 when there is anything to carry: ask a person to make the change.

    **Required roles**: Admin or Manager. This is the ONLY way to change a part's revision:
    ``PUT /parts/{part_id}`` and ``PUT /materials/{material_id}`` refuse a changed revision 409.

    Body: ``{new_revision, reason, source_document_id?, eco_id?}``. ``new_revision`` is upper-cased
    and must be 1-5 letters or digits (422). ``reason`` is required (422 without it).
    ``source_document_id`` (the customer drawing at this revision) and ``eco_id`` must belong to
    the active company (404; a document above your access level is 404 too).

    The deprecated query form ``?new_revision=X`` still works when there is no body, but it also
    needs ``reason`` -- a call that sends only ``new_revision`` answers 422 naming the missing
    reason.

    Refused **409**: the part is already at that revision, or has been at it before (a label is
    never reused). **404**: no such live part in your company (restore a deleted part first).

    The first change of a part with no recorded history also records its current revision as a
    baseline row. Every change appends an immutable row to ``GET /parts/{part_id}/revisions`` and
    a required audit row; if an audit row cannot be saved nothing changes (503).

    **Open changes go back for re-confirmation.** The change moves every open all-units engineering
    change on the part (``status = recorded``) to ``needs_reconfirmation``, one event and one audit
    row each. Until engineering answers each one (``POST /part-change-log/{entry_id}/reconfirm``), its
    floor "changed -- verify" badge stays only on jobs released before the change, which may still verify
    it once, and is not shown on newer work. ``GET /parts/{part_id}/revision-carry-preview``
    lists them first. An **API token** may change the revision only when there is nothing to carry:
    otherwise **403** and nothing is written -- ask a person to make the change.

    **409** also when the part or one of its changes was changed by another request at the same time.

    **Returns**: the updated part, plus ``carried_forward_entry_ids`` (the changes sent back).
    """
    if payload is not None:
        if new_revision is not None and new_revision.strip().upper() != payload.new_revision.strip().upper():
            raise HTTPException(
                status_code=422,
                detail="new_revision is in both the body and the query string with different values; send the body only",
            )
        target, why = payload.new_revision, payload.reason
        source_document_id, eco_id = payload.source_document_id, payload.eco_id
    else:
        if new_revision is None:
            raise HTTPException(status_code=422, detail="new_revision is required (send {new_revision, reason})")
        target, why = new_revision, reason
        source_document_id, eco_id = None, None

    part = lock_live_part_or_404(db, company_id, part_id)
    try:
        with required_audit(db, REVISION_REQUIRED_AUDIT_DETAIL):
            bump = bump_part_revision(
                db,
                part,
                target,
                why or "",
                current_user,
                company_id=company_id,
                audit=audit,
                source_document_id=source_document_id,
                eco_id=eco_id,
            )
            carried_ids = [entry.id for entry, _ in bump.carried]
            db.commit()
    except HTTPException:
        db.rollback()
        raise
    except StaleDataError as exc:
        # The carry flushes version-locked part_change_entries rows (PR 11): one edited by another
        # request between the select and the flush. Nothing was saved.
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="An engineering change on this part was changed by another request at the same time; nothing "
            "was saved. Reload and retry.",
        ) from exc
    except IntegrityError as exc:
        # The row lock serializes bumps on Postgres; where it is not honored (SQLite) two
        # concurrent bumps meet at uq_part_revisions_company_part_revision instead. Nothing
        # was saved, so say so as a conflict rather than a 500.
        db.rollback()
        if "part_revisions" not in str(exc.orig):
            raise
        raise HTTPException(
            status_code=409,
            detail="This part's revision was changed by another request at the same time; nothing was saved. "
            "Reload and retry.",
        ) from exc
    db.refresh(part)
    return PartRevisionBumpResponse.model_validate(part).model_copy(update={"carried_forward_entry_ids": carried_ids})


# Owner decision 5 (2026-12-11): a new customer revision copies the BOM, so it takes the BOM-create
# roles. The Engineering grant alone is not enough (BOM writes are role-only, migration 140).
CUSTOMER_REVISION_ROLES = [UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR]


@router.post("/{part_id}/customer-revision", response_model=CustomerRevisionResponse, status_code=201)
def create_customer_revision(
    part_id: int,
    payload: CustomerRevisionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(CUSTOMER_REVISION_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Start a new customer revision of a part: bump it, copy its BOM to a draft, re-open its changes.

    **Required roles**: Admin, Manager or Supervisor (the BOM-create roles); never an API token,
    a station token or a badge-only session (403). One transaction:

    * the part moves to ``new_revision`` through the revision door (the same rules and history as
      ``POST /parts/{part_id}/revision``: 1-5 letters or digits, never a label it has been at, a
      required ``reason``, optional ``source_document_id`` / ``eco_id``);
    * its ACTIVE BOM's header and every line are copied into a new BOM at ``new_revision``,
      **draft and inactive** -- the part keeps building from the old BOM until
      ``POST /bom/{bom_id}/activate`` makes the new one active (after it is released). Files
      attached to BOM lines belong to the component parts and follow by reference;
    * every open all-units engineering change on the part moves to ``needs_reconfirmation`` (one
      event each) for ``POST /part-change-log/{entry_id}/reconfirm`` -- the revision door does this
      on every revision change, so ``GET /parts/{part_id}/revision-carry-preview`` lists them first.
      Their floor badge stays only on jobs released before the change. This-unit-only changes do not
      carry forward.

    **409**: no active BOM to copy, a BOM (deleted ones count) already at that label, or any
    revision-door refusal. **404**: no such live part. **503**: an audit row could not be saved;
    nothing was changed.
    """
    try:
        with required_audit(db, bom_revision_service.CUSTOMER_REVISION_AUDIT_DETAIL):
            result = bom_revision_service.create_customer_revision(
                db, part_id, payload, current_user, company_id=company_id, audit=audit
            )
            db.commit()
    except HTTPException:
        db.rollback()
        raise
    except (IntegrityError, StaleDataError) as exc:
        # A concurrent bump of the same part or a concurrent copy to the same label (the part row lock
        # serializes them on Postgres; SQLite ignores it). Nothing was saved.
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="This part was changed by another request at the same time; nothing was saved. Reload and retry.",
        ) from exc
    return result


@router.post("/{part_id}/bom-revision-copy", response_model=BOMRevisionCopyResponse, status_code=201)
def copy_bom_to_current_revision(
    part_id: int,
    payload: BOMRevisionCopyRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(CUSTOMER_REVISION_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Copy a part's active BOM to a draft BOM at the part's current revision (no revision bump).

    For a part already moved to a new revision by another door (New revision, or a unit change log
    bump of a sub-assembly) that has no BOM at that label yet. **Required roles**: Admin, Manager
    or Supervisor (the BOM-create roles; the Engineering grant alone is not enough); never an API
    token, a station token or a badge-only session (403).

    * The target label is always the part's recorded ``revision``; ``expected_revision`` must
      match it (trimmed, case-folded) or the request is **409** -- a concurrent bump cannot redirect
      the copy. ``source_bom_id``, when sent, must still be the part's active BOM (**409**).
    * The ACTIVE BOM's header and every line are copied into a new BOM, **draft and inactive**;
      release it and ``POST /bom/{bom_id}/activate`` it when it is ready. No part revision is
      recorded, no engineering change is carried forward, no other part's BOM and no work order is
      touched.

    **409**: no active BOM, the active BOM already at the label, any other BOM (deleted ones count)
    at the label, a part revision that is not a valid label, or a stale compare-and-swap field.
    **404**: no such live part. **422**: a blank ``reason`` or an unknown field. **503**: the audit
    row could not be saved; nothing was changed.
    """
    try:
        with required_audit(db, bom_revision_service.BOM_REVISION_COPY_AUDIT_DETAIL):
            result = bom_revision_service.copy_bom_to_current_revision(
                db, part_id, payload, current_user, company_id=company_id, audit=audit
            )
            db.commit()
    except HTTPException:
        db.rollback()
        raise
    except (IntegrityError, StaleDataError) as exc:
        # A concurrent copy to the same label (the part row lock serializes them on Postgres; SQLite
        # ignores it and uq_boms_company_part_revision refuses the second). Nothing was saved.
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="This part was changed by another request at the same time; nothing was saved. Reload and retry.",
        ) from exc
    return result


@router.get("/{part_id}/revisions", response_model=List[PartRevisionResponse])
def list_part_revision_history(
    part_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """A part's revision history, newest first. Pure read.

    One row per revision the part has been at, with the reason, who changed it, and the
    drawing / ECO it named. A part whose revision has never been changed through
    ``POST /parts/{part_id}/revision`` has no rows yet (history starts at the first change,
    which also records the revision the part carried before it as a baseline row).
    """
    return list_part_revisions(db, company_id, part_id)


@router.get("/{part_id}/history", response_model=PartHistoryResponse)
def get_part_history(
    part_id: int,
    category: Optional[PartHistoryCategory] = None,
    actor_id: Optional[int] = Query(None, gt=0),
    start_at: Optional[datetime] = None,
    end_at: Optional[datetime] = None,
    cursor: Optional[str] = Query(None, max_length=1000),
    limit: int = Query(30, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Who changed what, and when, on a part: the part itself, its revisions, its BOM and BOM lines
    (including lines on other assemblies that use it), its routings and routing steps, and its
    documents, plus change-log events on entries that name the part (as the part or as a BOM
    component). Newest first; pure read. Same access as `GET /parts/{part_id}`.

    Each item names the CHANGED FIELDS only ("Updated name, revision"), never their values, and
    never a reason, note, cost or record number. `category` is one of part / revision / bom /
    routing / document / change_log. Page with `limit` and the returned `next_cursor`. Documents you cannot
    open are left out.
    """
    return list_part_history(
        db,
        company_id,
        part_id,
        viewer=current_user,
        category=category,
        actor_id=actor_id,
        start_at=start_at,
        end_at=end_at,
        cursor=cursor,
        limit=limit,
    )


def _where_used_sort_key(row: PartWhereUsedRow):
    """Parent part number, then the parent BOM, then the line's find number (numeric first), then item number."""
    find = (row.find_number or "").strip()
    find_key = (0, int(find), "") if find.isdigit() else (1, 0, find.upper())
    return (row.parent_part_number.upper(), row.bom_id, find_key, row.item_number, row.bom_item_id)


@router.get("/{part_id}/where-used", response_model=PartWhereUsedResponse)
def get_part_where_used(
    part_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Where a part is used: every live BOM in this company that lists it as a component. Pure read.

    One level up only. Each row is one BOM line: the parent assembly (id, number, name,
    revision), the parent BOM (id, revision, status) and the line itself (find number, item
    number, splice group, sourcing, quantity, unit of measure, item type). Sorted by parent part
    number, then find / item number. Works for any part, including leaf and purchased parts that
    have no BOM of their own. To walk further up, call this again with a parent part id.

    A part that is not in the active company, or is deleted, is 404. Deleted BOMs and deleted
    parent parts are left out.
    """
    live = tenant_query(db, Part, company_id).filter(Part.id == part_id, Part.is_deleted == False)  # noqa: E712
    part = live.first()
    if not part:
        raise HTTPException(status_code=404, detail="Part not found")

    # Every predicate is tenant-scoped on its own: the BOM line, its BOM and the parent part
    # each carry ``company_id``, and a mis-parented row must never surface another tenant's
    # assembly. The parent part is joined (not resolved through ``BOM.part``, which carries no
    # tenant predicate) and its tombstone filtered here -- ``tenant_parts_by_id``, which the
    # BOM-keyed ``/bom/{bom_id}/where-used`` uses, does not filter ``is_deleted``.
    rows = live_where_used_rows(db, company_id, part_id)
    used_in = [
        PartWhereUsedRow(
            bom_item_id=item.id,
            bom_id=bom.id,
            bom_revision=bom.revision,
            bom_status=_enum_text(bom.status),
            bom_is_active=bool(bom.is_active) and not bom.is_deleted,
            parent_part_id=parent.id,
            parent_part_number=parent.part_number,
            parent_part_name=parent.name,
            parent_part_revision=parent.revision,
            find_number=item.find_number,
            item_number=item.item_number,
            splice_group=item.splice_group,
            sourcing=_enum_text(item.sourcing),
            quantity=item.quantity,
            unit_of_measure=_enum_text(item.unit_of_measure),
            item_type=_enum_text(item.item_type),
        )
        for item, bom, parent in rows
    ]
    used_in.sort(key=_where_used_sort_key)
    return PartWhereUsedResponse(part_id=part.id, part_number=part.part_number, used_in=used_in)


@router.get("/{part_id}/nests", response_model=PartNestListResponse)
def get_part_nests(
    part_id: int,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    include_same_as: bool = Query(False, description="Also every member of this part's same-as group"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """The laser nests that cut this part, read from each nest's parts table. Pure read.

    Live entries first (``source`` ``live``): every proposed or confirmed parts-table link naming
    the part on a live nest of a live work order, with the nest's program number, revision, runs,
    the printed Sheet / Total / Missing quantities and the work order. Then history (``source``
    ``record``): for each nest with no live link, the newest ledger record for the part -- the
    nest was re-imported (``superseded_by_import``), replaced without the part (``replaced``), or
    its work order was hard-deleted (``work_order_deleted``); ``nest_exists`` says whether the nest
    is still live. ``Sheet`` is the pieces a program makes across all its runs; ``Total`` is the
    whole job's count, repeated on every nest -- never add it up across nests.

    Same access as ``GET /parts/{part_id}`` (a soft-deleted part's history is still readable); a
    nest PDF you may not open is reported as no PDF and its raw reference text is withheld. Paged
    with ``limit`` / ``offset``; 404 for a part that is not in your company.

    ``include_same_as=true`` adds the nests of every part in this part's same-as group (deleted and
    inactive members included), each member's history judged against that member's own live rows,
    and labels every row with ``member_part_id`` / ``member_part_number`` (null when false). Display
    only.
    """
    part = tenant_query(db, Part, company_id).filter(Part.id == part_id).first()
    if part is None:
        raise HTTPException(status_code=404, detail="Part not found")
    members = part_same_as_service.member_part_ids(db, company_id, part.id) if include_same_as else None
    return list_part_nests(db, company_id, part.id, current_user, limit=limit, offset=offset, same_as_part_ids=members)


def _enum_text(value: Any) -> Any:
    """A ``str``-backed enum column read back as an enum or a plain string: always the string."""
    return value.value if isinstance(value, enum.Enum) else value


def _live_part_or_404(db: Session, company_id: int, part_id: int) -> Part:
    """A NON-deleted part in the active company, or 404. Used by the two activation verbs.

    **The soft-delete refusal here is load-bearing, not tidiness.** Invariant 3 records
    that ``parts.is_active`` doubles as the soft-delete MASK: ``delete_part`` sets
    ``is_deleted`` AND ``is_active=False`` AND ``status="obsolete"`` together. So a verb
    able to set ``is_active=True`` on a tombstoned row would clear a delete mask — the
    exact 2026-08-16 ``Vendor`` trap, where six vendor query sites looked safe only
    because ``delete_vendor`` also cleared ``is_active``. ``POST /parts/{id}/restore`` is
    the verb for a deleted part; these two are not it, and they must not become it by
    accident.

    ``deactivate`` refuses a deleted part too, for symmetry and for a second reason: a
    deleted part is ALREADY inactive and obsolete, so "deactivate" on one is either a
    no-op dressed up as a state change or a signal the caller meant ``restore`` first.

    Deliberately NOT shared with ``update_part``, which resolves deleted parts on
    purpose (see the comment there) — that pair's behavior is a decision about the
    parts/materials edit doors as a whole, not a line to tighten in passing.
    """
    part = tenant_query(db, Part, company_id).filter(Part.id == part_id).first()
    if not part:
        raise HTTPException(status_code=404, detail="Part not found")
    if part.is_deleted:
        raise HTTPException(
            status_code=404,
            detail=f"Part '{part.part_number}' is deleted - restore it first",
        )
    return part


@router.post(
    "/{part_id}/deactivate",
    response_model=PartActivationResponse,
    summary="Take a part out of use without deleting it",
)
def deactivate_part(
    part_id: int,
    payload: PartDeactivateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
):
    """Mark a part inactive/obsolete. It is NOT deleted and ``is_deleted`` is never written.

    This exists because until now nothing could do it. ``PartUpdate`` carries neither
    ``is_active`` nor ``status``, and the only writer of those columns was
    ``delete_part`` — which also soft-deletes. So a leftover empty SKU (a sheet size the
    shop no longer buys, sitting at 0) could only be left cluttering every picker, or
    deleted outright. Now it can simply be retired.

    **These two verbs are the ONLY non-delete writers of ``parts.is_active``, and that
    is deliberate.** Do NOT add ``is_active`` or ``status`` to ``PartUpdate``:
    ``PUT /parts/{id}`` and ``PUT /materials/{id}`` are blind ``setattr`` loops whose
    lookups do not filter ``is_deleted``, so exposing the flag there would hand every
    Supervisor a way to clear a soft-delete mask through an ordinary form save
    (invariant 3's ``Vendor`` trap).

    **Role: ADMIN / MANAGER**, matching the combine verb this shipped with and the
    renumber/revision identity tier — not the Supervisor edit tier.

    * **404** — no such part in this company, or it is soft-deleted ("restore it first").
    * **409** ``part_still_has_stock`` — the part still has material on hand and
      ``acknowledge_remaining_stock`` was not set. Deactivating a part with stock is
      legitimate (a superseded SKU being wound down) but is never accidental.
    * **200** with ``no_op: true`` — already inactive and obsolete. A request that
      changes nothing must not fail; a double-click and a retry are both ordinary.

    ``is_active`` and ``status`` are written TOGETHER so the two can never disagree.
    """
    part = _live_part_or_404(db, company_id, part_id)

    already_inactive = not bool(part.is_active) and (part.status or "") == OBSOLETE_PART_STATUS
    if already_inactive:
        return PartActivationResponse(
            part_id=part.id,
            part_number=part.part_number,
            is_active=False,
            status=part.status or OBSOLETE_PART_STATUS,
            no_op=True,
        )

    # BEFORE the first setattr, so a refusal leaves the row untouched — the same
    # ordering ``assert_backflush_change_allowed`` and ``renumber_part`` follow.
    # ``part_total_on_hand`` counts EVERY stock row, held and quarantined ones
    # included: those are still material on a shelf, and hiding the part that names
    # them from every list is exactly what makes this worth confirming.
    on_hand = part_total_on_hand(db, company_id, part.id)
    if on_hand > 0 and not payload.acknowledge_remaining_stock:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Part '{part.part_number}' still has {on_hand:g} on hand. Confirm you want to deactivate "
                "it anyway, or move the stock first."
            ),
        )

    where_used_parents = live_where_used_parent_numbers(db, company_id, part.id)
    if where_used_parents and not payload.acknowledge_where_used:
        named = ", ".join(where_used_parents[:8])
        extra = "" if len(where_used_parents) <= 8 else f" and {len(where_used_parents) - 8} more"
        raise HTTPException(
            status_code=409,
            detail=(
                f"Part '{part.part_number}' is still used on {len(where_used_parents)} live BOM"
                f"{'' if len(where_used_parents) == 1 else 's'} ({named}{extra}). "
                "Confirm you want to deactivate it anyway, or remove it from those BOMs first."
            ),
        )

    old_values = {"is_active": bool(part.is_active), "status": part.status}
    part.is_active = False
    part.status = OBSOLETE_PART_STATUS

    audit = AuditService(db, current_user, request)
    audit.log_update(
        "part",
        part.id,
        part.part_number,
        old_values=old_values,
        new_values={"is_active": False, "status": OBSOLETE_PART_STATUS},
        description=(
            f"Deactivated part {part.part_number} (reason: {payload.reason}). "
            "Not deleted — it stays in the catalog and every document naming it still resolves."
        ),
        extra_data={
            "reason": payload.reason,
            "quantity_on_hand_at_deactivation": on_hand,
            "acknowledged_remaining_stock": bool(payload.acknowledge_remaining_stock),
            "acknowledged_where_used": bool(payload.acknowledge_where_used),
            "where_used_parent_count": len(where_used_parents),
        },
    )

    db.commit()
    db.refresh(part)
    return PartActivationResponse(
        part_id=part.id,
        part_number=part.part_number,
        is_active=bool(part.is_active),
        status=part.status or OBSOLETE_PART_STATUS,
        no_op=False,
    )


@router.post(
    "/{part_id}/activate",
    response_model=PartActivationResponse,
    summary="Put a retired part back into use",
)
def activate_part(
    part_id: int,
    payload: PartActivateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
):
    """Undo a deactivation. Refuses a soft-deleted part — see ``_live_part_or_404``.

    ``status`` is only rewritten when it currently reads ``obsolete``, so this verb
    undoes exactly what ``deactivate`` did and never clobbers a meaningful third value
    (``pending_approval``). The pairing rule it upholds is "inactive implies obsolete",
    not "active implies active".

    Unlike ``restore_vendor``, this does NOT need a remembered prior value. That control
    exists because a RESTORE (undoing a delete) must return the record without returning
    the permission — restoring a supplier must not silently re-approve it. This verb is
    the permission decision itself: an explicit, audited, ADMIN/MANAGER action whose only
    purpose is to put the part back in use, and which is visible the moment it happens
    because the part reappears in every list.

    **200** with ``no_op: true`` when the part is already active and not obsolete.
    """
    part = _live_part_or_404(db, company_id, part_id)

    currently_obsolete = (part.status or ACTIVE_PART_STATUS) == OBSOLETE_PART_STATUS
    if bool(part.is_active) and not currently_obsolete:
        return PartActivationResponse(
            part_id=part.id,
            part_number=part.part_number,
            is_active=True,
            status=part.status or ACTIVE_PART_STATUS,
            no_op=True,
        )

    old_values = {"is_active": bool(part.is_active), "status": part.status}
    part.is_active = True
    if currently_obsolete:
        part.status = ACTIVE_PART_STATUS

    audit = AuditService(db, current_user, request)
    audit.log_update(
        "part",
        part.id,
        part.part_number,
        old_values=old_values,
        new_values={"is_active": True, "status": part.status},
        description=(
            f"Reactivated part {part.part_number}" + (f" (reason: {payload.reason})" if payload.reason else "")
        ),
        extra_data={"reason": payload.reason} if payload.reason else None,
    )

    db.commit()
    db.refresh(part)
    return PartActivationResponse(
        part_id=part.id,
        part_number=part.part_number,
        is_active=bool(part.is_active),
        status=part.status or ACTIVE_PART_STATUS,
        no_op=False,
    )


@router.delete("/{part_id}")
def delete_part(
    part_id: int,
    request: Request,
    hard_delete: bool = Query(False, description="Permanently delete the record (admin only, use with caution)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
):
    """
    Soft delete a part (default) or permanently delete (hard_delete=true).

    **Soft delete**: Marks the part as deleted but preserves data for recovery and audit trail.
    The part will be excluded from normal queries but can be restored.

    **Hard delete**: Permanently removes the record. Use with extreme caution.
    Only available if no dependencies exist (work orders, BOMs, etc.).
    """
    part = db.query(Part).filter(Part.id == part_id, Part.company_id == company_id).first()
    if not part:
        raise HTTPException(status_code=404, detail="Part not found")

    audit = AuditService(db, current_user, request)

    if hard_delete:
        # Check for dependencies before hard delete
        from app.models.bom import BOM, BOMItem
        from app.models.work_order import WorkOrder

        wo_count = db.query(WorkOrder).filter(WorkOrder.part_id == part_id).count()
        # DELIBERATELY blind to ``BOM.is_deleted`` (and to ``is_active``): this is a
        # referential-integrity probe for a PHYSICAL delete, not a business read. A
        # soft-deleted BOM row still exists and still holds a real foreign key to this
        # part, and ``delete_bom`` retains its lines on purpose, so hard-deleting the
        # part underneath it would orphan both. Filtering here would make the guard
        # weaker, not more correct.
        bom_count = db.query(BOM).filter(BOM.part_id == part_id).count()
        bom_item_count = db.query(BOMItem).filter(BOMItem.component_part_id == part_id).count()

        if wo_count > 0 or bom_count > 0 or bom_item_count > 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot hard delete: Part has {wo_count} work orders, {bom_count} BOMs, {bom_item_count} BOM references",
            )

        from app.services.quality_record_service import car_reference_count, car_reference_refusal

        car_refusal = car_reference_refusal(car_reference_count(db, company_id, part_id=part_id), "Part")
        if car_refusal is not None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=car_refusal)

        history_refusal = hard_delete_history_refusal(db, company_id, part_id, "Part")
        if history_refusal is not None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=history_refusal)

        audit.log_delete("part", part.id, part.part_number)
        db.delete(part)
        db.commit()
        return {"message": "Part permanently deleted"}

    # Soft delete
    part.soft_delete(current_user.id)

    # ORDER IS LOAD-BEARING: capture the CURRENT is_active FIRST, then force it False.
    # Reversed, the sidecar records the value the very next line is about to write and
    # every restore reactivates -- the bug this column exists to prevent. See
    # Part.is_active_before_delete and restore_part below (and migration 086, which
    # mirrors 082's control for Vendor).
    #
    # The ``is_active = False`` write STAYS. Not writing it (so restore would have
    # nothing to put back) is the tempting shortcut and is a security regression:
    # ``GET /parts/`` and ``GET /materials/`` both default ``active_only=True`` and
    # filter this flag, as does every picker built on them. It is a deliberate second
    # layer behind the ``is_deleted`` filters, and dropping it would silently change
    # what "deleted" means to any query added later.
    #
    # Known, accepted imprecision (same as Vendor): ``Part.is_active`` is itself
    # NULLABLE, so a row whose is_active is NULL records NULL here -- which restore
    # cannot tell from "we never recorded one" and therefore restores as INACTIVE.
    # That errs the SAFE way (off, not on). Stated here because it is the reason this
    # sentinel must never be "tidied" into a NOT NULL column: NULL has to stay
    # reachable to mean "deleted before 086 shipped".
    part.is_active_before_delete = part.is_active
    part.is_active = False
    part.status = OBSOLETE_PART_STATUS

    # Audit log (before the terminal commit so it persists atomically)
    audit.log_delete("part", part.id, part.part_number, soft_delete=True)

    db.commit()

    return {"message": "Part marked as deleted (soft delete)", "can_restore": True}


@router.post("/{part_id}/restore", summary="Restore a soft-deleted part")
def restore_part(
    part_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
):
    """
    Restore a soft-deleted part, PRESERVING the ``is_active`` state it had when it was
    deleted. Raw lookup (NOT ``_live_part_or_404``) so it can see the soft-deleted row --
    seeing the tombstone is this verb's entire job.

    **Required roles**: Admin or Manager

    Clears the deletion metadata. It does NOT necessarily return the part to *active*
    status -- see below.

    WHAT THIS USED TO DO, AND WHY IT WAS WRONG
    ------------------------------------------
    This verb hard-coded ``part.is_active = True`` and ``part.status = "active"``. That was
    harmless while "inactive but not deleted" was essentially unreachable for a part:
    ``PartUpdate`` carries neither column, and the only writer of them was ``delete_part``,
    which also sets ``is_deleted``. The **Combine/Merge SKUs** feature deliberately creates
    that state at scale -- ``POST /parts/{id}/deactivate``, and the combine's
    ``deactivate_source`` flag, retire the folded-away SKU as a routine, reasoned, audited
    step -- so the hazard became ours:

        Fold ``.0625-60X144-304SS`` onto ``SH-A240-304-0.0625-60X144-2B`` and deactivate the
        source. Someone later deletes the empty husk; someone else restores it. It came back
        ACTIVE and ``status='active'`` -- back in every picker, selectable again for
        receiving and BOM lines -- the deliberate retirement silently reversed, with **no
        audit row saying anyone decided to re-activate it**.

    Invariant 3 (CLAUDE.md): **a restore returns the RECORD, not the permission.** Undoing a
    delete is a records decision; putting a retired part number back into use is an
    engineering decision, and it must not be made as a side effect. Re-activating a
    recovered part stays the separately audited ``POST /parts/{id}/activate``. This is the
    same control migration ``082`` established for ``Vendor``; migration ``086`` is its
    twin for ``parts``.

    THE RESOLUTION RULE
    -------------------
    ``is_active = COALESCE(is_active_before_delete, False)``. BOTH soft-delete doors record
    the pre-delete value in the sidecar (``Part.is_active_before_delete``) --
    ``delete_part`` here and ``delete_material`` in ``materials.py``, which writes the same
    ``parts`` rows and has no restore verb of its own, so its deletes come back through
    THIS handler. They must agree: if one door skipped the capture, every part deleted
    through it would restore INACTIVE regardless of how it was actually switched, which is
    safe in direction but is still the record saying something that was never true.

    So NULL now means exactly one thing: the delete predates migration ``086``. That
    unknown resolves to the **RESTRICTIVE** value, ``False``, NOT to the pre-086
    unconditional ``True``.

    That is a DELIBERATE BREAK from the old behavior -- do not "preserve backward
    compatibility" by flipping it back. The asymmetry is the argument: restoring too
    restrictively costs one explicit, audited re-activation and is visible immediately (the
    part is missing from a list somebody expected it in); restoring too permissively is
    indistinguishable from a legitimate approval and is never detected at all.

    ``status`` follows whatever ``is_active`` resolves to and is never hard-coded. It is
    only rewritten to ``active`` when the part resolves ACTIVE *and* currently reads
    ``obsolete`` -- the same minimal-rewrite rule ``activate_part`` uses, so a meaningful
    third value (``pending_approval``) is never clobbered. Resolving INACTIVE leaves the
    ``obsolete`` that ``delete_part`` wrote, upholding the "inactive implies obsolete"
    pairing the deactivate/activate verbs enforce.

    The sidecar is CLEARED here so a later delete/restore cycle can never read this one's
    stale value.

    OPERATIONAL NOTE (read before assuming a restored part is usable)
    ----------------------------------------------------------------
    A part that comes back INACTIVE is filtered out of ``GET /parts/`` and
    ``GET /materials/`` (both default ``active_only=True``), and the Parts and Materials
    pages do not override that -- so it is invisible there and the ``PartActivationDialog``
    on those pages cannot reach it. Re-activating one currently means calling
    ``POST /parts/{id}/activate`` directly, or adding an ``active_only=false`` view to those
    lists (the Vendors page's three-way Active/Inactive/Deleted switch is the pattern). The
    response body below reports ``is_active``/``status`` precisely so a caller can tell that
    a restore came back switched off rather than discovering it later.
    """
    part = db.query(Part).filter(Part.id == part_id, Part.company_id == company_id).first()
    if not part:
        raise HTTPException(status_code=404, detail="Part not found")

    if not part.is_deleted:
        raise HTTPException(status_code=400, detail="Part is not deleted")

    audit = AuditService(db, current_user, request)

    # COALESCE(is_active_before_delete, False) -- see the docstring for why the NULL branch
    # is False and not the pre-086 True. The prior is_active of a part deleted before 086 is
    # genuinely unknown: the delete overwrote it in place, and the audit_log delete row
    # records the deletion, not the flag. Resolving that unknown to ON would fabricate
    # catalog state; resolving it to OFF asks a human to make the call.
    restored_is_active = False if part.is_active_before_delete is None else bool(part.is_active_before_delete)

    # READ the real prior values instead of asserting them. The old code hard-coded
    # ``old_values={"is_deleted": True, "status": "obsolete"}`` -- a FABRICATED prior value
    # whenever the status was something else (``pending_approval``, or anything a legacy row
    # carried), written into the tamper-evident audit_log. ``is_deleted: True`` is the one
    # value safe to assert, and it is still read off the row for symmetry; the "not deleted
    # -> 400" guard above proves it anyway.
    previous_is_deleted = bool(part.is_deleted)
    previous_is_active = part.is_active
    previous_status = part.status

    part.restore()
    part.is_active = restored_is_active
    # Minimal status rewrite, mirroring activate_part: only lift `obsolete` back to `active`,
    # and only when the part is actually coming back active. Never hard-code "active" here --
    # that is half of the bug this verb had.
    if restored_is_active and (part.status or ACTIVE_PART_STATUS) == OBSOLETE_PART_STATUS:
        part.status = ACTIVE_PART_STATUS
    # Clear the sidecar: it is only meaningful while the row is deleted. Left set, a part
    # deleted again and restored again would read THIS cycle's value if some future edit ever
    # skipped the delete-side capture.
    part.is_active_before_delete = None

    # Audit log (before the terminal commit so it persists atomically).
    #
    # ``is_active`` is in the diff on purpose: this verb writes an approval-relevant flag,
    # and the entire point of preserving it is that the value matters. Leaving it out would
    # make the one column a reader would ask about the one column the restore row does not
    # record. Both halves are READ off the row, so the diff cannot understate a real change
    # or invent one that did not happen.
    audit.log_update(
        "part",
        part.id,
        part.part_number,
        old_values={"is_deleted": previous_is_deleted, "is_active": previous_is_active, "status": previous_status},
        new_values={"is_deleted": False, "is_active": restored_is_active, "status": part.status},
        action="restore",
        description=(
            f"Restored part {part.part_number}"
            + (
                ""
                if restored_is_active
                else " (returned INACTIVE — the record is back, the permission is not; "
                "reactivate deliberately via POST /parts/{id}/activate)"
            )
        ),
    )

    db.commit()
    db.refresh(part)

    return {
        "message": (
            "Part restored successfully"
            if restored_is_active
            else "Part restored, but left inactive — reactivate it deliberately if it should be usable again"
        ),
        "part_id": part.id,
        # Reported so a caller can SEE that a restore came back switched off. Without these
        # the restrictive resolution is silent until somebody notices the part missing from
        # a picker.
        "is_active": bool(part.is_active),
        "status": part.status or ACTIVE_PART_STATUS,
    }
