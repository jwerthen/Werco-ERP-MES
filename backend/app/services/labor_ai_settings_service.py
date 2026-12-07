"""Labor AI settings: the defaults, the read, the per-action re-read, and the ONE audited writer.

A company without a ``labor_ai_settings`` row runs on ``LABOR_AI_DEFAULTS`` (learning,
suggestions, prompts, alerts and estimate fill ON; automatic approve / close OFF, i.e.
shadow mode). The row is written ONLY by :func:`update_settings` (``PUT /labor-ai/settings``,
an Admin signed in): compare-and-swap on ``version``, the row taken ``FOR UPDATE``, and one
REQUIRED ``labor_ai_settings_update`` audit row. No background job ever writes it --
bookkeeping lives in ``labor_ai_state``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.labor_ai import LaborAiSettings
from app.models.user import User
from app.models.work_center import WorkCenter
from app.services.audit_service import AuditService

# THE defaults. The model's column defaults mirror these; a unit test asserts they are equal.
LABOR_AI_DEFAULTS: Dict[str, Any] = {
    "enabled": True,
    "operator_prompts": True,
    "supervisor_alerts": True,
    "fill_estimates": True,
    "auto_approve": False,
    "auto_close": False,
    "single_job_work_center_ids": None,
    "auto_close_grace_minutes": 240,
    "still_working_hold_minutes": 120,
    "auto_approve_after_hours": 24.0,
    "learning_break_windows": None,
}

SETTING_FIELDS: Tuple[str, ...] = tuple(LABOR_AI_DEFAULTS)
AUTOMATION_FIELDS: Tuple[str, ...] = ("auto_close", "auto_approve")
# The two settings where an explicit null MEANS something (no single-job work center / no windows).
NULLABLE_FIELDS: Tuple[str, ...] = ("single_job_work_center_ids", "learning_break_windows")

# The ARQ cron names an operator must allowlist in WORKER_CRON_JOBS (P3 registers them).
LABOR_AI_CRON_JOB_NAMES: Tuple[str, ...] = (
    "labor_ai_sweep_job",
    "learn_labor_standards_job",
    "labor_ai_daily_summary_job",
)

LABOR_AI_SETTINGS_STALE_DETAIL = "The Labor AI settings were changed by someone else. Reload them and try again."
LABOR_AI_SETTINGS_AUDIT_DETAIL = (
    "The audit record for the Labor AI settings could not be saved; nothing was changed. Retry."
)
LABOR_AI_SETTINGS_UNKNOWN_WORK_CENTER_DETAIL = (
    "single_job_work_center_ids must name active work centers of this company: {ids} do not."
)


@dataclass(frozen=True)
class LaborAiSettingsSnapshot:
    """An immutable view of a company's Labor AI settings (the defaults when no row exists)."""

    version: int
    enabled: bool
    operator_prompts: bool
    supervisor_alerts: bool
    fill_estimates: bool
    auto_approve: bool
    auto_close: bool
    single_job_work_center_ids: Optional[Tuple[int, ...]]
    auto_close_grace_minutes: int
    still_working_hold_minutes: int
    auto_approve_after_hours: float
    learning_break_windows: Tuple[Dict[str, int], ...]
    auto_close_enabled_at: Optional[datetime] = None
    updated_by: Optional[int] = None
    updated_at: Optional[datetime] = None
    exists: bool = False

    def as_dict(self) -> Dict[str, Any]:
        """The setting values (no bookkeeping), JSON-friendly."""
        return {
            "enabled": self.enabled,
            "operator_prompts": self.operator_prompts,
            "supervisor_alerts": self.supervisor_alerts,
            "fill_estimates": self.fill_estimates,
            "auto_approve": self.auto_approve,
            "auto_close": self.auto_close,
            "single_job_work_center_ids": (
                list(self.single_job_work_center_ids) if self.single_job_work_center_ids is not None else None
            ),
            "auto_close_grace_minutes": self.auto_close_grace_minutes,
            "still_working_hold_minutes": self.still_working_hold_minutes,
            "auto_approve_after_hours": self.auto_approve_after_hours,
            "learning_break_windows": [dict(window) for window in self.learning_break_windows] or None,
        }


def _windows(value: Optional[Iterable]) -> Tuple[Dict[str, int], ...]:
    windows = []
    for window in value or ():
        if hasattr(window, "model_dump"):
            window = window.model_dump()
        windows.append({"start_minute": int(window["start_minute"]), "minutes": int(window["minutes"])})
    return tuple(windows)


def _ids(value: Optional[Iterable]) -> Optional[Tuple[int, ...]]:
    if value is None:
        return None
    return tuple(sorted(int(v) for v in value))


def default_settings() -> LaborAiSettingsSnapshot:
    d = LABOR_AI_DEFAULTS
    return LaborAiSettingsSnapshot(
        version=0,
        enabled=d["enabled"],
        operator_prompts=d["operator_prompts"],
        supervisor_alerts=d["supervisor_alerts"],
        fill_estimates=d["fill_estimates"],
        auto_approve=d["auto_approve"],
        auto_close=d["auto_close"],
        single_job_work_center_ids=_ids(d["single_job_work_center_ids"]),
        auto_close_grace_minutes=d["auto_close_grace_minutes"],
        still_working_hold_minutes=d["still_working_hold_minutes"],
        auto_approve_after_hours=float(d["auto_approve_after_hours"]),
        learning_break_windows=_windows(d["learning_break_windows"]),
        exists=False,
    )


def snapshot_from_row(row: LaborAiSettings) -> LaborAiSettingsSnapshot:
    return LaborAiSettingsSnapshot(
        version=int(row.version),
        enabled=bool(row.enabled),
        operator_prompts=bool(row.operator_prompts),
        supervisor_alerts=bool(row.supervisor_alerts),
        fill_estimates=bool(row.fill_estimates),
        auto_approve=bool(row.auto_approve),
        auto_close=bool(row.auto_close),
        single_job_work_center_ids=_ids(row.single_job_work_center_ids),
        auto_close_grace_minutes=int(row.auto_close_grace_minutes),
        still_working_hold_minutes=int(row.still_working_hold_minutes),
        auto_approve_after_hours=float(row.auto_approve_after_hours),
        learning_break_windows=_windows(row.learning_break_windows),
        auto_close_enabled_at=row.auto_close_enabled_at,
        updated_by=row.updated_by,
        updated_at=row.updated_at,
        exists=True,
    )


def _row_query(db: Session, company_id: int):
    return db.query(LaborAiSettings).filter(LaborAiSettings.company_id == company_id)


def get_settings(db: Session, company_id: int) -> LaborAiSettingsSnapshot:
    """The company's settings; the defaults (``version`` 0) when no row exists. Pure read."""
    row = _row_query(db, company_id).first()
    return snapshot_from_row(row) if row is not None else default_settings()


def read_settings_for_action(db: Session, company_id: int) -> Optional[LaborAiSettingsSnapshot]:
    """Re-read the row ``FOR SHARE`` (Postgres; a plain read on SQLite) before an automatic action.

    The PUT takes the row ``FOR UPDATE``, so switching automation off serializes against an
    action in flight. Returns None when no row exists: with no row, automation is OFF.
    """
    query = _row_query(db, company_id)
    if db.get_bind().dialect.name == "postgresql":
        query = query.with_for_update(read=True)
    row = query.populate_existing().first()
    return snapshot_from_row(row) if row is not None else None


def _validate_work_centers(db: Session, company_id: int, ids: List[int]) -> None:
    if not ids:
        return
    found = {
        wc_id
        for (wc_id,) in db.query(WorkCenter.id)
        .filter(
            WorkCenter.company_id == company_id,
            WorkCenter.id.in_(ids),
            WorkCenter.is_active.is_(True),
        )
        .all()
    }
    missing = sorted(set(ids) - found)
    if missing:
        raise HTTPException(
            status_code=422,
            detail=LABOR_AI_SETTINGS_UNKNOWN_WORK_CENTER_DETAIL.format(ids=", ".join(str(i) for i in missing)),
        )


def _insert_if_absent(db: Session, company_id: int, now: datetime, actor_id: Optional[int]) -> int:
    """``INSERT ... ON CONFLICT (company_id) DO NOTHING`` with the defaults; returns rows inserted."""
    values = {
        "company_id": company_id,
        "version": 1,
        **{key: value for key, value in LABOR_AI_DEFAULTS.items()},
        "updated_by": actor_id,
        "updated_at": now,
    }
    table = LaborAiSettings.__table__
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        stmt = pg_insert(table).values(**values).on_conflict_do_nothing(index_elements=["company_id"])
        return int(db.execute(stmt).rowcount or 0)
    if dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        stmt = sqlite_insert(table).values(**values).on_conflict_do_nothing(index_elements=["company_id"])
        return int(db.execute(stmt).rowcount or 0)
    try:
        with db.begin_nested():
            db.execute(insert(table).values(**values))
        return 1
    except IntegrityError:
        return 0


def _snapshot_values(snapshot: LaborAiSettingsSnapshot) -> Dict[str, Any]:
    values = snapshot.as_dict()
    values["version"] = snapshot.version
    values["auto_close_enabled_at"] = (
        snapshot.auto_close_enabled_at.isoformat() if snapshot.auto_close_enabled_at else None
    )
    return values


def update_settings(
    db: Session,
    company_id: int,
    *,
    actor: User,
    audit: AuditService,
    payload: Any,
    now: Optional[datetime] = None,
) -> LaborAiSettings:
    """Apply ``PUT /labor-ai/settings`` (an Admin, interactive person -- the route checks both).

    * ``payload.version == 0`` creates the row (``INSERT ... ON CONFLICT DO NOTHING``); losing
      that race is 409 ``LABOR_AI_SETTINGS_STALE_DETAIL``.
    * otherwise the row is taken ``FOR UPDATE`` and its ``version`` must equal the payload's (409).
    * ``single_job_work_center_ids`` must name active work centers of the company (422).
    * turning ``auto_close`` on -- or turning ``enabled`` back on while ``auto_close`` is on --
      stamps ``auto_close_enabled_at = now`` (the backlog guard); turning ``auto_close`` off
      clears it.
    * one REQUIRED ``labor_ai_settings_update`` audit row with old / new values (raises
      ``AuditWriteError``: the caller wraps this in ``required_audit`` -> rollback + 503).

    Flushes; the caller commits.
    """
    now = now or datetime.utcnow()
    fields_set = set(getattr(payload, "model_fields_set", set()))
    if "single_job_work_center_ids" in fields_set and payload.single_job_work_center_ids is not None:
        _validate_work_centers(db, company_id, list(payload.single_job_work_center_ids))

    if payload.version == 0:
        if _insert_if_absent(db, company_id, now, getattr(actor, "id", None)) == 0:
            raise HTTPException(status_code=409, detail=LABOR_AI_SETTINGS_STALE_DETAIL)
        old = default_settings()
        query = _row_query(db, company_id)
        if db.get_bind().dialect.name == "postgresql":
            query = query.with_for_update()
        row = query.populate_existing().one()
        new_version = 1
    else:
        query = _row_query(db, company_id)
        if db.get_bind().dialect.name == "postgresql":
            query = query.with_for_update()
        row = query.populate_existing().first()
        if row is None or int(row.version) != int(payload.version):
            raise HTTPException(status_code=409, detail=LABOR_AI_SETTINGS_STALE_DETAIL)
        old = snapshot_from_row(row)
        new_version = int(row.version) + 1

    for field_name in SETTING_FIELDS:
        if field_name not in fields_set:
            continue
        value = getattr(payload, field_name)
        if value is None and field_name not in NULLABLE_FIELDS:
            continue  # a null flag or number is "leave it"; the NOT NULL column keeps its value
        if field_name == "learning_break_windows":
            value = [dict(window) for window in _windows(value)] or None
        if field_name == "single_job_work_center_ids":
            value = list(_ids(value)) if value is not None else None
        setattr(row, field_name, value)

    enabled_automation = [name for name in AUTOMATION_FIELDS if bool(getattr(row, name)) and not getattr(old, name)]
    # The backlog guard is anchored to when automatic close became EFFECTIVE (``enabled AND
    # auto_close``), not merely when the ``auto_close`` flag flipped: while the master switch is
    # off the sweep does nothing, so turning it back on must re-stamp, or every clock that became
    # due during the off period would be closed by the first sweep after it.
    if bool(row.auto_close) and (not old.auto_close or (bool(row.enabled) and not old.enabled)):
        row.auto_close_enabled_at = now
    elif not bool(row.auto_close):
        row.auto_close_enabled_at = None
    row.version = new_version
    row.updated_by = getattr(actor, "id", None)
    row.updated_at = now
    db.flush()

    new = snapshot_from_row(row)
    extra: Dict[str, Any] = {"settings_version": new_version}
    if enabled_automation:
        extra["enabled_automation"] = enabled_automation
    audit.log_update(
        resource_type="system",
        resource_id=row.id,
        resource_identifier="labor_ai_settings",
        old_values=_snapshot_values(old),
        new_values=_snapshot_values(new),
        description=f"Updated the Labor AI settings (version {new_version})",
        action="labor_ai_settings_update",
        extra_data=extra,
        required=True,
    )
    return row
