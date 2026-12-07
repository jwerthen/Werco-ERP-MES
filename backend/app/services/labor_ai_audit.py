"""The audit writer for Labor AI's own (system) writes.

Every row Labor AI writes goes through :class:`LaborAiAudit`: ``user_id`` NULL (there is no
person -- precedents ``jobs/oee_jobs.py``, ``hank_watch_service``), an explicit
``company_id``, and ``extra_data`` always carrying ``actor: "labor_ai"``,
``labor_ai_version``, ``trigger``, ``triggered_by_user_id`` and ``decision_id`` (when a
ledger row exists). It is an :class:`AuditService`, so the hash chain, the chain lock and
the required / best-effort contracts are exactly the shared ones; ``log_required`` and
every ``log_*`` helper funnel through the overridden :meth:`LaborAiAudit.log`.

Labor AI is a separate, narrowly scoped path (owner ruling 2026-12-05): it shares no code
with the AI recommendation applier and never constructs one.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.labor_ai import LEARNER_VERSION
from app.services.audit_service import AuditService

LABOR_AI_ACTOR = "labor_ai"


class LaborAiAudit(AuditService):
    """``AuditService`` for the Labor AI system actor (no user; explicit company; folded provenance)."""

    def __init__(
        self,
        db: Session,
        company_id: int,
        *,
        trigger: str,
        triggered_by: Optional[int] = None,
        decision_id: Optional[int] = None,
        labor_ai_version: str = LEARNER_VERSION,
    ):
        super().__init__(db, user=None, request=None, company_id=company_id)
        self.trigger = trigger
        self.triggered_by = triggered_by
        self.decision_id = decision_id
        self.labor_ai_version = labor_ai_version

    def with_decision(self, decision_id: Optional[int]) -> "LaborAiAudit":
        """Set the ledger row the next audit rows belong to (returns self)."""
        self.decision_id = decision_id
        return self

    def provenance(self) -> Dict[str, Any]:
        folded: Dict[str, Any] = {
            "actor": LABOR_AI_ACTOR,
            "labor_ai_version": self.labor_ai_version,
            "trigger": self.trigger,
            "triggered_by_user_id": self.triggered_by,
        }
        if self.decision_id is not None:
            folded["decision_id"] = self.decision_id
        return folded

    def log(
        self,
        action: str,
        resource_type: str,
        resource_id: Optional[int] = None,
        resource_identifier: Optional[str] = None,
        description: Optional[str] = None,
        old_values: Optional[Dict] = None,
        new_values: Optional[Dict] = None,
        success: bool = True,
        error_message: Optional[str] = None,
        extra_data: Optional[Dict] = None,
        company_id: Optional[int] = None,
    ) -> AuditLog:
        # The provenance keys always win: a caller's extra_data can never re-label the actor.
        folded = {**(extra_data or {}), **self.provenance()}
        return super().log(
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            resource_identifier=resource_identifier,
            description=description,
            old_values=old_values,
            new_values=new_values,
            success=success,
            error_message=error_message,
            extra_data=folded,
            company_id=company_id if company_id is not None else self.company_id,
        )
