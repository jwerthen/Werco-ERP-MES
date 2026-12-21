"""Admin laser thickness routing rules (migration 154).

One row maps an inclusive thickness window in inches onto one laser work
center. Nest import consults this table only when the caller did not pick a
machine; an explicit work-center id still wins.
"""

from datetime import datetime

from sqlalchemy import DDL, Boolean, Column, DateTime, Float, ForeignKey, Integer, String, event, true
from sqlalchemy.orm import relationship

from app.db.database import Base
from app.db.mixins import TenantMixin


class LaserThicknessRoute(Base, TenantMixin):
    __tablename__ = "laser_thickness_routes"

    id = Column(Integer, primary_key=True, index=True)
    min_thickness_in = Column(Float, nullable=False)
    max_thickness_in = Column(Float, nullable=False)
    work_center_id = Column(Integer, ForeignKey("work_centers.id"), nullable=False, index=True)
    notes = Column(String(255), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True, server_default=true())
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    work_center = relationship("WorkCenter")


def security_sql(table: str) -> tuple[str, ...]:
    """RLS / REVOKE DDL. Migration 154 carries its own frozen copy; a test pins them equal."""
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
    END $$""",  # nosec B608
    )


for _statement in security_sql(LaserThicknessRoute.__tablename__):
    event.listen(LaserThicknessRoute.__table__, "after_create", DDL(_statement).execute_if(dialect="postgresql"))
