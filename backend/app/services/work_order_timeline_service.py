"""Bounded, read-only job history. No audit payloads, rates, costs or auth context.

Each source query takes at most page_size + 1 rows using the same global cursor.
The merge therefore remains bounded even when one job has years of history.
Supplemental quality telemetry is labelled separately and does not fill holes
in authoritative history. Actor lookup is tenant-scoped, including historically mis-parented FKs.
"""

from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import and_, literal, or_, select

from app.db.ledger_filter import work_order_ledger_filter
from app.db.tenant_filter import tenant_query
from app.models.audit_log import AuditLog
from app.models.inventory import InventoryTransaction
from app.models.operational_event import OperationalEvent
from app.models.part import Part
from app.models.process_sheet import OperationStepRecord
from app.models.production_receipt import ProductionReceipt
from app.models.quality import FirstArticleInspection, NonConformanceReport
from app.models.time_entry import TimeEntry
from app.models.work_order import WorkOrder, WorkOrderOperation
from app.models.work_order_blocker import WorkOrderBlocker
from app.services.entity_timeline import TimelineSource, actor_in_tenant, check_window, decode_cursor, run_timeline


def _value(value):
    return value.value if hasattr(value, "value") else value


# The column naming the operation a timeline row belongs to, per source model. Every item a
# single operation owns carries ``operation_id``, so a reader can tie it to that operation by
# a field rather than by parsing its link -- and the AI-external redaction does exactly that
# (``operation_id`` is an identifying key there): a blocker filed against an operation links
# to ``#job-blockers``, not to the operation, and its free-text title reached an AI-external
# token although the operation itself was withheld (code review P0 round 2, finding 3).
_OPERATION_COLUMN = {
    WorkOrderOperation: "id",
    ProductionReceipt: "operation_id",
    TimeEntry: "operation_id",
    WorkOrderBlocker: "operation_id",
    OperationStepRecord: "work_order_operation_id",
}


def _operation_id(model, row):
    column = _OPERATION_COLUMN.get(model)
    return getattr(row, column) if column else None


PART_CHANGE_AUDIT_PREFIX = "Changed the part of "


def _deleted_operation_ids(db, company_id, wo):
    """Ids of this job's steps a DRAFT part-change rebuild deleted, read from its own audit rows.

    The audit rows written against those steps (created, edited, ...) are the job's history, but
    the steps are gone, so the live-operation subquery no longer reaches them. Every part change
    records ``operations_before`` on its REQUIRED audit row (``work_order_part_change_service``);
    that list is the authority. An id now owned by another work order's step (an engine that reuses
    freed ids) is dropped rather than shown on the wrong job.
    """
    rows = (
        db.query(AuditLog.extra_data)
        .filter(
            AuditLog.resource_type == "work_order",
            AuditLog.resource_id == wo.id,
            AuditLog.success == "true",
            AuditLog.description.like(PART_CHANGE_AUDIT_PREFIX + "%"),
        )
        .all()
    )
    ids = set()
    for (extra,) in rows:
        if not isinstance(extra, dict) or extra.get("transition") != "part_changed":
            continue
        for summary in extra.get("operations_before") or []:
            if isinstance(summary, dict) and isinstance(summary.get("id"), int):
                ids.add(summary["id"])
    if not ids:
        return []
    reused = {
        row[0]
        for row in db.query(WorkOrderOperation.id)
        .filter(WorkOrderOperation.id.in_(ids), WorkOrderOperation.work_order_id != wo.id)
        .all()
    }
    return sorted(ids - reused)


def list_work_order_timeline(
    db, company_id, work_order_id, *, category=None, actor_id=None, start_at=None, end_at=None, cursor=None, limit=30
):
    wo = (
        tenant_query(db, WorkOrder, company_id)
        .filter(WorkOrder.id == work_order_id, WorkOrder.is_deleted.is_(False))
        .first()
    )
    if wo is None:
        raise HTTPException(404, "Work order not found")
    if actor_id is not None and not actor_in_tenant(db, company_id, actor_id):
        return {"items": [], "next_cursor": None}
    after = decode_cursor(cursor)
    check_window(start_at, end_at)
    op_ids = select(WorkOrderOperation.id).where(
        WorkOrderOperation.company_id == company_id, WorkOrderOperation.work_order_id == wo.id
    )
    time_ids = select(TimeEntry.id).where(TimeEntry.company_id == company_id, TimeEntry.work_order_id == wo.id)
    ncr_ids = select(NonConformanceReport.id).where(
        NonConformanceReport.company_id == company_id,
        NonConformanceReport.work_order_id == wo.id,
        NonConformanceReport.is_deleted.is_(False),
    )
    audit_ncr_ids = select(NonConformanceReport.id).where(
        NonConformanceReport.company_id == company_id, NonConformanceReport.work_order_id == wo.id
    )
    fai_ids = select(FirstArticleInspection.id).where(
        FirstArticleInspection.company_id == company_id, FirstArticleInspection.work_order_id == wo.id
    )
    blocker_ids = select(WorkOrderBlocker.id).where(
        WorkOrderBlocker.company_id == company_id, WorkOrderBlocker.work_order_id == wo.id
    )
    deleted_op_ids = _deleted_operation_ids(db, company_id, wo)
    url = f"/work-orders/{wo.id}"
    sources = []

    def add(model, source, kind, at, actor, filters, render, evidence="business_record"):
        sources.append(
            TimelineSource(
                model=model,
                source=source,
                category=kind,
                at=at,
                actor=actor,
                filters=filters,
                render=render,
                evidence=evidence,
                annotate=lambda row: {
                    "operation_id": _operation_id(model, row),
                    "_part_id": row.part_id if model is InventoryTransaction else None,
                },
            )
        )

    add(
        WorkOrder,
        "job-created",
        "job",
        WorkOrder.created_at,
        WorkOrder.created_by,
        [WorkOrder.id == wo.id],
        lambda row: ("Work order created", row.work_order_number, "Work order", url),
    )
    add(
        WorkOrderOperation,
        "operation-start",
        "production",
        WorkOrderOperation.actual_start,
        literal(None),
        [WorkOrderOperation.work_order_id == wo.id],
        lambda row: (
            "Operation started",
            f"{row.operation_number or row.sequence} · {row.name}",
            "Operation",
            url + f"#operation-{row.id}",
        ),
    )
    add(
        WorkOrderOperation,
        "operation-end",
        "production",
        WorkOrderOperation.actual_end,
        literal(None),
        [WorkOrderOperation.work_order_id == wo.id],
        lambda row: (
            "Operation finished",
            f"{row.operation_number or row.sequence} · {row.name}",
            "Operation",
            url + f"#operation-{row.id}",
        ),
    )
    add(
        TimeEntry,
        "clock-in",
        "labor",
        TimeEntry.clock_in,
        TimeEntry.user_id,
        [TimeEntry.work_order_id == wo.id],
        lambda row: ("Clocked in", f"{_value(row.entry_type)} session", "Labor record", url + "#job-timeline"),
    )
    add(
        TimeEntry,
        "clock-out",
        "labor",
        TimeEntry.clock_out,
        TimeEntry.user_id,
        [TimeEntry.work_order_id == wo.id],
        lambda row: (
            "Clocked out",
            (
                f"Recorded session: {row.duration_hours:g} hours"
                if row.duration_hours is not None
                else "Duration not recorded"
            ),
            "Labor record",
            url + "#job-timeline",
        ),
    )
    add(
        ProductionReceipt,
        "production-receipt",
        "production",
        ProductionReceipt.created_at,
        ProductionReceipt.operator_id,
        [ProductionReceipt.operation_id.in_(op_ids)],
        lambda row: (
            "Production report accepted",
            "Recorded totals: "
            + ", ".join(
                f"{label} {row.response.get('operation', {}).get(key, 'unknown')}"
                for key, label in [("quantity_complete", "good"), ("quantity_scrapped", "scrap")]
            ),
            "Production receipt",
            url + f"#operation-{row.operation_id}",
        ),
    )
    add(
        InventoryTransaction,
        "material",
        "material",
        InventoryTransaction.created_at,
        InventoryTransaction.created_by,
        [work_order_ledger_filter(wo.id, company_id)],
        lambda row: (
            f"Material {_value(row.transaction_type)}",
            f"{row.quantity:+g} · lot {row.lot_number or 'not recorded'}",
            "Stock movement",
            f"/warehouse?tab=inventory&inventory_tab=movements&work_order_id={wo.id}",
        ),
    )
    add(
        WorkOrderBlocker,
        "blocker-open",
        "blocker",
        WorkOrderBlocker.reported_at,
        WorkOrderBlocker.reported_by,
        [WorkOrderBlocker.work_order_id == wo.id],
        lambda row: ("Blocker reported", row.title, "Blocker", url + "#job-blockers"),
    )
    add(
        WorkOrderBlocker,
        "blocker-resolved",
        "blocker",
        WorkOrderBlocker.resolved_at,
        WorkOrderBlocker.resolved_by,
        [WorkOrderBlocker.work_order_id == wo.id],
        lambda row: ("Blocker resolved", row.title, "Blocker", url + "#job-blockers"),
    )
    add(
        NonConformanceReport,
        "ncr-created",
        "quality",
        NonConformanceReport.created_at,
        NonConformanceReport.detected_by,
        [NonConformanceReport.work_order_id == wo.id, NonConformanceReport.is_deleted.is_(False)],
        lambda row: ("Nonconformance recorded", row.ncr_number, "NCR", f"/quality?ncr={row.id}"),
    )
    add(
        FirstArticleInspection,
        "fai-created",
        "quality",
        FirstArticleInspection.created_at,
        literal(None),
        [FirstArticleInspection.work_order_id == wo.id],
        lambda row: ("First article inspection created", row.fai_number, "FAI", f"/quality?tab=fai&fai={row.id}"),
    )

    add(
        OperationStepRecord,
        "step-record",
        "quality",
        OperationStepRecord.recorded_at,
        OperationStepRecord.recorded_by,
        [OperationStepRecord.work_order_operation_id.in_(op_ids)],
        lambda row: (
            "Process-step evidence recorded",
            (
                "Superseded by a correction"
                if row.superseded_by_id
                else (
                    "Conforming measurement"
                    if row.is_conforming is True
                    else "Nonconforming measurement" if row.is_conforming is False else "Recorded step evidence"
                )
            ),
            "Operation evidence",
            url + f"#operation-{row.work_order_operation_id}",
        ),
    )
    # Some older quality edits emit only operational events. They are useful
    # context, explicitly supplemental, and never substituted for audit evidence.
    add(
        OperationalEvent,
        "quality-event",
        "quality",
        OperationalEvent.occurred_at,
        OperationalEvent.user_id,
        [
            OperationalEvent.work_order_id == wo.id,
            OperationalEvent.source_module == "quality",
            OperationalEvent.event_type.in_(["ncr_updated", "fai_updated"]),
            # A future-dated row would sit at the top of the history until its date
            # passed. Only the server writes these types (POST /operational-events
            # refuses them), so this bounds rows from any other writer. Naive UTC, the
            # form OperationalEventService.emit writes.
            OperationalEvent.occurred_at <= datetime.utcnow(),
            or_(
                and_(OperationalEvent.entity_type == "ncr", OperationalEvent.entity_id.in_(ncr_ids)),
                and_(OperationalEvent.entity_type == "fai", OperationalEvent.entity_id.in_(fai_ids)),
            ),
        ],
        lambda row: (
            "Quality update reported",
            "Supplemental event; inspect the quality record for its current state.",
            "Quality record",
            f"/quality?{row.entity_type}={row.entity_id}",
        ),
        evidence="telemetry",
    )

    def render_audit(row):
        # Free-form descriptions/JSON may contain customer prices, payroll, IPs,
        # or private notes. Expose only the action and reviewed public field names.
        allowed = {
            "part_id",
            "status",
            "scheduled_start",
            "scheduled_end",
            "due_date",
            "priority",
            "quantity_complete",
            "quantity_scrapped",
            "quantity_reworked",
        }
        changed = (
            sorted(allowed.intersection((row.new_values or {}).keys())) if isinstance(row.new_values, dict) else []
        )
        return (
            row.action.replace("_", " ").capitalize(),
            (
                "Updated " + ", ".join(key.replace("_", " ") for key in changed)
                if changed
                else "Recorded action on this job or its related record"
            ),
            f"Audit #{row.id}",
            url + f"#event-audit:{row.id}",
        )

    add(
        AuditLog,
        "audit",
        "audit",
        AuditLog.timestamp,
        AuditLog.user_id,
        [
            AuditLog.success == "true",
            or_(
                and_(AuditLog.resource_type == "work_order", AuditLog.resource_id == wo.id),
                and_(AuditLog.resource_type == "work_order_operation", AuditLog.resource_id.in_(op_ids)),
                and_(AuditLog.resource_type == "work_order_operation", AuditLog.resource_id.in_(deleted_op_ids)),
                and_(AuditLog.resource_type == "time_entry", AuditLog.resource_id.in_(time_ids)),
                and_(AuditLog.resource_type == "ncr", AuditLog.resource_id.in_(audit_ncr_ids)),
                and_(AuditLog.resource_type == "fai", AuditLog.resource_id.in_(fai_ids)),
                and_(AuditLog.resource_type == "work_order_blocker", AuditLog.resource_id.in_(blocker_ids)),
            ),
        ],
        render_audit,
        evidence="audit",
    )

    def finalize(entries):
        part_ids = {row["_part_id"] for row in entries if row["_part_id"]}
        parts = {
            row.id: row.part_number for row in tenant_query(db, Part, company_id).filter(Part.id.in_(part_ids)).all()
        }
        for row in entries:
            if row["_part_id"] is not None:
                row["detail"] = "{} · {}".format(parts.get(row["_part_id"], "Unavailable material"), row["detail"])

    return run_timeline(
        db,
        company_id,
        sources,
        category=category,
        actor_id=actor_id,
        start_at=start_at,
        end_at=end_at,
        after=after,
        limit=limit,
        finalize=finalize,
    )
