"""A person's saved dashboard layout: presentation only, never authority.

RETIRED. The dashboard became one fixed page (PR #447) and its read/save/reset routes
were removed afterwards; nothing reads or writes this table any more. The model and
migration ``118`` stay on purpose: the rows are per-user data with audit history, so the
table is kept (and still built on a fresh bootstrap) rather than dropped. Dropping it is
an owner decision and would need its own guarded, reversible migration.

One row per (company, user). ``layout_json`` held the ordered widget placements the
SPA rendered on ``/``: ``{}`` meant "use the stock default" (written only by the old
reset verb); ``{"format_version": 1, "widgets": [...]}`` was a customized layout.
"""

from datetime import datetime, timezone

from sqlalchemy import DDL, JSON, CheckConstraint, Column, DateTime, ForeignKey, Integer, UniqueConstraint, event

from app.db.database import Base
from app.db.mixins import TenantMixin


class DashboardLayout(Base, TenantMixin):
    __tablename__ = 'dashboard_layouts'
    __table_args__ = (
        # The unique constraint supplies the compound index for the tenant/user
        # lookup; another index on the same columns would duplicate it.
        UniqueConstraint('company_id', 'user_id', name='uq_dashboard_layout_company_user'),
        CheckConstraint('version >= 1', name='ck_dashboard_layout_version'),
    )
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
    # The retired service performed explicit CAS on this column with required audit.
    version = Column(Integer, nullable=False, default=1, server_default='1')
    layout_json = Column(JSON(none_as_null=True), nullable=False, default=dict, server_default='{}')
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))


# Mirror migration 118 for model-bootstrap installations. ERP server authentication
# and tenant/user checks own access; PostgREST client roles receive no grants.
_SECURITY_SQL = (
    'ALTER TABLE dashboard_layouts ENABLE ROW LEVEL SECURITY',
    'REVOKE ALL ON TABLE dashboard_layouts FROM PUBLIC',
    'REVOKE ALL ON SEQUENCE dashboard_layouts_id_seq FROM PUBLIC',
    """DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE dashboard_layouts FROM anon;
        REVOKE ALL ON SEQUENCE dashboard_layouts_id_seq FROM anon;
      END IF;
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE dashboard_layouts FROM authenticated;
        REVOKE ALL ON SEQUENCE dashboard_layouts_id_seq FROM authenticated;
      END IF;
    END $$""",
)
for _statement in _SECURITY_SQL:
    event.listen(DashboardLayout.__table__, 'after_create', DDL(_statement).execute_if(dialect='postgresql'))
