"""Per-user first-day / first-shift checklist: catalog + persisted progress.

The catalog is role-keyed and names only routes that already exist. Deep links
grant nothing. Progress is one tenant-scoped row per person. GET never writes.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.credentials import KIOSK_TOKEN_SCOPE, is_api_token_credential, is_interactive_person
from app.db.locks import acquire_generator_lock
from app.db.tenant_filter import tenant_query
from app.models.company import Company
from app.models.first_day_checklist import FirstDayChecklist
from app.models.user import User, UserRole
from app.schemas.first_day_checklist import FirstDayChecklistItem, FirstDayChecklistResponse, FirstDayChecklistSave
from app.services.audit_service import AuditService

AUDIT_RESOURCE_TYPE = 'first_day_checklist'
STALE_VERSION_DETAIL = 'This checklist was updated in another session. Refresh and try again.'
COMPANY_CHANGED_DETAIL = 'The active company changed. Refresh and try again.'
NOT_EDITABLE_DETAIL = 'This session cannot save checklist progress.'
UNKNOWN_ITEM_DETAIL = 'Unknown checklist item.'

# Existing routes only. Quality and Shipping land on `/quality` and `/shipping`
# (the latter redirects to the warehouse shipping tab). Stored item ids stay put.
CHECKLISTS: dict[str, dict[str, Any]] = {
    UserRole.OPERATOR.value: {
        'title': 'Your First Shift',
        'items': (
            {'id': 'read-getting-started', 'label': 'Read Getting Started', 'href': '/help/getting-started'},
            {'id': 'read-operator-guide', 'label': 'Read the operator / shop-floor guide', 'href': '/help/operator'},
            {
                'id': 'open-kiosk-queue',
                'label': 'Open the shop-floor queue and confirm your station',
                'href': '/shop-floor/operations?kiosk=1',
            },
            {
                'id': 'read-refusals',
                'label': 'Read the five things the system will refuse',
                'href': '/help/refusals',
            },
            {'id': 'open-help', 'label': 'Know where Help lives on this station', 'href': '/help'},
        ),
    },
    UserRole.MANAGER.value: {
        'title': 'Your First Day',
        'items': (
            {'id': 'read-getting-started', 'label': 'Read Getting Started', 'href': '/help/getting-started'},
            {'id': 'open-action-inbox', 'label': 'Review the Action Inbox', 'href': '/action-inbox'},
            {'id': 'open-work-orders', 'label': 'Open Work Orders', 'href': '/work-orders'},
            {'id': 'open-scheduling', 'label': 'Check Scheduling', 'href': '/scheduling'},
            {'id': 'review-labor', 'label': 'Review Labor', 'href': '/labor-review'},
            {'id': 'read-planner-guide', 'label': 'Read the planner / manager guide', 'href': '/help/planner'},
        ),
    },
    UserRole.ADMIN.value: {
        'title': 'Your First Day',
        'items': (
            {'id': 'read-getting-started', 'label': 'Read Getting Started', 'href': '/help/getting-started'},
            {'id': 'review-users', 'label': 'Review Users', 'href': '/users'},
            {'id': 'admin-settings', 'label': 'Open Admin Settings', 'href': '/admin/settings'},
            {'id': 'audit-log', 'label': 'Open the Audit Log', 'href': '/audit-log'},
            {'id': 'import-center', 'label': 'Open Import Center', 'href': '/import-center'},
            {'id': 'read-admin-guide', 'label': 'Read the administrator guide', 'href': '/help/admin'},
        ),
    },
    UserRole.QUALITY.value: {
        'title': 'Your First Day',
        'items': (
            {'id': 'read-getting-started', 'label': 'Read Getting Started', 'href': '/help/getting-started'},
            {'id': 'open-ncrs', 'label': 'Open Quality NCRs', 'href': '/quality?tab=ncr'},
            {'id': 'open-fai', 'label': 'Review FAIs', 'href': '/quality?tab=fai'},
            {'id': 'open-cars', 'label': 'Review CARs', 'href': '/quality?tab=car'},
            {'id': 'read-planner-guide', 'label': 'Read the planner / quality guide', 'href': '/help/planner'},
        ),
    },
    UserRole.SHIPPING.value: {
        'title': 'Your First Day',
        'items': (
            {'id': 'read-getting-started', 'label': 'Read Getting Started', 'href': '/help/getting-started'},
            {'id': 'open-shipping', 'label': 'Open Shipping', 'href': '/shipping'},
            {'id': 'open-warehouse', 'label': 'Open Warehouse', 'href': '/warehouse'},
            {'id': 'open-inventory', 'label': 'Review Inventory', 'href': '/inventory'},
            {'id': 'read-warehouse-guide', 'label': 'Read the warehouse guide', 'href': '/help/warehouse'},
        ),
    },
}


def catalog_for_role(role: Optional[str]) -> Optional[dict[str, Any]]:
    if not role:
        return None
    return CHECKLISTS.get(role)


def _normalize_completed(raw: Any, allowed: Iterable[str]) -> list[str]:
    allowed_set = set(allowed)
    if not isinstance(raw, list):
        return []
    seen: list[str] = []
    for item in raw:
        if isinstance(item, str) and item in allowed_set and item not in seen:
            seen.append(item)
    return seen


def _row(db: Session, company_id: int, user_id: int, *, locked: bool = False) -> Optional[FirstDayChecklist]:
    query = tenant_query(db, FirstDayChecklist, company_id).filter(FirstDayChecklist.user_id == user_id)
    if locked:
        query = query.with_for_update()
    return query.one_or_none()


class FirstDayChecklistService:
    def __init__(self, db: Session, user: User, company_id: int):
        self.db = db
        self.user = user
        self.company_id = company_id

    def _role_value(self) -> Optional[str]:
        role = self.user.role
        return role.value if isinstance(role, UserRole) else (str(role) if role else None)

    def can_edit(self) -> bool:
        elevated = self.user.is_superuser or self.user.role == UserRole.PLATFORM_ADMIN
        company_active = self.db.query(Company.is_active).filter(Company.id == self.company_id).scalar()
        kiosk_person = getattr(self.user, '_token_scope', None) == KIOSK_TOKEN_SCOPE
        return bool(
            company_active
            and self.user.is_active
            and (self.user.company_id == self.company_id or elevated)
            and not is_api_token_credential(self.user)
            and (is_interactive_person(self.user) or kiosk_person)
            and not getattr(self.user, '_read_only_company_context', False)
        )

    def response(self, row: Optional[FirstDayChecklist] = None) -> FirstDayChecklistResponse:
        catalog = catalog_for_role(self._role_value())
        if catalog is None:
            return FirstDayChecklistResponse(
                available=False,
                company_id=self.company_id,
                version=row.version if row is not None else 0,
                role=self._role_value(),
                can_edit=False,
            )
        allowed = [item['id'] for item in catalog['items']]
        completed = _normalize_completed(row.completed_item_ids if row is not None else [], allowed)
        completed_set = set(completed)
        return FirstDayChecklistResponse(
            available=True,
            company_id=self.company_id,
            version=row.version if row is not None else 0,
            role=self._role_value(),
            title=catalog['title'],
            items=[
                FirstDayChecklistItem(
                    id=item['id'],
                    label=item['label'],
                    href=item['href'],
                    completed=item['id'] in completed_set,
                )
                for item in catalog['items']
            ],
            dismissed=bool(row.dismissed) if row is not None else False,
            updated_at=row.updated_at if row is not None else None,
            can_edit=self.can_edit(),
        )

    def get(self) -> FirstDayChecklistResponse:
        return self.response(_row(self.db, self.company_id, self.user.id))

    def save(self, command: FirstDayChecklistSave, audit: AuditService) -> FirstDayChecklistResponse:
        if command.expected_company_id != self.company_id:
            raise HTTPException(409, COMPANY_CHANGED_DETAIL)
        if not self.can_edit():
            raise HTTPException(403, NOT_EDITABLE_DETAIL)
        catalog = catalog_for_role(self._role_value())
        if catalog is None:
            raise HTTPException(404, 'No first-day checklist for this role.')
        allowed = [item['id'] for item in catalog['items']]
        unknown = [item_id for item_id in command.completed_item_ids if item_id not in allowed]
        if unknown:
            raise HTTPException(422, UNKNOWN_ITEM_DETAIL)
        completed = _normalize_completed(command.completed_item_ids, allowed)
        acquire_generator_lock(self.db, f'first_day_checklist:{self.user.id}', self.company_id)
        row = _row(self.db, self.company_id, self.user.id, locked=True)
        current_version = row.version if row is not None else 0
        if command.expected_version != current_version:
            raise HTTPException(409, STALE_VERSION_DETAIL)
        previous = {
            'completed_item_ids': list(row.completed_item_ids or []) if row is not None else [],
            'dismissed': bool(row.dismissed) if row is not None else False,
        }
        payload = {'completed_item_ids': completed, 'dismissed': bool(command.dismissed)}
        if row is not None and previous == payload:
            return self.response(row)
        now = datetime.now(timezone.utc)
        if row is None:
            row = FirstDayChecklist(
                company_id=self.company_id,
                user_id=self.user.id,
                version=1,
                completed_item_ids=completed,
                dismissed=bool(command.dismissed),
                created_at=now,
                updated_at=now,
            )
            self.db.add(row)
            self.db.flush()
            action = 'CREATE'
        else:
            count = (
                tenant_query(self.db, FirstDayChecklist, self.company_id)
                .filter(
                    FirstDayChecklist.id == row.id,
                    FirstDayChecklist.user_id == self.user.id,
                    FirstDayChecklist.version == command.expected_version,
                )
                .update(
                    {
                        'version': current_version + 1,
                        'completed_item_ids': completed,
                        'dismissed': bool(command.dismissed),
                        'updated_at': now,
                    },
                    synchronize_session=False,
                )
            )
            if count != 1:
                raise HTTPException(409, STALE_VERSION_DETAIL)
            action = 'UPDATE'
            self.db.refresh(row)
        audit.log_required(
            action,
            AUDIT_RESOURCE_TYPE,
            resource_id=row.id,
            resource_identifier=f'Employee {self.user.id} first-day checklist',
            old_values={'version': current_version, **previous} if action == 'UPDATE' else None,
            new_values={'version': row.version, **payload},
            extra_data={'source': AUDIT_RESOURCE_TYPE, 'role': self._role_value()},
        )
        self.db.flush()
        return self.response(row)
