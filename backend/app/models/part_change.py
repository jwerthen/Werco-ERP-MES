"""The part change log: recorded engineering changes and floor suggestions, per part (migration 142).

The unit change log replaces the per-unit Excel workbook. Each ROW of ``part_change_entries`` is one
change against one part at one revision -- a recorded engineering change ("Cut 1 in off the DXF")
or a floor suggestion an operator raised -- and each row of ``part_change_events`` is one thing that
happened to an entry (recorded, edited, responded to, verified on a unit, withdrawn, ...).

``services/part_change_service.py`` is the ONLY writer of both tables. Every verb writes one event
and one REQUIRED audit row in the same transaction (invariant 2), and no verb deletes: an entry is
withdrawn, superseded or rejected, never removed.

part_change_entries
-------------------
* ``part_revision`` is a SNAPSHOT of ``parts.revision`` at record time, not an FK to
  ``part_revisions``: a part that predates migration 139 has no history rows until its first bump.
* ``kind`` x ``status`` is one CHECK (:data:`KIND_STATUS_CHECK`): an engineering change is
  ``recorded`` / ``verified`` / ``superseded`` / ``withdrawn`` / ``needs_reconfirmation`` (the last
  is for a new customer revision, PR 7); a floor suggestion is ``open`` / ``under_review`` /
  ``approved`` / ``rejected`` / ``implemented`` (the workbook's own words).
* The BOM line is identified by the ``find_number`` SNAPSHOT plus ``component_part_id``.
  ``bom_item_id`` is a convenience link only, and it is the one FK here declared
  ``ON DELETE SET NULL``: BOM lines are physically deleted (the line-delete verb, a BOM's
  delete-orphan cascade) and a BOM copied to a new revision gets new line ids, so the link cannot
  be what carries the meaning -- the find number does, and it survives the delete. This table is
  mutable (no immutability trigger), so the ``SET NULL`` is legal here; it would not be on
  ``part_change_events``.
* ``laser_nest_id`` is ``ON DELETE SET NULL`` for the same reason: a nest-package re-import
  physically deletes the work order's packages and, by cascade, their nests ("IMPORT REPLACES
  EVERYTHING"). The nest REVISION (``laser_nest_revision_id``) is append-only and never deleted, so
  it is a plain FK and keeps the record of which program the change named.
* Every other reference is a plain named FK with no ``ON DELETE``. The physical-delete doors that
  could reach one refuse first, legibly: ``DELETE /documents/{id}`` (``_retained_record_refusal``),
  the work-order hard delete, and both part hard-delete doors
  (``part_revision_service.hard_delete_history_refusal``).
* ``import_source_ref`` + ``uq_part_change_entries_company_import_ref`` make a workbook re-import
  write nothing (PR 4d). A plain composite UNIQUE: NULLs are distinct on both Postgres and SQLite,
  so app-created rows (NULL ref) never collide -- the same effect as a partial unique, with no
  partial-index predicate to keep in lock-step.
* ``request_key`` is a create's idempotency key (8-80 chars, ``[A-Za-z0-9_-]``):
  ``uq_part_change_entries_company_request_key`` is a PARTIAL unique index on
  ``(company_id, request_key) WHERE request_key IS NOT NULL`` (``postgresql_where`` and
  ``sqlite_where``, mirrored in the migration), so a re-tap writes nothing and keys match nothing
  across companies. The length is a CHECK; the charset is validated by the request schema.
* ``component_revision`` snapshots the component's revision at record time;
  ``component_part_revision_id`` (plain FK to the append-only ``part_revisions``) names the
  revision row a BOM-row bump produced (PR 4c). Neither is ever sent by a client.
* The label is ``CL-{id:04d}`` (:func:`entry_label`), computed, never stored -- the continuous
  improvement ``CI-`` pattern; no allocator.
* ``version`` is the mapper's ``version_id_col``: a stale concurrent write raises
  ``StaleDataError`` (409), and every write verb also compares an explicit ``expected_version``.

part_change_events
------------------
APPEND-ONLY, the ``part_revisions`` posture (migration 139): the mapper events below refuse an
ORM update or delete, and on Postgres a trigger refuses ``UPDATE`` / ``DELETE`` / ``TRUNCATE``
from any connection. SQLite gets no trigger, deliberately (the suite's teardown deletes rows).
Its FKs carry no ``ON DELETE``: a ``SET NULL`` would be an ``UPDATE`` the trigger refuses.

Deliberately NO ORM relationships to these rows from ``Part`` / ``WorkOrder`` / ``Document``: a
cascade there would turn an ORM delete of the parent into a delete (or NULL-ing update) of the
record.
"""

from datetime import datetime

from sqlalchemy import (
    DDL,
    JSON,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    text,
)

from app.db.database import Base
from app.db.mixins import TenantMixin

ENTRIES_TABLE = "part_change_entries"
EVENTS_TABLE = "part_change_events"

KIND_ENGINEERING_CHANGE = "engineering_change"
KIND_FLOOR_SUGGESTION = "floor_suggestion"
ENTRY_KINDS = (KIND_ENGINEERING_CHANGE, KIND_FLOOR_SUGGESTION)

# Engineering change statuses.
STATUS_RECORDED = "recorded"
STATUS_VERIFIED = "verified"
STATUS_SUPERSEDED = "superseded"
STATUS_WITHDRAWN = "withdrawn"
STATUS_NEEDS_RECONFIRMATION = "needs_reconfirmation"
ENGINEERING_CHANGE_STATUSES = (
    STATUS_RECORDED,
    STATUS_VERIFIED,
    STATUS_SUPERSEDED,
    STATUS_WITHDRAWN,
    STATUS_NEEDS_RECONFIRMATION,
)

# Floor suggestion statuses (the workbook's own words).
STATUS_OPEN = "open"
STATUS_UNDER_REVIEW = "under_review"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
STATUS_IMPLEMENTED = "implemented"
FLOOR_SUGGESTION_STATUSES = (
    STATUS_OPEN,
    STATUS_UNDER_REVIEW,
    STATUS_APPROVED,
    STATUS_REJECTED,
    STATUS_IMPLEMENTED,
)

STATUSES_BY_KIND = {
    KIND_ENGINEERING_CHANGE: ENGINEERING_CHANGE_STATUSES,
    KIND_FLOOR_SUGGESTION: FLOOR_SUGGESTION_STATUSES,
}
# Still waiting on someone: an unverified change, or a suggestion nobody has closed.
OPEN_STATUSES = (STATUS_RECORDED, STATUS_NEEDS_RECONFIRMATION, STATUS_OPEN, STATUS_UNDER_REVIEW, STATUS_APPROVED)

SCOPE_ALL_UNITS = "all_units"
SCOPE_THIS_UNIT_ONLY = "this_unit_only"
SCOPES = (SCOPE_ALL_UNITS, SCOPE_THIS_UNIT_ONLY)

SOURCE_APP = "app"
SOURCE_IMPORT = "import"
# A floor suggestion raised from a kiosk screen (PR 5a).
SOURCE_KIOSK = "kiosk"
SOURCES = (SOURCE_APP, SOURCE_IMPORT, SOURCE_KIOSK)

# A client-chosen idempotency key on a create (``POST /part-change-log``, PR 4c's BOM-row verb, the
# kiosk suggest of PR 5a): 8-80 characters of ``[A-Za-z0-9_-]`` (the charset is the schema's job; the
# length is a portable CHECK). Unique per company among the rows that carry one.
REQUEST_KEY_MIN_LENGTH = 8
REQUEST_KEY_MAX_LENGTH = 80
REQUEST_KEY_UNIQUE_INDEX = "uq_part_change_entries_company_request_key"
REQUEST_KEY_PREDICATE = "request_key IS NOT NULL"

# A copy of a recorded change carried to a same-as part (PR 10b, migration 146): at most one copy
# of one source per (company, BOM component). Partial, so only copies collide. A copy always names
# its component (CARRIED_FROM_CHECK), so Postgres' NULLs-are-distinct cannot let two copies through.
CARRIED_FROM_FK = "fk_part_change_entries_carried_from"
CARRIED_FROM_UNIQUE_INDEX = "uq_part_change_entries_company_carried_from"
CARRIED_FROM_PREDICATE = "carried_from_entry_id IS NOT NULL"

EVENT_RECORDED = "recorded"
EVENT_EDITED = "edited"
EVENT_STATUS_CHANGED = "status_changed"
EVENT_RESPONDED = "responded"
EVENT_VERIFIED = "verified"
EVENT_RECONFIRMED = "reconfirmed"
EVENT_IMPORTED = "imported"
EVENT_WITHDRAWN = "withdrawn"
EVENT_KINDS = (
    EVENT_RECORDED,
    EVENT_EDITED,
    EVENT_STATUS_CHANGED,
    EVENT_RESPONDED,
    EVENT_VERIFIED,
    EVENT_RECONFIRMED,
    EVENT_IMPORTED,
    EVENT_WITHDRAWN,
)


def _in(values) -> str:
    return ", ".join(f"'{value}'" for value in values)


# CHECK texts. Migration 142 carries frozen copies; its test pins them equal.
KIND_STATUS_CHECK = (
    f"(kind = '{KIND_ENGINEERING_CHANGE}' AND status IN ({_in(ENGINEERING_CHANGE_STATUSES)})) OR "
    f"(kind = '{KIND_FLOOR_SUGGESTION}' AND status IN ({_in(FLOOR_SUGGESTION_STATUSES)}))"
)
SCOPE_CHECK = f"scope IN ({_in(SCOPES)})"
SOURCE_CHECK = f"source IN ({_in(SOURCES)})"
IMPLEMENTED_CHECK = "status <> 'implemented' OR implemented_by_entry_id IS NOT NULL"
UNIT_SCOPE_CHECK = "scope <> 'this_unit_only' OR unit_number IS NOT NULL"
VERIFIED_CHECK = (
    "status <> 'verified' OR source = 'import' OR "
    "(verified_by IS NOT NULL AND (verified_work_order_id IS NOT NULL OR verified_unit_number IS NOT NULL))"
)
AUTHOR_CHECK = "author_id IS NOT NULL OR legacy_initials IS NOT NULL"
DESCRIPTION_CHECK = "length(trim(description)) > 0"
VERSION_CHECK = "version >= 1"
REQUEST_KEY_CHECK = (
    f"request_key IS NULL OR length(request_key) BETWEEN {REQUEST_KEY_MIN_LENGTH} AND {REQUEST_KEY_MAX_LENGTH}"
)
CARRIED_FROM_CHECK = "carried_from_entry_id IS NULL OR component_part_id IS NOT NULL"
EVENT_KIND_CHECK = f"kind IN ({_in(EVENT_KINDS)})"
EVENT_ACTOR_CHECK = "actor_id IS NOT NULL OR legacy_initials IS NOT NULL"

REFUSE_MUTATION_FUNCTION = "part_change_events_refuse_mutation"
ROW_TRIGGER = "trg_part_change_events_no_update_delete"
TRUNCATE_TRIGGER = "trg_part_change_events_no_truncate"
IMMUTABLE_MESSAGE = "Part change events are immutable; record a new event."


def entry_label(entry_id: int) -> str:
    """The display label of entry ``entry_id`` (``CL-0007``)."""
    return f"CL-{int(entry_id):04d}"


class PartChangeEntry(Base, TenantMixin):
    """One recorded change or floor suggestion against a part. See the module docstring."""

    __tablename__ = ENTRIES_TABLE
    __table_args__ = (
        CheckConstraint(KIND_STATUS_CHECK, name="ck_part_change_entries_kind_status"),
        CheckConstraint(SCOPE_CHECK, name="ck_part_change_entries_scope"),
        CheckConstraint(SOURCE_CHECK, name="ck_part_change_entries_source"),
        CheckConstraint(IMPLEMENTED_CHECK, name="ck_part_change_entries_implemented"),
        CheckConstraint(UNIT_SCOPE_CHECK, name="ck_part_change_entries_unit_scope"),
        CheckConstraint(VERIFIED_CHECK, name="ck_part_change_entries_verified"),
        CheckConstraint(AUTHOR_CHECK, name="ck_part_change_entries_author"),
        CheckConstraint(DESCRIPTION_CHECK, name="ck_part_change_entries_description"),
        CheckConstraint(VERSION_CHECK, name="ck_part_change_entries_version"),
        CheckConstraint(REQUEST_KEY_CHECK, name="ck_part_change_entries_request_key"),
        CheckConstraint(CARRIED_FROM_CHECK, name="ck_part_change_entries_carried_from"),
        UniqueConstraint("company_id", "import_source_ref", name="uq_part_change_entries_company_import_ref"),
        Index("ix_part_change_entries_company_part_rev", "company_id", "part_id", "part_revision", "created_at", "id"),
        Index("ix_part_change_entries_company_status", "company_id", "status"),
        Index("ix_part_change_entries_company_work_order", "company_id", "work_order_id"),
        Index("ix_part_change_entries_company_document", "company_id", "document_id"),
        # Partial: only rows that carry a key collide (mirrored in migration 142).
        Index(
            REQUEST_KEY_UNIQUE_INDEX,
            "company_id",
            "request_key",
            unique=True,
            postgresql_where=text(REQUEST_KEY_PREDICATE),
            sqlite_where=text(REQUEST_KEY_PREDICATE),
        ),
        # Partial: only carried copies collide (mirrored in migration 146).
        Index(
            CARRIED_FROM_UNIQUE_INDEX,
            "company_id",
            "carried_from_entry_id",
            "component_part_id",
            unique=True,
            postgresql_where=text(CARRIED_FROM_PREDICATE),
            sqlite_where=text(CARRIED_FROM_PREDICATE),
        ),
    )

    id = Column(Integer, primary_key=True)
    part_id = Column(Integer, ForeignKey("parts.id", name="fk_part_change_entries_part"), nullable=False)
    # Snapshot of parts.revision when the entry was recorded (same width).
    part_revision = Column(String(20), nullable=False)
    kind = Column(String(30), nullable=False)
    status = Column(String(30), nullable=False)
    title = Column(String(200), nullable=True)
    description = Column(Text, nullable=False)

    # Item identity: the find-number snapshot + component carry the meaning (module docstring).
    find_number = Column(String(20), nullable=True)
    component_part_id = Column(
        Integer, ForeignKey("parts.id", name="fk_part_change_entries_component_part"), nullable=True
    )
    # Snapshot of the COMPONENT's parts.revision when the entry was recorded (set whenever a
    # component is resolved, a revision bump or not), so the record keeps naming the drawing
    # revision the change was made against after the component moves on.
    component_revision = Column(String(20), nullable=True)
    # The component's part_revisions row the change produced (PR 4c's BOM-row bump). part_revisions
    # is append-only and never deleted, so a plain FK. 4a's verbs leave it NULL.
    component_part_revision_id = Column(
        Integer,
        ForeignKey("part_revisions.id", name="fk_part_change_entries_component_part_revision"),
        nullable=True,
    )
    # The ONE SET NULL on a record FK here: BOM lines are physically deleted and copied with new
    # ids, so this is a convenience link; find_number above keeps the meaning.
    bom_item_id = Column(
        Integer,
        ForeignKey("bom_items.id", name="fk_part_change_entries_bom_item", ondelete="SET NULL"),
        nullable=True,
    )

    # Optional links.
    # SET NULL: a nest-package re-import physically deletes nests (module docstring).
    laser_nest_id = Column(
        Integer,
        ForeignKey("laser_nests.id", name="fk_part_change_entries_laser_nest", ondelete="SET NULL"),
        nullable=True,
    )
    laser_nest_revision_id = Column(
        Integer,
        ForeignKey("laser_nest_revisions.id", name="fk_part_change_entries_laser_nest_revision"),
        nullable=True,
    )
    document_id = Column(Integer, ForeignKey("documents.id", name="fk_part_change_entries_document"), nullable=True)
    work_order_id = Column(
        Integer, ForeignKey("work_orders.id", name="fk_part_change_entries_work_order"), nullable=True
    )
    unit_number = Column(String(50), nullable=True)
    eco_id = Column(
        Integer, ForeignKey("engineering_change_orders.id", name="fk_part_change_entries_eco"), nullable=True
    )
    implemented_by_entry_id = Column(
        Integer, ForeignKey("part_change_entries.id", name="fk_part_change_entries_implemented_by"), nullable=True
    )
    superseded_by_entry_id = Column(
        Integer, ForeignKey("part_change_entries.id", name="fk_part_change_entries_superseded_by"), nullable=True
    )
    # The entry this row is a carried copy of (PR 10b, migration 146): a plain self-FK, no ON DELETE
    # (entries are never physically deleted). NULL on every entry that is not a copy.
    carried_from_entry_id = Column(Integer, ForeignKey("part_change_entries.id", name=CARRIED_FROM_FK), nullable=True)
    scope = Column(String(20), nullable=False, default=SCOPE_ALL_UNITS)

    # Authorship. legacy_initials is the workbook's initials kept as written (D14).
    author_id = Column(Integer, ForeignKey("users.id", name="fk_part_change_entries_author"), nullable=True)
    author_name = Column(String(255), nullable=True)
    legacy_initials = Column(String(20), nullable=True)
    # The date the change happened (the workbook's date), not created_at.
    occurred_on = Column(Date, nullable=False)

    # Verification snapshot (the latest verified event).
    verified_by = Column(Integer, ForeignKey("users.id", name="fk_part_change_entries_verified_by"), nullable=True)
    verified_at = Column(DateTime, nullable=True)
    verified_work_order_id = Column(
        Integer, ForeignKey("work_orders.id", name="fk_part_change_entries_verified_work_order"), nullable=True
    )
    verified_unit_number = Column(String(50), nullable=True)

    # Latest-response snapshot (the latest responded event).
    response_text = Column(Text, nullable=True)
    response_by = Column(Integer, ForeignKey("users.id", name="fk_part_change_entries_response_by"), nullable=True)
    response_on = Column(Date, nullable=True)

    # Import provenance (PR 4d).
    source = Column(String(20), nullable=False, default=SOURCE_APP)
    import_source_ref = Column(String(200), nullable=True)
    # The create's idempotency key (see REQUEST_KEY_*): a replay by the same author returns this row.
    request_key = Column(String(REQUEST_KEY_MAX_LENGTH), nullable=True)

    created_by = Column(Integer, ForeignKey("users.id", name="fk_part_change_entries_created_by"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_by = Column(Integer, ForeignKey("users.id", name="fk_part_change_entries_updated_by"), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    version = Column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": version}

    @property
    def label(self) -> str:
        return entry_label(self.id)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<PartChangeEntry {self.id} part={self.part_id} {self.kind}/{self.status}>"


class PartChangeEvent(Base, TenantMixin):
    """One thing that happened to a change-log entry. Append-only -- see the module docstring."""

    __tablename__ = EVENTS_TABLE
    __table_args__ = (
        CheckConstraint(EVENT_KIND_CHECK, name="ck_part_change_events_kind"),
        CheckConstraint(EVENT_ACTOR_CHECK, name="ck_part_change_events_actor"),
        Index("ix_part_change_events_entry_created", "entry_id", "created_at", "id"),
    )

    id = Column(Integer, primary_key=True)
    entry_id = Column(Integer, ForeignKey("part_change_entries.id", name="fk_part_change_events_entry"), nullable=False)
    kind = Column(String(30), nullable=False)
    from_status = Column(String(30), nullable=True)
    to_status = Column(String(30), nullable=True)
    body = Column(Text, nullable=True)
    decision = Column(String(30), nullable=True)
    work_order_id = Column(
        Integer, ForeignKey("work_orders.id", name="fk_part_change_events_work_order"), nullable=True
    )
    unit_number = Column(String(50), nullable=True)
    actor_id = Column(Integer, ForeignKey("users.id", name="fk_part_change_events_actor"), nullable=True)
    actor_name = Column(String(255), nullable=True)
    legacy_initials = Column(String(20), nullable=True)
    occurred_on = Column(Date, nullable=True)
    changes = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<PartChangeEvent {self.id} entry={self.entry_id} {self.kind}>"


@event.listens_for(PartChangeEvent, "before_update")
@event.listens_for(PartChangeEvent, "before_delete")
def _refuse_event_mutation(_mapper, _connection, _target):
    raise ValueError(IMMUTABLE_MESSAGE)


def _security_statements(table: str) -> tuple:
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
    END $$""",  # nosec B608 - table name is this module's constant, never input
    )


# Lock-step with migration 142. ``create_all`` is a supported bootstrap path, and mapper events
# alone do not protect bulk SQL or another database connection. Postgres only: deny-by-default
# RLS with zero policies on both tables (``FROM PUBLIC`` too, per 113), the Supabase roles named
# only inside ``pg_roles`` existence checks, and the events table's immutability trigger.
for _statement in _security_statements(ENTRIES_TABLE):
    event.listen(PartChangeEntry.__table__, "after_create", DDL(_statement).execute_if(dialect="postgresql"))

_events = PartChangeEvent.__table__
for _statement in _security_statements(EVENTS_TABLE) + (
    f"""CREATE OR REPLACE FUNCTION {REFUSE_MUTATION_FUNCTION}() RETURNS TRIGGER
      LANGUAGE plpgsql SET search_path = '' AS $$ BEGIN
        RAISE EXCEPTION '{IMMUTABLE_MESSAGE}' USING ERRCODE = '23514';
        RETURN NULL;
      END; $$""",
    f"DROP TRIGGER IF EXISTS {ROW_TRIGGER} ON {EVENTS_TABLE}",
    f"CREATE TRIGGER {ROW_TRIGGER} BEFORE UPDATE OR DELETE ON {EVENTS_TABLE} "
    f"FOR EACH ROW EXECUTE FUNCTION {REFUSE_MUTATION_FUNCTION}()",
    f"DROP TRIGGER IF EXISTS {TRUNCATE_TRIGGER} ON {EVENTS_TABLE}",
    f"CREATE TRIGGER {TRUNCATE_TRIGGER} BEFORE TRUNCATE ON {EVENTS_TABLE} "
    f"FOR EACH STATEMENT EXECUTE FUNCTION {REFUSE_MUTATION_FUNCTION}()",
):
    event.listen(_events, "after_create", DDL(_statement).execute_if(dialect="postgresql"))
event.listen(
    _events,
    "after_drop",
    DDL(f"DROP FUNCTION IF EXISTS {REFUSE_MUTATION_FUNCTION}()").execute_if(dialect="postgresql"),
)
