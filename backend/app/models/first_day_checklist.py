"""A person's first-day / first-shift checklist progress.

One row per (company, user). ``completed_item_ids`` is a JSON list of catalog
item ids for the caller's current role; unknown ids are dropped on read. The
catalog itself lives in ``first_day_checklist_service`` and grants nothing --
each deep link still hits the destination's own authorization.

Writes go through ``FirstDayChecklistService`` (CAS on ``version`` + required
audit). Presentation and personal progress only.
"""

from datetime import datetime, timezone

from sqlalchemy import (
    DDL,
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    UniqueConstraint,
    event,
)

from app.db.database import Base
from app.db.mixins import TenantMixin


class FirstDayChecklist(Base, TenantMixin):
    __tablename__ = 'first_day_checklists'
    __table_args__ = (
        UniqueConstraint('company_id', 'user_id', name='uq_first_day_checklist_company_user'),
        CheckConstraint('version >= 1', name='ck_first_day_checklist_version'),
    )
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
    version = Column(Integer, nullable=False, default=1, server_default='1')
    completed_item_ids = Column(JSON(none_as_null=True), nullable=False, default=list, server_default='[]')
    dismissed = Column(Boolean, nullable=False, default=False, server_default='false')
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))


_SECURITY_SQL = (
    'ALTER TABLE first_day_checklists ENABLE ROW LEVEL SECURITY',
    'REVOKE ALL ON TABLE first_day_checklists FROM PUBLIC',
    'REVOKE ALL ON SEQUENCE first_day_checklists_id_seq FROM PUBLIC',
    """DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE first_day_checklists FROM anon;
        REVOKE ALL ON SEQUENCE first_day_checklists_id_seq FROM anon;
      END IF;
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE first_day_checklists FROM authenticated;
        REVOKE ALL ON SEQUENCE first_day_checklists_id_seq FROM authenticated;
      END IF;
    END $$""",
)
for _statement in _SECURITY_SQL:
    event.listen(FirstDayChecklist.__table__, 'after_create', DDL(_statement).execute_if(dialect='postgresql'))
