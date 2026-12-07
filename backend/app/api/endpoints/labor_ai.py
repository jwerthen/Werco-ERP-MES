"""Labor AI: its settings, what it would do now, what it did, and what it has learned.

Labor AI is a deterministic statistical learner (no language model) that learns how long work
takes from the shop's own labor history -- every operation, not just laser nests -- and uses it
to suggest the clock-out of a forgotten clock, approve plausible labor and fill blank estimates.
Its writes are the system actor's (``app/services/labor_ai_sweep_service.py``); these routes
configure it and read it. The settings write and Run now are an Admin's decision made in the
app: every API token is refused 403 (``API_TOKEN_LABOR_AI_SETTINGS``) and neither is an MCP
tool. The path is outside the kiosk prefixes, so a badge-minted kiosk token never reaches it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.api.audit_guard import required_audit
from app.api.deps import get_audit_service, get_current_company_id, get_db, require_role
from app.core.credentials import API_TOKEN_LABOR_AI_SETTINGS, is_api_token_credential, is_interactive_person
from app.models.labor_ai import LaborTimeStandard
from app.models.user import User, UserRole
from app.models.work_center import WorkCenter
from app.schemas.labor_ai import (
    LABOR_STANDARD_GROUP_KINDS,
    LaborAiFillSummary,
    LaborAiPreviewResponse,
    LaborAiRunResponse,
    LaborAiSettingsResponse,
    LaborAiSettingsUpdate,
    LaborAiSummaryResponse,
    LaborStandardGroupLiteral,
    LaborStandardKindLiteral,
    LaborTimeStandardListResponse,
    LaborTimeStandardOut,
)
from app.services import labor_ai_sweep_service
from app.services.audit_service import AuditService
from app.services.labor_ai_settings_service import (
    LABOR_AI_CRON_JOB_NAMES,
    LABOR_AI_SETTINGS_AUDIT_DETAIL,
    LaborAiSettingsSnapshot,
    get_settings,
    update_settings,
)
from app.services.labor_ai_state_service import LABOR_AI_BUSY_DETAIL, acquire_lease, release_lease, renew_lease
from app.services.labor_review_service import LABOR_REVIEW_ROLES
from app.services.labor_shift import single_job_work_center_ids
from app.services.labor_standards_service import totals_from_samples

router = APIRouter()

_ADMIN = [UserRole.ADMIN]
_PREVIEW_ROLES = [UserRole.ADMIN, UserRole.MANAGER]


def _refuse_non_person(current_user: User) -> None:
    """The settings write and Run now are an Admin's decision, signed in to the app as themselves."""
    if is_api_token_credential(current_user) or not is_interactive_person(current_user):
        raise HTTPException(status_code=403, detail=API_TOKEN_LABOR_AI_SETTINGS)


def _settings_response(db: Session, company_id: int, snapshot: LaborAiSettingsSnapshot) -> LaborAiSettingsResponse:
    updated_by_name = None
    if snapshot.updated_by is not None:
        person = db.query(User).filter(User.id == snapshot.updated_by, User.company_id == company_id).first()
        if person is not None:
            updated_by_name = f"{person.first_name or ''} {person.last_name or ''}".strip() or None
    wc_ids = sorted(single_job_work_center_ids(db, company_id, snapshot))
    work_centers = (
        db.query(WorkCenter.id, WorkCenter.name)
        .filter(WorkCenter.company_id == company_id, WorkCenter.id.in_(wc_ids))
        .order_by(WorkCenter.name, WorkCenter.id)
        .all()
        if wc_ids
        else []
    )
    values: Dict[str, Any] = snapshot.as_dict()
    values["learning_break_windows"] = values.get("learning_break_windows") or []
    return LaborAiSettingsResponse(
        version=snapshot.version,
        **values,
        auto_close_enabled_at=snapshot.auto_close_enabled_at,
        updated_by=snapshot.updated_by,
        updated_by_name=updated_by_name,
        updated_at=snapshot.updated_at,
        effective_single_job_work_centers=[{"id": wc_id, "name": name} for wc_id, name in work_centers],
        state=labor_ai_sweep_service.state_out(db, company_id),
        cron_job_names=list(LABOR_AI_CRON_JOB_NAMES),
    )


@router.get("/settings", response_model=LaborAiSettingsResponse)
def get_labor_ai_settings(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(LABOR_REVIEW_ROLES)),
    company_id: int = Depends(get_current_company_id),
):
    """Read the company's Labor AI settings (``version`` 0 = never saved; the defaults apply).

    Also returns the work centers where clocking in to the next job ends the previous one
    (``effective_single_job_work_centers``: the Admin's list, or none when no list is set), when
    Labor AI last learned and swept (``state``; ``sweep_stale`` when the sweep has not run for an
    hour) and the background job names. Admin, Manager, Supervisor and Quality. Read-only:
    writes nothing.
    """
    return _settings_response(db, company_id, get_settings(db, company_id))


@router.put("/settings", response_model=LaborAiSettingsResponse)
def update_labor_ai_settings(
    payload: LaborAiSettingsUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_ADMIN)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Change the Labor AI settings at the ``version`` the Admin read (send 0 to create them).

    Admin only, signed in to the app as themselves: an API token is refused 403. Refused before
    anything is saved: 409 when the settings changed since they were read; 422 a value out of
    range or a work center that is not an active work center of the company. Turning automatic
    close on records when it was turned on, so clocks that were already due stay with a person.
    One audit row with the old and new values is required: 503 and nothing saved when it cannot
    be written. Not an MCP tool.
    """
    _refuse_non_person(current_user)
    with required_audit(db, LABOR_AI_SETTINGS_AUDIT_DETAIL):
        update_settings(db, company_id, actor=current_user, audit=audit, payload=payload)
    db.commit()
    return _settings_response(db, company_id, get_settings(db, company_id))


@router.get("/preview", response_model=LaborAiPreviewResponse)
def get_labor_ai_preview(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_PREVIEW_ROLES)),
    company_id: int = Depends(get_current_company_id),
):
    """What Labor AI would do right now if its automation were on, and how its suggestions compare.

    Counts the forgotten clocks it would close now (and how many of those rest on hard evidence:
    the next clock-in on the same single-job machine, or the operator's own "I already stopped"),
    the entries it would approve, the clocks already due that would stay with a person, the
    entries that need a person, its shadow (would-have) actions over the last 7 days, and the
    gap between its suggested clock-outs and the times people set (null below 20 comparisons).
    Admin and Manager. Read-only: writes nothing.
    """
    return labor_ai_sweep_service.preview(db, company_id)


@router.post("/run", response_model=LaborAiRunResponse)
def run_labor_ai(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(_ADMIN)),
    company_id: int = Depends(get_current_company_id),
    audit: AuditService = Depends(get_audit_service),
):
    """Run Labor AI now for this company: learn, fill estimates, then sweep (no notifications sent).

    Admin only, signed in to the app as themselves: an API token is refused 403. 409 when Labor
    AI is already running for the company, or when another run takes over mid-pass: then what
    already ran (the learn, and maybe the estimates) is saved and audited, and the 409's detail
    says so. Everything it writes carries the usual Labor AI audit rows, marked as run by this
    Admin. Not an MCP tool.
    """
    _refuse_non_person(current_user)
    from app.services.labor_estimate_fill_service import nightly_pass
    from app.services.labor_standards_service import learn_company

    settings = get_settings(db, company_id)
    now = datetime.utcnow()
    token = acquire_lease(db, company_id, "run_now", now=now)
    if token is None:
        raise HTTPException(status_code=409, detail=LABOR_AI_BUSY_DETAIL)
    # The phase after which the lease was lost (a long pass let a cron take it): what ran up to
    # there is committed, so the answer says so and the audit row is still written.
    stopped_after: Optional[str] = None
    try:
        learned = learn_company(
            db, company_id, now=now, trigger="run_now", triggered_by=current_user.id, lease_token=token
        )
        response = LaborAiRunResponse(learned=learned.as_summary(), disabled=not settings.enabled)
        # Renew between phases: a long learn must not let a cron take the lease and run
        # alongside the rest of this pass.
        if settings.enabled and not renew_lease(db, company_id, token):
            stopped_after = "learn"
        elif settings.enabled:
            fill = nightly_pass(db, company_id, now=now)
            response.fill = LaborAiFillSummary(
                filled=fill.filled,
                refreshed=fill.refreshed,
                skipped_no_standard=fill.skipped_no_standard,
                skipped_stale=fill.skipped_stale,
                skipped_audit=fill.skipped_audit,
                skipped_ineligible=fill.skipped_ineligible,
                disabled=fill.disabled,
            )
            if not renew_lease(db, company_id, token):
                stopped_after = "estimates"
            else:
                sweep = labor_ai_sweep_service.run_sweep(
                    db, company_id, now=now, trigger="run_now", triggered_by=current_user.id, lease_token=token
                )
                response.sweep = sweep.as_summary()
                response.disabled = sweep.disabled
    finally:
        release_lease(db, company_id, token)
    try:
        audit.log(
            action="labor_ai_run_now",
            resource_type="system",
            resource_identifier="labor_ai",
            description="Ran Labor AI now (learn, estimates, sweep)",
            extra_data={
                "learned": response.learned.model_dump() if response.learned is not None else None,
                "sweep": response.sweep,
                "disabled": response.disabled,
                "stopped_after": stopped_after,
            },
            company_id=company_id,
        )
        db.commit()
    except Exception:  # noqa: BLE001 - the person's Run now row is best-effort
        db.rollback()
    if stopped_after is not None:
        raise HTTPException(status_code=409, detail=labor_ai_run_stopped_detail(stopped_after))
    return response


def labor_ai_run_stopped_detail(stopped_after: str) -> str:
    """The 409 for a Run now whose lease was taken mid-pass: what ran is saved, the rest did not run."""
    done = "Labor AI learned the standards" if stopped_after == "learn" else "Labor AI learned and filled estimates"
    return f"{done} (saved), then stopped: another Labor AI run took over. Try again in a few minutes to sweep."


@router.get("/summary", response_model=LaborAiSummaryResponse)
def get_labor_ai_summary(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(LABOR_REVIEW_ROLES)),
    company_id: int = Depends(get_current_company_id),
):
    """Labor AI at a glance: its switches, what needs a person now, the last 7 days, what it learned.

    ``needs_review_open`` / ``needs_review_closed`` / ``ready_to_approve`` count today's entries
    by Labor AI's verdict; ``last_7_days`` counts its automatic and shadow actions and what
    people did with them (``accepted`` = a suggestion taken as-is, ``edited`` = a different time
    set); ``standards`` counts the learned time standards. Admin, Manager, Supervisor and
    Quality. Read-only: writes nothing.
    """
    return labor_ai_sweep_service.summary(db, company_id)


@router.get("/standards", response_model=LaborTimeStandardListResponse)
def list_labor_time_standards(
    key_kind: Optional[LaborStandardKindLiteral] = Query(None, description="Only this kind of standard."),
    key_group: Optional[LaborStandardGroupLiteral] = Query(
        None,
        description=(
            "Only this group: nest (a laser program or file at one laser), laser_sheet (a sheet size or whole "
            "laser), part (a part's operation), work_center (clock length)."
        ),
    ),
    work_center_id: Optional[int] = Query(None),
    q: Optional[str] = Query(None, max_length=100, description="Text in the standard's label or CNC program."),
    min_jobs: Optional[int] = Query(None, ge=0, description="Only standards learned from at least this many jobs."),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_role(LABOR_REVIEW_ROLES)),
    company_id: int = Depends(get_current_company_id),
):
    """List the learned time standards, most recently fed first.

    A standard is how long one kind of work takes, learned from finished jobs: a laser program,
    a sheet of one material and thickness on one laser, a part's operation at one work center,
    or a work center's typical clock length. Admin, Manager, Supervisor and Quality. Read-only.
    """
    query = (
        db.query(LaborTimeStandard, WorkCenter.name)
        .outerjoin(
            WorkCenter,
            (WorkCenter.id == LaborTimeStandard.work_center_id) & (WorkCenter.company_id == company_id),
        )
        .filter(LaborTimeStandard.company_id == company_id)
    )
    if key_kind is not None:
        query = query.filter(LaborTimeStandard.key_kind == key_kind)
    if key_group is not None:
        query = query.filter(LaborTimeStandard.key_kind.in_(LABOR_STANDARD_GROUP_KINDS[key_group]))
    if work_center_id is not None:
        query = query.filter(LaborTimeStandard.work_center_id == work_center_id)
    if min_jobs is not None:
        query = query.filter(LaborTimeStandard.n_jobs >= min_jobs)
    if q:
        pattern = f"%{q.strip()}%"
        query = query.filter(or_(LaborTimeStandard.label.ilike(pattern), LaborTimeStandard.cnc_number.ilike(pattern)))
    total = query.count()
    rows = (
        query.order_by(
            LaborTimeStandard.last_sample_at.is_(None),
            LaborTimeStandard.last_sample_at.desc(),
            LaborTimeStandard.id,
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    items: List[LaborTimeStandardOut] = []
    for row, wc_name in rows:
        out = LaborTimeStandardOut.model_validate(row, from_attributes=True)
        hours_total, units_total, totals_jobs = totals_from_samples(row.samples)
        items.append(
            out.model_copy(
                update={
                    "work_center_name": wc_name,
                    "hours_total": round(hours_total, 4) if hours_total is not None else None,
                    "units_total": units_total,
                    "totals_jobs": totals_jobs,
                    "pooled_hours_per_unit": (
                        round(hours_total / units_total, 6) if hours_total is not None and units_total else None
                    ),
                }
            )
        )
    return LaborTimeStandardListResponse(
        items=items, total=total, page=page, page_size=page_size, has_next=page * page_size < total
    )
