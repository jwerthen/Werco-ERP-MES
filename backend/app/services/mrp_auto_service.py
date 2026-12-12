"""
MRP Auto-Processing Service

Drafts purchase orders from MRP ORDER actions and flags EXPEDITE actions. It is NOT scheduled:
the 06:00 cron runs MRP in REVIEW mode only (``run_mrp_review_job``), because nothing in this
system executes supply without a named person's Accept (standing ruling). This service is
reachable only through an explicitly enqueued ``run_mrp_job(mode="AUTO_DRAFT")``, which nothing
in the repo enqueues today.

Deliberately absent (removed 2026-11-23, plan mrp/6 step 1):

* an AUTO_SUBMIT mode that wrote purchase orders as SENT and work orders as RELEASED;
* a work-order creator -- it wrote a ``wo_number`` column that does not exist, and the reviewed
  door (``MRPSupplyService``, behind ``POST /mrp/actions/{id}/supply-draft``) is the one way a
  MANUFACTURE recommendation becomes a work order; MANUFACTURE actions are left for review;
* the "first active vendor" fallback for a part with no supplier mapping and no purchase history:
  such an ORDER action is left with an error asking a buyer to choose the supplier.
"""

import asyncio
import logging
from datetime import date, datetime
from typing import Dict, List, Optional, Set

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db.locks import acquire_generator_lock
from app.models.mrp import MRPAction, PlanningAction
from app.models.part import Part
from app.models.purchasing import POStatus, PurchaseOrder, PurchaseOrderLine, Vendor
from app.models.supplier_part import SupplierPartMapping
from app.models.user import User
from app.services.audit_service import AuditService
from app.services.bom_revision_service import dead_component_reason
from app.services.mrp_service import (
    CUSTOMER_SUPPLIED_SUPPLY_DETAIL,
    RETIRED_PART_SUPPLY_DETAIL,
    is_customer_supplied,
)
from app.services.supplier_approval_service import approval_warnings, not_disqualified_clause

logger = logging.getLogger(__name__)

# Hold references to fire-and-forget expedite-notification tasks so the event loop does
# not GC them mid-flight; each removes itself on completion.
_expedite_tasks: Set[asyncio.Task] = set()


class MRPAutoMode:
    """MRP Auto-processing modes"""

    REVIEW = "REVIEW"  # Generate actions, require manual approval (the only scheduled mode)
    AUTO_DRAFT = "AUTO_DRAFT"  # Draft POs for ORDER actions; MANUFACTURE is left for review

    ALL = frozenset({REVIEW, AUTO_DRAFT})


NO_SOURCING_DETAIL = (
    "This part has no supplier-part mapping and no purchase history, so MRP does not pick a supplier "
    "for it. Choose one on the MRP supply review."
)


class DisqualifiedSourcingError(ValueError):
    """The part's only suppliers are Disqualified on the ASL; MRP will not choose another.

    A ``ValueError`` so ``process_actions`` records it on the action like every other
    "cannot create this PO" reason."""


class MRPAutoService:
    """Service for auto-processing MRP actions"""

    def __init__(self, db: Session, company_id: int):
        """Create an auto-processing service scoped to a single tenant.

        Every PO/WO it creates is stamped with ``company_id`` and every lookup
        (parts, vendors, supplier mappings, PO history) is confined to it.
        """
        self.db = db
        self.company_id = company_id

    def process_actions(
        self, actions: List[MRPAction], mode: str = MRPAutoMode.REVIEW, user_id: int = None
    ) -> Dict[str, int]:
        """
        Process MRP actions based on mode

        Args:
            actions: List of MRP actions to process
            mode: Processing mode (REVIEW or AUTO_DRAFT; anything else is refused)
            user_id: User ID for audit (None = system user)

        Returns:
            Dict with counts of processed actions. ``manufacture_left_for_review`` counts the
            MANUFACTURE actions this pass deliberately did not turn into work orders.
        """
        if mode not in MRPAutoMode.ALL:
            raise ValueError(f"Unknown MRP auto-processing mode {mode!r}; use REVIEW or AUTO_DRAFT")
        results = {"pos_created": 0, "manufacture_left_for_review": 0, "actions_processed": 0, "errors": 0}

        if mode == MRPAutoMode.REVIEW:
            # No auto-processing in review mode
            return results

        acquire_generator_lock(self.db, 'mrp_planning', self.company_id)
        for action in actions:
            try:
                # Share the planner's transaction lock and recover current state so
                # automatic jobs cannot recreate a reviewed/manual supply draft.
                action = (
                    self.db.query(MRPAction)
                    .filter(MRPAction.id == action.id, MRPAction.company_id == self.company_id)
                    .populate_existing()
                    .with_for_update()
                    .first()
                )
                if not action or action.processed or action.result_po_id or action.result_wo_id:
                    continue
                # Never draft supply, or send an expedite, for a customer-supplied part (owner
                # decision 2026-11-22). A fresh run raises no action for one; this catches an action
                # minted before the part was flagged, so an AUTO_DRAFT pass never drafts supply for
                # material the customer furnishes. Recorded on the action like any other refusal.
                part = self.db.query(Part).filter(Part.id == action.part_id, Part.company_id == self.company_id).first()
                # Nor for a retired part -- deleted, inactive or not in this company (unit change
                # log PR 14), tested first as the explosion does. Defence in depth: a fresh run plans
                # no demand for one, so this catches the window between the run's commit and this
                # lock, and a direct caller handing in older actions. Symmetric with the supply
                # review's 409; recorded on the action, nothing drafted, for every action type.
                if dead_component_reason(part) is not None:
                    raise ValueError(RETIRED_PART_SUPPLY_DETAIL)
                if part is not None and is_customer_supplied(part):
                    raise ValueError(CUSTOMER_SUPPLIED_SUPPLY_DETAIL)
                if action.action_type == PlanningAction.ORDER:
                    # Create purchase order
                    po = self._create_po_from_action(action, mode, user_id)
                    if po:
                        results["pos_created"] += 1
                        action.processed = True
                        action.processed_at = datetime.utcnow()
                        action.result_po_id = po.id

                elif action.action_type == PlanningAction.MANUFACTURE:
                    # Never drafted automatically: a work order is a person's click through the
                    # MRP supply review (MRPSupplyService), which numbers it and copies the routing.
                    results["manufacture_left_for_review"] += 1
                    continue

                elif action.action_type == PlanningAction.EXPEDITE:
                    # Flag for manual expedite
                    self._flag_for_expedite(action, user_id)

                results["actions_processed"] += 1

            except Exception as e:
                logger.error(f"Failed to process MRP action {action.id}: {e}")
                results["errors"] += 1
                action.error_message = str(e)

        self.db.commit()
        return results

    def _create_po_from_action(self, action: MRPAction, mode: str, user_id: int = None) -> PurchaseOrder:
        """Create purchase order from MRP action"""

        part = self.db.query(Part).filter(Part.id == action.part_id, Part.company_id == self.company_id).first()
        if not part:
            raise ValueError(f"Part {action.part_id} not found")

        # Get preferred vendor
        vendor = self._get_preferred_vendor(action.part_id)
        if not vendor:
            raise ValueError(NO_SOURCING_DETAIL)

        # Generate PO number
        po_number = self._generate_po_number()

        # Always a draft: sending is a buyer's action.
        status = POStatus.DRAFT

        # Create PO (scoped to this tenant)
        po = PurchaseOrder(
            company_id=self.company_id,
            po_number=po_number,
            vendor_id=vendor.id,
            status=status,
            order_date=date.today(),
            expected_date=action.required_date,
            created_by=user_id,
            notes=f"Auto-created by MRP run {action.mrp_run_id}",
        )
        self.db.add(po)
        self.db.flush()

        # Create PO line
        unit_price = self._get_part_cost(action.part_id, vendor.id)
        po_line = PurchaseOrderLine(
            company_id=self.company_id,
            purchase_order_id=po.id,
            part_id=action.part_id,
            quantity_ordered=action.quantity,
            unit_price=unit_price,
            line_total=(action.quantity or 0) * (unit_price or 0),
            line_number=1,
        )
        self.db.add(po_line)

        # Audit log
        details = {"mrp_action_id": action.id, "mode": mode, "auto_created": True}
        # The advisory ASL warnings this automatic PO carries (Conditional, not on the ASL,
        # re-evaluation overdue, out of scope), recorded on its create row like every other door.
        warnings = approval_warnings(vendor, [part])
        if warnings:
            details["supplier_approval_warnings"] = warnings
        self._create_audit_log(
            action="CREATE_PO",
            entity_type="PurchaseOrder",
            entity_id=po.id,
            details=details,
            user_id=user_id,
        )

        logger.info(f"Created PO {po_number} from MRP action {action.id}")
        return po

    def _flag_for_expedite(self, action: MRPAction, user_id: int = None):
        """Flag action for manual expedite and notify Purchasing.

        Runs inside the async MRP job (a running loop exists). The notification is
        dispatched fire-and-forget on a FRESH session so it never interleaves with this
        method's shared ``self.db`` unit of work. Recipient identities are resolved here
        (tenant-scoped) and re-loaded in the task; all CUI-safe primitives are captured so
        no ORM object crosses the coroutine boundary.
        """
        from app.services.notification_service import get_notification_recipients

        part = self.db.query(Part).filter(Part.id == action.part_id, Part.company_id == self.company_id).first()
        if not part:
            return

        recipient_ids = [
            u.id for u in get_notification_recipients(self.db, department="Purchasing", company_id=self.company_id)
        ]
        company_id = self.company_id
        part_id = part.id
        part_number = part.part_number
        # CUI-safe (§11.1): the expedite email carries the part identifier + required date
        # only. Do NOT pass the order quantity into the email context (quantities are CUI
        # field detail and must not cross the external SMTP boundary).
        required_date = action.required_date.isoformat() if getattr(action, "required_date", None) else None

        async def _dispatch_expedite() -> None:
            from app.db.session import SessionLocal
            from app.services import notification_links as links
            from app.services.notification_dispatch import dispatch_direct

            if not recipient_ids:
                return
            db = SessionLocal()
            try:
                users = (
                    db.query(User)
                    .filter(User.id.in_(recipient_ids), User.company_id == company_id, User.is_active.is_(True))
                    .all()
                )
                if not users:
                    return
                await dispatch_direct(
                    db,
                    event_key="mrp.expedite_required",
                    company_id=company_id,
                    recipients=users,
                    related_type="Part",
                    related_id=part_id,
                    title=f"EXPEDITE REQUIRED: {part_number}",
                    body="MRP flagged this part for manual expedite.",
                    link=links.part_detail(part_id),
                    template="expedite_required",
                    context={
                        "part_number": part_number,
                        "required_date": required_date,
                        "link_path": links.part_detail(part_id),
                    },
                )
            except Exception:  # pragma: no cover - an expedite notification must not fail MRP
                logger.exception("expedite notification failed for part %s (company %s)", part_id, company_id)
            finally:
                db.close()

        try:
            loop = asyncio.get_running_loop()
            task = loop.create_task(_dispatch_expedite())
            _expedite_tasks.add(task)
            task.add_done_callback(_expedite_tasks.discard)
        except RuntimeError:  # pragma: no cover - MRP runs inside the async worker job
            asyncio.run(_dispatch_expedite())

        action.processed = True
        action.processed_at = datetime.utcnow()

    def _get_preferred_vendor(self, part_id: int) -> Vendor:
        """
        Get preferred vendor for a part.

        Lookup priority:
        1. Check SupplierPartMapping for vendor associations
        2. Check recent purchase order history for most-used vendor
        There is no third priority. A part with no mapping and no history returns ``None`` and its
        ORDER action is left with ``NO_SOURCING_DETAIL`` -- the old "first active vendor" fallback
        (no ORDER BY, no scope) put an arbitrary supplier on a normal-looking draft.

        No priority ever picks a vendor Disqualified on the Approved Supplier List. A part whose
        only suppliers (by mapping or history) are Disqualified raises
        ``DisqualifiedSourcingError`` rather than falling to priority 3.

        Args:
            part_id: The part ID to find a vendor for

        Returns:
            Vendor object, or None when the part has no usable sourcing
        """
        # Priority 1: Check supplier part mappings for this part (scoped to this tenant)
        mapping = (
            self.db.query(SupplierPartMapping)
            .filter(
                SupplierPartMapping.company_id == self.company_id,
                SupplierPartMapping.part_id == part_id,
                SupplierPartMapping.is_active == True,
                SupplierPartMapping.vendor_id.isnot(None),
            )
            .join(Vendor)
            # is_deleted alongside is_active here and on both priorities below: this picks the
            # supplier for AUTOMATICALLY generated purchase orders, so a removed supplier being
            # selectable here is the highest-consequence path in the vendor sweep. is_active
            # was only masking it -- delete_vendor happens to clear that flag.
            #
            # No cron reaches this any more (the 6 AM job is REVIEW-only) and AUTO_SUBMIT is
            # gone, so the worst artifact reachable through here is a DRAFT PO from an
            # explicitly enqueued AUTO_DRAFT run, awaiting a buyer's Send.
            .filter(
                Vendor.is_active == True,
                Vendor.is_deleted == False,
                Vendor.company_id == self.company_id,
                # Never auto-pick a vendor Disqualified on the Approved Supplier List.
                not_disqualified_clause(),
            )
            .first()
        )

        # ``mapping.vendor`` carries no predicate of its own, but it needs none: the join
        # above already admitted only live, active, same-tenant vendors, so the traversal
        # returns exactly that row. Do not add a redundant second check here.
        if mapping and mapping.vendor:
            logger.debug(f"Found preferred vendor {mapping.vendor.name} from supplier mapping for part {part_id}")
            return mapping.vendor

        # Priority 2: Check recent PO history to find most-used vendor for this part
        recent_vendor_query = (
            self.db.query(Vendor, func.count(PurchaseOrderLine.id).label('order_count'))
            .join(PurchaseOrder, PurchaseOrder.vendor_id == Vendor.id)
            .join(PurchaseOrderLine, PurchaseOrderLine.purchase_order_id == PurchaseOrder.id)
            .filter(
                PurchaseOrderLine.part_id == part_id,
                Vendor.is_active == True,
                Vendor.is_deleted == False,
                Vendor.company_id == self.company_id,
                # Never auto-pick a vendor Disqualified on the Approved Supplier List.
                not_disqualified_clause(),
                PurchaseOrder.company_id == self.company_id,
            )
            .group_by(Vendor.id)
            .order_by(func.count(PurchaseOrderLine.id).desc())
            .first()
        )

        if recent_vendor_query:
            vendor = recent_vendor_query[0]
            logger.debug(f"Found vendor {vendor.name} from PO history for part {part_id}")
            return vendor

        # The part HAS sourcing, and every live supplier of it is Disqualified: say so, rather than
        # the generic no-sourcing text, so the buyer knows which supplier the ASL stopped.
        disqualified = self._disqualified_sourcing_vendor(part_id)
        if disqualified is not None:
            raise DisqualifiedSourcingError(
                f"{disqualified.name} is Disqualified on the Approved Supplier List and is the only supplier "
                "this part is sourced from (supplier-part mapping or purchase history); MRP does not pick "
                "another supplier for it. Choose one on the MRP supply review."
            )
        return None

    def _disqualified_sourcing_vendor(self, part_id: int) -> Optional[Vendor]:
        """A live, active supplier of this part -- by supplier-part mapping, else by purchase
        history -- WITHOUT the Disqualified filter. Called only once priorities 1 and 2 found no
        usable supplier, so anything it returns is a Disqualified one."""
        mapped = (
            self.db.query(Vendor)
            .join(SupplierPartMapping, SupplierPartMapping.vendor_id == Vendor.id)
            .filter(
                SupplierPartMapping.company_id == self.company_id,
                SupplierPartMapping.part_id == part_id,
                SupplierPartMapping.is_active == True,
                Vendor.is_active == True,
                Vendor.is_deleted == False,
                Vendor.company_id == self.company_id,
            )
            .order_by(Vendor.id)
            .first()
        )
        if mapped is not None:
            return mapped
        return (
            self.db.query(Vendor)
            .join(PurchaseOrder, PurchaseOrder.vendor_id == Vendor.id)
            .join(PurchaseOrderLine, PurchaseOrderLine.purchase_order_id == PurchaseOrder.id)
            .filter(
                PurchaseOrderLine.part_id == part_id,
                PurchaseOrder.company_id == self.company_id,
                Vendor.is_active == True,
                Vendor.is_deleted == False,
                Vendor.company_id == self.company_id,
            )
            .order_by(Vendor.id)
            .first()
        )

    def _get_part_cost(self, part_id: int, vendor_id: int) -> float:
        """
        Get part cost from vendor.

        Lookup priority:
        1. Check recent purchase orders from this vendor for actual pricing
        2. Fall back to part's standard cost

        Args:
            part_id: The part ID to get cost for
            vendor_id: The vendor ID (if known) to check pricing for

        Returns:
            Float representing unit cost for the part
        """
        # Priority 1: Check recent PO pricing from this vendor
        if vendor_id:
            recent_price = (
                self.db.query(PurchaseOrderLine.unit_price)
                .join(PurchaseOrder, PurchaseOrder.id == PurchaseOrderLine.purchase_order_id)
                .filter(
                    PurchaseOrderLine.part_id == part_id,
                    PurchaseOrder.vendor_id == vendor_id,
                    PurchaseOrder.status != POStatus.CANCELLED,
                    PurchaseOrder.company_id == self.company_id,
                )
                .order_by(PurchaseOrder.created_at.desc())
                .first()
            )

            if recent_price and recent_price[0]:
                logger.debug(f"Using recent PO price ${recent_price[0]} for part {part_id} from vendor {vendor_id}")
                return recent_price[0]

        # Priority 2: Fall back to part standard cost
        part = self.db.query(Part).filter(Part.id == part_id, Part.company_id == self.company_id).first()
        if part and part.standard_cost:
            logger.debug(f"Using standard cost ${part.standard_cost} for part {part_id}")
            return part.standard_cost

        logger.warning(f"No cost information found for part {part_id}, returning 0.0")
        return 0.0

    def _generate_po_number(self) -> str:
        """Generate PO number"""
        today = datetime.now().strftime("%Y%m%d")
        prefix = f"PO-{today}-"

        last_po = (
            self.db.query(PurchaseOrder)
            .filter(PurchaseOrder.company_id == self.company_id, PurchaseOrder.po_number.like(f"{prefix}%"))
            .order_by(PurchaseOrder.po_number.desc())
            .first()
        )

        if last_po:
            last_num = int(last_po.po_number.split("-")[-1])
            new_num = last_num + 1
        else:
            new_num = 1

        return f"{prefix}{new_num:03d}"

    def _create_audit_log(self, action: str, entity_type: str, entity_id: int, details: Dict, user_id: int = None):
        """Create audit log entry"""
        user = None
        if user_id is not None:
            user = self.db.query(User).filter(User.id == user_id).first()

        resource_type_map = {"PurchaseOrder": "purchase_order"}
        resource_type = resource_type_map.get(entity_type, entity_type)
        description = f"{action} {resource_type} {entity_id}"

        AuditService(self.db, user).log(
            action=action,
            resource_type=resource_type,
            resource_id=entity_id,
            description=description,
            extra_data=details,
        )
