"""Data export endpoints for CSV and Excel downloads."""

import io
from datetime import date, datetime
from enum import Enum
from typing import Any, List, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Query as SAQuery
from sqlalchemy.orm import Session, joinedload

from app.api.date_window import LOCAL_DATE_FROM_DESCRIPTION, LOCAL_DATE_TO_DESCRIPTION, date_window
from app.api.deps import get_audit_service, get_current_company_id, require_role
from app.core.time_utils import START_AFTER_END_DETAIL
from app.db.database import get_db
from app.models.inventory import InventoryItem, InventoryTransaction
from app.models.part import Part, PartType
from app.models.purchasing import POStatus, PurchaseOrder, PurchaseOrderLine
from app.models.quality import FAIStatus
from app.models.quote import Quote, QuoteStatus
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.services import bom_export_service, fai_service
from app.services.audit_service import AuditService
from app.services.company_time import company_zone
from app.services.export_audit import log_export
from app.services.export_safety import attachment_content_disposition
from app.services.export_service import generate_csv, generate_excel
from app.services.owned_property_service import owner_name_for, owner_names, ownership_key

router = APIRouter()


# Caps the row set an export materializes. ``generate_excel`` builds the whole
# workbook in memory via io.BytesIO before streaming, so the peak is ~2x this.
# Mirrors MAX_IMPORT_ROWS (app/services/import_service.py) -- an export a human
# opens in Excel and an import a human uploads are the same size problem.
MAX_EXPORT_ROWS = 10_000

# Bulk export is its own access category, distinct from a domain read. The
# operational reads behind these datasets are deliberately read-broad (any
# authenticated user in the tenant -- docs/RBAC_PERMISSIONS.md -> Access
# enforcement model), and that stays true; what is gated here is handing the
# WHOLE dataset over as a file in one request. Tier matches the analytics
# custom-report export (``analytics.py`` -> ``export_custom_report``), the
# system's other general-purpose exporter, so /exports/* stops being the odd one
# out among exports. Every route in this module is also audited -- an export is a
# disclosure event (see ``app/services/export_audit.py``).
EXPORT_ROLES = [UserRole.ADMIN, UserRole.MANAGER]

# Every free-text filter below carries a ``max_length``. That is not only the
# a45f738 "bound every export parameter" precedent: once these routes are
# audited, a filter value is no longer transient -- it is copied verbatim into an
# ``audit_log`` row that the 008/060 triggers make un-UPDATE-able and
# un-DELETE-able and that is covered by the integrity hash. Unbounded caller text
# would therefore be unbounded, unremovable text in the chain. The bound matches
# the column each filter compares against (warehouse String(50),
# Quote.customer_name String(255)), so no request that could ever match a row is
# refused. ``export_audit._json_safe`` re-caps as defense in depth for callers
# that reach the seam another way.


class ExportFormat(str, Enum):
    CSV = "csv"
    XLSX = "xlsx"


def fetch_export_rows(query: SAQuery) -> List[Any]:
    """Materialize an export query, refusing rather than silently truncating.

    Over-fetches by one so the over-limit condition is detected exactly instead
    of guessed. Refusal (400) is the right posture here, not truncation: these
    endpoints return a StreamingResponse of a file, which has no channel to
    signal "this is partial", so a truncated spreadsheet is indistinguishable
    from a complete one -- and these are documents a manager reconciles from.
    """
    rows = query.limit(MAX_EXPORT_ROWS + 1).all()
    if len(rows) > MAX_EXPORT_ROWS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"This export matches more than {MAX_EXPORT_ROWS:,} rows. "
                "Narrow the date range or add a filter, then export again."
            ),
        )
    return rows


def get_content_type(format: ExportFormat) -> str:
    if format == ExportFormat.CSV:
        return "text/csv"
    return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def get_file_extension(format: ExportFormat) -> str:
    return format.value


def require_ordered_dates(start_date: Optional[date], end_date: Optional[date]) -> None:
    """422 when a calendar-``Date``-column range is reversed (it used to return an empty file).

    The ``created_at`` filters get the same refusal from ``date_window``; this is the
    check for the exports that filter a ``Date`` column directly (PO ``order_date``,
    ``Quote.quote_date``), which have no time-of-day boundary to convert.
    """
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=START_AFTER_END_DETAIL)


def export_filename(stem: str, zone: ZoneInfo, format: ExportFormat) -> str:
    """``<stem>_<YYYYmmdd_HHMMSS>.<ext>`` stamped on the company's wall clock, not the server's."""
    return f"{stem}_{datetime.now(zone).strftime('%Y%m%d_%H%M%S')}.{get_file_extension(format)}"


# Work Orders Export
@router.get("/work-orders/export")
def export_work_orders(
    format: ExportFormat = Query(ExportFormat.CSV, description="Export format (csv or xlsx)"),
    start_date: Optional[date] = Query(None, description=f"Created on or after. {LOCAL_DATE_FROM_DESCRIPTION}"),
    end_date: Optional[date] = Query(None, description=f"Created on or before. {LOCAL_DATE_TO_DESCRIPTION}"),
    status: Optional[WorkOrderStatus] = Query(None, description="Filter by status"),
    columns: Optional[List[str]] = Query(None, description="Columns to include"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(EXPORT_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Export work orders to CSV or Excel (ADMIN/MANAGER). The export is audited.

    ``start_date``/``end_date`` are inclusive calendar dates in the company time zone
    (local midnight to the next local midnight, converted to UTC). Datetime cells are
    ISO-8601 in the company time zone with their UTC offset (``2026-01-15T17:30:00-06:00``);
    date cells are ``YYYY-MM-DD``.
    """
    zone = company_zone(db, company_id)
    created_from, created_before = date_window(start_date, end_date, zone)
    query = db.query(WorkOrder).filter(WorkOrder.company_id == company_id).options(joinedload(WorkOrder.part))
    query = query.filter(WorkOrder.is_deleted == False)

    if created_from is not None:
        query = query.filter(WorkOrder.created_at >= created_from)
    if created_before is not None:
        query = query.filter(WorkOrder.created_at < created_before)
    if status:
        query = query.filter(WorkOrder.status == status)

    work_orders = fetch_export_rows(query.order_by(WorkOrder.created_at.desc()))

    default_columns = [
        "work_order_number",
        "part_number",
        "part_name",
        "status",
        "priority",
        "quantity_ordered",
        "quantity_complete",
        "quantity_scrapped",
        "customer_name",
        "customer_po",
        "due_date",
        "scheduled_start",
        "actual_start",
        "actual_end",
        "created_at",
    ]

    export_columns = columns if columns else default_columns

    data = []
    for wo in work_orders:
        row = {
            "work_order_number": wo.work_order_number,
            "part_number": wo.part.part_number if wo.part else "",
            "part_name": wo.part.name if wo.part else "",
            "status": wo.status.value if hasattr(wo.status, 'value') else wo.status,
            "priority": wo.priority,
            "quantity_ordered": float(wo.quantity_ordered),
            "quantity_complete": float(wo.quantity_complete or 0),
            "quantity_scrapped": float(wo.quantity_scrapped or 0),
            "customer_name": wo.customer_name or "",
            "customer_po": wo.customer_po or "",
            "due_date": wo.due_date,
            "scheduled_start": wo.scheduled_start,
            "actual_start": wo.actual_start,
            "actual_end": wo.actual_end,
            "created_at": wo.created_at,
        }
        data.append({k: v for k, v in row.items() if k in export_columns})

    log_export(
        db,
        audit,
        dataset="work_order",
        label="work order",
        row_count=len(data),
        export_format=format.value,
        columns=export_columns,
        known_columns=default_columns,
        filters={"start_date": start_date, "end_date": end_date, "status": status},
    )

    filename = export_filename("work_orders", zone, format)

    if format == ExportFormat.CSV:
        content = generate_csv(data, export_columns, zone=zone)
        return StreamingResponse(
            io.StringIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    else:
        content = generate_excel(data, export_columns, "Work Orders", zone=zone)
        return StreamingResponse(
            io.BytesIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )


# Parts Export
@router.get("/parts/export")
def export_parts(
    format: ExportFormat = Query(ExportFormat.CSV, description="Export format (csv or xlsx)"),
    part_type: Optional[PartType] = Query(None, description="Filter by part type"),
    active_only: bool = Query(True, description="Only export active parts"),
    columns: Optional[List[str]] = Query(None, description="Columns to include"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(EXPORT_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Export parts to CSV or Excel (ADMIN/MANAGER). The export is audited.

    Datetime cells are ISO-8601 in the company time zone with their UTC offset.
    """
    zone = company_zone(db, company_id)
    query = db.query(Part).filter(Part.company_id == company_id, Part.is_deleted == False)

    if part_type:
        query = query.filter(Part.part_type == part_type)
    if active_only:
        query = query.filter(Part.is_active == True)

    parts = fetch_export_rows(query.order_by(Part.part_number))

    default_columns = [
        "part_number",
        "name",
        "description",
        "part_type",
        "revision",
        "status",
        "unit_of_measure",
        "standard_cost",
        "lead_time_days",
        "reorder_point",
        "reorder_quantity",
        "safety_stock",
        "customer_part_number",
        "created_at",
    ]

    export_columns = columns if columns else default_columns

    data = []
    for p in parts:
        row = {
            "part_number": p.part_number,
            "name": p.name,
            "description": p.description or "",
            "part_type": p.part_type.value if hasattr(p.part_type, 'value') else p.part_type,
            "revision": p.revision or "",
            "status": p.status or "",
            "unit_of_measure": (
                p.unit_of_measure.value if hasattr(p.unit_of_measure, 'value') else str(p.unit_of_measure)
            ),
            "standard_cost": float(p.standard_cost or 0),
            "lead_time_days": p.lead_time_days,
            "reorder_point": float(p.reorder_point or 0),
            "reorder_quantity": float(p.reorder_quantity or 0),
            "safety_stock": float(p.safety_stock or 0),
            "customer_part_number": p.customer_part_number or "",
            "created_at": p.created_at,
        }
        data.append({k: v for k, v in row.items() if k in export_columns})

    log_export(
        db,
        audit,
        dataset="part",
        label="part",
        row_count=len(data),
        export_format=format.value,
        columns=export_columns,
        known_columns=default_columns,
        filters={"part_type": part_type, "active_only": active_only},
    )

    filename = export_filename("parts", zone, format)

    if format == ExportFormat.CSV:
        content = generate_csv(data, export_columns, zone=zone)
        return StreamingResponse(
            io.StringIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    else:
        content = generate_excel(data, export_columns, "Parts", zone=zone)
        return StreamingResponse(
            io.BytesIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )


# Inventory Export
@router.get("/inventory/export")
def export_inventory(
    format: ExportFormat = Query(ExportFormat.CSV, description="Export format (csv or xlsx)"),
    warehouse: Optional[str] = Query(None, max_length=50, description="Filter by warehouse"),
    has_quantity: bool = Query(True, description="Only items with nonzero quantity (negatives included)"),
    columns: Optional[List[str]] = Query(None, description="Columns to include"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(EXPORT_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Export inventory to CSV or Excel (ADMIN/MANAGER). The export is audited.

    Datetime cells (``received_date`` is a timestamp) are ISO-8601 in the company time
    zone with their UTC offset.

    ``ownership`` (company / customer / supplier, AS9100D 8.5.3) and ``owner_name`` say
    whose material each row is. ``total_value`` is kept per row for every owner, so a
    reader totalling the company's own inventory filters on ``ownership = company``.
    """
    zone = company_zone(db, company_id)
    query = (
        db.query(InventoryItem).filter(InventoryItem.company_id == company_id).options(joinedload(InventoryItem.part))
    )
    query = query.filter(InventoryItem.is_active == True)

    if warehouse:
        query = query.filter(InventoryItem.warehouse == warehouse)
    if has_quantity:
        # != 0, not > 0 -- matches the inventory LIST view (inventory.py, B11): the
        # shortage posture deliberately drives a lot NEGATIVE rather than fail a
        # completion, and the exported spreadsheet is what a manager reconciles from,
        # so a driven-negative lot must be visible here too, not just on screen.
        query = query.filter(InventoryItem.quantity_on_hand != 0)

    items = fetch_export_rows(query.order_by(InventoryItem.part_id, InventoryItem.location))

    default_columns = [
        "part_number",
        "part_name",
        "location",
        "warehouse",
        "quantity_on_hand",
        "quantity_allocated",
        "quantity_available",
        "lot_number",
        "serial_number",
        "unit_cost",
        "total_value",
        "received_date",
        "ownership",
        "owner_name",
    ]

    export_columns = columns if columns else default_columns

    # Owner names for the whole export in at most two tenant-scoped queries.
    names = owner_names(db, company_id, items)
    data = []
    for item in items:
        qty = float(item.quantity_on_hand or 0)
        cost = float(item.unit_cost or 0)
        row = {
            "part_number": item.part.part_number if item.part else "",
            "part_name": item.part.name if item.part else "",
            "location": item.location or "",
            "warehouse": item.warehouse or "",
            "quantity_on_hand": qty,
            "quantity_allocated": float(item.quantity_allocated or 0),
            "quantity_available": float(item.quantity_available or qty),
            "lot_number": item.lot_number or "",
            "serial_number": item.serial_number or "",
            "unit_cost": cost,
            "total_value": qty * cost,
            "received_date": item.received_date,
            "ownership": ownership_key(item)[0],
            "owner_name": owner_name_for(item, names) or "",
        }
        data.append({k: v for k, v in row.items() if k in export_columns})

    log_export(
        db,
        audit,
        dataset="inventory_item",
        label="inventory",
        row_count=len(data),
        export_format=format.value,
        columns=export_columns,
        known_columns=default_columns,
        filters={"warehouse": warehouse, "has_quantity": has_quantity},
    )

    filename = export_filename("inventory", zone, format)

    if format == ExportFormat.CSV:
        content = generate_csv(data, export_columns, zone=zone)
        return StreamingResponse(
            io.StringIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    else:
        content = generate_excel(data, export_columns, "Inventory", zone=zone)
        return StreamingResponse(
            io.BytesIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )


# Purchase Orders Export
@router.get("/purchase-orders/export")
def export_purchase_orders(
    format: ExportFormat = Query(ExportFormat.CSV, description="Export format (csv or xlsx)"),
    start_date: Optional[date] = Query(None, description="Filter by order date from"),
    end_date: Optional[date] = Query(None, description="Filter by order date to"),
    status: Optional[POStatus] = Query(None, description="Filter by status"),
    vendor_id: Optional[int] = Query(None, description="Filter by vendor"),
    columns: Optional[List[str]] = Query(None, description="Columns to include"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(EXPORT_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Export purchase orders to CSV or Excel (ADMIN/MANAGER). The export is audited.

    ``start_date``/``end_date`` filter the ``order_date`` calendar column (no time of
    day, so no zone conversion); a reversed range is a 422. Datetime cells are ISO-8601
    in the company time zone with their UTC offset.
    """
    require_ordered_dates(start_date, end_date)
    zone = company_zone(db, company_id)
    query = (
        db.query(PurchaseOrder)
        .filter(
            PurchaseOrder.company_id == company_id,
            PurchaseOrder.is_deleted == False,  # noqa: E712
        )
        .options(
            # Vendor deliberately unfiltered on soft delete (both PO exports): an export of
            # historical purchase orders must name the supplier each was placed with, deleted
            # or not. Filtering would blank a column of the record, not protect anything.
            joinedload(PurchaseOrder.vendor),
            joinedload(PurchaseOrder.lines).joinedload(PurchaseOrderLine.part),
        )
    )

    if start_date:
        query = query.filter(PurchaseOrder.order_date >= start_date)
    if end_date:
        query = query.filter(PurchaseOrder.order_date <= end_date)
    if status:
        query = query.filter(PurchaseOrder.status == status)
    if vendor_id:
        query = query.filter(PurchaseOrder.vendor_id == vendor_id)

    pos = fetch_export_rows(query.order_by(PurchaseOrder.created_at.desc()))

    default_columns = [
        "po_number",
        "vendor_name",
        "vendor_code",
        "status",
        "order_date",
        "required_date",
        "expected_date",
        "subtotal",
        "tax",
        "shipping",
        "total",
        "line_count",
        "created_at",
    ]

    export_columns = columns if columns else default_columns

    data = []
    for po in pos:
        row = {
            "po_number": po.po_number,
            "vendor_name": po.vendor.name if po.vendor else "",
            "vendor_code": po.vendor.code if po.vendor else "",
            "status": po.status.value if hasattr(po.status, 'value') else po.status,
            "order_date": po.order_date,
            "required_date": po.required_date,
            "expected_date": po.expected_date,
            "subtotal": float(po.subtotal or 0),
            "tax": float(po.tax or 0),
            "shipping": float(po.shipping or 0),
            "total": float(po.total or 0),
            "line_count": len(po.lines),
            "created_at": po.created_at,
        }
        data.append({k: v for k, v in row.items() if k in export_columns})

    log_export(
        db,
        audit,
        dataset="purchase_order",
        label="purchase order",
        row_count=len(data),
        export_format=format.value,
        columns=export_columns,
        known_columns=default_columns,
        filters={
            "start_date": start_date,
            "end_date": end_date,
            "status": status,
            "vendor_id": vendor_id,
        },
    )

    filename = export_filename("purchase_orders", zone, format)

    if format == ExportFormat.CSV:
        content = generate_csv(data, export_columns, zone=zone)
        return StreamingResponse(
            io.StringIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    else:
        content = generate_excel(data, export_columns, "Purchase Orders", zone=zone)
        return StreamingResponse(
            io.BytesIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )


# Purchase Order Lines Export (detailed)
@router.get("/purchase-orders/lines/export")
def export_purchase_order_lines(
    format: ExportFormat = Query(ExportFormat.CSV, description="Export format (csv or xlsx)"),
    start_date: Optional[date] = Query(None, description="Filter by order date from"),
    end_date: Optional[date] = Query(None, description="Filter by order date to"),
    status: Optional[POStatus] = Query(None, description="Filter by PO status"),
    columns: Optional[List[str]] = Query(None, description="Columns to include"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(EXPORT_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Export purchase order lines, detailed, to CSV or Excel (ADMIN/MANAGER). The export is audited.

    ``start_date``/``end_date`` filter the parent PO's ``order_date`` calendar column; a
    reversed range is a 422.
    """
    require_ordered_dates(start_date, end_date)
    zone = company_zone(db, company_id)
    # Tenant scope, on BOTH sides of the join. ``PurchaseOrderLine.company_id``
    # (TenantMixin) is the authoritative scope; the parent predicate additionally
    # stops a line from being read through a foreign PO. The join is
    # UNCONDITIONAL on purpose: it used to live inside the optional-filter block
    # below, so a request with no query parameters had no join for a parent
    # predicate to apply to -- and the child column was never filtered at all,
    # which is how this endpoint returned every company's PO lines.
    #
    # The parent's soft-delete predicate is on the same filter for the same
    # reason, and matches export_purchase_orders above: `PurchaseOrderLine` has
    # no SoftDeleteMixin and `delete_purchase_order` does not touch the child
    # rows, so without it a retracted PO's number and vendor keep rendering onto
    # every surviving line. The delete guard refuses once any line has been
    # received, so those survivors are precisely the OPEN COMMITMENTS -- the
    # rows a manager reconciles open purchase commitments from.
    query = (
        db.query(PurchaseOrderLine)
        .join(PurchaseOrder)
        .filter(
            PurchaseOrderLine.company_id == company_id,
            PurchaseOrder.company_id == company_id,
            PurchaseOrder.is_deleted == False,  # noqa: E712
        )
        .options(
            # Vendor deliberately unfiltered on soft delete -- see the PO export above.
            joinedload(PurchaseOrderLine.purchase_order).joinedload(PurchaseOrder.vendor),
            joinedload(PurchaseOrderLine.part),
        )
    )

    if start_date:
        query = query.filter(PurchaseOrder.order_date >= start_date)
    if end_date:
        query = query.filter(PurchaseOrder.order_date <= end_date)
    if status:
        query = query.filter(PurchaseOrder.status == status)

    lines = fetch_export_rows(query)

    default_columns = [
        "po_number",
        "line_number",
        "vendor_name",
        "part_number",
        "part_name",
        "quantity_ordered",
        "quantity_received",
        "unit_price",
        "line_total",
        "required_date",
        "is_closed",
    ]

    export_columns = columns if columns else default_columns

    data = []
    for line in lines:
        row = {
            "po_number": line.purchase_order.po_number if line.purchase_order else "",
            "line_number": line.line_number,
            "vendor_name": (
                line.purchase_order.vendor.name if line.purchase_order and line.purchase_order.vendor else ""
            ),
            "part_number": line.part.part_number if line.part else "",
            "part_name": line.part.name if line.part else "",
            "quantity_ordered": float(line.quantity_ordered or 0),
            "quantity_received": float(line.quantity_received or 0),
            "unit_price": float(line.unit_price or 0),
            "line_total": float(line.line_total or 0),
            "required_date": line.required_date,
            "is_closed": line.is_closed,
        }
        data.append({k: v for k, v in row.items() if k in export_columns})

    log_export(
        db,
        audit,
        dataset="purchase_order_line",
        label="purchase order line",
        row_count=len(data),
        export_format=format.value,
        columns=export_columns,
        known_columns=default_columns,
        filters={"start_date": start_date, "end_date": end_date, "status": status},
    )

    filename = export_filename("po_lines", zone, format)

    if format == ExportFormat.CSV:
        content = generate_csv(data, export_columns, zone=zone)
        return StreamingResponse(
            io.StringIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    else:
        content = generate_excel(data, export_columns, "PO Lines", zone=zone)
        return StreamingResponse(
            io.BytesIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )


# Quotes Export
@router.get("/quotes/export")
def export_quotes(
    format: ExportFormat = Query(ExportFormat.CSV, description="Export format (csv or xlsx)"),
    start_date: Optional[date] = Query(None, description="Filter by quote date from"),
    end_date: Optional[date] = Query(None, description="Filter by quote date to"),
    status: Optional[QuoteStatus] = Query(None, description="Filter by status"),
    customer: Optional[str] = Query(None, max_length=255, description="Filter by customer name"),
    columns: Optional[List[str]] = Query(None, description="Columns to include"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(EXPORT_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Export quotes to CSV or Excel (ADMIN/MANAGER). The export is audited.

    ``start_date``/``end_date`` filter the ``quote_date`` calendar column (no time of
    day, so no zone conversion); a reversed range is a 422. Datetime cells are ISO-8601
    in the company time zone with their UTC offset.
    """
    require_ordered_dates(start_date, end_date)
    zone = company_zone(db, company_id)
    query = db.query(Quote).filter(Quote.company_id == company_id).options(joinedload(Quote.lines))

    if start_date:
        query = query.filter(Quote.quote_date >= start_date)
    if end_date:
        query = query.filter(Quote.quote_date <= end_date)
    if status:
        query = query.filter(Quote.status == status)
    if customer:
        query = query.filter(Quote.customer_name.ilike(f"%{customer}%"))

    quotes = fetch_export_rows(query.order_by(Quote.created_at.desc()))

    default_columns = [
        "quote_number",
        "revision",
        "customer_name",
        "customer_contact",
        "customer_email",
        "status",
        "quote_date",
        "valid_until",
        "subtotal",
        "total",
        "lead_time_days",
        "line_count",
        "created_at",
    ]

    export_columns = columns if columns else default_columns

    data = []
    for q in quotes:
        row = {
            "quote_number": q.quote_number,
            "revision": q.revision or "",
            "customer_name": q.customer_name or "",
            "customer_contact": q.customer_contact or "",
            "customer_email": q.customer_email or "",
            "status": q.status.value if hasattr(q.status, 'value') else q.status,
            "quote_date": q.quote_date,
            "valid_until": q.valid_until,
            "subtotal": float(q.subtotal or 0),
            "total": float(q.total or 0),
            "lead_time_days": q.lead_time_days,
            "line_count": len(q.lines),
            "created_at": q.created_at,
        }
        data.append({k: v for k, v in row.items() if k in export_columns})

    log_export(
        db,
        audit,
        dataset="quote",
        label="quote",
        row_count=len(data),
        export_format=format.value,
        columns=export_columns,
        known_columns=default_columns,
        filters={
            "start_date": start_date,
            "end_date": end_date,
            "status": status,
            "customer": customer,
        },
    )

    filename = export_filename("quotes", zone, format)

    if format == ExportFormat.CSV:
        content = generate_csv(data, export_columns, zone=zone)
        return StreamingResponse(
            io.StringIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    else:
        content = generate_excel(data, export_columns, "Quotes", zone=zone)
        return StreamingResponse(
            io.BytesIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )


# Inventory Transactions Export
@router.get("/inventory/transactions/export")
def export_inventory_transactions(
    format: ExportFormat = Query(ExportFormat.CSV, description="Export format (csv or xlsx)"),
    start_date: Optional[date] = Query(None, description=f"Transactions on or after. {LOCAL_DATE_FROM_DESCRIPTION}"),
    end_date: Optional[date] = Query(None, description=f"Transactions on or before. {LOCAL_DATE_TO_DESCRIPTION}"),
    part_id: Optional[int] = Query(None, description="Filter by part"),
    transaction_type: Optional[str] = Query(None, max_length=40, description="Filter by transaction type"),
    columns: Optional[List[str]] = Query(None, description="Columns to include"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(EXPORT_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Export inventory transactions to CSV or Excel (ADMIN/MANAGER). The export is audited.

    ``start_date``/``end_date`` are inclusive calendar dates in the company time zone
    (local midnight to the next local midnight, converted to UTC). Datetime cells are
    ISO-8601 in the company time zone with their UTC offset.
    """
    zone = company_zone(db, company_id)
    created_from, created_before = date_window(start_date, end_date, zone)
    query = (
        db.query(InventoryTransaction)
        .filter(InventoryTransaction.company_id == company_id)
        .options(joinedload(InventoryTransaction.part))
    )

    if created_from is not None:
        query = query.filter(InventoryTransaction.created_at >= created_from)
    if created_before is not None:
        query = query.filter(InventoryTransaction.created_at < created_before)
    if part_id:
        query = query.filter(InventoryTransaction.part_id == part_id)
    if transaction_type:
        query = query.filter(InventoryTransaction.transaction_type == transaction_type)

    transactions = fetch_export_rows(query.order_by(InventoryTransaction.created_at.desc()))

    default_columns = [
        "part_number",
        "part_name",
        "transaction_type",
        "quantity",
        "from_location",
        "to_location",
        "lot_number",
        "serial_number",
        "reference_type",
        "reference_number",
        "unit_cost",
        "total_cost",
        "reason_code",
        "notes",
        "created_at",
    ]

    export_columns = columns if columns else default_columns

    data = []
    for txn in transactions:
        row = {
            "part_number": txn.part.part_number if txn.part else "",
            "part_name": txn.part.name if txn.part else "",
            "transaction_type": (
                txn.transaction_type.value if hasattr(txn.transaction_type, 'value') else txn.transaction_type
            ),
            "quantity": float(txn.quantity or 0),
            "from_location": txn.from_location or "",
            "to_location": txn.to_location or "",
            "lot_number": txn.lot_number or "",
            "serial_number": txn.serial_number or "",
            "reference_type": txn.reference_type or "",
            "reference_number": txn.reference_number or "",
            "unit_cost": float(txn.unit_cost or 0),
            "total_cost": float(txn.total_cost or 0),
            "reason_code": txn.reason_code or "",
            "notes": txn.notes or "",
            "created_at": txn.created_at,
        }
        data.append({k: v for k, v in row.items() if k in export_columns})

    log_export(
        db,
        audit,
        dataset="inventory_transaction",
        label="inventory transaction",
        row_count=len(data),
        export_format=format.value,
        columns=export_columns,
        known_columns=default_columns,
        filters={
            "start_date": start_date,
            "end_date": end_date,
            "part_id": part_id,
            "transaction_type": transaction_type,
        },
    )

    filename = export_filename("inventory_transactions", zone, format)

    if format == ExportFormat.CSV:
        content = generate_csv(data, export_columns, zone=zone)
        return StreamingResponse(
            io.StringIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    else:
        content = generate_excel(data, export_columns, "Transactions", zone=zone)
        return StreamingResponse(
            io.BytesIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )


# FAI Log Export -- the FAI log of record as a file
#
# The first seven default columns are the paper log this replaces, in its order (form QF
# 7.5-3.4: FAI Report #, Date Submitted, Part #, Product Description, Customer, Job #,
# Complete (X)); the rest are what that log never captured. ``is_complete`` is written as
# the form's "X" (blank while open) so the file reads like the log it continues.
FAI_LOG_LEGACY_COLUMNS = [
    "fai_number",
    "log_date",
    "part_number",
    "part_name",
    "customer",
    "job_number",
    "is_complete",
]
FAI_LOG_EXTRA_COLUMNS = [
    "part_revision",
    "customer_po",
    "status",
    "fai_type",
    "reason",
    "serial_number",
    "inspection_date",
    "completed_date",
    "customer_approval_required",
    "customer_approved",
    "customer_approval_date",
]


@router.get("/fai/export")
def export_fai_log(
    format: ExportFormat = Query(ExportFormat.CSV, description="Export format (csv or xlsx)"),
    start_date: Optional[date] = Query(None, description="Log date from (inclusive, Central)"),
    end_date: Optional[date] = Query(None, description="Log date to (inclusive, Central)"),
    status: Optional[FAIStatus] = Query(None, description="Filter by FAI status (result)"),
    customer: Optional[str] = Query(None, max_length=255, description="Customer name contains"),
    part_id: Optional[int] = Query(None, gt=0, description="Filter by part"),
    work_order_id: Optional[int] = Query(None, gt=0, description="Filter by work order (job)"),
    search: Optional[str] = Query(
        None, max_length=255, description="FAI #, part # or description, job #, customer PO or serial contains"
    ),
    columns: Optional[List[str]] = Query(None, description="Columns to include"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(EXPORT_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Export the FAI log of record to CSV or Excel (ADMIN/MANAGER). The export is audited.

    Same lines and filters as ``GET /quality/fai/log``, newest first. A line keeps naming a
    since-deleted part or work order: the log is a historical record.
    """
    query = fai_service.fai_log_query(
        db,
        company_id,
        start_date=start_date,
        end_date=end_date,
        status=status,
        customer=customer,
        part_id=part_id,
        work_order_id=work_order_id,
        search=search,
    )
    lines = fai_service.fai_log_rows(fetch_export_rows(query))

    default_columns = FAI_LOG_LEGACY_COLUMNS + FAI_LOG_EXTRA_COLUMNS
    export_columns = columns if columns else default_columns

    data = []
    for line in lines:
        row = {
            "fai_number": line.fai_number,
            "log_date": line.log_date,
            "part_number": line.part_number or "",
            "part_name": line.part_name or "",
            "customer": line.customer or "",
            "job_number": line.job_number or "",
            "is_complete": "X" if line.is_complete else "",
            "part_revision": line.part_revision or "",
            "customer_po": line.customer_po or "",
            "status": line.status.value,
            "fai_type": line.fai_type or "",
            "reason": line.reason or "",
            "serial_number": line.serial_number or "",
            "inspection_date": line.inspection_date,
            "completed_date": line.completed_date,
            "customer_approval_required": line.customer_approval_required,
            "customer_approved": line.customer_approved,
            "customer_approval_date": line.customer_approval_date,
        }
        data.append({k: v for k, v in row.items() if k in export_columns})

    log_export(
        db,
        audit,
        dataset="fai",
        label="FAI log",
        row_count=len(data),
        export_format=format.value,
        columns=export_columns,
        known_columns=default_columns,
        filters={
            "start_date": start_date,
            "end_date": end_date,
            "status": status,
            "customer": customer,
            "part_id": part_id,
            "work_order_id": work_order_id,
            "search": search,
        },
    )

    filename = f"fai_log_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{get_file_extension(format)}"

    if format == ExportFormat.CSV:
        content = generate_csv(data, export_columns)
        return StreamingResponse(
            io.StringIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    else:
        content = generate_excel(data, export_columns, "FAI Log")
        return StreamingResponse(
            io.BytesIO(content),
            media_type=get_content_type(format),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )


# BOM Export (one revision)
@router.get("/bom/export")
def export_bom(
    format: ExportFormat = Query(ExportFormat.CSV, description="Export format (csv or xlsx)"),
    bom_id: Optional[int] = Query(None, gt=0, description="The BOM (revision) to export"),
    part_id: Optional[int] = Query(None, gt=0, description="Or: the assembly part; its active BOM unless revision"),
    revision: Optional[str] = Query(None, max_length=20, description="With part_id: the BOM at this revision label"),
    columns: Optional[List[str]] = Query(None, description="Columns to include"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(EXPORT_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Export one BOM revision's lines to CSV or Excel (ADMIN/MANAGER). The export is audited.

    Name the BOM by ``bom_id``, or by ``part_id`` plus an optional ``revision`` label (matched
    trimmed and case-insensitively; without it, the part's active BOM). 422 for neither or both,
    404 when no live BOM in your company matches, 409 when two BOMs of the part share the label
    (export by ``bom_id``). One row per line; no column is a datetime.
    """
    bom = bom_export_service.resolve_export_bom(db, company_id, bom_id=bom_id, part_id=part_id, revision=revision)
    part, rows = bom_export_service.bom_export_rows(db, company_id, bom)
    if len(rows) > MAX_EXPORT_ROWS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"This BOM has more than {MAX_EXPORT_ROWS:,} lines.",
        )

    default_columns = bom_export_service.BOM_EXPORT_COLUMNS
    export_columns = columns if columns else default_columns
    data = [{k: v for k, v in row.items() if k in export_columns} for row in rows]

    log_export(
        db,
        audit,
        dataset="bom",
        label="BOM line",
        row_count=len(data),
        export_format=format.value,
        columns=export_columns,
        known_columns=default_columns,
        filters={"bom_id": bom_id, "part_id": part_id, "revision": revision},
        resource_id=bom.id,
        resource_identifier=f"{part.part_number if part is not None else bom.part_id} rev {bom.revision or ''}".strip(),
    )

    zone = company_zone(db, company_id)
    stem = f"bom_{part.part_number if part is not None else bom.part_id}_rev{bom.revision or ''}"
    filename = export_filename(stem, zone, format)
    disposition = {"Content-Disposition": attachment_content_disposition(filename)}
    if format == ExportFormat.CSV:
        return StreamingResponse(
            io.StringIO(generate_csv(data, export_columns, zone=zone)),
            media_type=get_content_type(format),
            headers=disposition,
        )
    return StreamingResponse(
        io.BytesIO(generate_excel(data, export_columns, "BOM", zone=zone)),
        media_type=get_content_type(format),
        headers=disposition,
    )
