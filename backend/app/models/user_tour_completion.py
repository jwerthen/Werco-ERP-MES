"""Per-user guided-tour completion, scoped to the active company."""

from datetime import datetime, timezone

from sqlalchemy import DDL, Column, DateTime, ForeignKey, Integer, String, UniqueConstraint, event

from app.db.database import Base
from app.db.mixins import TenantMixin


class UserTourCompletion(Base, TenantMixin):
    """One completed tour for one user in one company.

    Completion is a personal UX record, never a production or quality document.
    The unique key is the never-twice guarantee: finishing the same tour again
    is a no-op. Queries always filter ``company_id`` and ``user_id``.
    """

    __tablename__ = "user_tour_completions"
    __table_args__ = (
        UniqueConstraint(
            "company_id",
            "user_id",
            "tour_id",
            name="uq_user_tour_completions_company_user_tour",
        ),
    )

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    tour_id = Column(String(64), nullable=False)
    completed_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


_SECURITY_SQL = (
    "ALTER TABLE user_tour_completions ENABLE ROW LEVEL SECURITY",
    "REVOKE ALL ON TABLE user_tour_completions FROM PUBLIC",
    "REVOKE ALL ON SEQUENCE user_tour_completions_id_seq FROM PUBLIC",
    """DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE user_tour_completions FROM anon;
        REVOKE ALL ON SEQUENCE user_tour_completions_id_seq FROM anon;
      END IF;
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE user_tour_completions FROM authenticated;
        REVOKE ALL ON SEQUENCE user_tour_completions_id_seq FROM authenticated;
      END IF;
    END $$""",
)
for _statement in _SECURITY_SQL:
    event.listen(
        UserTourCompletion.__table__,
        "after_create",
        DDL(_statement).execute_if(dialect="postgresql"),
    )
