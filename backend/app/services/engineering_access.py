"""Who may do engineering work: the per-user Engineering grant (migration 140).

Admin grants "Engineering" to a user on top of the user's role (``PUT
/users/{user_id}/engineering-authorization``). The grant only ever ADDS: it widens a fixed
list of engineering write gates (part revision, the ECO writes, document upload / new document
revision, Hank's ``attach_document``) and nothing else. In particular it does NOT widen
document visibility -- ``document_access.RESTRICTED_DOCUMENT_ROLES`` stays role-based, so a
granted Operator can upload a document but still cannot open a ``restricted`` one.

The rule exists once, here:

* :func:`has_engineering_grant` -- the grant itself, read from the user row at check time
  (never copied into a JWT or an API token);
* :func:`can_engineer` -- the role path (Admin / Manager / superuser / Platform Admin) OR the
  grant. ``app.api.deps.require_role_or_engineering`` is the dependency form for a route that
  also admits other roles; :func:`can_engineer` is the in-body form for a door with no route
  dependency of its own (Hank's ``attach_document``), so the two doors agree.
"""

from __future__ import annotations

from typing import Any, Optional

from app.core.credentials import is_interactive_person
from app.models.user import UserRole

# Roles that do engineering work without the grant. A superuser and a Platform Admin pass too,
# as they pass every ``require_role`` gate.
ENGINEERING_ROLES = frozenset({UserRole.ADMIN, UserRole.MANAGER})


def _role(user: Any) -> Optional[UserRole]:
    role = getattr(user, "role", None)
    if role is None or isinstance(role, UserRole):
        return role
    try:
        return UserRole(getattr(role, "value", role))
    except ValueError:
        return None


def has_engineering_grant(user: Optional[Any]) -> bool:
    """True only when ``user`` holds the Engineering grant and may exercise it on this request.

    All four must hold (fail closed on anything missing):

    * ``user.engineering_authorized`` is exactly ``True``;
    * ``user.is_active`` is exactly ``True``;
    * a person signed in to the app in their own session (:func:`is_interactive_person`) --
      never an API token of any scope, never a kiosk / badge token;
    * the request's active company is the user's own company. The grant is made by a
      company's Admin for that company, so a platform account switched into another tenant
      carries no grant there (the same rule as ``document_access.is_export_authorized``).
    """
    if user is None:
        return False
    if getattr(user, "engineering_authorized", False) is not True:
        return False
    if getattr(user, "is_active", False) is not True:
        return False
    if not is_interactive_person(user):
        return False
    home = getattr(user, "company_id", None)
    active = getattr(user, "_active_company_id", None)
    return home is not None and home == active


def can_engineer(user: Optional[Any]) -> bool:
    """True when ``user`` may do engineering work: Admin / Manager / superuser / Platform Admin, or the grant."""
    if user is None:
        return False
    if getattr(user, "is_superuser", False) is True:
        return True
    role = _role(user)
    if role == UserRole.PLATFORM_ADMIN or role in ENGINEERING_ROLES:
        return True
    return has_engineering_grant(user)
