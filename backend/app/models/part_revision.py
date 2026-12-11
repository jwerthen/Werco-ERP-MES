"""The append-only revision history of a part (migration 139).

``parts.revision`` is the part's CURRENT revision label. This table is the record of how it got
there: one row per revision the part has been at, written only by
``services/part_revision_service.bump_part_revision`` -- the one writer of ``parts.revision``
after create. The first bump of a part with no history writes a SEED row for the revision it
already carried (``previous_revision`` NULL, reason ``"baseline (pre-history)"``) before the bump
row, so a history always starts from a known value. There is no backfill: pre-139 parts have no
rows until their first bump.

``uq_part_revisions_company_part_revision`` refuses a label the part has already been at, so a
revision label is never reused within one part's history.

APPEND-ONLY
-----------
No verb updates or deletes a row, ever: a correction is a new revision. The service is the only
writer and it only ``INSERT``s; the mapper events below refuse an ORM update or delete; and on
Postgres a trigger refuses ``UPDATE`` / ``DELETE`` / ``TRUNCATE`` from any connection (the same
posture as ``laser_nest_revisions``, migration 138, and ``quote_nesting_revisions``, migration
101). SQLite gets no trigger, deliberately, exactly as migration 139 declares it: the test
suite's per-test teardown deletes rows from every table.

Every reference is a real, named FK with no ``ON DELETE``: ``part_id`` (parts are soft-deleted,
so the row never vanishes; a hard delete of a part with history is refused by the FK, which is
the point -- the history outlives the selection), ``source_document_id`` (the customer drawing
at this revision; a document a revision names cannot be hard-deleted out from under it),
``eco_id`` and ``created_by``. ``ON DELETE SET NULL`` would be an ``UPDATE`` the immutability
trigger refuses, so none is declared.

Deliberately NO ORM relationship from ``Part`` to these rows: a cascade on that relationship
would turn an ORM delete of a part into an ORM delete (or NULL-ing UPDATE) of its history, which
the guard below refuses.

This row is a business record, not the audit record: every bump also writes a REQUIRED
``audit_log`` row through ``AuditService`` in the same transaction (invariant 2).
"""

from datetime import datetime

from sqlalchemy import DDL, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, event

from app.db.database import Base
from app.db.mixins import TenantMixin

# The reason the lazily written seed row carries (``services/part_revision_service``).
BASELINE_REASON = "baseline (pre-history)"

REFUSE_MUTATION_FUNCTION = "part_revisions_refuse_mutation"
ROW_TRIGGER = "trg_part_revisions_no_update_delete"
TRUNCATE_TRIGGER = "trg_part_revisions_no_truncate"
IMMUTABLE_MESSAGE = "Part revisions are immutable; record a new revision."


class PartRevision(Base, TenantMixin):
    """One revision a part has been at. Append-only -- see the module docstring."""

    __tablename__ = "part_revisions"
    __table_args__ = (
        # A part's history never repeats a label; also the (company_id, part_id) read path for
        # GET /parts/{id}/revisions.
        UniqueConstraint("company_id", "part_id", "revision", name="uq_part_revisions_company_part_revision"),
    )

    id = Column(Integer, primary_key=True)
    part_id = Column(Integer, ForeignKey("parts.id", name="fk_part_revisions_part"), nullable=False)

    # Same width as ``parts.revision``.
    revision = Column(String(20), nullable=False)
    # The label the part carried before this one; NULL on the first (seed) row only.
    previous_revision = Column(String(20), nullable=True)
    # When this revision took effect (UTC).
    effective_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    reason = Column(Text, nullable=False)

    # The customer drawing at this revision.
    source_document_id = Column(
        Integer, ForeignKey("documents.id", name="fk_part_revisions_source_document"), nullable=True
    )
    eco_id = Column(Integer, ForeignKey("engineering_change_orders.id", name="fk_part_revisions_eco"), nullable=True)

    created_by = Column(Integer, ForeignKey("users.id", name="fk_part_revisions_created_by"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<PartRevision part={self.part_id} {self.previous_revision}->{self.revision}>"


@event.listens_for(PartRevision, "before_update")
@event.listens_for(PartRevision, "before_delete")
def _refuse_revision_mutation(_mapper, _connection, _target):
    raise ValueError(IMMUTABLE_MESSAGE)


# Lock-step with migration 139. ``create_all`` is a supported bootstrap path, and mapper events
# alone do not protect bulk SQL or another database connection. Postgres only: the RLS / REVOKE
# posture of every table since 059 (deny-by-default, zero policies; ``FROM PUBLIC`` too, per
# 113), the Supabase roles named only inside ``pg_roles`` existence checks, and the immutability
# trigger.
_table = PartRevision.__table__
for _statement in (
    f"ALTER TABLE {_table.name} ENABLE ROW LEVEL SECURITY",
    f"REVOKE ALL ON TABLE {_table.name} FROM PUBLIC",
    f"REVOKE ALL ON SEQUENCE {_table.name}_id_seq FROM PUBLIC",
    f"""DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE {_table.name} FROM anon;
        REVOKE ALL ON SEQUENCE {_table.name}_id_seq FROM anon;
      END IF;
      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE {_table.name} FROM authenticated;
        REVOKE ALL ON SEQUENCE {_table.name}_id_seq FROM authenticated;
      END IF;
    END $$""",  # nosec B608 - table name is this module's constant, never input
    f"""CREATE OR REPLACE FUNCTION {REFUSE_MUTATION_FUNCTION}() RETURNS TRIGGER
      LANGUAGE plpgsql SET search_path = '' AS $$ BEGIN
        RAISE EXCEPTION '{IMMUTABLE_MESSAGE}' USING ERRCODE = '23514';
        RETURN NULL;
      END; $$""",
    f"DROP TRIGGER IF EXISTS {ROW_TRIGGER} ON {_table.name}",
    f"CREATE TRIGGER {ROW_TRIGGER} BEFORE UPDATE OR DELETE ON {_table.name} "
    f"FOR EACH ROW EXECUTE FUNCTION {REFUSE_MUTATION_FUNCTION}()",
    f"DROP TRIGGER IF EXISTS {TRUNCATE_TRIGGER} ON {_table.name}",
    f"CREATE TRIGGER {TRUNCATE_TRIGGER} BEFORE TRUNCATE ON {_table.name} "
    f"FOR EACH STATEMENT EXECUTE FUNCTION {REFUSE_MUTATION_FUNCTION}()",
):
    event.listen(_table, "after_create", DDL(_statement).execute_if(dialect="postgresql"))
event.listen(
    _table,
    "after_drop",
    DDL(f"DROP FUNCTION IF EXISTS {REFUSE_MUTATION_FUNCTION}()").execute_if(dialect="postgresql"),
)
