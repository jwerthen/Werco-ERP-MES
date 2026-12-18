"""
MRP (Material Requirements Planning) Service
Calculates material requirements based on:
- Work orders and their BOMs
- Current inventory levels
- Safety stock requirements
- Lead times
"""

from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.db.locks import acquire_generator_lock
from app.models.bom import BOM, BOMItem, BOMItemType
from app.models.inventory import InventoryItem
from app.models.mrp import MRPAction, MRPRequirement, MRPRun, MRPRunStatus, PlanningAction
from app.models.part import Part, is_material_supply_part_type
from app.models.purchasing import POStatus, PurchaseOrder, PurchaseOrderLine
from app.models.work_order import WorkOrder, WorkOrderStatus
from app.services.bom_revision_service import dead_component_reason, tenant_component_parts
from app.services.owned_property_service import COMPANY_OWNED_ITEM_CLAUSES
from app.services.work_order_state_service import is_batch_pool_work_order


def is_customer_supplied(part) -> bool:
    """THE customer-supplied predicate for planning (owner decision 2026-11-22).

    A customer-supplied (customer-furnished) part creates no MRP demand: the BOM explosion
    skips it, and every door that turns an MRP action into supply -- an AUTO_DRAFT pass
    (``MRPAutoService.process_actions``) and the reviewed draft / purchase batch
    (``MRPSupplyService.review``) -- refuses it with ``CUSTOMER_SUPPLIED_SUPPLY_DETAIL``. It
    reads the part's own flag only, never stock ownership.
    """
    return bool(getattr(part, "customer_supplied", False))


CUSTOMER_SUPPLIED_SUPPLY_DETAIL = (
    "This part is customer-supplied: the customer furnishes it, so MRP does not plan supply for it. "
    "Clear the part's customer-supplied flag first if the shop now buys or makes it."
)


RETIRED_PART_SUPPLY_DETAIL = (
    "This part is deleted, inactive or not a part of this company, so MRP does not plan supply for it. "
    "Reactivate the part first if the shop still buys or makes it."
)

# How many skip-report entries a run stores in ``MRPRun.skipped_lines`` (migration 148); the exact
# count is always ``MRPRun.total_skipped_lines``.
MRP_SKIPPED_LINES_CAP = 200

# ``kind`` of a skip-report entry: a BOM line whose component is dead, or an open work order whose
# OWN part is deleted (its BOM is not exploded at all; reported once per work order).
SKIP_KIND_BOM_LINE = "bom_line"
SKIP_KIND_WORK_ORDER_PART = "work_order_part"


def _skipped_line_sort_key(entry: Dict[str, Any]) -> Tuple:
    return (
        entry.get("work_order_number") or "",
        entry.get("work_order_id") or 0,
        0 if entry.get("kind") == SKIP_KIND_WORK_ORDER_PART else 1,
        entry.get("bom_level") if entry.get("bom_level") is not None else -1,
        entry.get("bom_id") or 0,
        entry.get("item_number") if entry.get("item_number") is not None else -1,
        entry.get("bom_item_id") or 0,
    )


class MRPService:
    def __init__(self, db: Session, company_id: int):
        """Create an MRP service scoped to a single tenant.

        All reads (work orders, inventory) and all writes
        (MRPRun/MRPRequirement/MRPAction) are confined to ``company_id``.
        """
        self.db = db
        self.company_id = company_id
        # The retired-component skip report of the LAST ``get_work_order_requirements`` call,
        # kept BESIDE its return value, never in it: ``MRPSupplyService.review`` filters that list
        # with ``r['part_id'] == part.id`` and must never see a skip entry.
        self.last_skipped_lines: List[Dict[str, Any]] = []

    def generate_run_number(self) -> str:
        """Generate unique MRP run number"""
        today = datetime.now().strftime("%Y%m%d")
        prefix = f"MRP-{today}-"

        last_run = (
            self.db.query(MRPRun)
            .filter(MRPRun.run_number.like(f"{prefix}%"))
            .order_by(MRPRun.run_number.desc())
            .first()
        )

        if last_run:
            last_num = int(last_run.run_number.split("-")[-1])
            new_num = last_num + 1
        else:
            new_num = 1

        return f"{prefix}{new_num:03d}"

    @staticmethod
    def _enum_value(value) -> str:
        if hasattr(value, "value"):
            return str(value.value).strip().lower()
        if isinstance(value, str):
            return value.strip().lower()
        return str(value).strip().lower()

    def get_inventory_summary(self, part_id: int) -> Tuple[float, float, float]:
        """Get inventory quantities for a part: (on_hand, allocated, on_order).

        ``on_hand`` and ``allocated`` count COMPANY-OWNED stock only
        (``COMPANY_OWNED_ITEM_CLAUSES``, AS9100D 8.5.3). A customer's or supplier's
        material on the rack is not the shop's supply: automatic consumption never draws
        it, so netting demand against it would suppress the purchase or make action the
        shop actually needs. Demand for a part whose only stock is owned therefore shows as
        a shortage. With no owned stock both figures are what they were before migration
        129. This is the one netting seam: the MRP run and the reviewed supply draft's
        fingerprint (``mrp_supply_service``) both read it.
        """
        # On hand from inventory (scoped to this tenant). The status rule is MRP's own,
        # kept as it was; only the ownership clause is new.
        on_hand_result = (
            self.db.query(func.sum(InventoryItem.quantity_on_hand))
            .filter(
                InventoryItem.company_id == self.company_id,
                InventoryItem.part_id == part_id,
                InventoryItem.is_active == True,
                InventoryItem.status == "available",
                *COMPANY_OWNED_ITEM_CLAUSES,
            )
            .scalar()
            or 0.0
        )

        # Allocated from inventory (scoped to this tenant). Same ownership rule as on hand:
        # a reservation on someone else's material does not reduce the shop's own supply.
        allocated_result = (
            self.db.query(func.sum(InventoryItem.quantity_allocated))
            .filter(
                InventoryItem.company_id == self.company_id,
                InventoryItem.part_id == part_id,
                InventoryItem.is_active == True,
                *COMPANY_OWNED_ITEM_CLAUSES,
            )
            .scalar()
            or 0.0
        )

        # On order (MS-4): scheduled make-WO output not yet received as inventory.
        # Sum the REMAINING output (quantity_ordered - quantity_complete) of this
        # tenant's RELEASED / IN_PROGRESS work orders that PRODUCE this part, so MRP
        # nets parent demand against in-flight WO supply instead of re-ordering parts
        # that are already being manufactured. COMPLETE WOs are excluded -- their
        # output is received into InventoryItem on completion (Batch 6 / INV-1), so it
        # is already counted in on_hand; counting it here too would double it.
        # Explicit MRP draft supply also counts to avoid duplicate recommendations.
        on_order_rows = (
            self.db.query(WorkOrder.quantity_ordered, WorkOrder.quantity_complete)
            .filter(
                WorkOrder.company_id == self.company_id,
                WorkOrder.part_id == part_id,
                WorkOrder.is_deleted == False,
                or_(
                    WorkOrder.status.in_([WorkOrderStatus.RELEASED, WorkOrderStatus.IN_PROGRESS]),
                    (WorkOrder.status == WorkOrderStatus.DRAFT)
                    & WorkOrder.id.in_(
                        self.db.query(MRPAction.result_wo_id).filter(MRPAction.company_id == self.company_id)
                    ),
                ),
            )
            .all()
        )
        on_order = sum(max(0.0, float(ordered or 0) - float(complete or 0)) for ordered, complete in on_order_rows)

        # Firm PO supply plus explicitly reviewed MRP drafts cover the shortage.
        # Draft documents remain unissued, but must not be recommended twice.
        po_rows = (
            self.db.query(PurchaseOrderLine.quantity_ordered, PurchaseOrderLine.quantity_received)
            .join(PurchaseOrder, PurchaseOrder.id == PurchaseOrderLine.purchase_order_id)
            .filter(
                PurchaseOrder.company_id == self.company_id,
                PurchaseOrderLine.company_id == self.company_id,
                PurchaseOrderLine.part_id == part_id,
                PurchaseOrderLine.is_closed == False,
                PurchaseOrder.is_deleted == False,
                or_(
                    PurchaseOrder.status.in_(
                        [POStatus.PENDING_APPROVAL, POStatus.APPROVED, POStatus.SENT, POStatus.PARTIAL]
                    ),
                    (PurchaseOrder.status == POStatus.DRAFT)
                    & PurchaseOrder.id.in_(
                        self.db.query(MRPAction.result_po_id).filter(MRPAction.company_id == self.company_id)
                    ),
                ),
            )
            .all()
        )
        on_order += sum(max(0.0, float(ordered or 0) - float(received or 0)) for ordered, received in po_rows)
        return float(on_hand_result), float(allocated_result), float(on_order)

    def get_work_order_requirements(self, horizon_end: date, include_allocated: bool = True) -> List[Dict]:
        """Material requirements from this tenant's open work orders (components only).

        Retired components (unit change log PR 14, owner decision Q1 2026-12-12) are not planned:
        a BOM line whose component part is deleted, inactive (``is_active`` false or NULL) or not a
        part of this company -- :func:`bom_revision_service.dead_component_reason`, the PR 12b rule
        -- creates no requirement, and a work order whose OWN part is DELETED has no BOM exploded
        at all (an inactive work-order part still plans: the job exists). Every skip is recorded in
        ``self.last_skipped_lines`` -- deduplicated by (work order, BOM line), quantities summed --
        and NEVER appended to the returned list, whose ``part_id`` contract
        ``MRPSupplyService.review`` relies on.
        """
        requirements = []
        skipped_report: List[Dict[str, Any]] = []
        self.last_skipped_lines = skipped_report

        # Get active work orders within planning horizon (scoped to this tenant)
        work_orders = (
            self.db.query(WorkOrder)
            .filter(
                WorkOrder.company_id == self.company_id,
                WorkOrder.is_deleted == False,
                WorkOrder.status.in_([WorkOrderStatus.DRAFT, WorkOrderStatus.RELEASED, WorkOrderStatus.IN_PROGRESS]),
                WorkOrder.due_date <= horizon_end,
            )
            .all()
        )

        # Lazy: the endpoints module imports services at load time.
        from app.api.endpoints.work_orders import bom_for_work_order

        # Each work order's OWN part, tenant-scoped, in one read (a part-less laser job has none).
        wo_parts = tenant_component_parts(self.db, (wo.part_id for wo in work_orders), self.company_id)

        for wo in work_orders:
            # A batch-pool child is not a finished good. Its part is the set (or a flat
            # group's member), and a null ``bom_id`` would still follow that part's active
            # BOM. The unit jobs plan the housing; exploding the child as well would count
            # the same demand twice.
            if is_batch_pool_work_order(wo):
                continue

            # The BOM this work order was BUILT from (migration 144; NULL pin = the part's
            # active BOM), scoped to this tenant. Invariant 3 -- MRP must not plan demand off a
            # BOM the shop deleted: the resolver's default excludes soft-deleted rows.
            bom = bom_for_work_order(self.db, wo, self.company_id)

            if not bom:
                continue

            # Calculate remaining quantity needed
            qty_remaining = wo.quantity_ordered - wo.quantity_complete
            if qty_remaining <= 0:
                continue

            # A work order whose own part was DELETED is not exploded (owner Q3b): reported once.
            # Only deleted -- an inactive part's open job still needs its material.
            wo_part = wo_parts.get(wo.part_id) if wo.part_id else None
            if wo_part is not None and dead_component_reason(wo_part) == "deleted":
                skipped_report.append(
                    {
                        "kind": SKIP_KIND_WORK_ORDER_PART,
                        "work_order_id": wo.id,
                        "work_order_number": wo.work_order_number,
                        "bom_id": bom.id,
                        "bom_revision": bom.revision,
                        "bom_item_id": None,
                        "item_number": None,
                        "component_part_id": wo_part.id,
                        "component_part_number": wo_part.part_number,
                        "reason": "deleted",
                        "quantity_skipped": float(qty_remaining),
                        "bom_level": None,
                    }
                )
                continue

            # Explode BOM to get all requirements; dead lines land in ``wo_skipped`` (one entry per
            # BOM line however many paths of this work order reach it).
            wo_skipped: Dict[int, Dict[str, Any]] = {}
            bom_requirements = self.explode_bom_for_mrp(
                bom.id, qty_remaining, wo.due_date or date.today() + timedelta(days=7), 0, skipped=wo_skipped
            )

            for req in bom_requirements:
                req['source_type'] = 'work_order'
                req['source_id'] = wo.id
                req['source_number'] = wo.work_order_number
                requirements.append(req)

            for entry in wo_skipped.values():
                skipped_report.append({"work_order_id": wo.id, "work_order_number": wo.work_order_number, **entry})

        skipped_report.sort(key=_skipped_line_sort_key)
        return requirements

    @staticmethod
    def _extended_quantity(item: BOMItem, parent_qty: float) -> float:
        return item.quantity * parent_qty * (1 + (item.scrap_factor or 0))

    def explode_bom_for_mrp(
        self,
        bom_id: int,
        parent_qty: float,
        required_date: date,
        level: int,
        visited: Optional[set] = None,
        skipped: Optional[Dict[int, Dict[str, Any]]] = None,
    ) -> List[Dict]:
        """Recursively explode BOM for MRP requirements.

        Lines and component parts are read TENANT-SCOPED (never ``bom.items`` /
        ``item.component_part``, whose joins carry no company predicate). Per line, in this order:
        an alternate is ignored; a dead component (:func:`dead_component_reason`) is skipped and,
        when ``skipped`` is given, recorded there keyed by BOM line id (a foreign part is recorded
        with no id and no number); a customer-supplied component is skipped silently; otherwise
        the line is demand, and a MAKE line recurses into the child part's active BOM. A skipped
        line never recurses, so a dead or customer-supplied subassembly suppresses its subtree.
        """
        if visited is None:
            visited = set()

        if bom_id in visited:
            return []  # Prevent circular reference

        visited.add(bom_id)
        requirements: List[Dict] = []

        bom = (
            self.db.query(BOM)
            .filter(BOM.id == bom_id, BOM.company_id == self.company_id, BOM.is_deleted == False)
            .first()
        )
        if not bom:
            return requirements

        items = (
            self.db.query(BOMItem)
            .filter(BOMItem.bom_id == bom.id, BOMItem.company_id == self.company_id)
            .order_by(BOMItem.item_number, BOMItem.id)
            .all()
        )
        parts = tenant_component_parts(
            self.db, (item.component_part_id for item in items if not item.is_alternate), self.company_id
        )

        for item in items:
            if item.is_alternate:  # Skip alternates for now
                continue
            if not item.component_part_id:
                continue

            part = parts.get(item.component_part_id)
            ext_qty = self._extended_quantity(item, parent_qty)

            # A retired component (deleted / inactive / not in this company) creates no demand
            # (unit change log PR 14) and no recursion; tested BEFORE customer-supplied so a part
            # that is both is reported.
            reason = dead_component_reason(part)
            if reason is not None:
                if skipped is not None:
                    entry = skipped.get(item.id)
                    if entry is None:
                        # ``not_in_company`` never names the other row (PR 12b / backflush precedent).
                        named = part if reason != "not_in_company" else None
                        skipped[item.id] = {
                            "kind": SKIP_KIND_BOM_LINE,
                            "bom_id": bom.id,
                            "bom_revision": bom.revision,
                            "bom_item_id": item.id,
                            "item_number": item.item_number,
                            "component_part_id": named.id if named is not None else None,
                            "component_part_number": named.part_number if named is not None else None,
                            "reason": reason,
                            "quantity_skipped": float(ext_qty),
                            "bom_level": level,
                        }
                    else:
                        entry["quantity_skipped"] = float(entry["quantity_skipped"]) + float(ext_qty)
                continue
            if part is None:  # pragma: no cover - a live reason implies a row
                continue

            # A customer-supplied component creates no demand (owner decision 2026-11-22): no
            # requirement, so no shortage and no action, and no recursion -- if the customer
            # furnishes a subassembly, the shop neither buys nor makes what is inside it.
            if is_customer_supplied(part):
                continue

            # Adjust required date by lead time offset
            item_required_date = required_date - timedelta(days=item.lead_time_offset)

            # Add requirement for this item
            requirements.append(
                {
                    'part_id': part.id,
                    'part_number': part.part_number,
                    'part_name': part.name,
                    'part_type': self._enum_value(part.part_type),
                    'quantity': ext_qty,
                    'required_date': item_required_date,
                    'bom_level': level,
                    'parent_part_id': bom.part_id,
                    'item_type': self._enum_value(item.item_type),
                    'lead_time_days': part.lead_time_days,
                }
            )

            # If this is a MAKE item, recurse into its BOM (scoped to this tenant)
            if self._enum_value(item.item_type) == BOMItemType.MAKE.value:
                child_bom = (
                    self.db.query(BOM)
                    .filter(
                        BOM.company_id == self.company_id,
                        BOM.part_id == part.id,
                        BOM.is_active == True,
                        BOM.is_deleted == False,
                    )
                    .first()
                )

                if child_bom:
                    child_requirements = self.explode_bom_for_mrp(
                        child_bom.id,
                        ext_qty,
                        item_required_date - timedelta(days=part.lead_time_days),
                        level + 1,
                        visited.copy(),
                        skipped=skipped,
                    )
                    requirements.extend(child_requirements)

        return requirements

    def aggregate_requirements(self, requirements: List[Dict]) -> Dict[int, Dict]:
        """Aggregate requirements by part and date"""
        aggregated = {}

        for req in requirements:
            part_id = req['part_id']
            req_date = req['required_date']

            if part_id not in aggregated:
                aggregated[part_id] = {
                    'part_id': part_id,
                    'part_number': req['part_number'],
                    'part_name': req['part_name'],
                    'part_type': req['part_type'],
                    'lead_time_days': req.get('lead_time_days', 0),
                    'by_date': {},
                    'total_required': 0,
                    'sources': [],
                }

            date_key = req_date.isoformat() if isinstance(req_date, date) else str(req_date)

            if date_key not in aggregated[part_id]['by_date']:
                aggregated[part_id]['by_date'][date_key] = 0

            aggregated[part_id]['by_date'][date_key] += req['quantity']
            aggregated[part_id]['total_required'] += req['quantity']

            if 'source_number' in req:
                aggregated[part_id]['sources'].append(
                    {
                        'type': req.get('source_type'),
                        'number': req.get('source_number'),
                        'quantity': req['quantity'],
                        'date': req_date,
                    }
                )

        return aggregated

    def calculate_shortages_and_actions(
        self, aggregated: Dict[int, Dict], include_safety_stock: bool = True
    ) -> Tuple[List[MRPRequirement], List[MRPAction]]:
        """Calculate shortages and generate recommended actions"""
        requirements_list = []
        actions_list = []

        for part_id, data in aggregated.items():
            part = self.db.query(Part).filter(Part.id == part_id, Part.company_id == self.company_id).first()
            # Backstop (unit change log PR 14): a retired part never gets a requirement row or an
            # action, whatever path brought it here. ``MRPSupplyService.review`` recomputes the
            # reviewed quantity through this method too, so review and run agree.
            if not part or dead_component_reason(part) is not None:
                continue

            on_hand, allocated, on_order = self.get_inventory_summary(part_id)
            available = on_hand - allocated

            safety_stock = part.safety_stock if include_safety_stock else 0
            running_available = available + on_order

            # Process requirements by date
            sorted_dates = sorted(data['by_date'].keys())

            for date_str in sorted_dates:
                qty_required = data['by_date'][date_str]
                req_date = date.fromisoformat(date_str) if isinstance(date_str, str) else date_str

                # Calculate shortage
                shortage = max(0, qty_required + safety_stock - running_available)

                # Create requirement record (scoped to this tenant)
                req = MRPRequirement(
                    company_id=self.company_id,
                    part_id=part_id,
                    required_date=req_date,
                    quantity_required=qty_required,
                    quantity_on_hand=on_hand,
                    quantity_on_order=on_order,
                    quantity_allocated=allocated,
                    quantity_available=available,
                    quantity_shortage=shortage,
                    source_type='aggregated',
                    bom_level=0,
                )
                requirements_list.append(req)

                # Generate action if shortage
                if shortage > 0:
                    lead_time = part.lead_time_days or 0
                    order_date = req_date - timedelta(days=lead_time)

                    # Determine action type based on catalog group
                    if is_material_supply_part_type(part.part_type):
                        action_type = PlanningAction.ORDER
                    else:
                        action_type = PlanningAction.MANUFACTURE

                    # Check if order date is in the past
                    if order_date < date.today():
                        action_type = PlanningAction.EXPEDITE
                        order_date = date.today()

                    action = MRPAction(
                        company_id=self.company_id,
                        part_id=part_id,
                        action_type=action_type,
                        priority=1 if action_type == PlanningAction.EXPEDITE else 5,
                        quantity=shortage,
                        required_date=req_date,
                        suggested_order_date=order_date,
                        notes=f"Shortage of {shortage:.2f} units needed by {req_date}",
                    )
                    actions_list.append(action)

                # Update running available
                running_available -= qty_required

        return requirements_list, actions_list

    def run_mrp(
        self,
        user_id: int,
        planning_horizon_days: int = 90,
        include_safety_stock: bool = True,
        include_allocated: bool = True,
    ) -> MRPRun:
        """Execute a full MRP run"""

        # Serialize published runs against reviewed draft creation for this tenant.
        acquire_generator_lock(self.db, "mrp_planning", self.company_id)
        # Create MRP run record (scoped to this tenant)
        mrp_run = MRPRun(
            company_id=self.company_id,
            run_number=self.generate_run_number(),
            planning_horizon_days=planning_horizon_days,
            include_safety_stock=include_safety_stock,
            include_allocated=include_allocated,
            status=MRPRunStatus.RUNNING,
            started_at=datetime.utcnow(),
            created_by=user_id,
        )
        self.db.add(mrp_run)
        self.db.flush()

        try:
            horizon_end = date.today() + timedelta(days=planning_horizon_days)

            # Get requirements from work orders (the skip report is collected beside them)
            requirements = self.get_work_order_requirements(horizon_end, include_allocated)
            skipped_lines = list(self.last_skipped_lines)

            # Aggregate by part
            aggregated = self.aggregate_requirements(requirements)

            # Calculate shortages and actions
            req_records, action_records = self.calculate_shortages_and_actions(aggregated, include_safety_stock)

            # Link to MRP run and save
            for req in req_records:
                req.mrp_run_id = mrp_run.id
                self.db.add(req)

            for action in action_records:
                action.mrp_run_id = mrp_run.id
                self.db.add(action)

            # Update run statistics
            mrp_run.status = MRPRunStatus.COMPLETE
            mrp_run.completed_at = datetime.utcnow()
            mrp_run.total_parts_analyzed = len(aggregated)
            mrp_run.total_requirements = len(req_records)
            mrp_run.total_actions = len(action_records)
            mrp_run.total_skipped_lines = len(skipped_lines)
            mrp_run.skipped_lines = skipped_lines[:MRP_SKIPPED_LINES_CAP]

            self.db.commit()
            self.db.refresh(mrp_run)

        except Exception as e:
            mrp_run.status = MRPRunStatus.ERROR
            mrp_run.error_message = str(e)
            mrp_run.completed_at = datetime.utcnow()
            self.db.commit()
            raise

        return mrp_run
