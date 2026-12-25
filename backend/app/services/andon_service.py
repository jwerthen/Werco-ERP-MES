"""One-tap Andon lifecycle on top of WorkOrderBlocker.

Raise / flag a call, list the live board, acknowledge, respond (On My Way),
and escalate unacknowledged calls when SLA windows pass. Tenant-scoped.
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session, joinedload

from app.core.time_utils import ensure_utc
from app.models.time_entry import TimeEntrySource
from app.models.user import User
from app.models.work_order import OperationStatus, WorkOrderOperation
from app.models.work_order_blocker import (
    UNRESOLVED_BLOCKER_STATUSES,
    WorkOrderBlocker,
    WorkOrderBlockerCategory,
    WorkOrderBlockerSeverity,
    WorkOrderBlockerStatus,
)
from app.schemas.shop_floor_commands import OperationHoldRequest
from app.schemas.work_order_blocker import WorkOrderBlockerCreate
from app.services.andon_sla import (
    ANDON_BUTTON_CATEGORIES,
    ANDON_BUTTON_TITLES,
    ANDON_CATEGORY_TITLES,
    andon_clock_started_at,
    due_escalation_tier,
    lead_sla_minutes,
)
from app.services.audit_service import AuditService
from app.services.operational_event_service import OperationalEventService
from app.services.shop_floor_commands import hold_operation_command
from app.services.work_order_blocker_service import WorkOrderBlockerService
from app.services.work_order_state_service import TERMINAL_WO_STATUSES


def _telemetry_source(source: Optional[str], raised_via: str) -> Optional[TimeEntrySource]:
    if source in {member.value for member in TimeEntrySource}:
        return TimeEntrySource(source)
    if raised_via in {"kiosk", "crew"}:
        return TimeEntrySource.KIOSK
    if raised_via in {"desktop", "office"}:
        return TimeEntrySource.DESKTOP
    return None


def _elapsed_seconds(started: Optional[datetime], now: datetime) -> int:
    if started is None:
        return 0
    started_utc = ensure_utc(started)
    now_utc = ensure_utc(now)
    if started_utc is None or now_utc is None:
        return 0
    delta = now_utc - started_utc
    return max(0, int(delta.total_seconds()))


class AndonService:
    def __init__(self, db: Session):
        self.db = db

    def list_active(self, *, company_id: int, limit: int = 100) -> List[WorkOrderBlocker]:
        """Live board rows: every unresolved Andon call, then ordinary holds.

        Andon calls are rows with both ``raised_via`` and ``sla_minutes``. They
        are listed ahead of ordinary holds so a newly raised tier-0 call stays
        visible when older holds would otherwise fill ``limit``. If Andon calls
        alone exceed ``limit``, every Andon call is still returned.
        """
        query = self.db.query(WorkOrderBlocker).options(
            joinedload(WorkOrderBlocker.work_order),
            joinedload(WorkOrderBlocker.operation),
        )
        unresolved = (
            WorkOrderBlocker.company_id == company_id,
            WorkOrderBlocker.status.in_(UNRESOLVED_BLOCKER_STATUSES),
        )
        andon = and_(
            WorkOrderBlocker.raised_via.isnot(None),
            WorkOrderBlocker.sla_minutes.isnot(None),
        )
        ordinary = or_(
            WorkOrderBlocker.raised_via.is_(None),
            WorkOrderBlocker.sla_minutes.is_(None),
        )
        order = (WorkOrderBlocker.escalation_tier.desc(), WorkOrderBlocker.reported_at.asc())
        andon_rows = query.filter(*unresolved, andon).order_by(*order).all()
        remaining = max(0, limit - len(andon_rows))
        hold_rows = []
        if remaining:
            hold_rows = query.filter(*unresolved, ordinary).order_by(*order).limit(remaining).all()
        return andon_rows + hold_rows

    def raise_call(
        self,
        *,
        company_id: int,
        user: User,
        operation_id: int,
        button: Optional[str] = None,
        raised_via: str = "desktop",
        source: Optional[str] = None,
        audit: Optional[AuditService] = None,
        category: Optional[str] = None,
        note: Optional[str] = None,
    ) -> WorkOrderBlocker:
        resolved_category: Optional[str] = None
        resolved_title: Optional[str] = None
        if category:
            category_value = category.value if hasattr(category, "value") else str(category)
            if category_value not in ANDON_CATEGORY_TITLES:
                raise ValueError("Unknown Andon category")
            resolved_category = category_value
            resolved_title = (note or "").strip() or ANDON_CATEGORY_TITLES[category_value]
        elif button not in ANDON_BUTTON_CATEGORIES:
            raise ValueError("Unknown Andon category")
        else:
            resolved_category = ANDON_BUTTON_CATEGORIES[button]
            resolved_title = ANDON_BUTTON_TITLES[button]
        if resolved_category is None or resolved_title is None:
            raise ValueError("Unknown Andon category")

        operation = (
            self.db.query(WorkOrderOperation)
            .options(joinedload(WorkOrderOperation.work_order))
            .filter(WorkOrderOperation.id == operation_id, WorkOrderOperation.company_id == company_id)
            .first()
        )
        if operation is None:
            raise ValueError("Operation not found")
        work_order = operation.work_order
        if work_order is None or work_order.company_id != company_id:
            raise ValueError("Work order not found")

        existing = (
            self.db.query(WorkOrderBlocker)
            .filter(
                WorkOrderBlocker.company_id == company_id,
                WorkOrderBlocker.operation_id == operation.id,
                WorkOrderBlocker.status.in_(UNRESOLVED_BLOCKER_STATUSES),
            )
            .order_by(WorkOrderBlocker.reported_at.asc())
            .first()
        )
        if existing is not None:
            already_andon = bool(existing.raised_via)
            now = datetime.utcnow()
            if not existing.raised_via:
                existing.raised_via = raised_via
            if existing.sla_minutes is None:
                existing.sla_minutes = lead_sla_minutes(existing.severity)
            if not already_andon:
                # Keep the hold's reported_at. The Andon SLA starts at the flag.
                existing.andon_raised_at = now
            existing.updated_at = now
            if audit is not None:
                audit.log(
                    action="ANDON_FLAG",
                    resource_type="work_order_blocker",
                    resource_id=existing.id,
                    description=f"Andon call '{existing.title}' flagged from {raised_via}",
                    extra_data={"raised_via": raised_via, "button": button, "category": resolved_category},
                )
            if not already_andon:
                # An ordinary hold had already notified without andon:true, so the
                # always-notify list never fired. Flagging it as Andon is the raise.
                OperationalEventService(self.db).emit_best_effort(
                    company_id=company_id,
                    event_type="work_order_blocker_created",
                    source_module="shop_floor",
                    entity_type="work_order_blocker",
                    entity_id=existing.id,
                    work_order_id=existing.work_order_id,
                    operation_id=existing.operation_id,
                    user_id=user.id,
                    severity=existing.severity,
                    event_payload={
                        "category": existing.category,
                        "title": existing.title,
                        "andon": True,
                        "upgraded_from_hold": True,
                        "raised_via": raised_via,
                        "button": button,
                    },
                )
            self.db.flush()
            return existing

        category = resolved_category
        title = resolved_title
        severity = WorkOrderBlockerSeverity.HIGH.value
        hold_source = _telemetry_source(source, raised_via)
        if operation.status != OperationStatus.ON_HOLD:
            hold_operation_command(
                self.db,
                user,
                company_id,
                operation.id,
                OperationHoldRequest(
                    category=WorkOrderBlockerCategory(category),
                    severity=WorkOrderBlockerSeverity.HIGH,
                    note=title,
                    source=hold_source,
                ),
                audit,
                andon=True,
            )
            created = (
                self.db.query(WorkOrderBlocker)
                .filter(
                    WorkOrderBlocker.company_id == company_id,
                    WorkOrderBlocker.operation_id == operation.id,
                    WorkOrderBlocker.status.in_(UNRESOLVED_BLOCKER_STATUSES),
                )
                .order_by(WorkOrderBlocker.id.desc())
                .first()
            )
            if created is not None:
                # hold_operation_command composes a default title; keep a
                # caller note as the board title when the kiosk sent one.
                if (note or "").strip():
                    created.title = (note or "").strip()[:255]
                self._stamp_andon(created, raised_via=raised_via, severity=severity)
                self.db.flush()
                return created

        blocker = WorkOrderBlockerService(self.db).create_blocker(
            company_id=company_id,
            user=user,
            work_order_id=work_order.id,
            data=WorkOrderBlockerCreate(
                operation_id=operation.id,
                category=WorkOrderBlockerCategory(category),
                severity=WorkOrderBlockerSeverity.HIGH,
                # Title is String(255); the raise note may be 500. Keep the
                # full note and truncate only the board title, same as the
                # non-nest hold path.
                title=title[:255],
                note=title,
                put_operation_on_hold=operation.status != OperationStatus.ON_HOLD,
            ),
            audit=audit,
            source=hold_source.value if hold_source is not None else source,
            andon=True,
        )
        self._stamp_andon(blocker, raised_via=raised_via, severity=severity)
        self.db.flush()
        return blocker

    def respond(
        self,
        *,
        company_id: int,
        user: User,
        blocker_id: int,
        audit: Optional[AuditService] = None,
    ) -> WorkOrderBlocker:
        blocker = self._get(company_id, blocker_id)
        if blocker.status not in UNRESOLVED_BLOCKER_STATUSES:
            raise ValueError("Andon call is already closed")
        now = datetime.utcnow()
        previous = blocker.status
        if blocker.status == WorkOrderBlockerStatus.OPEN.value:
            blocker.status = WorkOrderBlockerStatus.ACKNOWLEDGED.value
            blocker.acknowledged_at = blocker.acknowledged_at or now
        blocker.responded_at = blocker.responded_at or now
        blocker.responded_by = blocker.responded_by or user.id
        blocker.updated_at = now
        if audit is not None:
            audit.log_status_change(
                "work_order_blocker",
                blocker.id,
                blocker.title,
                previous,
                blocker.status,
                description=f"Andon call '{blocker.title}' marked On My Way",
            )
        OperationalEventService(self.db).emit_best_effort(
            company_id=company_id,
            event_type="work_order_blocker_updated",
            source_module="shop_floor",
            entity_type="work_order_blocker",
            entity_id=blocker.id,
            work_order_id=blocker.work_order_id,
            operation_id=blocker.operation_id,
            user_id=user.id,
            severity=blocker.severity,
            event_payload={"status": blocker.status, "responded": True},
        )
        self.db.flush()
        return blocker

    def escalate_company(self, *, company_id: int, now: Optional[datetime] = None) -> int:
        now = now or datetime.utcnow()
        escalated = 0
        blockers = (
            self.db.query(WorkOrderBlocker)
            .options(joinedload(WorkOrderBlocker.work_order))
            .filter(
                WorkOrderBlocker.company_id == company_id,
                WorkOrderBlocker.status == WorkOrderBlockerStatus.OPEN.value,
                WorkOrderBlocker.raised_via.isnot(None),
                WorkOrderBlocker.sla_minutes.isnot(None),
            )
            .all()
        )
        audit = AuditService(self.db, user=None, company_id=company_id)
        for blocker in blockers:
            work_order = blocker.work_order
            if work_order is not None and work_order.status in TERMINAL_WO_STATUSES:
                continue
            due = due_escalation_tier(
                reported_at=andon_clock_started_at(blocker),
                current_tier=int(blocker.escalation_tier or 0),
                severity=blocker.severity,
                now=now,
                sla_minutes=blocker.sla_minutes,
            )
            if due <= int(blocker.escalation_tier or 0):
                continue
            previous = int(blocker.escalation_tier or 0)
            blocker.escalation_tier = due
            blocker.last_escalated_at = now
            blocker.updated_at = now
            OperationalEventService(self.db).emit(
                company_id=company_id,
                event_type="work_order_blocker_escalated",
                source_module="shop_floor",
                entity_type="work_order_blocker",
                entity_id=blocker.id,
                work_order_id=blocker.work_order_id,
                operation_id=blocker.operation_id,
                severity="critical" if due >= 2 else "high",
                event_payload={
                    "category": blocker.category,
                    "title": blocker.title,
                    "from_tier": previous,
                    "to_tier": due,
                    "andon": True,
                },
            )
            audit.log(
                action="ANDON_ESCALATE",
                resource_type="work_order_blocker",
                resource_id=blocker.id,
                description=f"Andon call '{blocker.title}' escalated from tier {previous} to {due}",
                extra_data={"actor": "andon_sla", "from_tier": previous, "to_tier": due},
            )
            escalated += 1
        self.db.flush()
        return escalated

    def board_row(self, blocker: WorkOrderBlocker, *, now: Optional[datetime] = None) -> dict:
        now = now or datetime.utcnow()
        operation = blocker.operation
        work_center_id = operation.work_center_id if operation is not None else None
        return {
            "id": blocker.id,
            "company_id": blocker.company_id,
            "work_order_id": blocker.work_order_id,
            "operation_id": blocker.operation_id,
            "work_order_number": blocker.work_order.work_order_number if blocker.work_order else None,
            "operation_name": operation.name if operation is not None else None,
            "work_center_id": work_center_id,
            "category": blocker.category,
            "severity": blocker.severity,
            "status": blocker.status,
            "title": blocker.title,
            "escalation_tier": int(blocker.escalation_tier or 0),
            "sla_minutes": blocker.sla_minutes,
            "raised_via": blocker.raised_via,
            "reported_at": blocker.reported_at,
            "acknowledged_at": blocker.acknowledged_at,
            "responded_at": blocker.responded_at,
            "responded_by": blocker.responded_by,
            "last_escalated_at": blocker.last_escalated_at,
            "elapsed_seconds": _elapsed_seconds(andon_clock_started_at(blocker), now),
        }

    def _stamp_andon(self, blocker: WorkOrderBlocker, *, raised_via: str, severity: str) -> None:
        blocker.raised_via = raised_via
        blocker.escalation_tier = int(blocker.escalation_tier or 0)
        blocker.sla_minutes = blocker.sla_minutes or lead_sla_minutes(severity)
        if blocker.andon_raised_at is None:
            blocker.andon_raised_at = blocker.reported_at or datetime.utcnow()

    def _get(self, company_id: int, blocker_id: int) -> WorkOrderBlocker:
        blocker = (
            self.db.query(WorkOrderBlocker)
            .options(
                joinedload(WorkOrderBlocker.work_order),
                joinedload(WorkOrderBlocker.operation),
            )
            .filter(WorkOrderBlocker.id == blocker_id, WorkOrderBlocker.company_id == company_id)
            .first()
        )
        if blocker is None:
            raise ValueError("Andon call not found")
        return blocker
