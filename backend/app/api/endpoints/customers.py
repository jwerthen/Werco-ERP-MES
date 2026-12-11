from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, EmailStr, ValidationError, field_validator
from sqlalchemy import or_
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.api.audit_guard import required_audit
from app.api.deps import get_audit_service, get_current_company_id, get_current_user, require_role
from app.core.credentials import is_api_token_credential
from app.core.time_utils import to_utc_iso
from app.db.database import get_db
from app.db.ledger_filter import LEDGER_QUANTITY_EPSILON
from app.db.tenant_filter import tenant_query
from app.models.customer import Customer
from app.models.governance import DataClassification
from app.models.inventory import InventoryItem
from app.models.part import Part, PartType
from app.models.purchasing import POReceipt
from app.models.tool_management import Tool
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.schemas.base import UTCModel
from app.schemas.export_control import (
    CustomerContractCreate,
    CustomerContractResponse,
    CustomerContractUpdate,
    CustomerExportControlResponse,
)
from app.services import export_control_service
from app.services.audit_service import AuditService, AuditWriteError
from app.services.import_service import ImportFileError, parse_import_file

router = APIRouter()

# Ceiling on the customer rows ``GET /customers/`` and ``GET /customers/names``
# will materialize. A generous bound, not a page size -- the customer master is
# two orders of magnitude smaller than this for every tenant today, so nothing a
# caller sees changes; it exists so a pathological request cannot read the whole
# table. ``/customers/names`` shares it because it feeds every picker.
MAX_CUSTOMER_ROWS = 5_000

# Who may EDIT the customer master. Matches every other customer write in this
# router (import, delete, restore) and the vendor master's create/update gate --
# a customer record carries the CoC/FAI requirements and the payment terms every
# quote and shipment reads, so it is an office-controlled master, not a floor
# record. Reads stay read-broad (docs/RBAC_PERMISSIONS.md -> Customers).
CUSTOMER_UPDATE_ROLES = [UserRole.ADMIN, UserRole.MANAGER]

# Who may CREATE a customer: the edit roles plus Supervisor -- exactly the roles
# ``POST /work-orders/`` admits. New Work Order (WorkOrderNew.tsx) creates the
# customer inline (``api.createCustomer({name})``) when the typed name is not in
# the master yet, and abandons the work-order submit if that create is refused, so
# a create gate narrower than the work-order gate would take "open a work order for
# a new customer" away from a role that may open work orders. Changing an EXISTING
# record (its CoC/FAI requirements, terms, name) stays ``CUSTOMER_UPDATE_ROLES``.
CUSTOMER_CREATE_ROLES = [UserRole.ADMIN, UserRole.MANAGER, UserRole.SUPERVISOR]

CUSTOMER_RENAME_AUDIT_UNAVAILABLE_DETAIL = (
    "The audit record for this customer rename could not be saved; nothing was changed. Retry."
)
CUSTOMER_HARD_DELETE_CONTRACTS_DETAIL = (
    "Cannot hard delete: Customer has export-control contracts or handling instructions. Soft delete it instead."
)


def _log_customer_update(
    audit: AuditService, customer: Customer, previous: dict, update_data: dict, *, required: bool
) -> None:
    """The customer UPDATE audit row: best-effort, except for a rename, where it is REQUIRED.

    ``export_control_service.customer_former_names`` reads a customer's former names from
    these rows: an old name of an export-controlled customer stays controlled whoever carries
    it next. A rename whose row was silently lost would free that name, so a rename raises
    ``AuditWriteError`` (the caller's ``required_audit`` rolls back and answers 503) instead.
    """
    if not required:
        audit.log_update("customer", customer.id, customer.name, old_values=previous, new_values=update_data)
        return
    try:
        entry = audit.log_update("customer", customer.id, customer.name, old_values=previous, new_values=update_data)
    except DBAPIError as exc:
        raise AuditWriteError("The customer rename's audit record could not be saved") from exc
    if entry is None:
        raise AuditWriteError("The customer rename's audit record could not be saved")


class CustomerCreate(BaseModel):
    name: str
    code: Optional[str] = None
    contact_name: Optional[str] = None
    email: Optional[EmailStr] = None
    phone: Optional[str] = None
    address_line1: Optional[str] = None
    address_line2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    zip_code: Optional[str] = None
    country: str = "USA"
    ship_to_name: Optional[str] = None
    ship_address_line1: Optional[str] = None
    ship_address_line2: Optional[str] = None
    ship_city: Optional[str] = None
    ship_state: Optional[str] = None
    ship_zip_code: Optional[str] = None
    ship_country: Optional[str] = None
    payment_terms: str = "Net 30"
    requires_coc: bool = True
    requires_fai: bool = False
    special_requirements: Optional[str] = None
    notes: Optional[str] = None

    @field_validator("email", mode="before")
    @classmethod
    def blank_email_is_absent(cls, value):
        return None if isinstance(value, str) and not value.strip() else value


class CustomerUpdate(BaseModel):
    name: Optional[str] = None
    contact_name: Optional[str] = None
    email: Optional[EmailStr] = None
    phone: Optional[str] = None
    address_line1: Optional[str] = None
    address_line2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    zip_code: Optional[str] = None
    country: Optional[str] = None
    ship_to_name: Optional[str] = None
    ship_address_line1: Optional[str] = None
    ship_address_line2: Optional[str] = None
    ship_city: Optional[str] = None
    ship_state: Optional[str] = None
    ship_zip_code: Optional[str] = None
    ship_country: Optional[str] = None
    payment_terms: Optional[str] = None
    requires_coc: Optional[bool] = None
    requires_fai: Optional[bool] = None
    special_requirements: Optional[str] = None
    notes: Optional[str] = None
    is_active: Optional[bool] = None

    @field_validator("email", mode="before")
    @classmethod
    def blank_email_is_absent(cls, value):
        return None if isinstance(value, str) and not value.strip() else value


class CustomerResponse(UTCModel):
    id: int
    name: str
    code: Optional[str] = None
    contact_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    address_line1: Optional[str] = None
    address_line2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    zip_code: Optional[str] = None
    country: Optional[str] = None
    ship_to_name: Optional[str] = None
    ship_address_line1: Optional[str] = None
    ship_address_line2: Optional[str] = None
    ship_city: Optional[str] = None
    ship_state: Optional[str] = None
    ship_zip_code: Optional[str] = None
    ship_country: Optional[str] = None
    payment_terms: Optional[str] = None
    requires_coc: bool
    requires_fai: bool
    special_requirements: Optional[str] = None
    notes: Optional[str] = None
    is_active: bool
    created_at: datetime

    class Config:
        from_attributes = True


class CustomerCsvImportError(BaseModel):
    row: int
    name: Optional[str] = None
    code: Optional[str] = None
    reason: str


class CustomerCsvImportResponse(BaseModel):
    imported_count: int
    skipped_count: int
    total_rows: int
    created_ids: List[int]
    errors: List[CustomerCsvImportError]
    dry_run: bool = False


def _parse_bool(value: str, default: bool = False) -> bool:
    if value == "":
        return default
    normalized = value.strip().lower()
    if normalized in {"true", "1", "yes", "y"}:
        return True
    if normalized in {"false", "0", "no", "n"}:
        return False
    raise ValueError(f"Invalid boolean value '{value}'")


def generate_customer_code(db: Session, name: str, company_id: int) -> str:
    """Generate a customer code from the name, unique within ``company_id``.

    Codes are unique PER COMPANY (``uq_customers_company_code``, migration 115), so
    the probe reads only the active company's codes -- another tenant's ``ACM001``
    is neither visible here nor a collision. Soft-deleted customers are counted on
    purpose: the constraint has no partial predicate, so a deleted customer still
    owns its code. The number starts at "matching codes + 1" (the historical
    behaviour) and steps past any code already taken, so a hand-keyed ``ACM002``
    can no longer make the generator mint a duplicate.
    """
    # Take first 3 chars of name, uppercase
    base = "".join(c for c in name.upper() if c.isalnum())[:3]
    if len(base) < 3:
        base = base.ljust(3, "X")

    taken = {
        code
        for (code,) in tenant_query(db, Customer, company_id)
        .with_entities(Customer.code)
        .filter(Customer.code.like(f"{base}%"))
        .all()
        if code
    }
    number = len(taken) + 1
    while f"{base}{number:03d}" in taken:
        number += 1
    return f"{base}{number:03d}"


@router.get("/", response_model=List[CustomerResponse])
def list_customers(
    active_only: bool = True,
    search: Optional[str] = None,
    include_deleted: bool = Query(False, description="Include soft-deleted customers (admin only)"),
    limit: int = Query(MAX_CUSTOMER_ROWS, ge=1, le=MAX_CUSTOMER_ROWS),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """List customers, ordered by name.

    Returns at most ``limit`` customers starting at ``offset``. ``search``
    matches name, code, contact name or city, case-insensitively. Rows past the
    limit are not returned; page through them with ``offset``.
    """
    # The default IS the ceiling (MAX_CUSTOMER_ROWS): a zero-argument caller
    # receives the whole customer master exactly as it did before the cap
    # existed, and only a pathological request reaches it.
    #
    # `ge=1` so a negative value cannot reach `.limit()` -- PostgreSQL rejects a
    # negative LIMIT and SQLite silently treats it as "unbounded"; `ge=0` on the
    # offset because PostgreSQL likewise rejects a negative OFFSET.
    query = db.query(Customer).filter(Customer.company_id == company_id)

    # Filter out soft-deleted unless explicitly requested by admin
    if not include_deleted or current_user.role != UserRole.ADMIN:
        query = query.filter(Customer.is_deleted == False)

    if active_only:
        query = query.filter(Customer.is_active == True)

    if search:
        # Matches every field the Customers page's client-side filter matches.
        # It used to be name-only, which meant searching by account code, buyer
        # name or city -- how a buyer actually finds an account -- returned
        # nothing from the server. Widened here AHEAD of the frontend dropping
        # its own filter, so the two can never disagree.
        search_filter = f"%{search}%"
        query = query.filter(
            or_(
                Customer.name.ilike(search_filter),
                Customer.code.ilike(search_filter),
                Customer.contact_name.ilike(search_filter),
                Customer.city.ilike(search_filter),
            )
        )

    customers = query.order_by(Customer.name).offset(offset).limit(limit).all()
    return customers


@router.get("/names")
def list_customer_names(
    limit: int = Query(MAX_CUSTOMER_ROWS, ge=1, le=MAX_CUSTOMER_ROWS),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get an id/name list of selectable customers, for dropdowns.

    Only active, non-deleted customers are returned, ordered by name -- at most
    ``limit`` of them starting at ``offset``.
    """
    # `is_deleted == False` is load-bearing: soft-delete does NOT imply
    # `is_active = False`, so without it a deleted customer stayed selectable in
    # every quote / RFQ / order picker fed by this endpoint. The sibling
    # list_customers has always applied the predicate; this one did not.
    customers = (
        db.query(Customer.id, Customer.name)
        .filter(
            Customer.is_active == True,
            Customer.is_deleted == False,
            Customer.company_id == company_id,
        )
        .order_by(Customer.name)
        .offset(offset)
        .limit(limit)
        .all()
    )
    return [{"id": c.id, "name": c.name} for c in customers]


@router.post("/import-csv", response_model=CustomerCsvImportResponse)
async def import_customers_csv(
    request: Request,
    file: UploadFile = File(...),
    dry_run: bool = Query(False, description="Validate only; no rows are written"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
):
    return await _import_customers_csv_impl(request, file, dry_run, db, current_user, company_id)


@router.get("/{customer_id}", response_model=CustomerResponse)
def get_customer(
    customer_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get customer by ID"""
    customer = db.query(Customer).filter(Customer.id == customer_id, Customer.company_id == company_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")
    return customer


async def _import_customers_csv_impl(
    request: Request,
    file: UploadFile,
    dry_run: bool,
    db: Session,
    current_user: User,
    company_id: int,
):
    """Import customer master records from CSV or XLSX with row-level errors."""
    content = await file.read()
    # Parse + import are CPU/DB-bound sync work; run them in the threadpool so a
    # large upload can't stall the event loop (the request-scoped Session/audit
    # are used sequentially from one worker thread — same as a sync endpoint).
    try:
        table = await run_in_threadpool(parse_import_file, file.filename, content, required_columns={"name"})
    except ImportFileError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _run_import() -> CustomerCsvImportResponse:
        existing_names = {
            (value or "").strip().lower()
            for (value,) in db.query(Customer.name).filter(Customer.company_id == company_id).all()
        }
        existing_codes = {
            (value or "").strip().lower()
            for (value,) in db.query(Customer.code).filter(Customer.company_id == company_id).all()
            if value
        }

        audit = AuditService(db, current_user, request)
        errors: List[CustomerCsvImportError] = []
        created_ids: List[int] = []
        total_rows = 0
        accepted_count = 0

        for row_number, row in table.iter_rows():
            total_rows += 1
            name = row.get("name", "")
            code = row.get("code", "")

            try:
                if not name:
                    raise ValueError("name is required")
                if name.lower() in existing_names:
                    raise ValueError("Customer name already exists")
                if code and code.lower() in existing_codes:
                    raise ValueError("Customer code already exists")

                customer_in = CustomerCreate(
                    name=name,
                    code=code or None,
                    contact_name=row.get("contact_name") or None,
                    email=row.get("email") or None,
                    phone=row.get("phone") or None,
                    address_line1=row.get("address_line1") or None,
                    address_line2=row.get("address_line2") or None,
                    city=row.get("city") or None,
                    state=row.get("state") or None,
                    zip_code=row.get("zip_code") or row.get("postal_code") or None,
                    country=row.get("country") or "USA",
                    ship_to_name=row.get("ship_to_name") or None,
                    ship_address_line1=row.get("ship_address_line1") or None,
                    ship_address_line2=row.get("ship_address_line2") or None,
                    ship_country=row.get("ship_country") or "USA",
                    ship_city=row.get("ship_city") or None,
                    ship_state=row.get("ship_state") or None,
                    ship_zip_code=row.get("ship_zip_code") or None,
                    payment_terms=row.get("payment_terms") or "Net 30",
                    requires_coc=_parse_bool(row.get("requires_coc", ""), True),
                    requires_fai=_parse_bool(row.get("requires_fai", ""), False),
                    special_requirements=row.get("special_requirements") or None,
                    notes=row.get("notes") or None,
                )
                is_active = _parse_bool(row.get("is_active", ""), True)
            except (ValueError, ValidationError) as exc:
                errors.append(
                    CustomerCsvImportError(row=row_number, name=name or None, code=code or None, reason=str(exc))
                )
                continue

            if dry_run:
                existing_names.add(name.lower())
                if code:
                    existing_codes.add(code.lower())
                accepted_count += 1
                continue

            try:
                customer_code = customer_in.code or generate_customer_code(db, customer_in.name, company_id)
                customer = Customer(**customer_in.model_dump(exclude={"code"}), code=customer_code)
                customer.company_id = company_id
                customer.is_active = is_active
                db.add(customer)
                db.flush()
                audit.log_create(
                    "customer", customer.id, customer.name, new_values=customer, extra_data={"source": "import"}
                )
                db.commit()
                db.refresh(customer)
            except Exception as exc:
                db.rollback()
                errors.append(CustomerCsvImportError(row=row_number, name=name, code=code or None, reason=str(exc)))
                continue

            existing_names.add(customer.name.lower())
            if customer.code:
                existing_codes.add(customer.code.lower())
            created_ids.append(customer.id)
            accepted_count += 1

        return CustomerCsvImportResponse(
            imported_count=accepted_count,
            skipped_count=len(errors),
            total_rows=total_rows,
            created_ids=created_ids,
            errors=errors,
            dry_run=dry_run,
        )

    return await run_in_threadpool(_run_import)


@router.get("/{customer_id}/stats")
def get_customer_stats(
    customer_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Get customer statistics including work order counts"""
    customer = db.query(Customer).filter(Customer.id == customer_id, Customer.company_id == company_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")

    # Both child reads are tenant-scoped. The link to a customer is the free-text
    # ``customer_name``, and names are only unique PER COMPANY, so an unscoped read
    # returned every other tenant's parts, work-order numbers and customer POs
    # filed under the same name.
    customer_parts = (
        tenant_query(db, Part, company_id)
        .filter(
            Part.customer_name == customer.name,
            Part.is_deleted == False,  # noqa: E712
        )
        .order_by(Part.part_number)
        .all()
    )
    part_ids = [part.id for part in customer_parts]

    work_orders_query = (
        tenant_query(db, WorkOrder, company_id)
        .options(joinedload(WorkOrder.part))
        .filter(WorkOrder.is_deleted == False)  # noqa: E712
    )

    if part_ids:
        work_orders_query = work_orders_query.filter(
            or_(
                WorkOrder.part_id.in_(part_ids),
                WorkOrder.customer_name == customer.name,
            )
        )
    else:
        work_orders_query = work_orders_query.filter(WorkOrder.customer_name == customer.name)

    work_orders = work_orders_query.order_by(WorkOrder.created_at.desc()).all()

    def _normalize_part_type(value: object) -> str:
        if hasattr(value, "value"):
            return str(value.value)
        return str(value or "")

    def _serialize_part(part: Part) -> dict:
        return {
            "id": part.id,
            "part_number": part.part_number,
            "name": part.name,
            "revision": part.revision,
            "part_type": _normalize_part_type(part.part_type),
            "customer_part_number": part.customer_part_number,
            "is_active": part.is_active,
        }

    def _serialize_work_order(wo: WorkOrder) -> dict:
        status_value = wo.status.value if hasattr(wo.status, "value") else str(wo.status)
        return {
            "id": wo.id,
            "work_order_number": wo.work_order_number,
            "status": status_value,
            "due_date": wo.due_date.isoformat() if wo.due_date else None,
            "quantity_ordered": float(wo.quantity_ordered),
            "created_at": to_utc_iso(wo.created_at),
            "part_id": wo.part_id,
            "part_number": wo.part.part_number if wo.part else None,
            "part_name": wo.part.name if wo.part else None,
            "customer_name": wo.customer_name,
            "customer_po": wo.customer_po,
        }

    serialized_parts = [_serialize_part(part) for part in customer_parts]
    assemblies = [part for part in serialized_parts if part["part_type"] == PartType.ASSEMBLY.value]
    non_assemblies = [part for part in serialized_parts if part["part_type"] != PartType.ASSEMBLY.value]

    serialized_work_orders = [_serialize_work_order(wo) for wo in work_orders]
    status_counts: dict[str, int] = {}
    for wo in serialized_work_orders:
        status = wo["status"]
        status_counts[status] = status_counts.get(status, 0) + 1

    current_statuses = {
        WorkOrderStatus.DRAFT.value,
        WorkOrderStatus.RELEASED.value,
        WorkOrderStatus.IN_PROGRESS.value,
        WorkOrderStatus.ON_HOLD.value,
    }
    past_statuses = {
        WorkOrderStatus.COMPLETE.value,
        WorkOrderStatus.CLOSED.value,
        WorkOrderStatus.CANCELLED.value,
    }

    current_work_orders = [wo for wo in serialized_work_orders if wo["status"] in current_statuses]
    past_work_orders = [wo for wo in serialized_work_orders if wo["status"] in past_statuses]
    part_count = len(serialized_parts)

    return {
        "customer_id": customer_id,
        "customer_name": customer.name,
        "part_count": part_count,
        "work_order_counts": {
            "total": len(serialized_work_orders),
            "by_status": status_counts,
        },
        "parts": non_assemblies,
        "assemblies": assemblies,
        "current_work_orders": current_work_orders,
        "past_work_orders": past_work_orders,
        "recent_work_orders": serialized_work_orders[:10],
    }


@router.post("/", response_model=CustomerResponse)
def create_customer(
    customer_in: CustomerCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(CUSTOMER_CREATE_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Create a customer in the active company. Admin / Manager / Supervisor.

    Supervisor is admitted because New Work Order creates the customer inline when
    the typed name is new, and Supervisor may create work orders.

    ``name`` and ``code`` must each be unique within the company (400 "Customer
    name already exists" / "Customer code already exists"); another company's
    customers never collide. ``code`` is generated from the name when omitted.
    Writes an audit_log CREATE row in the same transaction.
    """
    # Both probes DELIBERATELY see soft-deleted customers: uq_customers_company_name
    # and uq_customers_company_code have no partial predicate, so a deleted customer
    # still owns its name and code (and restore has no collision check).
    if tenant_query(db, Customer, company_id).filter(Customer.name == customer_in.name).first():
        raise HTTPException(status_code=400, detail="Customer name already exists")
    if customer_in.code and tenant_query(db, Customer, company_id).filter(Customer.code == customer_in.code).first():
        raise HTTPException(status_code=400, detail="Customer code already exists")

    code = customer_in.code or generate_customer_code(db, customer_in.name, company_id)

    customer = Customer(**customer_in.model_dump(exclude={"code"}), code=code)
    customer.company_id = company_id
    db.add(customer)
    try:
        # Flush first so the snapshot carries the id and column defaults, and log
        # BEFORE the commit so the audit row commits atomically with the customer.
        db.flush()
        audit.log_create("customer", customer.id, customer.name, new_values=customer)
        db.commit()
    except IntegrityError as exc:
        # TOCTOU backstop: a concurrent create can slip past the probes above.
        db.rollback()
        raise HTTPException(status_code=400, detail="Customer name or code already exists") from exc
    db.refresh(customer)
    return customer


@router.put("/{customer_id}", response_model=CustomerResponse)
def update_customer(
    customer_id: int,
    customer_in: CustomerUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(CUSTOMER_UPDATE_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Update a live customer in the active company. Admin / Manager only.

    Only the supplied fields change; a rename must stay unique within the company.
    Writes an audit_log UPDATE row with the supplied fields' old and new values. For a
    RENAME that row is required evidence: if it cannot be written, nothing is saved (503).
    Export control reads a customer's former names from these rows, so a rename that left
    no row would free a controlled customer's old name for another customer to clear.
    """
    customer = (
        db.query(Customer)
        .filter(Customer.id == customer_id, Customer.company_id == company_id, Customer.is_deleted.is_(False))
        .with_for_update(of=Customer)
        .first()
    )
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")

    update_data = customer_in.model_dump(exclude_unset=True)
    previous = {field: getattr(customer, field) for field in update_data}
    renamed = "name" in update_data and update_data["name"] != customer.name

    # Check name uniqueness if changing. Sees soft-deleted rows on purpose (see
    # create_customer): the per-company constraint spans them.
    if renamed:
        if tenant_query(db, Customer, company_id).filter(Customer.name == update_data["name"]).first():
            raise HTTPException(status_code=400, detail="Customer name already exists")

    for field, value in update_data.items():
        setattr(customer, field, value)

    try:
        # Flush BEFORE the audit call, inside the try. AuditService.log autoflushes on
        # its chain-tail read and swallows any exception as best-effort, so a pending
        # rename that hits uq_customers_company_name there would be eaten and the
        # commit would raise PendingRollbackError (500), not IntegrityError. Flushing
        # here surfaces the constraint violation to this handler first.
        db.flush()
        with required_audit(db, CUSTOMER_RENAME_AUDIT_UNAVAILABLE_DETAIL):
            _log_customer_update(audit, customer, previous, update_data, required=renamed)
        db.commit()
    except IntegrityError as exc:
        # TOCTOU backstop for a concurrent rename onto the same name.
        db.rollback()
        raise HTTPException(status_code=400, detail="Customer name already exists") from exc
    db.refresh(customer)
    return customer


def _join_words(words: List[str]) -> str:
    """``a``, ``a and b``, ``a, b and c``."""
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


@router.delete("/{customer_id}")
def delete_customer(
    customer_id: int,
    request: Request,
    hard_delete: bool = Query(False, description="Permanently delete (use with caution)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
):
    """Soft delete or permanently delete a customer.

    A second soft delete of an already soft-deleted customer is refused **400**;
    ``hard_delete=true`` on a tombstone is still allowed.
    """
    # Deliberately NOT filtered on is_deleted: delete must see the tombstone, both to
    # refuse a double soft delete below and to let hard_delete remove one.
    customer = db.query(Customer).filter(Customer.id == customer_id, Customer.company_id == company_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")

    if customer.is_deleted and not hard_delete:
        # A re-delete would overwrite deleted_at/deleted_by and write a DELETE row
        # claiming the customer was live -- falsifying the only record of the
        # is_active value it had before the first delete.
        raise HTTPException(status_code=400, detail="Customer is already deleted")

    audit = AuditService(db, current_user, request)

    if hard_delete:
        # Check for dependencies -- in THIS company only. Names are unique per
        # company, so an unscoped count refused the delete over another tenant's
        # parts and disclosed how many it had. A part LINKED by ``parts.customer_id``
        # (migration 139) counts too: after a rename its ``customer_name`` snapshot still
        # holds the old name, so the name match alone would miss it, and the plain FK
        # would then fail the delete on Postgres (and orphan the link on SQLite).
        part_count = (
            tenant_query(db, Part, company_id)
            .filter(or_(Part.customer_name == customer.name, Part.customer_id == customer.id))
            .count()
        )
        if part_count > 0:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot hard delete: Customer has {part_count} associated parts",
            )
        from app.services.quality_record_service import car_reference_count, car_reference_refusal

        car_refusal = car_reference_refusal(car_reference_count(db, company_id, customer_id=customer.id), "Customer")
        if car_refusal is not None:
            raise HTTPException(status_code=400, detail=car_refusal)
        # Owned property (AS9100D 8.5.3, migration 129): stock rows, tools and PO receipts naming
        # this customer as owner -- any quantity, any is_active, a voided receipt included. Each
        # holds an FK to the row, so without this the delete would fail at COMMIT instead; and
        # the record of whose property the shop holds must keep naming its owner.
        # Company-scoped counts.
        owned_stock_rows = (
            tenant_query(db, InventoryItem, company_id).filter(InventoryItem.owner_customer_id == customer.id).count()
        )
        # The rows ``POST /inventory/items/{id}/ownership`` can re-own: live and holding stock.
        reownable_stock_rows = (
            tenant_query(db, InventoryItem, company_id)
            .filter(
                InventoryItem.owner_customer_id == customer.id,
                InventoryItem.is_active == True,  # noqa: E712
                InventoryItem.quantity_on_hand > LEDGER_QUANTITY_EPSILON,
            )
            .count()
        )
        owned_tools = tenant_query(db, Tool, company_id).filter(Tool.owner_customer_id == customer.id).count()
        owned_receipts = (
            tenant_query(db, POReceipt, company_id).filter(POReceipt.owner_customer_id == customer.id).count()
        )
        if owned_stock_rows or owned_tools or owned_receipts:
            blocking = []
            if owned_stock_rows:
                blocking.append(f"{owned_stock_rows} inventory stock row{'s' if owned_stock_rows != 1 else ''}")
            if owned_tools:
                blocking.append(f"{owned_tools} tool{'s' if owned_tools != 1 else ''}")
            if owned_receipts:
                blocking.append(f"{owned_receipts} PO receipt{'s' if owned_receipts != 1 else ''}")
            if owned_receipts or reownable_stock_rows < owned_stock_rows:
                # A receipt is a historical record, and a deactivated or empty stock row cannot be
                # re-owned (the ownership verb refuses it): only a soft delete is open.
                remedy = (
                    "Some of these are records whose owner cannot be changed (PO receipts, or stock rows "
                    "that are deactivated or hold no stock), so soft delete the customer instead; it keeps "
                    "them naming their owner."
                )
            else:
                remedy = (
                    "Change their ownership first (POST /inventory/items/{id}/ownership for stock, "
                    "PUT /tool-management/tools/{id} for tools), or soft delete the customer."
                )
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Cannot hard delete: Customer owns {_join_words(blocking)} recorded as customer property. "
                    f"{remedy}"
                ),
            )
        # Export control: a customer with a contract or handling instruction keeps its ROW --
        # it is what ties its historical records (work orders, quotes) to its export control,
        # and a hard delete would free its name for another customer to clear them.
        if export_control_service.customer_has_export_control_records(db, company_id, customer.id):
            raise HTTPException(
                status_code=400,
                detail=CUSTOMER_HARD_DELETE_CONTRACTS_DETAIL,
            )

        # Log BEFORE the terminal commit so the audit row commits atomically
        # with the delete (AuditService.log only flushes; get_db never commits).
        # The full row goes into old_values: after this commit the audit chain is
        # the only place the record still exists.
        audit.log_delete("customer", customer.id, customer.name, old_values=customer)
        db.delete(customer)
        db.commit()
        return {"message": "Customer permanently deleted"}

    # Soft delete. The delete also clears is_active, so the row records the value it
    # had -- restore does not put it back (it re-activates unconditionally), and this
    # row is the only evidence of what the flag was.
    was_active = bool(customer.is_active)
    customer.soft_delete(current_user.id)
    customer.is_active = False
    # Log BEFORE the terminal commit so the audit row persists atomically.
    audit.log_delete(
        "customer",
        customer.id,
        customer.name,
        old_values={"is_deleted": False, "is_active": was_active},
        soft_delete=True,
    )
    db.commit()
    return {"message": "Customer marked as deleted (soft delete)", "can_restore": True}


@router.post("/{customer_id}/restore", summary="Restore a soft-deleted customer")
def restore_customer(
    customer_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
):
    """Restore a soft-deleted customer."""
    customer = db.query(Customer).filter(Customer.id == customer_id, Customer.company_id == company_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")

    if not customer.is_deleted:
        raise HTTPException(status_code=400, detail="Customer is not deleted")

    audit = AuditService(db, current_user, request)

    was_active = bool(customer.is_active)
    customer.restore()
    customer.is_active = True

    # Log BEFORE the terminal commit so the audit row commits atomically with
    # the restore (AuditService.log only flushes; get_db never commits). Both
    # flags the restore writes are recorded -- the is_active flip included.
    audit.log_update(
        "customer",
        customer.id,
        customer.name,
        old_values={"is_deleted": True, "is_active": was_active},
        new_values={"is_deleted": False, "is_active": True},
        action="restore",
    )
    db.commit()

    return {"message": f"Customer {customer.name} restored"}


# --------------------------------------------------------------------------- export control
#
# Claude-plugin brief P0.3. A customer is EXPORT-CONTROLLED when any of its contracts is
# ITAR / export controlled / CUI (any active flag, any dates -- the obligations outlive the
# contract); an AI-external API token then sees that customer's work orders, parts, NCRs,
# quotes, ... redacted. These three routes are the ONLY writer of ``customer_contracts``.
# Owner decision 2026-11-13: only an ADMIN may mark or un-mark a customer, and only as a
# person in the app -- never through an API token (403), whatever the token's role or scope.

# Who may read or change a customer's export control.
EXPORT_CONTROL_ROLES = [UserRole.ADMIN]
EXPORT_CONTROL_API_TOKEN_DETAIL = (
    "An API token cannot read or change a customer's export control: an Admin does it, signed in to the app."
)
EXPORT_CONTROL_AUDIT_UNAVAILABLE_DETAIL = (
    "The audit record for this export-control change could not be saved; nothing was changed. Retry."
)


def _refuse_api_token(current_user: User) -> None:
    if is_api_token_credential(current_user):
        raise HTTPException(status_code=403, detail=EXPORT_CONTROL_API_TOKEN_DETAIL)


def _export_control_customer_or_404(db: Session, company_id: int, customer_id: int) -> Customer:
    try:
        return export_control_service.customer_for_export_control(db, company_id, customer_id)
    except export_control_service.CustomerNotFound as exc:
        raise HTTPException(status_code=404, detail="Customer not found") from exc


def _export_control_view(db: Session, company_id: int, customer: Customer) -> CustomerExportControlResponse:
    control = export_control_service.customer_control_of(db, company_id, customer.id)
    contracts = []
    for contract in export_control_service.customer_contracts(db, company_id, customer.id):
        row = CustomerContractResponse.model_validate(contract)
        row.controlling = export_control_service.contract_is_controlling(contract)
        contracts.append(row)
    return CustomerExportControlResponse(
        customer_id=customer.id,
        customer_name=customer.name,
        customer_is_deleted=bool(customer.is_deleted),
        controlled=control is not None,
        data_classification=control.classification if control is not None else None,
        controlling_contract_id=control.contract_id if control is not None else None,
        contracts=contracts,
    )


@router.get(
    "/{customer_id}/export-control",
    response_model=CustomerExportControlResponse,
    summary="Read a customer's export-control standing and contracts",
)
def get_customer_export_control(
    customer_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(EXPORT_CONTROL_ROLES)),
    company_id: int = Depends(get_current_company_id),
):
    """A customer's export control: ``controlled`` (derived from every contract and classified
    handling instruction it has ever had), the winning classification, and every contract.

    ADMIN only, and never through an API token (403). A soft-deleted customer is readable:
    its historical records stay controlled. 404 for a customer outside the active company.
    """
    _refuse_api_token(current_user)
    customer = _export_control_customer_or_404(db, company_id, customer_id)
    return _export_control_view(db, company_id, customer)


@router.post(
    "/{customer_id}/contracts",
    response_model=CustomerExportControlResponse,
    status_code=201,
    summary="Add a contract to a customer (mark it ITAR / export controlled / CUI)",
)
def create_customer_export_contract(
    customer_id: int,
    payload: CustomerContractCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(EXPORT_CONTROL_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Record a contract under the customer; ``itar_controlled`` / ``export_controlled`` /
    ``contains_cui`` (or classification ``itar_export_controlled`` / ``cui``) makes the customer
    export-controlled for AI-external API tokens from the next request on.

    ADMIN only, never through an API token (403). ``reason`` is required and recorded on the
    REQUIRED audit row (and on a customer STATUS_CHANGE row when the customer's control
    changes); if the audit cannot be written nothing is saved (503). A duplicate
    ``contract_number`` in the company is 409. Returns the customer's export-control view.
    """
    _refuse_api_token(current_user)
    customer = _export_control_customer_or_404(db, company_id, customer_id)
    values = payload.model_dump(exclude={"reason"})
    values["default_data_classification"] = payload.default_data_classification.value
    try:
        with required_audit(db, EXPORT_CONTROL_AUDIT_UNAVAILABLE_DETAIL):
            export_control_service.create_customer_contract(
                db,
                audit,
                company_id=company_id,
                customer=customer,
                values=values,
                reason=payload.reason,
                actor_id=current_user.id,
            )
            db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="A contract with that number already exists") from exc
    db.refresh(customer)
    return _export_control_view(db, company_id, customer)


@router.put(
    "/{customer_id}/contracts/{contract_id}",
    response_model=CustomerExportControlResponse,
    summary="Change a customer's contract (including un-marking export control)",
)
def update_customer_export_contract(
    customer_id: int,
    contract_id: int,
    payload: CustomerContractUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(EXPORT_CONTROL_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Change the supplied fields of one of the customer's contracts. There is no delete:
    un-marking a customer is this ``PUT`` with the flags false.

    ADMIN only, never through an API token (403). ``reason`` is required and recorded on the
    REQUIRED audit row (503 and nothing saved if it cannot be written). 404 when the contract
    is not this customer's in the active company; 409 on a duplicate ``contract_number``. A
    request that changes nothing writes nothing.
    """
    _refuse_api_token(current_user)
    customer = _export_control_customer_or_404(db, company_id, customer_id)
    changes = payload.model_dump(exclude_unset=True, exclude={"reason"})
    if "default_data_classification" in changes and changes["default_data_classification"] is not None:
        changes["default_data_classification"] = DataClassification(changes["default_data_classification"]).value
    try:
        with required_audit(db, EXPORT_CONTROL_AUDIT_UNAVAILABLE_DETAIL):
            export_control_service.update_customer_contract(
                db,
                audit,
                company_id=company_id,
                customer=customer,
                contract_id=contract_id,
                changes=changes,
                reason=payload.reason,
                actor_id=current_user.id,
            )
            db.commit()
    except export_control_service.CustomerNotFound as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail="Contract not found") from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="A contract with that number already exists") from exc
    db.refresh(customer)
    return _export_control_view(db, company_id, customer)
