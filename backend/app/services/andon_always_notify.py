"""Always-notify recipients for Andon raises and SLA escalations.

Jon Werthen Jr. is identified the same way Werco's other shipped email defaults
are: an active-user lookup by ``jmw@wercomfg.com``, never a numeric user id.
Administrators can replace the list in Admin Settings. An empty saved list
turns the extra ping off; restoring the default re-resolves the shipped email.
"""

from __future__ import annotations

import json
import logging
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.company import Company
from app.models.quote_config import QuoteSettings
from app.models.user import User
from app.services.notification_email_recipients import deliverable

logger = logging.getLogger(__name__)

SETTING_KEY = "andon.always_notify"
# Same identity the notification-email-recipients runbook uses for Jon Werthen Jr.
WERCO_ANDON_ALWAYS_NOTIFY_EMAILS = ("jmw@wercomfg.com",)
ANDON_NOTIFY_EVENT_KEYS = frozenset({"wo.blocker_created", "wo.blocker_escalated"})


def default_emails(db: Session, company_id: int) -> tuple[str, ...]:
    company = db.query(Company).filter(Company.id == company_id).first()
    if company and company.slug == "werco":
        return WERCO_ANDON_ALWAYS_NOTIFY_EMAILS
    return ()


def _saved_ids(setting: QuoteSettings) -> list[int]:
    try:
        value = json.loads(setting.setting_value)
        if isinstance(value, list) and all(type(item) is int and item > 0 for item in value):
            return sorted(set(value))
    except (TypeError, ValueError):
        pass
    logger.error(
        "Invalid Andon always-notify setting for company %s; extra Andon pings disabled",
        setting.company_id,
    )
    return []


def _users_by_email(db: Session, company_id: int, emails: tuple[str, ...]) -> list[User]:
    if not emails:
        return []
    lowered = tuple(email.strip().lower() for email in emails)
    return (
        db.query(User)
        .filter(
            User.company_id == company_id,
            User.is_active.is_(True),
            func.lower(func.trim(User.email)).in_(lowered),
        )
        .all()
    )


def always_notify_users(db: Session, company_id: int) -> list[User]:
    """Active company users who must be pinged on every Andon raise and SLA escalation."""
    setting = (
        db.query(QuoteSettings)
        .filter(QuoteSettings.company_id == company_id, QuoteSettings.setting_key == SETTING_KEY)
        .first()
    )
    if setting is not None:
        ids = _saved_ids(setting)
        if not ids:
            return []
        return db.query(User).filter(User.company_id == company_id, User.is_active.is_(True), User.id.in_(ids)).all()
    return _users_by_email(db, company_id, default_emails(db, company_id))


def always_notify_user_ids(db: Session, company_id: int) -> set[int]:
    return {user.id for user in always_notify_users(db, company_id)}


def event_needs_always_notify(event_key: str, payload: Optional[dict]) -> bool:
    if event_key not in ANDON_NOTIFY_EVENT_KEYS:
        return False
    return bool((payload or {}).get("andon"))


def settings_payload(db: Session, company_id: int) -> dict:
    setting = (
        db.query(QuoteSettings)
        .filter(QuoteSettings.company_id == company_id, QuoteSettings.setting_key == SETTING_KEY)
        .first()
    )
    emails = default_emails(db, company_id)
    matched = _users_by_email(db, company_id, emails)
    matched_emails = {(user.email or "").strip().lower() for user in matched}
    if setting is not None:
        ids = _saved_ids(setting)
        is_custom = True
        missing = []
    else:
        ids = sorted(user.id for user in matched)
        is_custom = False
        missing = [email for email in emails if email not in matched_emails]
    return {
        "user_ids": ids,
        "is_custom": is_custom,
        "missing_default_emails": missing,
        "default_emails": list(emails),
    }


def save_always_notify(db: Session, company_id: int, user_ids: Optional[list[int]]) -> dict:
    """``user_ids is None`` restores the shipped default. ``[]`` disables the extra ping."""
    setting = (
        db.query(QuoteSettings)
        .filter(QuoteSettings.company_id == company_id, QuoteSettings.setting_key == SETTING_KEY)
        .first()
    )
    if user_ids is None:
        if setting is not None:
            db.delete(setting)
    else:
        ids = sorted(set(user_ids))
        if ids:
            users = (
                db.query(User).filter(User.company_id == company_id, User.id.in_(ids), User.is_active.is_(True)).all()
            )
            if {user.id for user in users if deliverable(user)} != set(ids):
                raise ValueError("Select active users in this company with deliverable email addresses.")
        if setting is not None:
            setting.setting_value = json.dumps(ids)
        else:
            db.add(
                QuoteSettings(
                    company_id=company_id,
                    setting_key=SETTING_KEY,
                    setting_value=json.dumps(ids),
                    setting_type="json",
                    description="Andon always-notify recipients",
                )
            )
    db.flush()
    return settings_payload(db, company_id)
