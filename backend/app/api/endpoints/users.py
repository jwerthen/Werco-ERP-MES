from datetime import datetime
from typing import Dict, List, Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy.orm import Session

from app.api.audit_guard import required_audit
from app.api.deps import (
    get_audit_service,
    get_current_company_id,
    get_current_user,
    require_role,
)
from app.core.credentials import (
    API_TOKEN_ENGINEERING_AUTHORIZATION,
    API_TOKEN_EXPORT_AUTHORIZATION,
    API_TOKEN_FLOOR_PIN_ADMIN,
    PASSWORD_CHANGE_PEOPLE_ONLY,
    is_api_token_credential,
    is_interactive_person,
)
from app.core.floor_pin import FloorPinInput, FloorPinRuleError, hash_floor_pin, validate_floor_pin
from app.core.security import get_password_hash, verify_password
from app.db.database import get_db
from app.models.company import Company
from app.models.notification import NotificationLog, NotificationPreference
from app.models.user import User, UserRole
from app.models.user_tour_completion import UserTourCompletion
from app.schemas.base import UTCModel
from app.schemas.comment import MentionableUser
from app.schemas.document_access import ExportAuthorizationUpdate
from app.schemas.notification import (
    NotificationPreferencesResponse,
    NotificationPreferencesUpdate,
    TestSMSResponse,
)
from app.schemas.user import (
    EngineeringAuthorizationUpdate,
    UnlistedDepartmentUser,
    UserDepartmentsResponse,
    validate_password_strength,
)
from app.schemas.user_tour import KNOWN_TOUR_IDS, TourCompletionItem, TourCompletionList
from app.services import api_token_service, comment_service
from app.services.audit_service import AuditService
from app.services.auth_user_cache import load_password_hash_for_verification
from app.services.hank_preference_service import get_hank_preference_values
from app.services.import_service import ImportFileError, parse_import_file
from app.services.notification_catalog import (
    ALL_CHANNELS,
    CATALOG,
    CHANNEL_SMS,
    LABOR_AI_IN_APP_ONLY_EVENTS,
    get_entry,
)
from app.services.notification_dispatch import (
    channels_from_pref,
    email_deliverable_for_user,
    get_preference_row,
)
from app.services.notification_email_recipients import email_recipient_overrides
from app.services.sms_content import build_test_sms_body
from app.services.sms_service import (
    SMS_TEST_HOURLY_CAP_PER_USER,
    TEST_QUOTA_CAPPED,
    TEST_QUOTA_UNAVAILABLE,
    InvalidPhoneNumberError,
    SMSEgressDisabledError,
    SMSPermanentError,
    normalize_phone,
    reserve_test_sms_quota,
    scrub_phone_numbers,
    send_sms,
    sms_configured,
)
from app.services.user_departments import (
    DEPARTMENTS,
    canonical_department,
    department_for_update,
    is_listed_department,
)
from app.services.user_identity import (
    IdentifierDerivationExhausted,
    synthetic_email_for_employee_id,
)
from app.services.user_invite_service import (
    INVITE_PASSWORD_CONFLICT_DETAIL,
    expire_open_invites,
    invite_url_for_token,
    issue_invite,
    require_invite_email,
)
from app.services.user_provisioning import (
    MANAGER_FLOOR_PIN_TARGET_ROLES,
    TENANT_ROLES,
    atomic_security_write,
    audit_user_created,
    audit_user_update,
    clear_floor_pin_on_promotion,
    create_tenant_user,
    generate_system_password,
    promotion_pin_markers,
    require_manageable_user,
    require_tenant_role,
    required_security_audit,
    resolve_admin_create_password,
    revoke_engineering_authorization_for_deactivation,
    revoke_export_authorization_for_deactivation,
)

router = APIRouter()


class UserCreate(BaseModel):
    """Admin create. Only names and the employee ID are always required.

    ``email`` may be left blank for a shop-floor employee: the account gets the minted
    ``emp-<badge>@users.werco.com`` placeholder (``create_tenant_user``). ``password`` may be
    left blank for an Operator only, who then signs in by badge; any other role is 400 without
    one (``resolve_admin_create_password``). Both rules are the CSV importer's.
    """

    email: Optional[EmailStr] = None
    # The same pattern every other write path enforces (schemas/user.py). ``POST /auth/login``
    # tells a badge from an address by "@", so an employee ID must never contain one -- and
    # for an account with no email of its own, the employee ID is the only way to sign in.
    employee_id: str = Field(..., min_length=1, max_length=50, pattern=r"^[A-Za-z0-9\-_]+$")
    first_name: str
    last_name: str
    password: Optional[str] = None
    role: UserRole = UserRole.OPERATOR
    department: Optional[str] = None
    phone: Optional[str] = None
    invite: bool = False

    @field_validator("email", "password", mode="before")
    @classmethod
    def _blank_is_absent(cls, v):
        # The form sends "" for an untouched field; treat it as "not provided".
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("employee_id", mode="before")
    @classmethod
    def _strip_employee_id(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("password")
    @classmethod
    def _validate_password(cls, v: Optional[str]) -> Optional[str]:
        # Reuse the canonical AS9100D/CMMC strength policy (schemas.user) so the
        # admin create path can't accept a weaker password than /auth/register.
        return validate_password_strength(v) if v is not None else None


class UserUpdate(BaseModel):
    email: Optional[EmailStr] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    role: Optional[UserRole] = None
    department: Optional[str] = None
    phone: Optional[str] = None
    is_active: Optional[bool] = None


class UserApproval(BaseModel):
    role: UserRole = UserRole.OPERATOR
    department: Optional[str] = None


class PendingApprovalSummary(BaseModel):
    count: int


class PasswordReset(BaseModel):
    new_password: str

    @field_validator("new_password")
    @classmethod
    def _validate_password(cls, v: str) -> str:
        # Admin-driven reset must meet the same strength policy as registration;
        # a weak password here would otherwise bypass /auth/register enforcement.
        return validate_password_strength(v)


class PasswordChange(BaseModel):
    current_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def _validate_password(cls, v: str) -> str:
        # Self-service password change must meet the same strength policy as the
        # admin create/reset and registration paths; a weak new password here
        # would otherwise bypass the enforced /auth/register policy.
        return validate_password_strength(v)


class FloorPinSet(BaseModel):
    """Request body for ``PUT /users/{user_id}/floor-pin``. The PIN is never echoed back."""

    pin: FloorPinInput = Field(..., repr=False)


class UserPhoneUpdate(BaseModel):
    """Self-service phone number change. ``None``/empty clears the number."""

    phone: Optional[str] = Field(None, max_length=32, description="Phone number; stored normalized to E.164")


class UserResponse(UTCModel):
    """User payload for the SELF profile and ADMIN/MANAGER user-management routes.

    FIELD MINIMIZATION (§8.12): this is the ONLY user schema that carries ``phone``
    and ``locked_until``, and every route using it is either self-scoped
    (``GET /users/me``, the self-service routes below) or gated to ADMIN/MANAGER user
    management. General user serialization goes through ``app.schemas.user.UserResponse``
    (auth/token/platform browse) and the per-domain ``UserSummary``-style schemas, none
    of which expose a phone number or lockout state. ``locked_until`` is exposed here so
    the admin Users page can surface a failed-login lockout and offer the
    ``POST /users/{id}/unlock`` action; on the self routes a user only ever sees their
    own lock state, which the login error already discloses.

    The floor-PIN state (``has_floor_pin`` / ``floor_pin_set_at`` / ``floor_pin_locked_until``)
    rides here for the same reason as ``locked_until``: it is credential state for the admin
    Floor PIN section. Never the PIN or its hash.

    Inherits ``UTCModel`` so the datetime fields (``created_at`` / ``updated_at`` /
    ``last_login`` / ``locked_until``) serialize as UTC ISO-8601 with a trailing ``Z``
    — ``locked_until`` in particular is compared against wall-clock "now" client-side.
    """

    id: int
    version: Optional[int] = 0
    email: str
    employee_id: str
    first_name: str
    last_name: str
    role: UserRole
    department: Optional[str] = None
    phone: Optional[str] = None
    is_active: bool
    is_superuser: bool = False
    company_id: Optional[int] = None
    company_name: Optional[str] = None
    created_at: datetime
    updated_at: Optional[datetime] = None
    last_login: Optional[datetime] = None
    locked_until: Optional[datetime] = None
    # Floor PIN for badge / employee-ID sign-on (AS9100D 8.5.2). ``floor_pin_locked_until`` in
    # the future means 5 wrong PINs locked it; a new PIN (``PUT .../floor-pin``) clears it.
    has_floor_pin: bool = False
    floor_pin_set_at: Optional[datetime] = None
    floor_pin_locked_until: Optional[datetime] = None
    # A promotion into Admin / Manager / Quality cleared the PIN: badge sign-on is refused until an
    # Admin sets a new PIN or clears it.
    floor_pin_reset_required: bool = False
    # Export authorization (AS9100D 7.5.3.1 / 7.5.3.2): the ONLY thing that opens an
    # export_controlled document. Who granted it and when (null after a revoke).
    export_authorized: bool = False
    export_authorized_at: Optional[datetime] = None
    export_authorized_by: Optional[int] = None
    # Engineering authorization (migration 140): a per-user grant, on top of the role, to bump part
    # revisions, write ECOs and upload documents. Who granted it and when (null after a revoke).
    # It does NOT widen which documents the user may open.
    engineering_authorized: bool = False
    engineering_authorized_at: Optional[datetime] = None
    engineering_authorized_by: Optional[int] = None
    must_change_password: bool = False


class UserCreateResponse(UserResponse):
    """Create / invite-reissue payload. ``invite_url`` is present only when an invite was minted."""

    invite_url: Optional[str] = None
    invite_expires_at: Optional[datetime] = None


class UserCsvImportError(BaseModel):
    row: int
    employee_id: Optional[str] = None
    email: Optional[str] = None
    reason: str


class UserCsvImportResponse(BaseModel):
    total_rows: int
    created_count: int
    skipped_count: int
    created_ids: List[int]
    errors: List[UserCsvImportError]
    dry_run: bool = False


def _generated_email(employee_id: str, existing_emails: set[str]) -> str:
    """Mint the synthetic address for an imported row that carries no email.

    The shape lives in ``services/user_identity`` (one shape, three seams); the only
    thing this importer owns is the dedup SCOPE. ``existing_emails`` is the preloaded,
    lowercased, PER-COMPANY set the row loop keeps up to date, so a candidate is
    resolved without a DB round trip per attempt.

    Raises ``IdentifierDerivationExhausted`` when the bounded walk finds no free
    spelling. The row loop catches it PER ROW -- see the call site for why an uncaught
    one would abort a bulk import halfway through.
    """
    return synthetic_email_for_employee_id(employee_id, lambda candidate: candidate in existing_emails)


def _normalized_phone_or_400(raw: Optional[str]) -> Optional[str]:
    """Validate + normalize a phone number to E.164, or ``None`` when cleared.

    Storage is E.164 only (§3.4) so the SMS transport never has to guess a country
    code. An unparseable number is a 400 rather than a silently-stored string that
    would fail at send time.
    """
    if raw is None:
        return None
    value = str(raw).strip()
    if not value:
        return None
    try:
        return normalize_phone(value)
    except InvalidPhoneNumberError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _effective_preferences(
    pref: Optional[NotificationPreference],
    user: User,
    *,
    email_overrides: Optional[Dict[str, set]] = None,
    hank_follow_up_enabled: bool = True,
) -> Dict[str, Dict[str, bool]]:
    """Resolve every catalog event's channels exactly as the dispatcher would.

    Uses the dispatcher's own ``channels_from_pref`` so the settings UI and the delivery
    path can never disagree. Read-only: it NEVER creates a preference row (§3.7/§9.8).

    ``user`` is required, not optional, and it is here for exactly one reason:
    ``channels_from_pref`` resolves a mandatory-EMAIL event differently for a recipient
    whose address cannot receive mail (it forces IN_APP on beside EMAIL, so the "can never
    be fully muted" guarantee lands somewhere readable). Left at the function's ``True``
    default this screen rendered a HYPOTHETICAL recipient with a working mailbox: a
    badge-only user who muted ``account.locked`` was shown ``['email']`` while the
    dispatcher resolved ``['email', 'in_app']`` and filed an in-app row — the screen
    contradicting the sender, for the recipient least able to notice. Deliverability is
    a property of THIS user, so the caller has to hand the user over; a defaulted
    parameter here is how the two halves drifted in the first place.
    """
    email_deliverable = email_deliverable_for_user(user)
    result = {
        event_key: {
            channel: channel in channels_from_pref(pref, entry, email_deliverable=email_deliverable)
            for channel in sorted(ALL_CHANNELS)
        }
        for event_key, entry in CATALOG.items()
    }
    for key, ids in (email_overrides or {}).items():
        if key in result:
            result[key]["email"] = user.id in ids
            result[key]["digest"] = False
    for key in LABOR_AI_IN_APP_ONLY_EVENTS:
        if key in result:
            result[key]["email"] = False
            result[key]["digest"] = False
    # Hank follow-ups are direct, private in-app receipts, governed by the
    # employee's typed Hank preference rather than the SMS-only editor below.
    if 'hank.follow_up' in result:
        result['hank.follow_up'] = {channel: channel == 'in_app' and hank_follow_up_enabled for channel in ALL_CHANNELS}
    return result


def _default_channel_map(entry) -> Dict[str, bool]:
    """Materialize a catalog entry's defaults into the persisted 4-key channel shape.

    The mandatory channel is deliberately NOT forced on here — the stored row records
    the user's own choice, and the dispatcher re-applies mandatory at send time, so a
    later catalog change to the mandatory set takes effect without rewriting rows.
    """
    return {channel: channel in entry.default_channels for channel in sorted(ALL_CHANNELS)}


@router.get("/", response_model=List[UserResponse])
def list_users(
    include_inactive: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
):
    """List all users"""
    query = db.query(User).filter(User.company_id == company_id)
    if not include_inactive:
        query = query.filter(User.is_active == True)
    users = query.order_by(User.last_name, User.first_name).all()
    return users


def _pending_approval_query(db: Session, company_id: int):
    return db.query(User).filter(
        User.company_id == company_id,
        User.is_active == False,
        User.role == UserRole.VIEWER,
    )


@router.get("/pending-approvals", response_model=List[UserResponse])
def list_pending_approvals(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
):
    """List inactive self-registered accounts awaiting admin approval."""
    return _pending_approval_query(db, company_id).order_by(User.created_at.desc()).all()


@router.get("/pending-approvals/summary", response_model=PendingApprovalSummary)
def pending_approval_summary(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
):
    """Return the number of self-registered accounts awaiting approval."""
    return PendingApprovalSummary(count=_pending_approval_query(db, company_id).count())


@router.get("/mention-search", response_model=List[MentionableUser])
def search_mentionable_users(
    q: str = Query(..., min_length=1, max_length=100, description="Part of a first, last or full name."),
    limit: int = Query(10, ge=1, le=25),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Find people to @mention in a comment: active people of the active company by name.

    Case-insensitive match on first name, last name or full name. Returns ``{id, display_name}``
    only -- never an email, role or phone. Any signed-in member of the company may call it.

    Declared ABOVE ``GET /{user_id}`` on purpose (like ``/me``): the path converter there would
    otherwise capture ``mention-search`` and answer 403 / 422 instead of this route.
    """
    return comment_service.search_mentionable_users(db, company_id=company_id, q=q, limit=limit)


@router.get("/me", response_model=UserResponse)
def get_current_user_info(current_user: User = Depends(get_current_user)):
    """Get current user info (self-profile — the one general route that exposes phone)."""
    return current_user


def _tour_completion_rows(db: Session, company_id: int, user_id: int):
    return (
        db.query(UserTourCompletion)
        .filter(
            UserTourCompletion.company_id == company_id,
            UserTourCompletion.user_id == user_id,
        )
        .order_by(UserTourCompletion.tour_id.asc())
        .all()
    )


def _tour_completion_list(rows) -> TourCompletionList:
    return TourCompletionList(
        completed=[TourCompletionItem(tour_id=row.tour_id, completed_at=row.completed_at) for row in rows]
    )


@router.get("/me/tour-completions", response_model=TourCompletionList)
def list_my_tour_completions(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Return the signed-in user's completed tours in the active company.

    Self-scoped: the query never accepts a user id. A kiosk badge token is the
    same person and may read this list so a shared tablet does not re-offer a
    tour the operator already finished.
    """
    return _tour_completion_list(_tour_completion_rows(db, company_id, current_user.id))


@router.put("/me/tour-completions/{tour_id}", response_model=TourCompletionList)
def complete_my_tour(
    tour_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Record that the signed-in user finished ``tour_id``.

    Idempotent: a second finish of the same tour returns the existing list and
    writes no second row or audit. Unknown tour ids are 422. Required audit on
    the first completion; 503 and nothing saved if that audit cannot be written.
    """
    if tour_id not in KNOWN_TOUR_IDS:
        raise HTTPException(status_code=422, detail="Unknown tour")

    existing = (
        db.query(UserTourCompletion)
        .filter(
            UserTourCompletion.company_id == company_id,
            UserTourCompletion.user_id == current_user.id,
            UserTourCompletion.tour_id == tour_id,
        )
        .first()
    )
    if existing is None:
        row = UserTourCompletion(
            company_id=company_id,
            user_id=current_user.id,
            tour_id=tour_id,
        )
        db.add(row)
        db.flush()
        with required_audit(db, "Unable to save the required audit record. Tour completion was not saved."):
            audit.log_required(
                action="UPDATE",
                resource_type="user_tour_completion",
                resource_id=row.id,
                resource_identifier=tour_id,
                description=f"Completed tour {tour_id}",
                extra_data={"tour_id": tour_id, "source": "self_service"},
            )
        db.commit()
    return _tour_completion_list(_tour_completion_rows(db, company_id, current_user.id))


@router.delete("/me/tour-completions", response_model=TourCompletionList)
def reset_my_tour_completions(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Clear the signed-in user's tour completions in the active company."""
    rows = _tour_completion_rows(db, company_id, current_user.id)
    if rows:
        tour_ids = [row.tour_id for row in rows]
        for row in rows:
            db.delete(row)
        db.flush()
        with required_audit(db, "Unable to save the required audit record. Tour completions were not cleared."):
            audit.log_required(
                action="DELETE",
                resource_type="user_tour_completion",
                resource_id=current_user.id,
                resource_identifier=str(current_user.id),
                description="Reset completed tours",
                extra_data={"tour_ids": tour_ids, "source": "self_service"},
            )
        db.commit()
    return TourCompletionList(completed=[])


# ---------------------------------------------------------------------------
# Self-service profile + notification settings (My Settings)
#
# All routes here are SELF-scoped: they read/write only ``current_user`` and never
# accept a user id, so no role gate beyond authentication is required and no user can
# reach another user's phone or preferences.
# ---------------------------------------------------------------------------


@router.put("/me/phone", response_model=UserResponse, summary="Set your own phone number")
def update_my_phone(
    payload: UserPhoneUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    audit: AuditService = Depends(get_audit_service),
):
    """Set or clear the current user's phone number (stored E.164, audited).

    The number is the target of every SMS notification, so the change is recorded on
    the tamper-evident trail — a silently redirected alert channel would be an audit
    gap. Sending remains gated by the company's ``allow_sms_egress`` kill switch and by
    per-event SMS opt-in; a phone alone sends nothing.
    """
    new_phone = _normalized_phone_or_400(payload.phone)
    previous = current_user.phone
    if new_phone == previous:
        return current_user

    current_user.phone = new_phone
    audit.log_update(
        "user",
        current_user.id,
        current_user.employee_id,
        old_values={"phone": previous},
        new_values={"phone": new_phone},
        description=f"Updated own phone number for user {current_user.employee_id}",
        extra_data={"source": "self_service"},
    )
    db.commit()
    db.refresh(current_user)
    return current_user


@router.get(
    "/me/notification-preferences",
    response_model=NotificationPreferencesResponse,
    summary="Get your effective notification preferences",
)
def get_my_notification_preferences(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Return the channel matrix the dispatcher would apply for this user right now.

    Read-only and NON-creating: a user who has never saved preferences simply sees the
    catalog defaults (no ``NotificationPreference`` row is written — §3.7/§9.8).
    ``sms_egress_enabled`` / ``sms_configured`` / ``phone`` let the UI explain why an
    SMS toggle would currently be inert.
    """
    pref = get_preference_row(db, current_user.id)
    allow_sms = db.query(Company.allow_sms_egress).filter(Company.id == company_id).scalar()
    return NotificationPreferencesResponse(
        preferences=_effective_preferences(
            pref,
            current_user,
            email_overrides=email_recipient_overrides(db, company_id),
            hank_follow_up_enabled=get_hank_preference_values(db, company_id, current_user.id).follow_up_alerts,
        ),
        has_saved_preferences=pref is not None,
        phone=current_user.phone,
        sms_egress_enabled=bool(allow_sms),
        sms_configured=sms_configured(),
    )


@router.put(
    "/me/notification-preferences",
    response_model=NotificationPreferencesResponse,
    summary="Update your notification preferences (PR 4 scope: the SMS channel)",
)
def update_my_notification_preferences(
    payload: NotificationPreferencesUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Save the current user's SMS opt-ins (audited).

    Scope: this PR owns the **SMS** channel only — no catalog event ships SMS in its
    defaults, so without an explicit opt-in here the SMS leg is unreachable. The row it
    writes keeps the full ``{in_app, email, sms, digest}`` shape per event (seeded from
    catalog defaults for events the user has never touched), so PR 3's complete matrix
    extends the same rows without a migration.

    This is the ONLY place a ``NotificationPreference`` row is created, and it stamps
    ``company_id`` from the active company (the TenantMixin column that today's
    auto-create path omits — §9.8).
    """
    unknown = sorted(key for key in payload.preferences if get_entry(key) is None)
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown notification event(s): {', '.join(unknown)}",
        )

    not_eligible = sorted(
        key for key, change in payload.preferences.items() if change.sms and not get_entry(key).sms_eligible
    )
    if not_eligible:
        raise HTTPException(
            status_code=400,
            detail=f"SMS is not available for event(s): {', '.join(not_eligible)}",
        )

    pref = get_preference_row(db, current_user.id)
    created = pref is None
    if pref is None:
        pref = NotificationPreference(user_id=current_user.id, preferences={})
        # TenantMixin column is non-null: stamp it from the ACTIVE company.
        pref.company_id = company_id
        db.add(pref)

    stored = dict(pref.preferences) if isinstance(pref.preferences, dict) else {}
    previous = {key: dict(value) for key, value in stored.items() if isinstance(value, dict)}

    for event_key, change in payload.preferences.items():
        entry = get_entry(event_key)
        base = stored.get(event_key)
        if not isinstance(base, dict):
            base = _default_channel_map(entry)
        merged = {channel: bool(base.get(channel, False)) for channel in sorted(ALL_CHANNELS)}
        merged[CHANNEL_SMS] = change.sms
        stored[event_key] = merged

    # Reassign (not mutate) so SQLAlchemy detects the JSON change.
    pref.preferences = stored
    db.flush()

    audit.log_update(
        "notification_preference",
        pref.id,
        current_user.employee_id,
        old_values={"preferences": previous},
        new_values={"preferences": stored},
        description=(
            f"{'Created' if created else 'Updated'} notification preferences for user {current_user.employee_id}"
        ),
        extra_data={
            "source": "self_service",
            "changed_events": sorted(payload.preferences.keys()),
        },
    )
    db.commit()
    db.refresh(pref)

    allow_sms = db.query(Company.allow_sms_egress).filter(Company.id == company_id).scalar()
    return NotificationPreferencesResponse(
        preferences=_effective_preferences(
            pref,
            current_user,
            email_overrides=email_recipient_overrides(db, company_id),
            hank_follow_up_enabled=get_hank_preference_values(db, company_id, current_user.id).follow_up_alerts,
        ),
        has_saved_preferences=True,
        phone=current_user.phone,
        sms_egress_enabled=bool(allow_sms),
        sms_configured=sms_configured(),
    )


@router.post("/me/test-sms", response_model=TestSMSResponse, summary="Send yourself a test SMS")
async def send_test_sms(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Send a test SMS to the current user's own number.

    Self-only: the destination is ``current_user.phone`` and can never be supplied by
    the caller, so this endpoint cannot be used to message an arbitrary number. It goes
    through the same ``sms_service`` path as real notifications, so the
    ``allow_sms_egress`` kill switch is enforced fail-closed here too.

    Bounded twice: per-IP in ``main.py`` (ENDPOINT_RATE_LIMITS) and — because the per-IP
    limit keys on address alone, so one account can multiply it by rotating egress IPs
    and it is disabled entirely wherever ``RATE_LIMIT_ENABLED=false`` — per-identity via
    :func:`reserve_test_sms_quota`. Every attempt is logged to ``notification_logs``.
    """
    if not current_user.phone:
        raise HTTPException(status_code=400, detail="Add a phone number before sending a test message")

    quota = await reserve_test_sms_quota(current_user.id)
    if quota == TEST_QUOTA_CAPPED:
        raise HTTPException(
            status_code=429,
            detail=f"Test-message limit reached ({SMS_TEST_HOURLY_CAP_PER_USER} per hour). Try again later.",
        )
    if quota == TEST_QUOTA_UNAVAILABLE:
        # Refuse rather than send unmetered, but don't claim a limit the user never hit.
        raise HTTPException(
            status_code=503,
            detail="Test messaging is temporarily unavailable. Try again shortly.",
        )

    body = build_test_sms_body()
    # Persist the attempt BEFORE the outbound call so the delivery log records it even
    # if the provider call (or this process) dies mid-flight.
    log = NotificationLog(
        company_id=company_id,
        user_id=current_user.id,
        event_type="sms.test",
        channel=CHANNEL_SMS,
        subject="Test SMS",
        body=body,
        sent=False,
    )
    db.add(log)
    db.commit()

    def _fail(error: str, status_code: int, detail: str) -> HTTPException:
        log.error = error
        db.commit()
        return HTTPException(status_code=status_code, detail=detail)

    try:
        result = await send_sms(db=db, company_id=company_id, to=current_user.phone, body=body)
    except SMSEgressDisabledError:
        raise _fail(
            "SMS egress is disabled for this company",
            400,
            "SMS is turned off for this company. An admin can enable it in Admin Settings.",
        )
    except InvalidPhoneNumberError as exc:
        # Scrubbed on the way into notification_logs.error (SUPERVISOR can read that
        # field but not `phone`); the caller is the number's owner, so the HTTP detail
        # they get back is unscrubbed.
        raise _fail(
            f"invalid phone number on file: {scrub_phone_numbers(str(exc))}",
            400,
            str(exc),
        )
    except SMSPermanentError as exc:
        raise _fail(
            f"provider rejected the message: {scrub_phone_numbers(str(exc))}",
            502,
            "The SMS provider rejected the message. Check the number and try again.",
        )
    except Exception:
        raise _fail(
            "transport failure",
            502,
            "Could not reach the SMS provider. Try again shortly.",
        )

    log.sent = result.sent
    log.provider_message_id = result.sid
    log.provider_status = result.provider_status
    log.error = None if result.sent else f"skipped: {result.reason}"
    db.commit()

    if not result.sent:
        return TestSMSResponse(
            status=result.status,
            detail="SMS is not configured on this server. Ask an administrator to finish Twilio setup.",
        )
    return TestSMSResponse(
        status=result.status,
        sid=result.sid,
        provider_status=result.provider_status,
        detail="Test message sent.",
    )


def _department_or_422(value: Optional[str], current: Optional[str] = None, *, updating: bool = False) -> Optional[str]:
    """The pick-list spelling of a department (``app.services.user_departments``), or 422 with the list."""
    try:
        return department_for_update(value, current) if updating else canonical_department(value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/departments", response_model=UserDepartmentsResponse)
def list_user_departments(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
):
    """The fixed Department pick list, and every user of this company (active or not) whose stored
    Department is not on it -- notifications match departments by exact name, so those users are
    reached by no department-based alert until an Admin picks one. Admin only. Writes nothing."""
    users = (
        db.query(User)
        .filter(User.company_id == company_id, User.department.isnot(None), User.department != "")
        .order_by(User.last_name, User.first_name, User.id)
        .all()
    )
    return UserDepartmentsResponse(
        departments=list(DEPARTMENTS),
        unlisted=[
            UnlistedDepartmentUser(
                id=user.id,
                name=user.full_name,
                employee_id=user.employee_id,
                is_active=bool(user.is_active),
                department=user.department,
            )
            for user in users
            if not is_listed_department(user.department)
        ],
    )


@router.get("/{user_id}", response_model=UserResponse)
def get_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN, UserRole.MANAGER])),
    company_id: int = Depends(get_current_company_id),
):
    """Get user by ID"""
    user = db.query(User).filter(User.id == user_id, User.company_id == company_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


@router.post("/", response_model=UserCreateResponse)
def create_user(
    user_in: UserCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Create a new user (Admin only).

    ``platform_admin`` is the cross-company Werco oversight role and can never be
    assigned from this tenant-scoped path. A company admin assigning ``admin``
    stays allowed per the RBAC matrix. The creation is recorded in the
    tamper-evident audit log.

    A production employee needs only a name and an employee ID: leave ``email`` blank and
    the account gets a placeholder address nothing is ever sent to; leave ``password`` blank
    (Operators only) and they sign in with their badge -- at the kiosk, or the Login page's
    Badge tab, behind a floor PIN when the company requires one.
    """
    invite_token = None
    invite_expires_at = None
    if user_in.invite:
        if user_in.password:
            raise HTTPException(status_code=400, detail=INVITE_PASSWORD_CONFLICT_DETAIL)
        require_invite_email(user_in.email)
        password = generate_system_password()
        password_generated = True
        must_change = True
    else:
        password = resolve_admin_create_password(user_in.role, user_in.password)
        password_generated = user_in.password is None
        # An Admin-supplied password is a temporary credential: the person must
        # choose their own at first password sign-in. A badge-only generated
        # password nobody was told stays usable as-is (they sign in by badge).
        must_change = user_in.password is not None
    with atomic_security_write(db):
        user = create_tenant_user(
            db,
            company_id=company_id,
            email=user_in.email,
            employee_id=user_in.employee_id,
            first_name=user_in.first_name,
            last_name=user_in.last_name,
            password=password,
            role=user_in.role,
            department=_department_or_422(user_in.department),
            phone=_normalized_phone_or_400(user_in.phone),
            created_by=current_user.id,
            must_change_password=must_change,
        )
        audit_user_created(audit, user, source="admin", password_generated=password_generated)
        if user_in.invite:
            invite_row, invite_token = issue_invite(db, user=user, created_by=current_user.id)
            invite_expires_at = invite_row.expires_at
            audit.log_required(
                action="CREATE",
                resource_type="user",
                resource_id=user.id,
                resource_identifier=user.employee_id,
                description=f"Issued invite for user {user.employee_id}",
                extra_data={"source": "user_invite"},
            )
    db.refresh(user)

    payload = UserCreateResponse.model_validate(user)
    if invite_token:
        payload.invite_url = invite_url_for_token(invite_token)
        payload.invite_expires_at = invite_expires_at
    return payload


@router.post("/{user_id}/invite", response_model=UserCreateResponse)
def reissue_user_invite(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Mint a fresh invite link for an existing account (Admin only).

    Previous unused invites for this person expire immediately. The raw token is
    returned once in ``invite_url`` and is never stored.
    """
    user = db.query(User).filter(User.id == user_id, User.company_id == company_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    require_manageable_user(current_user, user)
    require_invite_email(user.email)
    with atomic_security_write(db):
        invite_row, invite_token = issue_invite(db, user=user, created_by=current_user.id)
        audit.log_required(
            action="CREATE",
            resource_type="user",
            resource_id=user.id,
            resource_identifier=user.employee_id,
            description=f"Reissued invite for user {user.employee_id}",
            extra_data={"source": "user_invite_reissue"},
        )
    db.refresh(user)
    payload = UserCreateResponse.model_validate(user)
    payload.invite_url = invite_url_for_token(invite_token)
    payload.invite_expires_at = invite_row.expires_at
    return payload


@router.post("/import-csv", response_model=UserCsvImportResponse)
async def import_users_csv(
    request: Request,
    file: UploadFile = File(...),
    default_password: Optional[str] = Form(None),
    dry_run: bool = Query(False, description="Validate only; no rows are written"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
):
    """Import users from CSV or XLSX (Admin only)."""
    content = await file.read()
    # Parse + import are CPU/DB-bound sync work; run them in the threadpool so a
    # large upload can't stall the event loop (the request-scoped Session/audit
    # are used sequentially from one worker thread — same as a sync endpoint).
    try:
        table = await run_in_threadpool(
            parse_import_file,
            file.filename,
            content,
            required_columns={"employee_id", "first_name", "last_name"},
        )
    except ImportFileError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _run_import() -> UserCsvImportResponse:
        existing_employee_ids = {
            (value or "").strip().lower()
            for (value,) in db.query(User.employee_id).filter(User.company_id == company_id).all()
        }
        existing_emails = {
            (value or "").strip().lower()
            for (value,) in db.query(User.email).filter(User.company_id == company_id).all()
        }

        audit = AuditService(db, current_user, request)
        errors: List[UserCsvImportError] = []
        created_ids: List[int] = []
        total_rows = 0
        accepted_count = 0
        # New name (not a rebind): assigning to `default_password` here would make
        # the captured Form parameter an unbound local inside this closure.
        fallback_password = (default_password or "").strip()
        # platform_admin is the cross-company Werco oversight role; it must never be
        # mintable from a tenant spreadsheet, so don't advertise it as valid either.
        valid_roles = sorted(role.value for role in TENANT_ROLES)

        for row_number, row in table.iter_rows():
            total_rows += 1
            employee_id = row.get("employee_id", "")
            first_name = row.get("first_name", "")
            last_name = row.get("last_name", "")
            email = row.get("email", "")
            password = row.get("password", "") or fallback_password
            role_raw = (row.get("role", UserRole.OPERATOR.value) or UserRole.OPERATOR.value).strip().lower()
            department_raw = row.get("department") or None

            if not employee_id:
                errors.append(UserCsvImportError(row=row_number, reason="employee_id is required"))
                continue

            employee_key = employee_id.lower()
            if employee_key in existing_employee_ids:
                errors.append(
                    UserCsvImportError(
                        row=row_number,
                        employee_id=employee_id,
                        email=email or None,
                        reason="Employee ID already exists",
                    )
                )
                continue

            if not first_name or not last_name:
                errors.append(
                    UserCsvImportError(
                        row=row_number,
                        employee_id=employee_id,
                        email=email or None,
                        reason="first_name and last_name are required",
                    )
                )
                continue

            try:
                department = canonical_department(department_raw)
            except ValueError as exc:
                errors.append(
                    UserCsvImportError(row=row_number, employee_id=employee_id, email=email or None, reason=str(exc))
                )
                continue

            try:
                role = UserRole(role_raw)
            except ValueError:
                errors.append(
                    UserCsvImportError(
                        row=row_number,
                        employee_id=employee_id,
                        email=email or None,
                        reason=f"Invalid role '{role_raw}'. Valid roles: {', '.join(valid_roles)}",
                    )
                )
                continue

            if role not in TENANT_ROLES:
                # A company admin must not be able to mint a cross-company platform
                # admin from a spreadsheet row.
                errors.append(
                    UserCsvImportError(
                        row=row_number,
                        employee_id=employee_id,
                        email=email or None,
                        reason="role 'platform_admin' cannot be assigned via import",
                    )
                )
                continue

            password_generated = False
            if not password:
                if role == UserRole.OPERATOR:
                    password = generate_system_password()
                    password_generated = True
                else:
                    errors.append(
                        UserCsvImportError(
                            row=row_number,
                            employee_id=employee_id,
                            email=email or None,
                            reason="password is required for non-operator roles (CSV column or default_password form value)",
                        )
                    )
                    continue
            else:
                # A user-supplied password (CSV column or default_password) must meet
                # the same strength policy as the admin create/reset paths. The
                # operator auto-generated password above is policy-compliant by
                # construction and is intentionally not re-validated here.
                try:
                    validate_password_strength(password)
                except ValueError as exc:
                    errors.append(
                        UserCsvImportError(
                            row=row_number,
                            employee_id=employee_id,
                            email=email or None,
                            reason=f"Weak password: {exc}",
                        )
                    )
                    continue

            if not password:
                errors.append(
                    UserCsvImportError(
                        row=row_number,
                        employee_id=employee_id,
                        email=email or None,
                        reason="password is required",
                    )
                )
                continue

            if not email:
                try:
                    email = _generated_email(employee_id, existing_emails)
                except IdentifierDerivationExhausted:
                    # ONE BAD ROW, NOT A DEAD IMPORT. The mint is a bounded walk, so a
                    # badge whose every synthetic spelling is already held raises rather
                    # than returning a colliding address. Uncaught, that exception escapes
                    # the row loop and 500s the whole request -- abandoning the rows this
                    # loop has ALREADY COMMITTED (each accepted row commits individually,
                    # below) with no response naming what landed and what did not, which
                    # is the one thing an operator re-running a partial import needs.
                    # Recorded through the same per-row error channel as every other
                    # unusable row instead, so the import finishes and the response says
                    # exactly which row could not be served.
                    errors.append(
                        UserCsvImportError(
                            row=row_number,
                            employee_id=employee_id,
                            email=None,
                            reason="Could not derive a unique email address for this employee ID",
                        )
                    )
                    continue

            email_key = email.lower()
            if email_key in existing_emails:
                errors.append(
                    UserCsvImportError(
                        row=row_number,
                        employee_id=employee_id,
                        email=email,
                        reason="Email already registered",
                    )
                )
                continue

            if dry_run:
                accepted_count += 1
                existing_employee_ids.add(employee_key)
                existing_emails.add(email_key)
                continue

            try:
                with atomic_security_write(db):
                    user = create_tenant_user(
                        db,
                        company_id=company_id,
                        email=email,
                        employee_id=employee_id,
                        first_name=first_name,
                        last_name=last_name,
                        password=password,
                        role=role,
                        department=department,
                        created_by=current_user.id,
                        must_change_password=not password_generated,
                    )
                    audit_user_created(audit, user, source="import", password_generated=password_generated)
                db.refresh(user)
            except Exception:
                db.rollback()
                errors.append(
                    UserCsvImportError(
                        row=row_number,
                        employee_id=employee_id,
                        email=email,
                        reason="Failed to create user due to a database constraint",
                    )
                )
                continue

            created_ids.append(user.id)
            accepted_count += 1
            existing_employee_ids.add(employee_key)
            existing_emails.add(email_key)

        return UserCsvImportResponse(
            total_rows=total_rows,
            created_count=accepted_count,
            skipped_count=total_rows - accepted_count,
            created_ids=created_ids,
            errors=errors,
            dry_run=dry_run,
        )

    return await run_in_threadpool(_run_import)


@router.put("/{user_id}", response_model=UserResponse)
def update_user(
    user_id: int,
    user_in: UserUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Update a user (Admin only).

    ``platform_admin`` can never be assigned from this tenant-scoped path, and an
    admin cannot change their OWN role (self role-escalation guard) — editing
    one's own name/email/other fields stays allowed. The change (including any
    role escalation) is recorded in the tamper-evident audit log.

    Promoting a user INTO Admin, Manager or Quality from any other role clears their floor
    PIN (hash, set date, wrong-PIN count and locks) in the same transaction, recorded as
    ``floor_pin_cleared_on_promotion`` on the update's audit row. A user who HAD a PIN is also
    flagged ``floor_pin_reset_required`` (marked on the row too): their badge sign-on is refused
    **403** ``floor_pin_reset_required`` -- never downgraded to badge-only -- and their existing
    badge+PIN sessions end at the next request, until an Admin sets a new PIN (or clears it, an
    explicit decision to allow badge-only). Changes among those three roles and demotions keep
    the PIN.
    """
    user = db.query(User).filter(User.id == user_id, User.company_id == company_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    require_manageable_user(current_user, user)

    update_data = user_in.model_dump(exclude_unset=True)

    # platform_admin is the cross-company oversight role; a tenant admin must not
    # be able to promote anyone (incl. themselves) to it (mirrors approve/import).
    require_tenant_role(update_data.get("role"))

    # Self role-escalation guard (mirrors deactivate's self-guard): an admin must
    # not change their OWN role. Editing one's own other fields stays allowed.
    if user_id == current_user.id and "role" in update_data and update_data["role"] != user.role:
        raise HTTPException(status_code=400, detail="You cannot change your own role")

    # Phone now persists (it was a phantom field, §9.4) -- normalize to E.164 so the
    # admin path can't store a number the SMS transport would reject at send time.
    if "phone" in update_data:
        update_data["phone"] = _normalized_phone_or_400(update_data["phone"])
    # Department is a pick list; re-sending a legacy value unchanged is allowed (user_departments).
    if "department" in update_data:
        update_data["department"] = _department_or_422(update_data["department"], user.department, updating=True)

    # Check email uniqueness if changing
    if "email" in update_data and update_data["email"] != user.email:
        if db.query(User).filter(User.email == update_data["email"], User.company_id == company_id).first():
            raise HTTPException(status_code=400, detail="Email already registered")

    # Snapshot before mutating so the audit diff (e.g. a role change) is visible.
    # log_update runs both sides through _model_to_dict, which drops
    # hashed_password/password, so no secret reaches the audit log.
    old_values = {c.key: getattr(user, c.key) for c in user.__table__.columns}
    deactivating = update_data.get("is_active") is False and bool(user.is_active)

    with atomic_security_write(db):
        for field, value in update_data.items():
            setattr(user, field, value)

        # A promotion into a judgment role must not keep a PIN a Manager chose (same transaction).
        pin_cleared = clear_floor_pin_on_promotion(user, old_values["role"])
        audit_user_update(audit, user, old_values, extra_data=promotion_pin_markers(user) if pin_cleared else None)
        if deactivating:
            # Same rule as DELETE /users/{id}: losing is_active retires every live API
            # token the user holds (audited), so a later is_active=true revives none.
            api_token_service.revoke_api_tokens_for_user(
                db,
                company_id=company_id,
                user_id=user.id,
                revoked_by=current_user.id,
                reason=api_token_service.DEACTIVATION_REVOKE_REASON,
                audit=required_security_audit(audit),
            )
            # ...and its export and engineering authorizations, each with a companion audit row;
            # reactivation restores neither.
            revoke_export_authorization_for_deactivation(audit, user)
            revoke_engineering_authorization_for_deactivation(audit, user)
    db.refresh(user)
    return user


@router.post("/{user_id}/approve", response_model=UserResponse)
def approve_user(
    user_id: int,
    approval: UserApproval,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Approve a self-registered user and assign their operational role.

    Grants a role and activates the account, so the role + is_active transition is
    recorded in the tamper-evident audit log. Approving into Admin, Manager or Quality
    clears any floor PIN the pending account carried (``floor_pin_cleared_on_promotion`` on
    the audit row) and, when it had one, sets ``floor_pin_reset_required`` -- the same rule as
    ``PUT /users/{user_id}``.
    """
    require_tenant_role(approval.role, "Platform admin role cannot be assigned through approval")
    approval_department = _department_or_422(approval.department) if approval.department is not None else None

    user = db.query(User).filter(User.id == user_id, User.company_id == company_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    require_manageable_user(current_user, user)
    if user.is_active:
        raise HTTPException(status_code=400, detail="User is already active")
    if user.role != UserRole.VIEWER:
        raise HTTPException(status_code=400, detail="Only pending self-registered users can be approved")

    # Snapshot before mutating so the audit diff captures the role grant +
    # activation. _model_to_dict drops hashed_password/password from the diff.
    old_values = {c.key: getattr(user, c.key) for c in user.__table__.columns}

    with atomic_security_write(db):
        user.role = approval.role
        if approval.department is not None:
            user.department = approval_department
        user.is_active = True
        pin_cleared = clear_floor_pin_on_promotion(user, old_values["role"])

        audit_user_update(
            audit,
            user,
            old_values,
            action="approve",
            description=f"Approved user {user.employee_id} as {user.role.value}",
            extra_data=promotion_pin_markers(user) if pin_cleared else None,
        )
    db.refresh(user)
    return user


@router.post("/{user_id}/reset-password")
def reset_user_password(
    user_id: int,
    password_data: PasswordReset,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Reset a user's password (Admin only).

    CMMC AU-family event: the reset is recorded in the tamper-evident audit log.
    The new password/hash is deliberately NEVER included in the record.
    """
    user = db.query(User).filter(User.id == user_id, User.company_id == company_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    require_manageable_user(current_user, user)

    with atomic_security_write(db):
        now = datetime.utcnow()
        user.hashed_password = get_password_hash(password_data.new_password)
        user.password_changed_at = now
        user.must_change_password = True
        expire_open_invites(db, company_id=user.company_id, user_id=user.id, now=now)
        # No old/new values: the password hash must never enter the audit log.
        audit.log_required(
            action=AuditService.ACTIONS["PASSWORD_CHANGE"],
            resource_type="user",
            resource_id=user.id,
            resource_identifier=user.employee_id,
            description=f"Reset password for user {user.employee_id}",
            extra_data={"source": "admin_reset"},
        )

    return {"message": "Password reset successfully"}


@router.post("/change-password")
def change_own_password(
    password_data: PasswordChange,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    audit: AuditService = Depends(get_audit_service),
):
    """Change your own password (any signed-in person, in their own session).

    Refused 403 to an API token and to a badge / station token (``PASSWORD_CHANGE_PEOPLE_ONLY``)
    before the body's passwords are read. 400 when the current password is wrong; 422 when the
    new password fails the policy (12 or more characters, no common substring).

    The change, its ``password_changed_at`` stamp and the ``PASSWORD_CHANGE`` audit row
    (``extra_data.source = "self_service"``) commit as one transaction, the same
    ``atomic_security_write`` + ``log_required`` shape as the admin reset: a lost audit
    write rolls the change back (503 ``Unable to save audit record``). The new
    password/hash is deliberately NEVER included in the record.

    Changing the password does NOT end other signed-in sessions. ``POST /auth/refresh`` does
    not read ``password_changed_at``, so another session keeps refreshing until it signs out
    or sits unused for the 7-day idle window. Ending other sessions on a password change is
    a separate authentication change, not made here.
    """
    if not is_interactive_person(current_user):
        raise HTTPException(status_code=403, detail=PASSWORD_CHANGE_PEOPLE_ONLY)
    current_hash = load_password_hash_for_verification(db, current_user)
    if not current_hash or not verify_password(password_data.current_password, current_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect")

    with atomic_security_write(db):
        now = datetime.utcnow()
        current_user.hashed_password = get_password_hash(password_data.new_password)
        current_user.password_changed_at = now
        current_user.must_change_password = False
        expire_open_invites(
            db,
            company_id=current_user.company_id,
            user_id=current_user.id,
            now=now,
        )
        # No old/new values: the password hash must never enter the audit log.
        audit.log_required(
            action=AuditService.ACTIONS["PASSWORD_CHANGE"],
            resource_type="user",
            resource_id=current_user.id,
            resource_identifier=current_user.employee_id,
            description=f"Changed own password for user {current_user.employee_id}",
            extra_data={"source": "self_service"},
        )

    return {"message": "Password changed successfully"}


@router.delete("/{user_id}")
def deactivate_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Deactivate a user (Admin only). The is_active change is audit-logged.

    Every live API token the user holds is revoked in the same transaction
    (reason ``user deactivated``, actor = this Admin, one ``API_TOKEN_REVOKED``
    trail each) -- deactivation RETIRES a bot's credential, it never pauses it,
    so a later reactivation restores the account and no token. The response
    carries how many were revoked. An export authorization is revoked the same way
    (one ``EXPORT_AUTHORIZATION_REVOKE`` row; ``export_authorization_revoked`` in the
    response), and reactivation does not restore it. So is an engineering authorization (one
    ``ENGINEERING_AUTHORIZATION_REVOKE`` row; ``engineering_authorization_revoked``).
    """
    if user_id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot deactivate yourself")

    user = db.query(User).filter(User.id == user_id, User.company_id == company_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    require_manageable_user(current_user, user)

    old_status = "active" if user.is_active else "inactive"
    with atomic_security_write(db):
        user.is_active = False
        audit.log_required(
            action="STATUS_CHANGE",
            resource_type="user",
            resource_id=user.id,
            resource_identifier=user.employee_id,
            old_values={"status": old_status},
            new_values={"status": "inactive"},
        )
        revoked = api_token_service.revoke_api_tokens_for_user(
            db,
            company_id=company_id,
            user_id=user.id,
            revoked_by=current_user.id,
            reason=api_token_service.DEACTIVATION_REVOKE_REASON,
            audit=required_security_audit(audit),
        )
        export_revoked = revoke_export_authorization_for_deactivation(audit, user)
        engineering_revoked = revoke_engineering_authorization_for_deactivation(audit, user)

    return {
        "message": "User deactivated",
        "api_tokens_revoked": len(revoked),
        "export_authorization_revoked": export_revoked,
        "engineering_authorization_revoked": engineering_revoked,
    }


@router.post("/{user_id}/activate")
def activate_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Reactivate a user (Admin only). The is_active change is audit-logged.

    Restores the account, never a credential: the user's API tokens were revoked
    at deactivation and stay revoked -- mint a new one if the bot is coming back.
    """
    user = db.query(User).filter(User.id == user_id, User.company_id == company_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    require_manageable_user(current_user, user)

    old_status = "active" if user.is_active else "inactive"
    with atomic_security_write(db):
        user.is_active = True
        audit.log_required(
            action="STATUS_CHANGE",
            resource_type="user",
            resource_id=user.id,
            resource_identifier=user.employee_id,
            old_values={"status": old_status},
            new_values={"status": "active"},
        )

    return {"message": "User activated"}


@router.post("/{user_id}/unlock")
def unlock_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Clear a failed-login lockout (Admin only).

    After 5 failed logins the auth endpoints set ``locked_until`` 30 minutes out and
    refuse further attempts with "contact administrator" — but the clear sites in
    auth.py sit AFTER the lock check, so without this endpoint the only remedy is
    waiting out the timer. Unlock resets ``failed_login_attempts`` and clears
    ``locked_until``. The audit row is truthful about the prior state: a lock still
    in force (``locked_until`` in the future, the auth.py predicate) is logged as a
    STATUS_CHANGE (locked -> unlocked); clearing only RESIDUAL state — an expired
    lock, or failed attempts that never reached one — is logged as an UPDATE of the
    two fields, because no lockout status actually changed. Idempotent: unlocking a
    user with no lock state at all returns 200 and writes NO audit row (no
    fabricated status changes). Existing platform accounts require platform authority;
    lock state and required audit evidence commit together or roll back (503 on audit loss).
    """
    user = db.query(User).filter(User.id == user_id, User.company_id == company_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    require_manageable_user(current_user, user)

    had_lock_state = bool(user.failed_login_attempts) or user.locked_until is not None
    if not had_lock_state:
        return {"message": "User is not locked"}

    prior_locked_until = user.locked_until
    prior_failed_attempts = user.failed_login_attempts
    audit = required_security_audit(audit)
    with atomic_security_write(db):
        user.failed_login_attempts = 0
        user.locked_until = None
        identifier = user.employee_id or user.email
        was_locked_out = prior_locked_until is not None and prior_locked_until > datetime.utcnow()
        if was_locked_out:
            audit.log_status_change(
                "user",
                user.id,
                identifier,
                "locked",
                "unlocked",
                description=f"Cleared failed-login lockout for user {identifier}",
                extra_data={
                    "failed_login_attempts": prior_failed_attempts,
                    "locked_until": (prior_locked_until.isoformat() if prior_locked_until else None),
                },
            )
        else:
            audit.log_update(
                "user",
                user.id,
                identifier,
                old_values={
                    "failed_login_attempts": prior_failed_attempts,
                    "locked_until": (prior_locked_until.isoformat() if prior_locked_until else None),
                },
                new_values={"failed_login_attempts": 0, "locked_until": None},
                description=f"Cleared residual failed-login state for user {identifier} (no lock in force)",
            )

    return {"message": "User unlocked"}


# ---------------------------------------------------------------------------
# Floor PIN administration (AS9100D 8.5.2): the second factor on badge / employee-ID
# sign-on. ``app.core.floor_pin`` holds the rules and the hashing; the sign-on step is in
# ``app.api.endpoints.auth``. A PIN is a credential: never logged, audited or returned.
# ---------------------------------------------------------------------------

_FLOOR_PIN_ROLES = [UserRole.ADMIN, UserRole.MANAGER]
# The accounts a MANAGER may set, reset, clear or unlock a floor PIN for (one definition, in
# ``user_provisioning``, shared with the promotion rule in ``update_user`` / ``approve_user``).
# Every other role -- Admin, Manager, Quality -- carries judgment, and whoever chooses a
# person's PIN can sign in as that person with their badge, so those PINs need an Admin.
_MANAGER_FLOOR_PIN_TARGET_ROLES = MANAGER_FLOOR_PIN_TARGET_ROLES
_MANAGER_FLOOR_PIN_SCOPE_DETAIL = (
    "A Manager can manage floor PINs only for Operator, Supervisor, Shipping and Viewer accounts. "
    "Ask an Admin to manage this account's PIN."
)


def _refuse_api_token_floor_pin_admin(current_user: User) -> None:
    """403 for ANY API token on a floor-PIN route, before anything is read or written.

    Credential administration is a person's act -- an Admin or Manager signed in to the app,
    never a standing machine credential, whatever its role or scope. A crew-station badge
    token never reaches these routes (its path fence keeps it on the shop floor).
    """
    if is_api_token_credential(current_user):
        raise HTTPException(status_code=403, detail=API_TOKEN_FLOOR_PIN_ADMIN)


def _floor_pin_target_or_404(db: Session, user_id: int, company_id: int, current_user: User) -> User:
    """The target user in the ACTIVE company, after the authority checks, or 404 / 403.

    Mirrors the password-reset / unlock routes: tenant-scoped lookup (another company's user
    is a 404, never a 403), then ``require_manageable_user`` (a platform account's credentials
    are platform authority). One rule more, because a badge plus a PIN the caller chose is a
    sign-on: a MANAGER manages PINs only for Operator / Supervisor / Shipping / Viewer
    accounts (``_MANAGER_FLOOR_PIN_TARGET_ROLES``), so a Manager can never take over an
    Admin's, another Manager's or a Quality user's badge identity. An Admin (or a stored
    platform principal) manages any tenant account's PIN.
    """
    user = db.query(User).filter(User.id == user_id, User.company_id == company_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    require_manageable_user(current_user, user)
    actor_is_admin = current_user.is_superuser or current_user.role in (UserRole.ADMIN, UserRole.PLATFORM_ADMIN)
    if not actor_is_admin and (user.is_superuser or user.role not in _MANAGER_FLOOR_PIN_TARGET_ROLES):
        raise HTTPException(status_code=403, detail=_MANAGER_FLOOR_PIN_SCOPE_DETAIL)
    return user


@router.put("/{user_id}/floor-pin", response_model=UserResponse, summary="Set or reset a user's floor PIN")
def set_user_floor_pin(
    user_id: int,
    payload: FloorPinSet,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_FLOOR_PIN_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Set or replace the floor PIN a user must enter at badge / employee-ID sign-on (Admin or Manager).

    The PIN is 4 to 6 digits and may not be one digit repeated (0000), a straight run up or
    down (1234, 4321), or the user's own employee ID / the last digits of their badge; a
    broken rule is **422** naming the rule (never the PIN). Setting a PIN also clears the
    wrong-PIN count and any PIN lock, and the ``floor_pin_reset_required`` flag a promotion
    left. From then on ``POST /auth/employee-login``
    and the crew-station badge mint challenge that badge for the PIN, and every existing
    ``["badge", "pin"]`` session of this user -- it verified the OLD PIN -- is refused **401**
    ``floor_pin_reauth_required`` at its next request or refresh.

    Only a person signed in to the app does this: ANY API token is refused **403** before
    anything is read, and the route is not an MCP tool. The target must be in the active
    company (**404** otherwise); a platform account needs a platform administrator, and a
    Manager may manage only Operator, Supervisor, Shipping and Viewer accounts -- an Admin's,
    a Manager's or a Quality user's PIN needs an Admin (**403**). Recorded as a required
    ``FLOOR_PIN_SET`` audit row
    -- never the PIN or its hash -- in the same transaction (**503**, nothing saved, if it
    cannot be written). Returns the user record with ``has_floor_pin`` / ``floor_pin_set_at``.
    """
    _refuse_api_token_floor_pin_admin(current_user)
    user = _floor_pin_target_or_404(db, user_id, company_id, current_user)
    try:
        pin = validate_floor_pin(payload.pin, employee_id=user.employee_id)
    except FloorPinRuleError as exc:
        # The rule's own text; the value is never part of it.
        raise HTTPException(status_code=422, detail=str(exc)) from None

    now = datetime.utcnow()
    replaced_existing = user.has_floor_pin
    cleared_lock = user.floor_pin_locked_until is not None and user.floor_pin_locked_until > now
    cleared_reset_required = bool(user.floor_pin_reset_required)
    identifier = user.employee_id or user.email
    with atomic_security_write(db):
        user.floor_pin_hash = hash_floor_pin(pin)
        # A new set time is what ends every session that verified the old PIN (their ``pst``).
        user.floor_pin_set_at = now
        user.floor_pin_failed_attempts = 0
        user.floor_pin_locked_until = None
        user.floor_pin_reset_required = False
        # No old/new values: the PIN hash must never enter the audit log.
        audit.log_required(
            action="FLOOR_PIN_SET",
            resource_type="user",
            resource_id=user.id,
            resource_identifier=identifier,
            description=f"{'Reset' if replaced_existing else 'Set'} floor PIN for user {identifier}",
            extra_data={
                "source": "admin_set",
                "replaced_existing_pin": replaced_existing,
                "cleared_pin_lockout": cleared_lock,
                "cleared_pin_reset_required": cleared_reset_required,
            },
        )
    db.refresh(user)
    return user


@router.delete("/{user_id}/floor-pin", response_model=UserResponse, summary="Clear a user's floor PIN")
def clear_user_floor_pin(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_FLOOR_PIN_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Remove a user's floor PIN, and with it every PIN lock and the reset flag (Admin or Manager).

    Afterwards the badge signs in without a PIN -- unless the company requires one
    (``require_floor_pin``), in which case badge sign-on is refused **403**
    ``floor_pin_not_set`` until a new PIN is set. Clearing also lifts any PIN lock and the
    ``floor_pin_reset_required`` flag a promotion left: an explicit decision to
    let that person sign in on the badge alone. Every existing ``["badge", "pin"]`` session of
    the user is refused **401** ``floor_pin_reauth_required`` at its next request or refresh.
    Idempotent: a user with no PIN and no PIN lock or reset state is returned unchanged and
    nothing is recorded.

    Same authority as setting a PIN: no API token (**403**), not an MCP tool, the target in
    the active company (**404**), platform accounts need a platform administrator, and a
    Manager may manage only Operator, Supervisor, Shipping and Viewer accounts (**403**).
    Recorded as a required ``FLOOR_PIN_CLEARED`` audit row
    (**503**, nothing saved, if it cannot be written). Returns the user record.
    """
    _refuse_api_token_floor_pin_admin(current_user)
    user = _floor_pin_target_or_404(db, user_id, company_id, current_user)

    had_pin = user.has_floor_pin
    had_lock_state = bool(user.floor_pin_failed_attempts) or user.floor_pin_locked_until is not None
    had_reset_required = bool(user.floor_pin_reset_required)
    if not had_pin and not had_lock_state and not had_reset_required and user.floor_pin_set_at is None:
        return user

    now = datetime.utcnow()
    cleared_lock = user.floor_pin_locked_until is not None and user.floor_pin_locked_until > now
    identifier = user.employee_id or user.email
    with atomic_security_write(db):
        user.floor_pin_hash = None
        user.floor_pin_set_at = None
        user.floor_pin_failed_attempts = 0
        user.floor_pin_locked_until = None
        user.floor_pin_reset_required = False
        audit.log_required(
            action="FLOOR_PIN_CLEARED",
            resource_type="user",
            resource_id=user.id,
            resource_identifier=identifier,
            description=f"Cleared floor PIN for user {identifier}",
            extra_data={
                "source": "admin_clear",
                "had_pin": had_pin,
                "cleared_pin_lockout": cleared_lock,
                "cleared_pin_reset_required": had_reset_required,
            },
        )
    db.refresh(user)
    return user


@router.post(
    "/{user_id}/floor-pin/unlock",
    response_model=UserResponse,
    summary="Unlock a user's floor PIN after too many wrong tries",
)
def unlock_user_floor_pin(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_FLOOR_PIN_ROLES)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Lift a floor-PIN lock, keeping the PIN (Admin or Manager).

    Wrong PINs are cumulative until a correct PIN, and every 5th locks the badge's PIN for longer
    (``floor_pin_locked_until``): 15 minutes, 2 hours, 24 hours, 48 hours, 96 hours, then 7 days
    per further 5. Every lock expires on its own; one of 24 hours or more alerts the company's
    Admins (``floor_pin_lockout``), and this is how they lift it early. It clears the lock and
    the wrong-PIN count so the person can sign in with their existing PIN right away; the PIN
    itself is unchanged and sessions that verified it carry on (to replace it, use
    ``PUT /users/{user_id}/floor-pin``). A no-op when no lock is in force: **200** with the user
    record, nothing written, nothing recorded. The password-login lockout is separate
    (``POST /users/{user_id}/unlock``).

    Same authority as setting a PIN: no API token (**403**), not an MCP tool, the target in
    the active company (**404**), platform accounts need a platform administrator, and a
    Manager may manage only Operator, Supervisor, Shipping and Viewer accounts (**403**).
    Recorded as a required ``FLOOR_PIN_UNLOCKED`` audit row (**503**, nothing saved, if it
    cannot be written). Returns the user record.
    """
    _refuse_api_token_floor_pin_admin(current_user)
    user = _floor_pin_target_or_404(db, user_id, company_id, current_user)

    now = datetime.utcnow()
    prior_locked_until = user.floor_pin_locked_until
    if prior_locked_until is None or prior_locked_until <= now:
        return user

    prior_attempts = user.floor_pin_failed_attempts or 0
    identifier = user.employee_id or user.email
    with atomic_security_write(db):
        user.floor_pin_failed_attempts = 0
        user.floor_pin_locked_until = None
        audit.log_required(
            action="FLOOR_PIN_UNLOCKED",
            resource_type="user",
            resource_id=user.id,
            resource_identifier=identifier,
            description=f"Cleared floor PIN lockout for user {identifier}",
            extra_data={
                "source": "admin_unlock",
                "floor_pin_locked_until": prior_locked_until.isoformat(),
                "floor_pin_failed_attempts": prior_attempts,
            },
        )
    db.refresh(user)
    return user


# ---------------------------------------------------------------------------
# Export authorization (AS9100D 7.5.3.1 / 7.5.3.2, migration 131): the only thing that opens
# an ``export_controlled`` document (``app.services.document_access``). No role bypasses it.
# ---------------------------------------------------------------------------


@router.put(
    "/{user_id}/export-authorization",
    response_model=UserResponse,
    summary="Grant or revoke a user's export authorization",
)
def set_user_export_authorization(
    user_id: int,
    payload: ExportAuthorizationUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Grant or revoke a user's export authorization (Admin only), with a required reason.

    An export-authorized user may open ``export_controlled`` documents of their OWN company;
    nobody else may, whatever their role (Admin, superuser and Platform Admin included), and a
    platform account's grant never carries into a tenant it switches into. A grant stamps
    ``export_authorized_at`` / ``export_authorized_by``; a revoke clears them. Deactivating the
    user revokes it too, and reactivation does not restore it. **409** when the user is already
    in the requested state (judged on the locked user row). Only a person signed in to the app does this: ANY API
    token is refused **403** before anything is read, and the route is not an MCP tool. The
    target must be in the active company (**404** otherwise), and a platform account needs a
    platform administrator (**403**). Recorded as a required audit row with the old and new value
    and the reason, in the same transaction (**503**, nothing saved, if it cannot be written).
    Returns the user record.
    """
    if is_api_token_credential(current_user):
        raise HTTPException(status_code=403, detail=API_TOKEN_EXPORT_AUTHORIZATION)
    # Row-locked before the no-op check, so two concurrent grants (or a grant racing a
    # revoke) serialize and the second sees the first's result.
    user = (
        db.query(User)
        .filter(User.id == user_id, User.company_id == company_id)
        .with_for_update()
        .populate_existing()
        .first()
    )
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    require_manageable_user(current_user, user)
    granting = payload.export_authorized
    if bool(user.export_authorized) == granting:
        raise HTTPException(
            status_code=409,
            detail="The user is already export-authorized" if granting else "The user is not export-authorized",
        )

    old_values = {"export_authorized": bool(user.export_authorized)}
    previous_grant = {
        "export_authorized_at": user.export_authorized_at.isoformat() + "Z" if user.export_authorized_at else None,
        "export_authorized_by": user.export_authorized_by,
    }
    with atomic_security_write(db):
        user.export_authorized = granting
        user.export_authorized_at = datetime.utcnow() if granting else None
        user.export_authorized_by = current_user.id if granting else None
        audit_user_update(
            audit,
            user,
            old_values,
            action="EXPORT_AUTHORIZATION_GRANT" if granting else "EXPORT_AUTHORIZATION_REVOKE",
            description=(f"{'Granted' if granting else 'Revoked'} export authorization for user {user.employee_id}"),
            extra_data={"reason": payload.reason, **({} if granting else {"revoked_grant": previous_grant})},
        )
    db.refresh(user)
    return user


# ---------------------------------------------------------------------------
# Engineering authorization (migration 140, plan decision D17): a per-user grant, on top of the
# role, to do engineering work (part revisions, ECO writes, document upload / new document
# revision) without the Manager role. The predicate is
# ``app.services.engineering_access.has_engineering_grant``; it only ever ADDS, and it does not
# widen which documents the user may open.
# ---------------------------------------------------------------------------


@router.put(
    "/{user_id}/engineering-authorization",
    response_model=UserResponse,
    summary="Grant or revoke a user's engineering authorization",
)
def set_user_engineering_authorization(
    user_id: int,
    payload: EngineeringAuthorizationUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role([UserRole.ADMIN])),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Grant or revoke a user's engineering authorization (Admin only), with a required reason.

    An engineering-authorized user may, on top of their role, bump a part's revision, write
    engineering change orders and upload documents (including a new document revision) in their
    OWN company -- signed in to the app as themselves; their API tokens never carry it, and a
    platform account's grant never carries into a tenant it switches into. It does not widen
    which documents they may open. A grant stamps ``engineering_authorized_at`` /
    ``engineering_authorized_by``; a revoke clears them. Deactivating the user revokes it too,
    and reactivation does not restore it. **409** when the user is already in the requested state
    (judged on the locked user row). Only a person signed in to the app does this: ANY API token is
    refused **403** before anything is read, and the route is not an MCP tool. The target must be
    in the active company (**404** otherwise), and a platform account needs a platform
    administrator (**403**). Recorded as a required audit row with the old and new value and the
    reason, in the same transaction (**503**, nothing saved, if it cannot be written). Returns the
    user record.
    """
    if is_api_token_credential(current_user):
        raise HTTPException(status_code=403, detail=API_TOKEN_ENGINEERING_AUTHORIZATION)
    # Row-locked before the no-op check, so two concurrent grants (or a grant racing a
    # revoke) serialize and the second sees the first's result.
    user = (
        db.query(User)
        .filter(User.id == user_id, User.company_id == company_id)
        .with_for_update()
        .populate_existing()
        .first()
    )
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    require_manageable_user(current_user, user)
    granting = payload.engineering_authorized
    if bool(user.engineering_authorized) == granting:
        raise HTTPException(
            status_code=409,
            detail=(
                "The user is already engineering-authorized" if granting else "The user is not engineering-authorized"
            ),
        )

    old_values = {"engineering_authorized": bool(user.engineering_authorized)}
    previous_grant = {
        "engineering_authorized_at": (
            user.engineering_authorized_at.isoformat() + "Z" if user.engineering_authorized_at else None
        ),
        "engineering_authorized_by": user.engineering_authorized_by,
    }
    with atomic_security_write(db):
        user.engineering_authorized = granting
        user.engineering_authorized_at = datetime.utcnow() if granting else None
        user.engineering_authorized_by = current_user.id if granting else None
        audit_user_update(
            audit,
            user,
            old_values,
            action="ENGINEERING_AUTHORIZATION_GRANT" if granting else "ENGINEERING_AUTHORIZATION_REVOKE",
            description=(
                f"{'Granted' if granting else 'Revoked'} engineering authorization for user {user.employee_id}"
            ),
            extra_data={"reason": payload.reason, **({} if granting else {"revoked_grant": previous_grant})},
        )
    db.refresh(user)
    return user
