"""Authoritative auth-cache generations (migration 160).

Redis holds the short-TTL HMAC snapshot, but the generation a hit must match
lives here. Rewriting ``auth:user:gen:{id}`` / ``auth:epoch`` cannot roll this
counter back, so a captured envelope cannot authorize a pre-invalidation
identity after a demotion, deactivation, or grant revoke.

A missing row reads as generation 0. The first user or company write inserts
generation 1. There is no foreign key: a hard-deleted user or company must
not be blocked by this counter, and a leftover row cannot authorize anyone.
"""

from sqlalchemy import DDL, BigInteger, Column, Integer, String, UniqueConstraint, event

from app.db.database import Base


class AuthCacheGeneration(Base):
    """One monotonic generation for one cached user or company row."""

    __tablename__ = "auth_cache_generations"
    __table_args__ = (UniqueConstraint("subject_kind", "subject_id", name="uq_auth_cache_generations_subject"),)

    id = Column(Integer, primary_key=True)
    subject_kind = Column(String(16), nullable=False)
    subject_id = Column(Integer, nullable=False)
    generation = Column(BigInteger, nullable=False, default=0, server_default="0")


_SECURITY_SQL = (
    "ALTER TABLE auth_cache_generations ENABLE ROW LEVEL SECURITY",
    "REVOKE ALL ON TABLE auth_cache_generations FROM PUBLIC",
    "REVOKE ALL ON SEQUENCE auth_cache_generations_id_seq FROM PUBLIC",
    """DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE auth_cache_generations FROM anon;
        REVOKE ALL ON SEQUENCE auth_cache_generations_id_seq FROM anon;
      END IF;
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE auth_cache_generations FROM authenticated;
        REVOKE ALL ON SEQUENCE auth_cache_generations_id_seq FROM authenticated;
      END IF;
    END $$""",
)
for _statement in _SECURITY_SQL:
    event.listen(
        AuthCacheGeneration.__table__,
        "after_create",
        DDL(_statement).execute_if(dialect="postgresql"),
    )
