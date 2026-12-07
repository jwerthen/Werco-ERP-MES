"""Labor AI: settings, bookkeeping, learned time standards and the activity ledger (migration 137).

Labor AI is a deterministic statistical learner, not an LLM (owner rulings 2026-12-05,
``docs/LABOR_AI.md``). Four tenant tables, every one ``TenantMixin``:

* ``labor_ai_settings`` -- configuration, one row per company, written ONLY by the audited
  ``PUT /labor-ai/settings`` (``services/labor_ai_settings_service.update_settings``). A
  missing row means the defaults in ``LABOR_AI_DEFAULTS``; no background job ever writes it.
  ``version`` is a manual compare-and-swap integer bumped by that PUT -- deliberately NOT a
  ``version_id_col``.
* ``labor_ai_state`` -- bookkeeping and the per-company lease (``labor_ai_state_service``).
  Never audited: it records when the learner and the sweep last ran, never a business fact.
* ``labor_time_standards`` -- the LEARNED CACHE. Derived data, rebuilt by the learner from
  completed operations and their labor; stale keys are PHYSICALLY deleted (like
  ``ai_usage_events``), so it is deliberately not ``SoftDeleteMixin``. Nothing in it is a
  production record: deleting every row loses nothing the next learn cannot recompute.
* ``labor_ai_decisions`` -- the activity ledger: one row per automatic action, shadow
  (would-have) action and person-reviewed suggestion. The unique key
  ``(company_id, time_entry_id, action, mode)`` is the NEVER-TWICE guarantee for automatic
  actions. ``time_entry_id`` is a plain FK with no cascade: time entries are never physically
  deleted, and ledger evidence must never vanish by cascade.

Mirrors migration ``137_labor_ai`` exactly, including the Postgres RLS / REVOKE DDL
(deny-by-default with zero policies; Supabase roles named only under ``pg_roles`` checks).
"""

import enum
from datetime import datetime

from sqlalchemy import (
    DDL,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    event,
)
from sqlalchemy.types import JSON

from app.db.database import Base
from app.db.mixins import TenantMixin

LEARNER_VERSION = "labor-learner-3"  # 3: per-nest keys at a work center, linear laser, backfill (2026-12-07)


class LaborAiDecisionAction(str, enum.Enum):
    CLOSE = "close"
    APPROVE = "approve"
    CORRECT = "correct"


class LaborAiDecisionMode(str, enum.Enum):
    AUTOMATIC = "automatic"
    SHADOW = "shadow"
    REVIEWED = "reviewed"


class LaborAiDecisionStatus(str, enum.Enum):
    """Ledger status, per mode.

    * automatic: ``applied`` -> ``overridden`` (a person later set the clock-out) / ``reverted``
      (a person unapproved);
    * shadow: ``recorded`` -> ``compared`` (a person later acted; ``final_clock_out`` filled in)
      / ``moot`` (approved or closed with no times to compare);
    * reviewed: ``recorded`` (written inside the person's own correction).
    """

    APPLIED = "applied"
    OVERRIDDEN = "overridden"
    REVERTED = "reverted"
    RECORDED = "recorded"
    COMPARED = "compared"
    MOOT = "moot"


class LaborStandardKind(str, enum.Enum):
    LASER_PROGRAM = "laser_program"
    LASER_FILE = "laser_file"
    LASER_SHEET_WC = "laser_sheet_wc"
    LASER_WC = "laser_wc"
    PART_OP_WC = "part_op_wc"
    PART_OP = "part_op"
    WORK_CENTER = "work_center"


class LaborAiSettings(Base, TenantMixin):
    """Per-company Labor AI configuration. Defaults mirror ``LABOR_AI_DEFAULTS`` (a unit test pins them)."""

    __tablename__ = "labor_ai_settings"
    __table_args__ = (
        UniqueConstraint("company_id", name="uq_labor_ai_settings_company"),
        CheckConstraint("version >= 1", name="ck_labor_ai_settings_version"),
        CheckConstraint(
            "auto_close_grace_minutes >= 60 AND auto_close_grace_minutes <= 720",
            name="ck_labor_ai_settings_auto_close_grace_minutes",
        ),
        CheckConstraint(
            "still_working_hold_minutes >= 15 AND still_working_hold_minutes <= 480",
            name="ck_labor_ai_settings_still_working_hold_minutes",
        ),
        CheckConstraint(
            "auto_approve_after_hours >= 0 AND auto_approve_after_hours <= 168",
            name="ck_labor_ai_settings_auto_approve_after_hours",
        ),
    )

    id = Column(Integer, primary_key=True)
    version = Column(Integer, nullable=False, default=1, server_default="1")
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    operator_prompts = Column(Boolean, nullable=False, default=True, server_default="true")
    supervisor_alerts = Column(Boolean, nullable=False, default=True, server_default="true")
    fill_estimates = Column(Boolean, nullable=False, default=True, server_default="true")
    auto_approve = Column(Boolean, nullable=False, default=False, server_default="false")
    auto_close = Column(Boolean, nullable=False, default=False, server_default="false")
    # NULL = the default: no single-job work center (owner ruling 2026-12-07); a list = an Admin's.
    single_job_work_center_ids = Column(JSON, nullable=True)
    auto_close_grace_minutes = Column(Integer, nullable=False, default=240, server_default="240")
    still_working_hold_minutes = Column(Integer, nullable=False, default=120, server_default="120")
    auto_approve_after_hours = Column(Float, nullable=False, default=24.0, server_default="24.0")
    # [{start_minute: 0..1439, minutes: 1..120}], <= 6 items, validated by the request schema.
    learning_break_windows = Column(JSON, nullable=True)
    # Stamped by the PUT when ``auto_close`` flips on; cleared when it flips off (backlog guard).
    auto_close_enabled_at = Column(DateTime, nullable=True)
    updated_by = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL", name="fk_labor_ai_settings_updated_by"), nullable=True
    )
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class LaborAiState(Base, TenantMixin):
    """Bookkeeping and the per-company lease; created lazily (``INSERT ... ON CONFLICT DO NOTHING``)."""

    __tablename__ = "labor_ai_state"
    __table_args__ = (UniqueConstraint("company_id", name="uq_labor_ai_state_company"),)

    id = Column(Integer, primary_key=True)
    lease_until = Column(DateTime, nullable=True)
    lease_token = Column(String(36), nullable=True)
    lease_holder = Column(String(20), nullable=True)
    last_learned_at = Column(DateTime, nullable=True)
    last_learn_summary = Column(JSON, nullable=True)
    last_sweep_at = Column(DateTime, nullable=True)
    last_sweep_summary = Column(JSON, nullable=True)
    # Per key kind {K, sigma0} and per work-center group {beta}, from the last learn.
    learn_kind_params = Column(JSON, nullable=True)
    # The open clocks already announced in a supervisor digest: {"<time_entry_id>": "<UTC ISO>"},
    # pruned to the current candidates on every dispatch (labor_ai_alerts). Bookkeeping only.
    alerted_entries = Column(JSON, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class LaborTimeStandard(Base, TenantMixin):
    """One learned time standard (derived cache; physically replaced by every learn -- see the module docstring)."""

    __tablename__ = "labor_time_standards"
    __table_args__ = (
        UniqueConstraint("company_id", "key_kind", "key_text", name="uq_labor_time_standards_key"),
        Index("ix_labor_time_standards_company_wc", "company_id", "work_center_id"),
        Index("ix_labor_time_standards_company_part", "company_id", "part_id"),
        Index("ix_labor_time_standards_company_cnc", "company_id", "cnc_number"),
    )

    id = Column(Integer, primary_key=True)
    key_kind = Column(String(30), nullable=False)
    key_text = Column(String(500), nullable=False)
    label = Column(String(300), nullable=False)
    unit = Column(String(10), nullable=False)
    basis = Column(String(10), nullable=False)
    work_center_id = Column(
        Integer,
        ForeignKey("work_centers.id", ondelete="CASCADE", name="fk_labor_time_standards_work_center"),
        nullable=True,
    )
    # Parts can be hard-deleted (parts.py), so the cache row goes with them.
    part_id = Column(
        Integer, ForeignKey("parts.id", ondelete="CASCADE", name="fk_labor_time_standards_part"), nullable=True
    )
    operation_key = Column(String(60), nullable=True)
    cnc_number = Column(String(100), nullable=True)
    cnc_file_key = Column(String(255), nullable=True)
    material = Column(String(100), nullable=True)
    thickness = Column(String(50), nullable=True)
    sheet_size = Column(String(100), nullable=True)
    n_jobs = Column(Integer, nullable=False, default=0, server_default="0")
    n_entries = Column(Integer, nullable=False, default=0, server_default="0")
    n_setup_jobs = Column(Integer, nullable=False, default=0, server_default="0")
    inconsistent = Column(Boolean, nullable=False, default=False, server_default="false")
    log_center = Column(Float, nullable=True)
    log_spread = Column(Float, nullable=True)
    post_log_mean = Column(Float, nullable=True)
    pred_sigma = Column(Float, nullable=True)
    hours_per_unit = Column(Float, nullable=True)
    band_low_per_unit = Column(Float, nullable=True)
    band_high_per_unit = Column(Float, nullable=True)
    units_median = Column(Float, nullable=True)
    setup_hours_median = Column(Float, nullable=True)
    setup_p10 = Column(Float, nullable=True)
    setup_p90 = Column(Float, nullable=True)
    entry_hours_median = Column(Float, nullable=True)
    entry_hours_p90 = Column(Float, nullable=True)
    confidence = Column(Float, nullable=False, default=0.0, server_default="0")
    parent_key_text = Column(String(500), nullable=True)
    samples = Column(JSON, nullable=True)
    first_sample_at = Column(DateTime, nullable=True)
    last_sample_at = Column(DateTime, nullable=True)
    computed_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    learner_version = Column(String(30), nullable=False, default=LEARNER_VERSION)


class LaborAiDecision(Base, TenantMixin):
    """One Labor AI action, would-have action, or reviewed suggestion on a time entry."""

    __tablename__ = "labor_ai_decisions"
    __table_args__ = (
        UniqueConstraint(
            "company_id", "time_entry_id", "action", "mode", name="uq_labor_ai_decisions_entry_action_mode"
        ),
        CheckConstraint(
            "mode <> 'automatic' OR action IN ('close', 'approve')", name="ck_labor_ai_decisions_mode_action"
        ),
        Index("ix_labor_ai_decisions_company_created", "company_id", "created_at"),
        Index("ix_labor_ai_decisions_time_entry", "time_entry_id"),
    )

    id = Column(Integer, primary_key=True)
    # Plain FK, no cascade: time entries are never physically deleted.
    time_entry_id = Column(
        Integer, ForeignKey("time_entries.id", name="fk_labor_ai_decisions_time_entry"), nullable=False
    )
    action = Column(String(20), nullable=False)
    mode = Column(String(20), nullable=False)
    status = Column(String(20), nullable=False)
    entry_version = Column(Integer, nullable=False)
    proposed_clock_out = Column(DateTime, nullable=True)
    lower_bound = Column(DateTime, nullable=True)
    upper_bound = Column(DateTime, nullable=True)
    anchor = Column(String(40), nullable=True)
    confidence = Column(Float, nullable=False)
    reasons = Column(JSON, nullable=False)
    explanation = Column(String(500), nullable=False)
    # Never a person's name.
    evidence = Column(JSON, nullable=True)
    final_clock_out = Column(DateTime, nullable=True)
    via_accept = Column(Boolean, nullable=True)
    resolved_by = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL", name="fk_labor_ai_decisions_resolved_by"), nullable=True
    )
    resolved_at = Column(DateTime, nullable=True)
    trigger = Column(String(20), nullable=False)
    triggered_by = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL", name="fk_labor_ai_decisions_triggered_by"),
        nullable=True,
    )
    learner_version = Column(String(30), nullable=False, default=LEARNER_VERSION)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


LABOR_AI_TABLES = ("labor_ai_settings", "labor_ai_state", "labor_time_standards", "labor_ai_decisions")


def security_sql(table: str) -> tuple:
    """RLS + REVOKE for one of ``LABOR_AI_TABLES``; migration 137 emits the identical statements."""
    return (
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
        f"REVOKE ALL ON TABLE {table} FROM PUBLIC",
        f"REVOKE ALL ON SEQUENCE {table}_id_seq FROM PUBLIC",
        f"""DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE {table} FROM anon;
        REVOKE ALL ON SEQUENCE {table}_id_seq FROM anon;
      END IF;
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE {table} FROM authenticated;
        REVOKE ALL ON SEQUENCE {table}_id_seq FROM authenticated;
      END IF;
    END $$""",  # nosec B608 - ``table`` is one of this module's four table names, never input
    )


# Mirror migration 137 for model-bootstrap installations: deny-by-default RLS with zero
# policies; PostgREST client roles receive no grants. ERP server auth owns access.
for _model in (LaborAiSettings, LaborAiState, LaborTimeStandard, LaborAiDecision):
    for _statement in security_sql(_model.__tablename__):
        event.listen(_model.__table__, "after_create", DDL(_statement).execute_if(dialect="postgresql"))
