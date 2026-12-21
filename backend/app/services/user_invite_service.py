"""Mint, look up and accept one-time hire invite links.

The raw token is returned once to the Admin. Only its SHA-256 hash is stored.
A lookup that misses, expires, or was already accepted answers the same 404 so
the public routes are not an oracle on which tokens ever existed.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import get_password_hash
from app.models.user import User
from app.models.user_invite import UserInvite
from app.services.user_identity import is_synthetic_email

INVITE_TTL = timedelta(days=7)
INVITE_INVALID_DETAIL = "This invite link is invalid or has expired"
INVITE_EMAIL_REQUIRED_DETAIL = "An invite needs a real email address the new person can use"
INVITE_PASSWORD_CONFLICT_DETAIL = "An invite cannot also carry a password; the new person sets their own"


def hash_invite_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def invite_frontend_path(token: str) -> str:
    return f"/invite/{token}"


def invite_url_for_token(token: str) -> str:
    path = invite_frontend_path(token)
    base = (settings.FRONTEND_BASE_URL or "").rstrip("/")
    return f"{base}{path}" if base else path


def mint_invite_token() -> str:
    return secrets.token_urlsafe(32)


def require_invite_email(email: Optional[str]) -> str:
    if not email or is_synthetic_email(email):
        raise HTTPException(status_code=400, detail=INVITE_EMAIL_REQUIRED_DETAIL)
    return email


def issue_invite(
    db: Session,
    *,
    user: User,
    created_by: Optional[int],
    now: Optional[datetime] = None,
) -> Tuple[UserInvite, str]:
    """Stage a new invite for ``user`` and expire any still-open ones.

    Caller owns the transaction, audit row and commit. Returns the row and the
    raw token (never stored).
    """
    require_invite_email(user.email)
    now = now or datetime.utcnow()
    open_invites = (
        db.query(UserInvite)
        .filter(
            UserInvite.company_id == user.company_id,
            UserInvite.user_id == user.id,
            UserInvite.accepted_at.is_(None),
        )
        .all()
    )
    for invite in open_invites:
        invite.expires_at = now
    token = mint_invite_token()
    row = UserInvite(
        company_id=user.company_id,
        user_id=user.id,
        token_hash=hash_invite_token(token),
        expires_at=now + INVITE_TTL,
        created_by=created_by,
        created_at=now,
    )
    db.add(row)
    db.flush()
    user.must_change_password = True
    return row, token


def lookup_open_invite(db: Session, token: str, *, now: Optional[datetime] = None) -> UserInvite:
    now = now or datetime.utcnow()
    if not token or len(token) > 128:
        raise HTTPException(status_code=404, detail=INVITE_INVALID_DETAIL)
    invite = db.query(UserInvite).filter(UserInvite.token_hash == hash_invite_token(token)).first()
    if invite is None or invite.accepted_at is not None or invite.expires_at <= now:
        raise HTTPException(status_code=404, detail=INVITE_INVALID_DETAIL)
    user = db.query(User).filter(User.id == invite.user_id, User.company_id == invite.company_id).first()
    if user is None or not user.is_active:
        raise HTTPException(status_code=404, detail=INVITE_INVALID_DETAIL)
    invite._user = user  # request-local; not a mapped column
    return invite


def expire_open_invites(
    db: Session,
    *,
    company_id: Optional[int],
    user_id: int,
    now: Optional[datetime] = None,
) -> None:
    """Expire every unused invite for this person.

    A password change, admin reset, or invite accept must not leave a leftover
    link that can still set the password. ``expires_at = now`` is the same
    close ``issue_invite`` uses when it replaces an open invite.
    """
    if company_id is None:
        return
    now = now or datetime.utcnow()
    db.execute(
        update(UserInvite)
        .where(
            UserInvite.company_id == company_id,
            UserInvite.user_id == user_id,
            UserInvite.accepted_at.is_(None),
            UserInvite.expires_at > now,
        )
        .values(expires_at=now)
        .execution_options(synchronize_session=False)
    )


def accept_invite(db: Session, invite: UserInvite, password: str, *, now: Optional[datetime] = None) -> User:
    now = now or datetime.utcnow()
    user = getattr(invite, "_user", None) or db.query(User).filter(User.id == invite.user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail=INVITE_INVALID_DETAIL)
    # Consume first, and only if this row is still open. Two concurrent accepts
    # can both pass lookup_open_invite; only one UPDATE matches.
    consumed = db.execute(
        update(UserInvite)
        .where(
            UserInvite.id == invite.id,
            UserInvite.company_id == invite.company_id,
            UserInvite.accepted_at.is_(None),
            UserInvite.expires_at > now,
        )
        .values(accepted_at=now)
        .execution_options(synchronize_session=False)
    )
    if consumed.rowcount != 1:
        raise HTTPException(status_code=404, detail=INVITE_INVALID_DETAIL)
    invite.accepted_at = now
    user.hashed_password = get_password_hash(password)
    user.password_changed_at = now
    user.must_change_password = False
    expire_open_invites(db, company_id=user.company_id, user_id=user.id, now=now)
    db.flush()
    return user
