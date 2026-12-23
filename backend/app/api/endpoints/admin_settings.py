import json
import secrets
from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.api.deps import get_audit_service, get_current_company_id, require_role
from app.db.database import get_db
from app.models.company import Company
from app.models.laser_thickness_route import LaserThicknessRoute
from app.models.quote_config import (
    QuoteSettings,
    SettingsAuditLog,
)
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.schemas.admin_settings import (
    AuditLogWithUser,
    EmailRecipientsResponse,
    EmailRecipientsUpdate,
    WorkCenterRateResponse,
    WorkCenterRateUpdate,
    WorkCenterTypesResponse,
    WorkCenterTypesUpdate,
)
from app.schemas.master_data_guardrails import (
    LaserThicknessRouteCreate,
    LaserThicknessRouteResponse,
    LaserThicknessRouteUpdate,
)
from app.services.andon_always_notify import save_always_notify
from app.services.andon_always_notify import settings_payload as andon_always_notify_payload
from app.services.audit_service import AuditService
from app.services.laser_thickness_routing import ranges_overlap
from app.services.notification_email_recipients import (
    EMAIL_EVENTS,
    deliverable,
    email_recipient_ids,
    email_settings_response,
    setting_key,
)
from app.services.user_provisioning import atomic_security_write
from app.services.work_center_type_service import (
    get_in_use_work_center_types,
    get_work_center_types,
    set_work_center_types,
)

router = APIRouter()

# Admin-only dependency
admin_only = require_role([UserRole.ADMIN])


def log_change(
    db: Session,
    entity_type: str,
    entity_id: int,
    entity_name: str,
    action: str,
    current_user: User,
    field_changed: str = None,
    old_value: any = None,
    new_value: any = None,
    ip_address: str = None,
):
    """Record a settings change in the Admin page's settings HISTORY (``SettingsAuditLog``).

    **This is a display table, not the audit record.** ``settings_audit_log`` is a plain
    mutable tenant table outside the tamper-evident chain, kept because the Admin -> Settings
    history tab reads it (``GET /admin/settings/audit-log``). Every caller ALSO writes the
    authoritative row through ``AuditService`` in the same transaction (invariant 2) -- the
    role-permission verbs via ``log_required``, so a failed audit rolls the RBAC change back.
    Never call this on its own for a new settings write.

    SettingsAuditLog has a NOT NULL company_id (TenantMixin). The row is tagged
    with the *active* company — the one resolved by get_current_company_id, i.e.
    the company a platform admin has switched into (``current_user._active_company_id``)
    — falling back to the user's home company on non-request paths. This mirrors
    ``AuditService._resolve_company_id`` so settings audits attribute to the same
    tenant as every other write; using ``current_user.company_id`` here would
    mis-attribute a platform admin's cross-company change to their home company.
    """
    active_company_id = getattr(current_user, "_active_company_id", None)
    company_id = active_company_id if active_company_id is not None else current_user.company_id
    audit = SettingsAuditLog(
        entity_type=entity_type,
        entity_id=entity_id,
        entity_name=entity_name,
        action=action,
        field_changed=field_changed,
        old_value=json.dumps(old_value) if old_value is not None else None,
        new_value=json.dumps(new_value) if new_value is not None else None,
        changed_by=current_user.id,
        ip_address=ip_address,
        company_id=company_id,
    )
    db.add(audit)


def get_client_ip(request: Request) -> str:
    """Get client IP from request"""
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


# ============ EMAIL RECIPIENTS ============


@router.get("/email-recipients", response_model=EmailRecipientsResponse)
def get_email_recipients(
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
):
    payload = email_settings_response(db, company_id)
    payload["andon_always_notify"] = andon_always_notify_payload(db, company_id)
    return payload


@router.put("/email-recipients/{event_key}", response_model=EmailRecipientsResponse)
def update_email_recipients(
    event_key: str,
    data: EmailRecipientsUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Set (or, with ``user_ids: null``, restore the default for) one email event's audience.

    Audited on the tamper-evident chain (``notification_email_recipients`` UPDATE row) as
    well as in the settings history the Admin page reads. Both sides of the chain row are the
    EFFECTIVE audience (``email_recipient_ids``, read before and after the write) plus
    ``uses_default``, so the two sides mean the same thing; a save that changes neither -- e.g.
    restoring the default when no override is saved -- writes no row to either record.
    """
    if event_key not in EMAIL_EVENTS:
        raise HTTPException(status_code=400, detail="This email type does not have configurable recipients.")
    ids = sorted(set(data.user_ids)) if data.user_ids is not None else None
    if ids:
        users = db.query(User).filter(User.company_id == company_id, User.id.in_(ids), User.is_active.is_(True)).all()
        if {user.id for user in users if deliverable(user)} != set(ids):
            raise HTTPException(
                status_code=400, detail="Select active users in this company with deliverable email addresses."
            )

    # Serialize first saves as well as updates for this company.
    db.query(Company).filter(Company.id == company_id).with_for_update().one()
    key = setting_key(event_key)
    setting = (
        db.query(QuoteSettings).filter(QuoteSettings.company_id == company_id, QuoteSettings.setting_key == key).first()
    )
    previous_ids = email_recipient_ids(db, company_id, event_key)
    old_value = sorted(previous_ids) if previous_ids is not None else None
    # No saved row = the shipped default audience (``old_value`` is then that default's resolved
    # ids, or None for an event with no default addresses, i.e. the automatic audience) -- not
    # an explicit selection.
    old_uses_default = setting is None
    if ids is None:
        if setting is not None:
            db.delete(setting)
    elif setting is not None:
        setting.setting_value = json.dumps(ids)
    else:
        db.add(
            QuoteSettings(
                company_id=company_id,
                setting_key=key,
                setting_value=json.dumps(ids),
                setting_type="json",
                description=f"Email recipients: {EMAIL_EVENTS[event_key].label}",
            )
        )
    db.flush()
    # Re-resolve AFTER the write, so the new side is the effective audience too -- the request's
    # ``None`` means "restore the default", not "nobody", and must not be recorded as the latter.
    current_ids = email_recipient_ids(db, company_id, event_key)
    new_value = sorted(current_ids) if current_ids is not None else None
    new_uses_default = ids is None
    if (old_value, old_uses_default) != (new_value, new_uses_default):
        log_change(
            db,
            "email_recipients",
            None,
            EMAIL_EVENTS[event_key].label,
            "update",
            current_user,
            "user_ids",
            old_value,
            ids,
            get_client_ip(request),
        )
        # ``uses_default`` disambiguates the ids: a default audience is not an explicit
        # selection, even when it resolves to the same users.
        audit.log_update(
            "notification_email_recipients",
            None,
            event_key,
            old_values={"user_ids": old_value, "uses_default": old_uses_default},
            new_values={"user_ids": new_value, "uses_default": new_uses_default},
            description=f"Updated email recipients: {EMAIL_EVENTS[event_key].label}",
            extra_data={"event_key": event_key},
        )
    db.commit()
    payload = email_settings_response(db, company_id)
    payload["andon_always_notify"] = andon_always_notify_payload(db, company_id)
    return payload


@router.put("/andon-always-notify", response_model=EmailRecipientsResponse)
def update_andon_always_notify(
    data: EmailRecipientsUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Replace the Andon always-notify list. ``user_ids: null`` restores the shipped default."""
    previous = andon_always_notify_payload(db, company_id)
    db.query(Company).filter(Company.id == company_id).with_for_update().one()
    try:
        current = save_always_notify(db, company_id, data.user_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if (previous["user_ids"], previous["is_custom"]) != (current["user_ids"], current["is_custom"]):
        log_change(
            db,
            "andon_always_notify",
            None,
            "Andon always notify",
            "update",
            current_user,
            "user_ids",
            previous["user_ids"],
            current["user_ids"],
            get_client_ip(request),
        )
        audit.log_update(
            "andon_always_notify",
            None,
            "andon.always_notify",
            old_values={"user_ids": previous["user_ids"], "uses_default": not previous["is_custom"]},
            new_values={"user_ids": current["user_ids"], "uses_default": not current["is_custom"]},
            description="Updated Andon always-notify recipients",
        )
    db.commit()
    payload = email_settings_response(db, company_id)
    payload["andon_always_notify"] = andon_always_notify_payload(db, company_id)
    return payload


# ============ WORK CENTER RATES ============


@router.get("/work-center-rates", response_model=List[WorkCenterRateResponse])
def list_work_center_rates(
    include_inactive: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
):
    """List all work centers with their rates"""
    query = db.query(WorkCenter).filter(WorkCenter.company_id == company_id)
    if not include_inactive:
        query = query.filter(WorkCenter.is_active == True)
    return query.order_by(WorkCenter.name).all()


@router.put("/work-center-rates/{work_center_id}", response_model=WorkCenterRateResponse)
def update_work_center_rate(
    work_center_id: int,
    data: WorkCenterRateUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Update a work center's hourly (labor costing) rate.

    Audited on the tamper-evident chain as a ``work_center`` UPDATE -- the same resource type
    ``PUT /work-centers/{id}`` writes, so a rate's full history reads from one place.
    """
    wc = db.query(WorkCenter).filter(WorkCenter.id == work_center_id, WorkCenter.company_id == company_id).first()
    if not wc:
        raise HTTPException(status_code=404, detail="Work center not found")

    old_rate = wc.hourly_rate
    wc.hourly_rate = data.hourly_rate

    log_change(
        db,
        "work_center_rate",
        wc.id,
        wc.name,
        "update",
        current_user,
        "hourly_rate",
        old_rate,
        data.hourly_rate,
        get_client_ip(request),
    )
    audit.log_update(
        "work_center",
        wc.id,
        wc.code,
        old_values={"hourly_rate": old_rate},
        new_values={"hourly_rate": data.hourly_rate},
        description=f"Updated labor rate for work center {wc.code}",
        extra_data={"source": "admin_settings"},
    )

    db.commit()
    db.refresh(wc)
    return wc


# ============ WORK CENTER TYPES ============


@router.get("/work-center-types", response_model=WorkCenterTypesResponse)
def list_work_center_types_admin(
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
):
    """List allowed work center types"""
    # Include in-use types so the admin UI always shows the real types
    # currently referenced by work_centers, even if the saved JSON is stale
    # or got corrupted by a prior bad write. Without this, the UI can omit
    # in-use types, and every save then 400s on the "Cannot remove types in
    # use" guard in the PUT below.
    types = get_work_center_types(db, include_in_use=True, company_id=company_id)
    in_use = get_in_use_work_center_types(db, company_id=company_id)
    return {"types": types, "in_use": in_use}


@router.put("/work-center-types", response_model=WorkCenterTypesResponse)
def update_work_center_types_admin(
    data: WorkCenterTypesUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Update allowed work center types (audited on the chain and in the settings history)."""
    old_types = get_work_center_types(db, include_in_use=False, company_id=company_id)
    in_use = get_in_use_work_center_types(db, company_id=company_id)
    missing_in_use = [t for t in in_use if t not in (data.types or [])]
    if missing_in_use:
        raise HTTPException(status_code=400, detail=f"Cannot remove types in use: {', '.join(missing_in_use)}")
    types = set_work_center_types(db, data.types, company_id=company_id)
    log_change(
        db,
        "work_center_types",
        0,
        "work_center_types",
        "update",
        current_user,
        "types",
        old_types,
        types,
        get_client_ip(request),
    )
    audit.log_update(
        "work_center_types",
        None,
        "work_center_types",
        old_values={"types": old_types},
        new_values={"types": types},
        description="Updated allowed work center types",
    )
    db.commit()
    return {"types": types, "in_use": in_use}


# ============ AUDIT LOG ============


@router.get("/audit-log", response_model=List[AuditLogWithUser])
def get_audit_log(
    entity_type: Optional[str] = None,
    days: int = Query(30, ge=1, le=365),
    limit: int = Query(100, ge=1, le=5000),
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
):
    """Get audit log entries (up to 1 year history)"""
    cutoff_date = datetime.utcnow() - timedelta(days=min(days, 365))

    query = db.query(SettingsAuditLog, User.first_name, User.last_name).outerjoin(
        User, SettingsAuditLog.changed_by == User.id
    )

    query = query.filter(SettingsAuditLog.changed_at >= cutoff_date)

    if hasattr(SettingsAuditLog, 'company_id'):
        query = query.filter(SettingsAuditLog.company_id == company_id)

    if entity_type:
        query = query.filter(SettingsAuditLog.entity_type == entity_type)

    results = query.order_by(SettingsAuditLog.changed_at.desc()).limit(limit).all()

    response = []
    for audit, first_name, last_name in results:
        item = AuditLogWithUser(
            id=audit.id,
            entity_type=audit.entity_type,
            entity_id=audit.entity_id,
            entity_name=audit.entity_name,
            action=audit.action,
            field_changed=audit.field_changed,
            old_value=audit.old_value,
            new_value=audit.new_value,
            changed_by=audit.changed_by,
            changed_at=audit.changed_at,
            user_name=f"{first_name} {last_name}" if first_name else None,
        )
        response.append(item)

    return response


# ============ SEED DEFAULT DATA ============


def _generate_bootstrap_password() -> str:
    """Generate a strong, policy-compliant one-time bootstrap password.

    Unique per call — never a hardcoded/well-known value. Mirrors the operator
    auto-password convention in the users router.

    Validated rather than assumed compliant: the strength policy is length plus a
    substring blocklist (see ``validate_password_strength``), and a random token can
    incidentally contain a blocklisted substring. That is rare, but it is a real
    source of nondeterminism, so regenerate until the value actually passes instead
    of trusting the shape of the f-string.
    """
    from app.schemas.user import validate_password_strength

    for _ in range(10):
        candidate = f"Seed!{secrets.token_urlsafe(18)}1aZ"
        try:
            return validate_password_strength(candidate)
        except ValueError:
            continue
    # Unreachable in practice (each attempt fails with probability ~1e-5).
    raise RuntimeError("Could not generate a policy-compliant bootstrap password")


@router.post("/seed-database")
async def seed_database(db: Session = Depends(get_db), current_user: User = Depends(admin_only)):
    """Seed database with initial data. Requires admin authentication.

    Bootstrap credentials are GENERATED at runtime (never hardcoded) and returned
    exactly once in the response so the calling admin can distribute and rotate
    them. They satisfy the AS9100D/CMMC password-strength policy by construction.
    """

    from app.core.security import get_password_hash

    # Check if already seeded
    if db.query(User).first():
        return {"status": "already_seeded", "message": "Database already has users"}

    # One-time credentials surfaced to the calling admin. Each user gets a distinct
    # generated password; the plaintext exists only in this response, never in source.
    generated_credentials: dict = {}

    # Create admin user
    admin_password = _generate_bootstrap_password()
    admin = User(
        employee_id="EMP001",
        email="admin@werco.com",
        hashed_password=get_password_hash(admin_password),
        first_name="System",
        last_name="Administrator",
        role=UserRole.ADMIN,
        department="IT",
        is_superuser=True,
    )
    db.add(admin)
    generated_credentials["admin@werco.com"] = admin_password

    # Create sample users
    users_data = [
        ("EMP002", "jsmith@werco.com", "John", "Smith", UserRole.MANAGER, "Production"),
        ("EMP003", "mjohnson@werco.com", "Mary", "Johnson", UserRole.SUPERVISOR, "Fabrication"),
        ("EMP004", "bwilliams@werco.com", "Bob", "Williams", UserRole.OPERATOR, "CNC"),
        ("EMP005", "sjones@werco.com", "Sarah", "Jones", UserRole.QUALITY, "Quality"),
    ]

    for emp_id, email, first, last, role, dept in users_data:
        user_password = _generate_bootstrap_password()
        user = User(
            employee_id=emp_id,
            email=email,
            hashed_password=get_password_hash(user_password),
            first_name=first,
            last_name=last,
            role=role,
            department=dept,
        )
        db.add(user)
        generated_credentials[email] = user_password

    db.commit()
    return {
        "status": "success",
        "message": (
            "Database seeded with admin and sample users. Store these one-time "
            "credentials securely and rotate them immediately after first login."
        ),
        "credentials": generated_credentials,
    }


# ============ ROLE PERMISSIONS ============

from app.models.role_permission import ALL_PERMISSIONS, DEFAULT_ROLE_PERMISSIONS, PERMISSION_CATEGORIES, RolePermission


def _log_role_permission_change(
    audit: AuditService,
    *,
    stored_id: int,
    role: str,
    old_permissions: list,
    new_permissions: list,
    was_customized: bool,
    action: str,
    company_id: int,
) -> None:
    """Write the REQUIRED tamper-evident row for an RBAC change (raises ``AuditWriteError``).

    Callers run inside ``atomic_security_write``, which turns that error into a rollback of
    the permission change and a 503 -- an RBAC change with no evidence never commits.
    """
    old_set, new_set = set(old_permissions), set(new_permissions)
    verb = "Reset" if action == "reset" else "Updated"
    audit.log_required(
        action=AuditService.ACTIONS["UPDATE"],
        resource_type="role_permission",
        resource_id=stored_id,
        resource_identifier=role,
        description=f"{verb} permissions for role '{role}'" + (" to the defaults" if action == "reset" else ""),
        old_values={"permissions": sorted(old_set), "is_customized": was_customized},
        new_values={"permissions": sorted(new_set), "is_customized": action != "reset"},
        extra_data={
            "action": action,
            "granted": sorted(new_set - old_set),
            "revoked": sorted(old_set - new_set),
        },
        company_id=company_id,
    )


@router.get("/role-permissions")
def get_all_role_permissions(
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
):
    """
    Get permissions for all roles.
    Returns stored custom permissions or defaults if not customized.
    """
    stored = db.query(RolePermission).filter(RolePermission.company_id == company_id).all()
    stored_map = {rp.role: rp.permissions for rp in stored}

    result = {}
    for role in UserRole:
        if role in stored_map:
            result[role.value] = stored_map[role]
        else:
            result[role.value] = DEFAULT_ROLE_PERMISSIONS.get(role, [])

    return {
        "role_permissions": result,
        "all_permissions": ALL_PERMISSIONS,
        "permission_categories": PERMISSION_CATEGORIES,
        "roles": [{"value": r.value, "label": r.value.title()} for r in UserRole],
    }


@router.get("/role-permissions/{role}")
def get_role_permissions(
    role: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
):
    """Get permissions for a specific role"""
    try:
        user_role = UserRole(role)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid role: {role}")

    stored = (
        db.query(RolePermission)
        .filter(RolePermission.role == user_role, RolePermission.company_id == company_id)
        .first()
    )

    if stored:
        return {"role": role, "permissions": stored.permissions, "is_customized": True}
    else:
        return {"role": role, "permissions": DEFAULT_ROLE_PERMISSIONS.get(user_role, []), "is_customized": False}


@router.put("/role-permissions/{role}")
def update_role_permissions(
    role: str,
    request: Request,
    permissions: list[str],
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Update permissions for a specific role.

    An RBAC change, so its evidence is REQUIRED: the ``role_permission`` UPDATE row goes
    through ``log_required`` inside ``atomic_security_write`` -- if the audit row cannot be
    written, the permission change is rolled back and the caller gets **503**, the same
    posture as account administration.
    """
    try:
        user_role = UserRole(role)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid role: {role}")

    # Validate permissions
    invalid = [p for p in permissions if p not in ALL_PERMISSIONS]
    if invalid:
        raise HTTPException(status_code=400, detail=f"Invalid permissions: {invalid}")

    # Get or create role permission record
    stored = (
        db.query(RolePermission)
        .filter(RolePermission.role == user_role, RolePermission.company_id == company_id)
        .first()
    )

    was_customized = stored is not None
    old_permissions = list(stored.permissions or []) if stored else list(DEFAULT_ROLE_PERMISSIONS.get(user_role, []))

    with atomic_security_write(db):
        if stored:
            stored.permissions = permissions
            stored.updated_by = current_user.id
        else:
            stored = RolePermission(
                role=user_role,
                permissions=permissions,
                updated_by=current_user.id,
                company_id=company_id,
            )
            db.add(stored)
        # Flush first so a newly created override has its real id in both records (the
        # history row used to say entity_id 0 for every first customization).
        db.flush()

        log_change(
            db,
            "role_permission",
            stored.id,
            role,
            "update",
            current_user,
            field_changed="permissions",
            old_value=old_permissions,
            new_value=permissions,
            ip_address=get_client_ip(request),
        )
        _log_role_permission_change(
            audit,
            stored_id=stored.id,
            role=role,
            old_permissions=old_permissions,
            new_permissions=list(permissions),
            was_customized=was_customized,
            action="update",
            company_id=company_id,
        )

    db.refresh(stored)

    return {"role": role, "permissions": stored.permissions, "is_customized": True}


@router.post("/role-permissions/{role}/reset")
def reset_role_permissions(
    role: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Reset a role's permissions to defaults.

    Removes the company's override row (``role_permissions`` is configuration, not a
    ``SoftDeleteMixin`` record -- "no override" IS the default state). The RBAC change is
    evidenced by a REQUIRED ``role_permission`` audit row, atomically, exactly like the
    update verb; resetting a role that has no override changes nothing and writes nothing.
    """
    try:
        user_role = UserRole(role)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid role: {role}")

    stored = (
        db.query(RolePermission)
        .filter(RolePermission.role == user_role, RolePermission.company_id == company_id)
        .first()
    )

    if stored:
        old_permissions = list(stored.permissions or [])
        default_permissions = list(DEFAULT_ROLE_PERMISSIONS.get(user_role, []))
        stored_id = stored.id
        with atomic_security_write(db):
            db.delete(stored)

            log_change(
                db,
                "role_permission",
                stored_id,
                role,
                "reset",
                current_user,
                field_changed="permissions",
                old_value=old_permissions,
                new_value=default_permissions,
                ip_address=get_client_ip(request),
            )
            _log_role_permission_change(
                audit,
                stored_id=stored_id,
                role=role,
                old_permissions=old_permissions,
                new_permissions=default_permissions,
                was_customized=True,
                action="reset",
                company_id=company_id,
            )

    return {"role": role, "permissions": DEFAULT_ROLE_PERMISSIONS.get(user_role, []), "is_customized": False}


def _laser_route_response(route: LaserThicknessRoute) -> LaserThicknessRouteResponse:
    work_center_name = route.work_center.name if route.work_center is not None else None
    return LaserThicknessRouteResponse(
        id=route.id,
        min_thickness_in=route.min_thickness_in,
        max_thickness_in=route.max_thickness_in,
        work_center_id=route.work_center_id,
        work_center_name=work_center_name,
        notes=route.notes,
        is_active=bool(route.is_active),
    )


def _assert_laser_work_center(db: Session, company_id: int, work_center_id: int) -> WorkCenter:
    work_center = (
        db.query(WorkCenter)
        .filter(
            WorkCenter.id == work_center_id, WorkCenter.company_id == company_id, WorkCenter.is_active == True
        )  # noqa: E712
        .first()
    )
    if work_center is None:
        raise HTTPException(status_code=404, detail="Work center not found")
    from app.services.laser_thickness_routing import is_laser_work_center

    if not is_laser_work_center(work_center):
        raise HTTPException(status_code=400, detail="Thickness routing requires a laser work center")
    return work_center


def _assert_no_overlap(
    db: Session,
    company_id: int,
    min_thickness_in: float,
    max_thickness_in: float,
    *,
    exclude_id: Optional[int] = None,
) -> None:
    query = db.query(LaserThicknessRoute).filter(
        LaserThicknessRoute.company_id == company_id,
        LaserThicknessRoute.is_active == True,  # noqa: E712
    )
    if exclude_id is not None:
        query = query.filter(LaserThicknessRoute.id != exclude_id)
    for other in query.all():
        if ranges_overlap(min_thickness_in, max_thickness_in, other.min_thickness_in, other.max_thickness_in):
            raise HTTPException(
                status_code=409,
                detail="This thickness window overlaps an existing laser routing rule",
            )


@router.get("/laser-thickness-routes", response_model=List[LaserThicknessRouteResponse])
def list_laser_thickness_routes(
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
):
    """List this company's laser thickness routing rules."""
    routes = (
        db.query(LaserThicknessRoute)
        .filter(LaserThicknessRoute.company_id == company_id)
        .order_by(LaserThicknessRoute.min_thickness_in.asc(), LaserThicknessRoute.id.asc())
        .all()
    )
    return [_laser_route_response(route) for route in routes]


@router.post("/laser-thickness-routes", response_model=LaserThicknessRouteResponse, status_code=201)
def create_laser_thickness_route(
    payload: LaserThicknessRouteCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Create a laser thickness routing rule. Admin only."""
    _assert_laser_work_center(db, company_id, payload.work_center_id)
    _assert_no_overlap(db, company_id, payload.min_thickness_in, payload.max_thickness_in)
    route = LaserThicknessRoute(
        company_id=company_id,
        min_thickness_in=payload.min_thickness_in,
        max_thickness_in=payload.max_thickness_in,
        work_center_id=payload.work_center_id,
        notes=payload.notes,
        is_active=True,
        created_by=current_user.id,
    )
    db.add(route)
    db.flush()
    audit.log_create(
        "laser_thickness_route",
        route.id,
        f"{route.min_thickness_in}-{route.max_thickness_in} in",
        new_values=route,
    )
    log_change(
        db,
        "laser_thickness_route",
        route.id,
        f"{route.min_thickness_in}-{route.max_thickness_in}",
        "create",
        current_user,
        ip_address=get_client_ip(request),
    )
    db.commit()
    db.refresh(route)
    return _laser_route_response(route)


@router.put("/laser-thickness-routes/{route_id}", response_model=LaserThicknessRouteResponse)
def update_laser_thickness_route(
    route_id: int,
    payload: LaserThicknessRouteUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Update a laser thickness routing rule. Admin only."""
    route = (
        db.query(LaserThicknessRoute)
        .filter(LaserThicknessRoute.id == route_id, LaserThicknessRoute.company_id == company_id)
        .first()
    )
    if route is None:
        raise HTTPException(status_code=404, detail="Laser thickness route not found")
    update_data = payload.model_dump(exclude_unset=True)
    next_min = update_data.get("min_thickness_in", route.min_thickness_in)
    next_max = update_data.get("max_thickness_in", route.max_thickness_in)
    if next_max < next_min:
        raise HTTPException(
            status_code=422, detail="max_thickness_in must be greater than or equal to min_thickness_in"
        )
    if "work_center_id" in update_data and update_data["work_center_id"] is not None:
        _assert_laser_work_center(db, company_id, update_data["work_center_id"])
    next_active = update_data.get("is_active", route.is_active)
    if next_active:
        _assert_no_overlap(db, company_id, next_min, next_max, exclude_id=route.id)
    old_values = {c.key: getattr(route, c.key) for c in route.__table__.columns}
    for field, value in update_data.items():
        setattr(route, field, value)
    db.flush()
    audit.log_update(
        "laser_thickness_route",
        route.id,
        f"{route.min_thickness_in}-{route.max_thickness_in} in",
        old_values=old_values,
        new_values=route,
    )
    log_change(
        db,
        "laser_thickness_route",
        route.id,
        f"{route.min_thickness_in}-{route.max_thickness_in}",
        "update",
        current_user,
        ip_address=get_client_ip(request),
    )
    db.commit()
    db.refresh(route)
    return _laser_route_response(route)


@router.delete("/laser-thickness-routes/{route_id}", status_code=204)
def delete_laser_thickness_route(
    route_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(admin_only),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Deactivate a laser thickness routing rule. Admin only. The row is kept."""
    route = (
        db.query(LaserThicknessRoute)
        .filter(LaserThicknessRoute.id == route_id, LaserThicknessRoute.company_id == company_id)
        .first()
    )
    if route is None:
        raise HTTPException(status_code=404, detail="Laser thickness route not found")
    if not route.is_active:
        return
    old_values = {"is_active": True}
    route.is_active = False
    db.flush()
    audit.log_update(
        "laser_thickness_route",
        route.id,
        f"{route.min_thickness_in}-{route.max_thickness_in} in",
        old_values=old_values,
        new_values={"is_active": False},
        extra_data={"source": "laser_thickness_route_deactivate"},
    )
    log_change(
        db,
        "laser_thickness_route",
        route.id,
        f"{route.min_thickness_in}-{route.max_thickness_in}",
        "deactivate",
        current_user,
        ip_address=get_client_ip(request),
    )
    db.commit()
    return
