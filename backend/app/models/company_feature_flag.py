"""Per-company feature-flag overrides (migration 159).

A missing row means "use the install-wide default" (the matching setting in
``app.core.config``). A present row is the tenant's explicit override. Defaults
stay OFF so existing behavior is unchanged until an Admin flips a flag.
"""

from datetime import datetime

from sqlalchemy import DDL, Boolean, Column, DateTime, ForeignKey, Integer, String, UniqueConstraint, event, false

from app.db.database import Base


class CompanyFeatureFlag(Base):
    """One override of one named flag for one company."""

    __tablename__ = "company_feature_flags"
    __table_args__ = (UniqueConstraint("company_id", "flag_key", name="uq_company_feature_flags_company_key"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    flag_key = Column(String(64), nullable=False)
    enabled = Column(Boolean, nullable=False, default=False, server_default=false())
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    updated_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)


_SECURITY_SQL = (
    "ALTER TABLE company_feature_flags ENABLE ROW LEVEL SECURITY",
    "REVOKE ALL ON TABLE company_feature_flags FROM PUBLIC",
    "REVOKE ALL ON SEQUENCE company_feature_flags_id_seq FROM PUBLIC",
    """DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE company_feature_flags FROM anon;
        REVOKE ALL ON SEQUENCE company_feature_flags_id_seq FROM anon;
      END IF;
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE company_feature_flags FROM authenticated;
        REVOKE ALL ON SEQUENCE company_feature_flags_id_seq FROM authenticated;
      END IF;
    END $$""",
)
for _statement in _SECURITY_SQL:
    event.listen(
        CompanyFeatureFlag.__table__,
        "after_create",
        DDL(_statement).execute_if(dialect="postgresql"),
    )
