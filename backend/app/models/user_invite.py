"""One-time hire invite: the new person sets their own password from a link.

Lock-step with migration ``151_user_invites``. The raw token is shown once to the
Admin who minted it and never stored; ``token_hash`` is SHA-256 of that token.
"""

from datetime import datetime

from sqlalchemy import DDL, Column, DateTime, ForeignKey, Integer, String, UniqueConstraint, event
from sqlalchemy.orm import relationship

from app.db.database import Base
from app.db.mixins import TenantMixin


class UserInvite(Base, TenantMixin):
    __tablename__ = "user_invites"
    __table_args__ = (UniqueConstraint("token_hash", name="uq_user_invites_token_hash"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    token_hash = Column(String(64), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    accepted_at = Column(DateTime, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    user = relationship("User", foreign_keys=[user_id])


def security_sql(table: str) -> tuple[str, ...]:
    """RLS / REVOKE DDL. Migration 151 carries its own frozen copy; a test pins them equal."""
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


for _statement in security_sql(UserInvite.__tablename__):
    event.listen(UserInvite.__table__, "after_create", DDL(_statement).execute_if(dialect="postgresql"))
