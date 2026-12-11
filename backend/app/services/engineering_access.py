"""Who may do engineering work: the per-user Engineering grant (migration 140).

Admin grants "Engineering" to a user on top of the user's role (``PUT
/users/{user_id}/engineering-authorization``). The grant only ever ADDS: it widens a fixed
list of engineering write gates (part revision, the ECO writes, document upload / new document
revision, and attaching a document to a work order -- ``POST /documents/{id}/attach-work-order``
and Hank's ``attach_document``, the same verb through two doors, owner decision 2026-12-10) and
nothing else. In particular it does NOT widen document visibility --
``document_access.RESTRICTED_DOCUMENT_ROLES`` stays role-based, so a granted Operator can upload a
document but still cannot open a ``restricted`` one.

The rule exists once, here:

* :func:`has_engineering_grant` -- the grant itself, read from the user row at check time
  (never copied into a JWT or an API token);
* :func:`passes_by_role` -- the role path alone, exactly ``require_role``'s three pass
  conditions (superuser, Platform Admin, a listed role). ``app.api.deps.require_role_or_engineering``
  runs it first, then the grant. A route body uses it to tell a caller who passed ONLY by the
  grant (:func:`passes_only_by_grant`), for the few limits the grant carries that the role path
  does not:

  - an ECO's own requester, passing only by the grant, may not approve it, nor be named its
    approver (independent review, AS9100D 8.3.6 / 8.5.6); a grant-only caller may reject an ECO
    only while holding a pending approval on it;
  - a fresh document upload by a grant-only caller may not link a vendor (supplier-record linking
    stays with the document-control roles; a new revision keeps its predecessor's links). Linking a
    work order is allowed (owner decision 2026-12-10).

* :func:`can_engineer` -- the role path for :data:`ENGINEERING_ROLES` OR the grant: the in-body
  form of the ECO / part-revision gate, for a handler that must decide inside its body (its
  production caller is ``part_change_service._require_engineering``: ``POST /part-change-log``
  gates by ``kind``, so the route cannot carry the dependency). It is NOT a broader gate and must
  not be used for a door the grant does not widen.
"""

from __future__ import annotations

from typing import Any, Iterable, Optional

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


def passes_by_role(user: Optional[Any], allowed_roles: Iterable[UserRole]) -> bool:
    """True when ``user`` passes ``require_role(allowed_roles)``: superuser, Platform Admin, or a listed role."""
    if user is None:
        return False
    if getattr(user, "is_superuser", False) is True:
        return True
    role = _role(user)
    return role == UserRole.PLATFORM_ADMIN or (role is not None and role in set(allowed_roles))


def passes_only_by_grant(user: Optional[Any], allowed_roles: Iterable[UserRole]) -> bool:
    """True when ``user`` clears ``require_role_or_engineering(allowed_roles)`` by the grant and not by role."""
    return not passes_by_role(user, allowed_roles) and has_engineering_grant(user)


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
    return passes_by_role(user, ENGINEERING_ROLES) or has_engineering_grant(user)
