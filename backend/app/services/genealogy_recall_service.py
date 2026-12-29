"""Multi-level as-built serial/lot/heat genealogy, AS9100D mock recall,
BOM as-built variance (unplanned alternate detection), and typed
non-overlapping BOM effectivity resolution & auditing (Wave 2/3 Track #3).

Invariants:
- Strictly read-only: never mutates inventory, work orders, shipments, or BOMs.
- Strictly tenant-scoped: every ORM query filters ``company_id``.
- Canonical ledger semantics: uses ``work_order_ledger_filter`` across all three
  reference shapes (``work_order``, ``work_order_backflush``, ``work_order_operation``)
  with signed ISSUE (+abs) / RETURN (-abs) netting so fully-returned stock is never
  claimed in the as-built record (AS9100D 8.5.2).
- Uses ``company_today`` / ``company_window`` for calendar-date boundaries (never
  naive UTC ``datetime.combine``).
"""

from __future__ import annotations

import time
from collections import deque
from datetime import date, datetime
from typing import Any, Literal, Optional

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from app.db.ledger_filter import (
    LEDGER_QUANTITY_EPSILON,
    OPERATION_REFERENCE_TYPE,
    WORK_ORDER_REFERENCE_TYPES,
    work_order_ledger_filter,
)
from app.models.bom import BOM, BOMItem
from app.models.inventory import InventoryItem, InventoryTransaction, TransactionType
from app.models.part import Part
from app.models.purchasing import POReceipt, PurchaseOrder, PurchaseOrderLine
from app.models.quality import NonConformanceReport
from app.models.shipping import CertificateOfConformance, Shipment, ShipmentStatus
from app.models.work_order import WorkOrder, WorkOrderOperation
from app.services.company_time import company_today, company_window

RecallQueryType = Literal["lot", "heat", "serial"]
RecallDirection = Literal["both", "forward", "backward"]


def _norm(value: Optional[str]) -> str:
    return (value or "").strip()


def _bom_component_part_ids_for_work_orders(
    db: Session,
    company_id: int,
    work_orders: dict[int, WorkOrder],
) -> dict[int, Optional[set[int]]]:
    """Return ``{wo_id: set_of_expected_component_part_ids | None}``.

    Prefers ``WorkOrder.bom_id``; falls back to the part's active non-deleted BOM.
    Returns ``None`` when no BOM exists for the WO's parent part (so we don't emit
    false unplanned-alternate alerts on BOM-less make-to-print parts).
    """
    if not work_orders:
        return {}

    explicit_bom_ids = {wo.bom_id for wo in work_orders.values() if wo.bom_id is not None}
    fallback_part_ids = {wo.part_id for wo in work_orders.values() if wo.bom_id is None and wo.part_id is not None}

    boms_by_id: dict[int, BOM] = {}
    if explicit_bom_ids:
        for b in (
            db.query(BOM)
            .options(joinedload(BOM.items))
            .filter(BOM.company_id == company_id, BOM.id.in_(explicit_bom_ids))
            .all()
        ):
            boms_by_id[b.id] = b

    active_bom_by_part: dict[int, BOM] = {}
    if fallback_part_ids:
        rows = (
            db.query(BOM)
            .options(joinedload(BOM.items))
            .filter(
                BOM.company_id == company_id,
                BOM.part_id.in_(fallback_part_ids),
                BOM.is_deleted == False,  # noqa: E712
                BOM.is_active == True,  # noqa: E712
            )
            .order_by(BOM.id.desc())
            .all()
        )
        for b in rows:
            active_bom_by_part.setdefault(b.part_id, b)

    expected: dict[int, Optional[set[int]]] = {}
    for wo_id, wo in work_orders.items():
        bom = boms_by_id.get(wo.bom_id) if wo.bom_id is not None else active_bom_by_part.get(wo.part_id)
        if bom is None:
            expected[wo_id] = None
        else:
            expected[wo_id] = {item.component_part_id for item in (bom.items or []) if item.component_part_id}
    return expected


def _net_wo_consumptions_for_lots(
    db: Session,
    company_id: int,
    lots: set[str],
) -> list[dict[str, Any]]:
    """Find all (work_order_id, part_id, lot_number, net_qty) where ``lots`` were
    net-consumed (ISSUE - RETURN > epsilon) across all three WO ledger reference shapes."""
    if not lots:
        return []

    txns = (
        db.query(InventoryTransaction)
        .filter(
            InventoryTransaction.company_id == company_id,
            InventoryTransaction.lot_number.in_(lots),
            InventoryTransaction.reference_type.in_(WORK_ORDER_REFERENCE_TYPES),
            InventoryTransaction.transaction_type.in_((TransactionType.ISSUE, TransactionType.RETURN)),
            InventoryTransaction.reference_id.isnot(None),
        )
        .all()
    )
    if not txns:
        return []

    op_ids = {
        t.reference_id for t in txns if t.reference_type == OPERATION_REFERENCE_TYPE and t.reference_id is not None
    }
    op_to_wo: dict[int, int] = {}
    if op_ids:
        op_to_wo = {
            op_id: wo_id
            for op_id, wo_id in db.query(WorkOrderOperation.id, WorkOrderOperation.work_order_id)
            .filter(WorkOrderOperation.company_id == company_id, WorkOrderOperation.id.in_(op_ids))
            .all()
        }

    net: dict[tuple[int, Optional[int], str], float] = {}
    for t in txns:
        wo_id = op_to_wo.get(t.reference_id) if t.reference_type == OPERATION_REFERENCE_TYPE else t.reference_id
        if wo_id is None or not t.lot_number:
            continue
        key = (wo_id, t.part_id, t.lot_number)
        mag = abs(float(t.quantity or 0.0))
        if t.transaction_type == TransactionType.RETURN:
            net[key] = net.get(key, 0.0) - mag
        else:
            net[key] = net.get(key, 0.0) + mag

    return [
        {
            "work_order_id": wo_id,
            "component_part_id": part_id,
            "lot_number": lot_num,
            "net_qty": round(qty, 4),
        }
        for (wo_id, part_id, lot_num), qty in net.items()
        if qty > LEDGER_QUANTITY_EPSILON
    ]


def _produced_lots_for_work_orders(
    db: Session,
    company_id: int,
    wo_ids: set[int],
    work_orders: dict[int, WorkOrder],
) -> dict[int, list[dict[str, Any]]]:
    """Return ``{wo_id: [{lot_number, part_id, qty}]}`` produced by each WO."""
    if not wo_ids:
        return {}

    receive_txns = (
        db.query(InventoryTransaction)
        .filter(
            InventoryTransaction.company_id == company_id,
            InventoryTransaction.reference_type == "work_order",
            InventoryTransaction.reference_id.in_(wo_ids),
            InventoryTransaction.transaction_type == TransactionType.RECEIVE,
            InventoryTransaction.lot_number.isnot(None),
        )
        .all()
    )

    by_wo_lot: dict[tuple[int, str], dict[str, Any]] = {}
    for t in receive_txns:
        lot_num = _norm(t.lot_number)
        if not lot_num or t.reference_id is None:
            continue
        key = (t.reference_id, lot_num)
        entry = by_wo_lot.setdefault(key, {"lot_number": lot_num, "part_id": t.part_id, "qty": 0.0})
        entry["qty"] = round(entry["qty"] + abs(float(t.quantity or 0.0)), 4)

    # Fallback: include WorkOrder.lot_number when set on the WO header even if not yet received
    for wo_id in wo_ids:
        wo = work_orders.get(wo_id)
        if wo and _norm(wo.lot_number):
            lot_num = _norm(wo.lot_number)
            by_wo_lot.setdefault(
                (wo_id, lot_num),
                {"lot_number": lot_num, "part_id": wo.part_id, "qty": float(wo.quantity_complete or 0.0)},
            )

    grouped: dict[int, list[dict[str, Any]]] = {}
    for (wo_id, _), item in by_wo_lot.items():
        grouped.setdefault(wo_id, []).append(item)
    return grouped


def _producing_work_orders_for_lots(
    db: Session,
    company_id: int,
    lots: set[str],
) -> dict[str, set[int]]:
    """Return ``{lot_number: {producing_wo_ids}}`` for backward genealogy traversal."""
    if not lots:
        return {}

    result: dict[str, set[int]] = {}
    txns = (
        db.query(InventoryTransaction.lot_number, InventoryTransaction.reference_id)
        .filter(
            InventoryTransaction.company_id == company_id,
            InventoryTransaction.lot_number.in_(lots),
            InventoryTransaction.reference_type == "work_order",
            InventoryTransaction.transaction_type == TransactionType.RECEIVE,
            InventoryTransaction.reference_id.isnot(None),
        )
        .all()
    )
    for lot_num, wo_id in txns:
        if lot_num and wo_id is not None:
            result.setdefault(lot_num, set()).add(wo_id)

    wo_rows = (
        db.query(WorkOrder.lot_number, WorkOrder.id)
        .filter(
            WorkOrder.company_id == company_id,
            WorkOrder.is_deleted == False,  # noqa: E712
            WorkOrder.lot_number.in_(lots),
        )
        .all()
    )
    for lot_num, wo_id in wo_rows:
        if lot_num and wo_id is not None:
            result.setdefault(lot_num, set()).add(wo_id)

    return result


def _net_consumed_components_for_work_orders(
    db: Session,
    company_id: int,
    wo_ids: set[int],
) -> list[dict[str, Any]]:
    """Return net-consumed ``{work_order_id, component_part_id, lot_number, net_qty}`` for ``wo_ids``."""
    if not wo_ids:
        return []

    op_to_wo = {
        op_id: wo_id
        for op_id, wo_id in db.query(WorkOrderOperation.id, WorkOrderOperation.work_order_id)
        .filter(
            WorkOrderOperation.company_id == company_id,
            WorkOrderOperation.work_order_id.in_(wo_ids),
        )
        .all()
    }

    txns = (
        db.query(InventoryTransaction)
        .filter(
            InventoryTransaction.company_id == company_id,
            work_order_ledger_filter(wo_ids, company_id),
            InventoryTransaction.transaction_type.in_((TransactionType.ISSUE, TransactionType.RETURN)),
        )
        .all()
    )
    net: dict[tuple[int, Optional[int], Optional[str]], float] = {}
    for t in txns:
        wo_id = op_to_wo.get(t.reference_id) if t.reference_type == OPERATION_REFERENCE_TYPE else t.reference_id
        if wo_id is None:
            continue
        key = (wo_id, t.part_id, _norm(t.lot_number) or None)
        mag = abs(float(t.quantity or 0.0))
        if t.transaction_type == TransactionType.RETURN:
            net[key] = net.get(key, 0.0) - mag
        else:
            net[key] = net.get(key, 0.0) + mag

    return [
        {
            "work_order_id": wo_id,
            "component_part_id": part_id,
            "lot_number": lot_num,
            "net_qty": round(qty, 4),
        }
        for (wo_id, part_id, lot_num), qty in net.items()
        if qty > LEDGER_QUANTITY_EPSILON
    ]


def run_mock_recall(
    db: Session,
    *,
    company_id: int,
    query_type: RecallQueryType,
    query_value: str,
    direction: RecallDirection = "both",
    max_depth: int = 6,
) -> dict[str, Any]:
    """Execute a multi-level, tenant-scoped AS9100D mock recall & as-built genealogy
    traversal starting from a supplier lot, mill heat number, or serial number."""
    started = time.perf_counter()
    needle = _norm(query_value)
    if not needle:
        raise HTTPException(400, "Recall query value cannot be blank")

    seed_lots: set[str] = set()
    seed_serials: set[str] = set()
    seed_work_order_ids: set[int] = set()

    if query_type == "heat":
        needle_lower = needle.lower()
        inv_lots = (
            db.query(InventoryItem.lot_number)
            .filter(
                InventoryItem.company_id == company_id,
                func.lower(func.trim(InventoryItem.heat_lot)) == needle_lower,
                InventoryItem.lot_number.isnot(None),
            )
            .distinct()
            .all()
        )
        rec_lots = (
            db.query(POReceipt.lot_number)
            .filter(
                POReceipt.company_id == company_id,
                POReceipt.is_deleted == False,  # noqa: E712
                func.lower(func.trim(POReceipt.heat_number)) == needle_lower,
                POReceipt.lot_number.isnot(None),
            )
            .distinct()
            .all()
        )
        for (lot_num,) in inv_lots + rec_lots:
            if _norm(lot_num):
                seed_lots.add(_norm(lot_num))
    elif query_type == "lot":
        seed_lots.add(needle)
    elif query_type == "serial":
        seed_serials.add(needle)
        inv_rows = (
            db.query(InventoryItem.lot_number)
            .filter(
                InventoryItem.company_id == company_id,
                InventoryItem.serial_number == needle,
            )
            .all()
        )
        for (lot_num,) in inv_rows:
            if _norm(lot_num):
                seed_lots.add(_norm(lot_num))
        txn_rows = (
            db.query(
                InventoryTransaction.lot_number, InventoryTransaction.reference_type, InventoryTransaction.reference_id
            )
            .filter(
                InventoryTransaction.company_id == company_id,
                InventoryTransaction.serial_number == needle,
            )
            .all()
        )
        for lot_num, ref_type, ref_id in txn_rows:
            if _norm(lot_num):
                seed_lots.add(_norm(lot_num))
            if ref_type == "work_order" and ref_id is not None:
                seed_work_order_ids.add(ref_id)
        coc_rows = (
            db.query(CertificateOfConformance.work_order_id, CertificateOfConformance.lot_number)
            .filter(
                CertificateOfConformance.company_id == company_id,
                CertificateOfConformance.serial_numbers.ilike(f"%{needle}%"),
            )
            .all()
        )
        for wo_id, lot_num in coc_rows:
            if wo_id is not None:
                seed_work_order_ids.add(wo_id)
            if _norm(lot_num):
                seed_lots.add(_norm(lot_num))

    all_lots: set[str] = set(seed_lots)
    affected_wo_ids: set[int] = set(seed_work_order_ids)
    edges: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, int, Optional[str], Optional[int]]] = set()
    cycle_detected = False
    max_depth_reached = 0

    # --- Forward BFS (where did this lot / heat go?) ---
    if direction in ("both", "forward") and seed_lots:
        visited_fwd: set[str] = set(seed_lots)
        frontier: deque[tuple[str, int]] = deque((lot, 0) for lot in sorted(seed_lots))

        while frontier:
            # Batch all lots at the same depth for minimal DB round-trips
            current_depth = frontier[0][1]
            if current_depth >= max_depth:
                break
            batch_lots: set[str] = set()
            while frontier and frontier[0][1] == current_depth:
                lot_val, _ = frontier.popleft()
                batch_lots.add(lot_val)

            consumptions = _net_wo_consumptions_for_lots(db, company_id, batch_lots)
            if not consumptions:
                continue

            step_wo_ids = {c["work_order_id"] for c in consumptions}
            affected_wo_ids.update(step_wo_ids)
            step_wos = {
                wo.id: wo
                for wo in db.query(WorkOrder)
                .filter(
                    WorkOrder.company_id == company_id,
                    WorkOrder.id.in_(step_wo_ids),
                    WorkOrder.is_deleted == False,  # noqa: E712
                )
                .all()
            }
            produced_map = _produced_lots_for_work_orders(db, company_id, set(step_wos.keys()), step_wos)
            bom_expected = _bom_component_part_ids_for_work_orders(db, company_id, step_wos)

            next_depth = current_depth + 1
            for c in consumptions:
                wo = step_wos.get(c["work_order_id"])
                if wo is None:
                    continue
                expected_parts = bom_expected.get(wo.id)
                is_alternate = (
                    expected_parts is not None
                    and c["component_part_id"] is not None
                    and c["component_part_id"] not in expected_parts
                )
                produced_list = produced_map.get(wo.id) or [{"lot_number": None, "part_id": wo.part_id, "qty": 0.0}]
                for prod in produced_list:
                    prod_lot = prod["lot_number"]
                    edge_key = ("forward", c["lot_number"], wo.id, prod_lot, c["component_part_id"])
                    if edge_key not in seen_edges:
                        seen_edges.add(edge_key)
                        edges.append(
                            {
                                "direction": "forward",
                                "depth": next_depth,
                                "source_lot": c["lot_number"],
                                "component_part_id": c["component_part_id"],
                                "work_order_id": wo.id,
                                "work_order_number": wo.work_order_number,
                                "parent_part_id": wo.part_id,
                                "produced_lot": prod_lot,
                                "net_qty": c["net_qty"],
                                "unplanned_alternate": is_alternate,
                            }
                        )
                        if next_depth > max_depth_reached:
                            max_depth_reached = next_depth
                    if prod_lot:
                        all_lots.add(prod_lot)
                        if prod_lot in visited_fwd:
                            cycle_detected = True
                        else:
                            visited_fwd.add(prod_lot)
                            frontier.append((prod_lot, next_depth))

    # --- Backward BFS (what went into this lot?) ---
    if direction in ("both", "backward") and seed_lots:
        visited_bwd: set[str] = set(seed_lots)
        frontier_b: deque[tuple[str, int]] = deque((lot, 0) for lot in sorted(seed_lots))

        while frontier_b:
            current_depth = frontier_b[0][1]
            if current_depth >= max_depth:
                break
            batch_lots_b: set[str] = set()
            while frontier_b and frontier_b[0][1] == current_depth:
                lot_val, _ = frontier_b.popleft()
                batch_lots_b.add(lot_val)

            prod_wo_map = _producing_work_orders_for_lots(db, company_id, batch_lots_b)
            step_wo_ids_b = {wid for wids in prod_wo_map.values() for wid in wids}
            if not step_wo_ids_b:
                continue

            affected_wo_ids.update(step_wo_ids_b)
            step_wos_b = {
                wo.id: wo
                for wo in db.query(WorkOrder)
                .filter(
                    WorkOrder.company_id == company_id,
                    WorkOrder.id.in_(step_wo_ids_b),
                    WorkOrder.is_deleted == False,  # noqa: E712
                )
                .all()
            }
            consumed_list = _net_consumed_components_for_work_orders(db, company_id, set(step_wos_b.keys()))
            bom_expected_b = _bom_component_part_ids_for_work_orders(db, company_id, step_wos_b)

            # Invert prod_wo_map -> {wo_id: [produced_lots_in_batch]}
            wo_to_target_lots: dict[int, list[str]] = {}
            for lot_val, wids in prod_wo_map.items():
                for wid in wids:
                    wo_to_target_lots.setdefault(wid, []).append(lot_val)

            next_depth = current_depth + 1
            for comp in consumed_list:
                wo = step_wos_b.get(comp["work_order_id"])
                if wo is None:
                    continue
                expected_parts = bom_expected_b.get(wo.id)
                is_alternate = (
                    expected_parts is not None
                    and comp["component_part_id"] is not None
                    and comp["component_part_id"] not in expected_parts
                )
                for target_lot in wo_to_target_lots.get(wo.id, []):
                    src_lot = comp["lot_number"]
                    edge_key = ("backward", src_lot or "", wo.id, target_lot, comp["component_part_id"])
                    if edge_key not in seen_edges:
                        seen_edges.add(edge_key)
                        edges.append(
                            {
                                "direction": "backward",
                                "depth": next_depth,
                                "source_lot": src_lot,
                                "component_part_id": comp["component_part_id"],
                                "work_order_id": wo.id,
                                "work_order_number": wo.work_order_number,
                                "parent_part_id": wo.part_id,
                                "produced_lot": target_lot,
                                "net_qty": comp["net_qty"],
                                "unplanned_alternate": is_alternate,
                            }
                        )
                        if next_depth > max_depth_reached:
                            max_depth_reached = next_depth
                    if src_lot:
                        all_lots.add(src_lot)
                        if src_lot in visited_bwd:
                            cycle_detected = True
                        else:
                            visited_bwd.add(src_lot)
                            frontier_b.append((src_lot, next_depth))

    # --- Resolve metadata across all touched WOs, Parts, Receipts, Stock, Shipments, CoCs, NCRs ---
    all_wos: dict[int, WorkOrder] = {}
    if affected_wo_ids:
        for wo in (
            db.query(WorkOrder)
            .options(joinedload(WorkOrder.part))
            .filter(
                WorkOrder.company_id == company_id,
                WorkOrder.id.in_(affected_wo_ids),
                WorkOrder.is_deleted == False,  # noqa: E712
            )
            .all()
        ):
            all_wos[wo.id] = wo

    part_ids_needed = {pid for e in edges for pid in (e["component_part_id"], e["parent_part_id"]) if pid is not None}
    parts_by_id: dict[int, Part] = {}
    if part_ids_needed:
        for p in db.query(Part).filter(Part.company_id == company_id, Part.id.in_(part_ids_needed)).all():
            parts_by_id[p.id] = p

    for e in edges:
        cp = parts_by_id.get(e["component_part_id"])
        pp = parts_by_id.get(e["parent_part_id"])
        e["component_part_number"] = cp.part_number if cp else None
        e["parent_part_number"] = pp.part_number if pp else None

    # Upstream mill heats & PO receipts across all affected lots
    upstream_sources: list[dict[str, Any]] = []
    total_received_qty = 0.0
    if all_lots:
        receipts = (
            db.query(POReceipt)
            .options(
                joinedload(POReceipt.po_line)
                .joinedload(PurchaseOrderLine.purchase_order)
                .joinedload(PurchaseOrder.vendor),
                joinedload(POReceipt.po_line).joinedload(PurchaseOrderLine.part),
            )
            .filter(
                POReceipt.company_id == company_id,
                POReceipt.is_deleted == False,  # noqa: E712
                POReceipt.lot_number.in_(all_lots),
            )
            .order_by(POReceipt.received_at.asc())
            .all()
        )
        for r in receipts:
            qty_r = float(r.quantity_received or 0.0)
            total_received_qty += qty_r
            po = r.po_line.purchase_order if r.po_line else None
            part = r.po_line.part if r.po_line else None
            upstream_sources.append(
                {
                    "receipt_number": r.receipt_number,
                    "lot_number": r.lot_number,
                    "heat_number": r.heat_number,
                    "cert_number": r.cert_number,
                    "certificate_document_id": r.certificate_document_id,
                    "part_number": part.part_number if part else None,
                    "po_number": po.po_number if po else None,
                    "supplier_name": po.vendor.name if (po and po.vendor) else None,
                    "quantity_received": round(qty_r, 4),
                    "received_at": r.received_at.isoformat() if r.received_at else None,
                }
            )

    # Quarantineable Stock On Hand across all affected lots & serials
    quarantine_stock: list[dict[str, Any]] = []
    on_hand_quarantine_qty = 0.0
    stock_filters = []
    if all_lots:
        stock_filters.append(InventoryItem.lot_number.in_(all_lots))
    if seed_serials:
        stock_filters.append(InventoryItem.serial_number.in_(seed_serials))
    if stock_filters:
        stock_rows = (
            db.query(InventoryItem)
            .options(joinedload(InventoryItem.part))
            .filter(
                InventoryItem.company_id == company_id,
                InventoryItem.quantity_on_hand > LEDGER_QUANTITY_EPSILON,
                or_(*stock_filters),
            )
            .all()
        )
        for item in stock_rows:
            qty_h = float(item.quantity_on_hand or 0.0)
            on_hand_quarantine_qty += qty_h
            quarantine_stock.append(
                {
                    "inventory_item_id": item.id,
                    "part_number": item.part.part_number if item.part else None,
                    "part_name": item.part.name if item.part else None,
                    "lot_number": item.lot_number,
                    "heat_lot": item.heat_lot,
                    "serial_number": item.serial_number,
                    "location": item.location,
                    "status": item.status,
                    "quantity_on_hand": round(qty_h, 4),
                }
            )

    # Shipments & Certificates of Conformance for all affected WOs / lots / serials
    shipments_out: list[dict[str, Any]] = []
    affected_customers: set[str] = set()
    shipped_qty = 0.0

    for wo in all_wos.values():
        if _norm(wo.customer_name):
            affected_customers.add(_norm(wo.customer_name))

    coc_by_shipment: dict[int, CertificateOfConformance] = {}
    coc_filters = []
    if all_wos:
        coc_filters.append(CertificateOfConformance.work_order_id.in_(all_wos.keys()))
    if all_lots:
        coc_filters.append(CertificateOfConformance.lot_number.in_(all_lots))
    matched_cocs: list[CertificateOfConformance] = []
    if coc_filters:
        matched_cocs = (
            db.query(CertificateOfConformance)
            .filter(CertificateOfConformance.company_id == company_id, or_(*coc_filters))
            .all()
        )
        for coc in matched_cocs:
            coc_by_shipment[coc.shipment_id] = coc
            if _norm(coc.customer_name):
                affected_customers.add(_norm(coc.customer_name))

    shipment_ids_from_cocs = {c.shipment_id for c in matched_cocs if c.shipment_id is not None}
    ship_filters = []
    if all_wos:
        ship_filters.append(Shipment.work_order_id.in_(all_wos.keys()))
    if shipment_ids_from_cocs:
        ship_filters.append(Shipment.id.in_(shipment_ids_from_cocs))
    if ship_filters:
        ship_rows = (
            db.query(Shipment)
            .options(joinedload(Shipment.work_order))
            .filter(
                Shipment.company_id == company_id,
                Shipment.is_deleted == False,  # noqa: E712
                Shipment.status != ShipmentStatus.CANCELLED,
                or_(*ship_filters),
            )
            .order_by(Shipment.ship_date.desc().nullslast(), Shipment.id.desc())
            .all()
        )
        for sh in ship_rows:
            coc = coc_by_shipment.get(sh.id)
            qty_s = float(sh.quantity_shipped or 0.0)
            shipped_qty += qty_s
            cust = (
                _norm(coc.customer_name)
                if coc and _norm(coc.customer_name)
                else _norm(sh.ship_to_name) or (_norm(sh.work_order.customer_name) if sh.work_order else "")
            )
            if cust:
                affected_customers.add(cust)
            shipments_out.append(
                {
                    "shipment_id": sh.id,
                    "shipment_number": sh.shipment_number,
                    "status": sh.status.value if hasattr(sh.status, "value") else str(sh.status),
                    "customer_name": cust or None,
                    "work_order_number": sh.work_order.work_order_number if sh.work_order else None,
                    "lot_number": coc.lot_number if coc else (sh.work_order.lot_number if sh.work_order else None),
                    "coc_number": coc.coc_number if coc else None,
                    "quantity_shipped": round(qty_s, 4),
                    "ship_date": sh.ship_date.isoformat() if sh.ship_date else None,
                    "carrier": sh.carrier,
                    "tracking_number": sh.tracking_number,
                }
            )

    # NCR coverage across all affected WOs and lots
    ncr_filters = []
    if all_wos:
        ncr_filters.append(NonConformanceReport.work_order_id.in_(all_wos.keys()))
    if all_lots:
        ncr_filters.append(NonConformanceReport.lot_number.in_(all_lots))
    ncrs_out: list[dict[str, Any]] = []
    ncr_wo_ids: set[int] = set()
    if ncr_filters:
        ncr_rows = (
            db.query(NonConformanceReport)
            .filter(
                NonConformanceReport.company_id == company_id,
                NonConformanceReport.is_deleted == False,  # noqa: E712
                or_(*ncr_filters),
            )
            .order_by(NonConformanceReport.created_at.desc())
            .all()
        )
        for ncr in ncr_rows:
            if ncr.work_order_id is not None:
                ncr_wo_ids.add(ncr.work_order_id)
            ncrs_out.append(
                {
                    "ncr_id": ncr.id,
                    "ncr_number": ncr.ncr_number,
                    "status": ncr.status.value if hasattr(ncr.status, "value") else str(ncr.status),
                    "lot_number": ncr.lot_number,
                    "work_order_id": ncr.work_order_id,
                    "disposition": (
                        ncr.disposition.value
                        if hasattr(ncr.disposition, "value")
                        else (str(ncr.disposition) if ncr.disposition else None)
                    ),
                    "title": ncr.title,
                }
            )

    affected_work_orders_out = [
        {
            "work_order_id": wo.id,
            "work_order_number": wo.work_order_number,
            "part_number": wo.part.part_number if wo.part else None,
            "part_name": wo.part.name if wo.part else None,
            "customer_name": wo.customer_name,
            "lot_number": wo.lot_number,
            "status": wo.status.value if hasattr(wo.status, "value") else str(wo.status),
            "quantity_ordered": float(wo.quantity_ordered or 0.0),
            "quantity_complete": float(wo.quantity_complete or 0.0),
            "has_ncr": wo.id in ncr_wo_ids,
        }
        for wo in sorted(all_wos.values(), key=lambda w: w.work_order_number)
    ]

    unplanned_alternates = [e for e in edges if e["unplanned_alternate"]]
    net_consumed_qty = round(sum(e["net_qty"] for e in edges if e["direction"] == "forward"), 4)
    accounted_out = on_hand_quarantine_qty + shipped_qty
    containment_ratio = round((on_hand_quarantine_qty / accounted_out) * 100.0, 1) if accounted_out > 0 else 100.0
    ncr_coverage = round((len(ncr_wo_ids) / len(all_wos)) * 100.0, 1) if all_wos else (100.0 if ncrs_out else 0.0)
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)

    return {
        "query": {
            "query_type": query_type,
            "query_value": needle,
            "direction": direction,
            "max_depth": max_depth,
            "seed_lots": sorted(seed_lots),
            "seed_serials": sorted(seed_serials),
        },
        "summary": {
            "affected_lot_count": len(all_lots),
            "affected_work_order_count": len(all_wos),
            "affected_shipment_count": len(shipments_out),
            "affected_customer_count": len(affected_customers),
            "upstream_receipt_count": len(upstream_sources),
            "unplanned_alternate_count": len(unplanned_alternates),
            "ncr_count": len(ncrs_out),
            "ncr_coverage_pct": ncr_coverage,
            "total_received_qty": round(total_received_qty, 4),
            "on_hand_quarantine_qty": round(on_hand_quarantine_qty, 4),
            "net_consumed_qty": net_consumed_qty,
            "shipped_qty": round(shipped_qty, 4),
            "containment_ratio_pct": containment_ratio,
            "max_depth_reached": max_depth_reached,
            "cycle_detected": cycle_detected,
            "elapsed_ms": elapsed_ms,
        },
        "affected_lots": sorted(all_lots),
        "affected_customers": sorted(affected_customers),
        "genealogy_edges": edges,
        "unplanned_alternates": unplanned_alternates,
        "affected_work_orders": affected_work_orders_out,
        "quarantine_stock": quarantine_stock,
        "shipments": shipments_out,
        "upstream_sources": upstream_sources,
        "ncrs": ncrs_out,
    }


# ---------------------------------------------------------------------------
# Typed Non-Overlapping BOM Effectivity Resolver & Compliance Audit
# ---------------------------------------------------------------------------


def _serialize_bom_window(b: BOM) -> dict[str, Any]:
    return {
        "bom_id": b.id,
        "revision": b.revision,
        "status": b.status,
        "is_active": bool(b.is_active),
        "bom_type": b.bom_type,
        "effective_date": b.effective_date.isoformat() if b.effective_date else None,
        "obsolete_date": b.obsolete_date.isoformat() if b.obsolete_date else None,
        "component_count": len(b.items or []),
    }


def resolve_bom_effectivity(
    db: Session,
    *,
    company_id: int,
    part_id: int,
    as_of_date: Optional[date] = None,
) -> dict[str, Any]:
    """Deterministically resolve the released BOM effective for ``part_id`` on ``as_of_date``
    (company-local calendar day), flagging any overlapping effectivity windows."""
    part = db.query(Part).filter(Part.id == part_id, Part.company_id == company_id).first()
    if part is None:
        raise HTTPException(404, "Part not found")

    target_date = as_of_date or company_today(db, company_id)
    window_start_utc, window_end_utc = company_window(db, company_id, target_date, target_date)

    boms = (
        db.query(BOM)
        .options(joinedload(BOM.items))
        .filter(
            BOM.company_id == company_id,
            BOM.part_id == part_id,
            BOM.is_deleted == False,  # noqa: E712
        )
        .order_by(BOM.effective_date.asc().nullslast(), BOM.id.asc())
        .all()
    )

    # A released BOM is effective on target_date when its [effective_date, obsolete_date)
    # interval overlaps [window_start_utc, window_end_utc).
    matching: list[BOM] = []
    for b in boms:
        if (b.status or "").lower() != "released":
            continue
        eff = b.effective_date
        obs = b.obsolete_date
        if eff is not None and obs is not None and obs <= eff:
            continue  # inverted / invalid window cannot be resolved cleanly
        starts_before_day_ends = eff is None or eff < window_end_utc
        ends_after_day_starts = obs is None or obs > window_start_utc
        if starts_before_day_ends and ends_after_day_starts:
            matching.append(b)

    overlap_conflict = len(matching) > 1
    # Deterministic winner: active flag first, then latest effective_date, then highest id.
    resolved_bom: Optional[BOM] = None
    if matching:
        resolved_bom = sorted(
            matching,
            key=lambda b: (
                1 if b.is_active else 0,
                b.effective_date or datetime.min,
                b.id,
            ),
            reverse=True,
        )[0]

    return {
        "part_id": part.id,
        "part_number": part.part_number,
        "part_name": part.name,
        "as_of_date": target_date.isoformat(),
        "resolved": _serialize_bom_window(resolved_bom) if resolved_bom else None,
        "overlap_conflict": overlap_conflict,
        "matching_bom_count": len(matching),
        "matching_boms": [_serialize_bom_window(b) for b in matching],
        "total_bom_revisions": len(boms),
    }


def audit_bom_effectivity(
    db: Session,
    *,
    company_id: int,
    part_id: int,
) -> dict[str, Any]:
    """Audit all non-deleted BOM revisions of ``part_id`` for AS9100D configuration
    control defects: overlapping released effectivity windows, inverted dates,
    missing effective dates, revision gaps, and inactive/deleted components."""
    part = db.query(Part).filter(Part.id == part_id, Part.company_id == company_id).first()
    if part is None:
        raise HTTPException(404, "Part not found")

    boms = (
        db.query(BOM)
        .options(joinedload(BOM.items).joinedload(BOMItem.component_part))
        .filter(
            BOM.company_id == company_id,
            BOM.part_id == part_id,
            BOM.is_deleted == False,  # noqa: E712
        )
        .order_by(BOM.effective_date.asc().nullslast(), BOM.id.asc())
        .all()
    )

    issues: list[dict[str, Any]] = []
    released = [b for b in boms if (b.status or "").lower() == "released"]

    # 1. Per-BOM date hygiene checks
    for b in boms:
        eff = b.effective_date
        obs = b.obsolete_date
        if eff is not None and obs is not None and obs <= eff:
            issues.append(
                {
                    "severity": "error",
                    "code": "inverted_effectivity_window",
                    "bom_ids": [b.id],
                    "revisions": [b.revision],
                    "message": f"Revision {b.revision} has obsolete_date <= effective_date.",
                }
            )
        if (b.status or "").lower() == "released" and eff is None:
            issues.append(
                {
                    "severity": "warning",
                    "code": "released_missing_effective_date",
                    "bom_ids": [b.id],
                    "revisions": [b.revision],
                    "message": f"Released revision {b.revision} has no effective_date stamped.",
                }
            )

    # 2. Pairwise overlap & gap detection across released revisions with valid effective dates
    dated_released = sorted(
        [
            b
            for b in released
            if b.effective_date is not None and (b.obsolete_date is None or b.obsolete_date > b.effective_date)
        ],
        key=lambda b: (b.effective_date, b.id),
    )

    for idx in range(len(dated_released)):
        a = dated_released[idx]
        a_end = a.obsolete_date  # None => +infinity
        for jdx in range(idx + 1, len(dated_released)):
            b = dated_released[jdx]
            b_start = b.effective_date
            # Since a_start <= b_start, overlap occurs iff a_end is None or a_end > b_start
            if a_end is None or a_end > b_start:
                issues.append(
                    {
                        "severity": "error",
                        "code": "overlapping_effectivity_window",
                        "bom_ids": [a.id, b.id],
                        "revisions": [a.revision, b.revision],
                        "message": (
                            f"Released revisions {a.revision} and {b.revision} have overlapping "
                            f"effectivity windows starting {b_start.date().isoformat()}."
                        ),
                    }
                )
        if idx + 1 < len(dated_released) and a_end is not None:
            nxt = dated_released[idx + 1]
            if nxt.effective_date is not None and nxt.effective_date > a_end:
                gap_days = round((nxt.effective_date - a_end).total_seconds() / 86400.0, 2)
                if gap_days >= 1.0:
                    issues.append(
                        {
                            "severity": "warning",
                            "code": "effectivity_coverage_gap",
                            "bom_ids": [a.id, nxt.id],
                            "revisions": [a.revision, nxt.revision],
                            "message": (
                                f"{gap_days}-day effectivity gap between revision {a.revision} obsolete "
                                f"and revision {nxt.revision} effective."
                            ),
                        }
                    )

    # 3. Inactive or deleted components referenced on released/active BOMs
    for b in released:
        for item in b.items or []:
            cp = item.component_part
            if cp is not None and (cp.is_deleted or not cp.is_active):
                issues.append(
                    {
                        "severity": "warning",
                        "code": "inactive_bom_component",
                        "bom_ids": [b.id],
                        "revisions": [b.revision],
                        "message": (
                            f"Released revision {b.revision} references inactive/deleted component "
                            f"{cp.part_number} (line {item.item_number})."
                        ),
                    }
                )

    error_count = sum(1 for i in issues if i["severity"] == "error")
    warning_count = sum(1 for i in issues if i["severity"] == "warning")

    return {
        "part_id": part.id,
        "part_number": part.part_number,
        "part_name": part.name,
        "is_clean": error_count == 0 and warning_count == 0,
        "has_blocking_errors": error_count > 0,
        "error_count": error_count,
        "warning_count": warning_count,
        "revisions": [_serialize_bom_window(b) for b in boms],
        "issues": issues,
    }
