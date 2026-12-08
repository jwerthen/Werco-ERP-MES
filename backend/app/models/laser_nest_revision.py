"""The append-only change record behind replacing a laser nest (migration 138).

A laser nest -- one sheet program on a laser work order, or one nest inside a work order
template's captured plan -- is sometimes REPLACED: the program was optimized, the material
or the part changed, the customer revised the drawing, or the first one was wrong. The shop
uploads the new nest PDF and has to be able to say, later, WHAT changed and why. One row
here is that record, for either subject:

* ``work_order_nest`` -- ``POST /laser-nests/{id}/replace``: ``laser_nest_id`` set,
  ``template_id`` NULL;
* ``template_nest`` -- ``POST /work-order-templates/{id}/nests/{nest_key}/replace``:
  ``template_id`` + ``template_nest_key`` (the ``PlanLaserNest.source_nest_id`` inside the
  template's stored plan) set, ``laser_nest_id`` NULL.

``ck_laser_nest_revisions_subject`` enforces exactly one of those shapes, and
``ck_laser_nest_revisions_reason`` closes the reason vocabulary (:class:`NestRevisionReason`,
plain strings -- a new reason is a CHECK swap, never an ``ALTER TYPE``).

APPEND-ONLY
-----------
No verb updates or deletes a row, ever: a correction is a new replacement. The service is
the only writer and it only ``INSERT``s; the mapper events below refuse an ORM update or
delete; and on Postgres a trigger refuses ``UPDATE`` / ``DELETE`` / ``TRUNCATE`` from any
connection (the same posture as ``quote_nesting_revisions``, migration 101). SQLite gets no
trigger, deliberately, exactly as migration 138 declares it: the test suite's per-test
teardown drops every table.

WHY TWO OF THE REFERENCES HAVE NO FOREIGN KEY
---------------------------------------------
* ``laser_nest_id`` -- a nest-package re-import (``POST /work-orders/{id}/laser-nest-packages/import``,
  IMPORT REPLACES EVERYTHING) PHYSICALLY deletes the nests it replaces. A foreign key would
  either block that import (no ``ON DELETE``) or have to rewrite this row (``ON DELETE SET
  NULL`` is an ``UPDATE``, which the immutability trigger refuses). The record must outlive
  the nest and must not block the import, so the id is kept as a plain integer and
  ``nest_label`` snapshots a readable name.
* ``work_order_id`` -- the same reasoning for ``DELETE /work-orders/{id}?hard_delete=true``:
  the record must survive and must not block it; ``work_order_number`` is snapshotted.

Every other reference is a real, named FK with no ``ON DELETE``: ``template_id`` (templates
are only soft-deleted, so the row never vanishes), ``old_document_id`` / ``new_document_id``
(``DELETE /documents/{id}`` refuses a document a revision names -- records keep their PDFs),
``applied_from_revision_id`` (self: a template replace that pushed a work-order replacement)
and ``created_by``.

This row is a business record, not the audit record: every replacement also writes a
REQUIRED ``audit_log`` row through ``AuditService`` in the same transaction (invariant 2).
"""

import enum
from datetime import datetime

from sqlalchemy import (
    DDL,
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    event,
)

from app.db.database import Base
from app.db.mixins import TenantMixin


class NestRevisionReason(str, enum.Enum):
    """Why a nest was replaced -- the category half of the reason (owner decision 4).

    The other half is the required free-text ``change_notes``.
    """

    PROGRAM_OPTIMIZED = "program_optimized"
    MATERIAL_CHANGE = "material_change"
    PART_CHANGE = "part_change"
    CUSTOMER_REVISION = "customer_revision"
    ERROR_CORRECTION = "error_correction"
    OTHER = "other"


class NestRevisionSubject(str, enum.Enum):
    """Which kind of nest a revision row describes."""

    WORK_ORDER_NEST = "work_order_nest"
    TEMPLATE_NEST = "template_nest"


SUBJECT_CHECK = (
    "(subject_type = 'work_order_nest' AND laser_nest_id IS NOT NULL AND template_id IS NULL) "
    "OR (subject_type = 'template_nest' AND template_id IS NOT NULL AND template_nest_key IS NOT NULL "
    "AND laser_nest_id IS NULL)"
)
REASON_CHECK = "reason_code IN (" + ", ".join(f"'{reason.value}'" for reason in NestRevisionReason) + ")"

REFUSE_MUTATION_FUNCTION = "laser_nest_revisions_refuse_mutation"
ROW_TRIGGER = "trg_laser_nest_revisions_no_update_delete"
TRUNCATE_TRIGGER = "trg_laser_nest_revisions_no_truncate"
IMMUTABLE_MESSAGE = "Laser nest revisions are immutable; record a new revision."


class LaserNestRevision(Base, TenantMixin):
    """One replacement of a laser nest. Append-only -- see the module docstring."""

    __tablename__ = "laser_nest_revisions"
    __table_args__ = (
        CheckConstraint(SUBJECT_CHECK, name="ck_laser_nest_revisions_subject"),
        CheckConstraint(REASON_CHECK, name="ck_laser_nest_revisions_reason"),
        # One nest's history, newest first (GET /laser-nests/{id}/revisions).
        Index("ix_laser_nest_revisions_company_nest", "company_id", "laser_nest_id", "created_at"),
        # One template nest's history (GET /work-order-templates/{id}/nests).
        Index(
            "ix_laser_nest_revisions_company_template", "company_id", "template_id", "template_nest_key", "created_at"
        ),
        # The company log filtered by work order (GET /laser-nests/revisions?work_order_id=).
        Index("ix_laser_nest_revisions_company_work_order", "company_id", "work_order_id"),
    )

    id = Column(Integer, primary_key=True)
    # ``NestRevisionSubject`` value.
    subject_type = Column(String(20), nullable=False)

    # NO FOREIGN KEY, on purpose -- see the module docstring.
    laser_nest_id = Column(Integer, nullable=True)
    # The laser work order the nest sat on. NO FOREIGN KEY, on purpose (module docstring).
    work_order_id = Column(Integer, nullable=True)
    # Snapshot, readable after the work order row is gone.
    work_order_number = Column(String(50), nullable=True)

    template_id = Column(
        Integer, ForeignKey("work_order_templates.id", name="fk_laser_nest_revisions_template"), nullable=True
    )
    # ``PlanLaserNest.source_nest_id`` inside the template's stored plan.
    template_nest_key = Column(Integer, nullable=True)

    # ``cnc_number`` or ``nest_name`` at replacement time -- readable even if the nest row is gone.
    nest_label = Column(String(255), nullable=False)
    # The nest's ``cnc_number`` BEFORE the replacement (NULL = it had none). Unlike ``nest_label``
    # it never falls back to the nest name: applying a work-order replacement to a template nest
    # matches on exactly this value, the one ``matching_templates_for`` offered it by.
    cnc_number_at_replacement = Column(String(100), nullable=True)
    previous_revision_label = Column(String(10), nullable=False)
    revision_label = Column(String(10), nullable=False)

    # ``NestRevisionReason`` value, plus the required free text.
    reason_code = Column(String(40), nullable=False)
    change_notes = Column(Text, nullable=False)

    # ``{"field": {"old": x, "new": y}}`` for every field whose value changed, plus
    # ``"document": {"old": {id, file_name, revision}, "new": {...}}``.
    changed_fields = Column(JSON, nullable=False)

    old_document_id = Column(
        Integer, ForeignKey("documents.id", name="fk_laser_nest_revisions_old_document"), nullable=True
    )
    new_document_id = Column(
        Integer, ForeignKey("documents.id", name="fk_laser_nest_revisions_new_document"), nullable=True
    )
    # A template replace that applied a work-order replacement ("also update template X?").
    applied_from_revision_id = Column(
        Integer, ForeignKey("laser_nest_revisions.id", name="fk_laser_nest_revisions_applied_from"), nullable=True
    )

    # Owner decision 1: what had been cut when a partly-cut nest was replaced.
    runs_completed_at_replacement = Column(Float, nullable=True)
    planned_runs_at_replacement = Column(Integer, nullable=True)
    operation_status_at_replacement = Column(String(30), nullable=True)
    runs_started_acknowledged = Column(Boolean, nullable=False, default=False, server_default="false")

    created_by = Column(Integer, ForeignKey("users.id", name="fk_laser_nest_revisions_created_by"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<LaserNestRevision {self.subject_type} {self.previous_revision_label}->{self.revision_label}>"


@event.listens_for(LaserNestRevision, "before_update")
@event.listens_for(LaserNestRevision, "before_delete")
def _refuse_revision_mutation(_mapper, _connection, _target):
    raise ValueError(IMMUTABLE_MESSAGE)


# Lock-step with migration 138. ``create_all`` is a supported bootstrap path, and mapper
# events alone do not protect bulk SQL or another database connection. Postgres only: the
# RLS / REVOKE posture of every table since 059 (deny-by-default, zero policies; ``FROM
# PUBLIC`` too, per 113), the Supabase roles named only inside ``pg_roles`` existence checks,
# and the immutability trigger.
_table = LaserNestRevision.__table__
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
