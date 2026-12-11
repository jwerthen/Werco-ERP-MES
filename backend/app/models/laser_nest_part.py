"""Which parts a laser nest cuts (migration 143): the live link plus its append-only record.

A laser nest report PDF prints a parts table -- one row per DXF the program cuts, with the
pieces this program makes across its runs (``Sheet``), the job's total (``Total``) and the
pieces it could not place (``Missing``). ``services/laser_nest_parts_table.py`` reads that table
deterministically from the PDF's text layer, and ``services/laser_nest_parts_matcher.py``
proposes, for each row, the unit BOM line it cuts -- by find number only, and only on an exact,
unique hit. Two tables hold the result:

``laser_nest_parts`` -- THE nest <-> part link (one row per parts-table row of a live nest)
-------------------------------------------------------------------------------------------
Live and replaceable. ``part_id`` NULL is an UNMATCHED row, kept so a planner can resolve it
later. ``status`` is ``proposed`` (a matcher or copy suggestion -- never a commitment),
``confirmed`` (a person accepted it; ``confirmed_by`` / ``confirmed_at`` say who and when) or
``unmatched``. ``ck_laser_nest_parts_status`` ties ``part_id`` to the status, and
``ck_laser_nest_parts_confirmed`` requires the confirmation stamp. ``row_index`` is unique per
nest (``uq_laser_nest_parts_company_nest_row``), deliberately NOT ``part_id``: a real table can
cut one part from two DXFs. Every other reader (the part's Nests tab, the kiosk line, the
"changed -- verify" badge) reads THIS table; there is no second nest <-> part link.

* ``laser_nest_id`` cascades both ways a nest can vanish: the DB ``ON DELETE CASCADE`` on
  Postgres, and the ORM ``LaserNest.parts`` relationship (``all, delete-orphan``) because SQLite
  enforces no foreign keys in this project. A soft-deleted nest keeps its rows (its row stays).
* ``bom_item_id`` is ``ON DELETE SET NULL``: BOM lines are physically deleted and copied with new
  ids; ``find_number`` snapshots what the row named.
* ``part_id`` / ``unit_part_id`` carry no ``ON DELETE``: parts are only soft-deleted.

``laser_nest_part_records`` -- the append-only ledger of confirmed links
------------------------------------------------------------------------
A confirmed link is a traceability record (which program cut this part, for which job and unit),
and the live row is destroyed by a re-import, a nest replacement or a work order hard delete.
Before any of those removes a CONFIRMED row -- in the same transaction, before the delete -- a
record row is written here (events ``superseded_by_import`` / ``replaced`` /
``work_order_deleted``), and every confirmation writes ``confirmed``. Proposed and unmatched rows
are not history and are never recorded.

Same posture as ``laser_nest_revisions`` (138): the nest and work order are plain integers with
snapshots beside them (the record must outlive both and must not block their deletion; ``ON
DELETE SET NULL`` would be an ``UPDATE`` the trigger refuses), every other reference is a named
FK with no ``ON DELETE`` -- ``document_id`` included, which is why ``DELETE /documents/{id}``
refuses a document a record names -- the mapper events refuse an ORM update or delete, and on
Postgres a trigger refuses ``UPDATE`` / ``DELETE`` / ``TRUNCATE``. SQLite gets no trigger.

Both are business records beside the audit record: every write that creates, confirms or removes
a link also writes ``audit_log`` rows through ``AuditService`` in the same transaction.
"""

import enum
from datetime import datetime

from sqlalchemy import (
    DDL,
    JSON,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import relationship

from app.db.database import Base
from app.db.mixins import TenantMixin


class NestPartStatus(str, enum.Enum):
    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    UNMATCHED = "unmatched"


class NestPartMatchSource(str, enum.Enum):
    """Where a row's ``part_id`` came from."""

    PARSED = "parsed"  # the deterministic find-number matcher proposed it
    AI = "ai"  # transcribed by AI from a nest PDF with no text layer (6d), then matched; stored proposed / unmatched
    MANUAL = "manual"  # a person picked it
    COPIED = "copied"  # carried by a work-order duplicate / template build
    BACKFILL = "backfill"  # the re-parse of stored nest PDFs (6c)


class NestPartRecordEvent(str, enum.Enum):
    CONFIRMED = "confirmed"
    REPLACED = "replaced"
    SUPERSEDED_BY_IMPORT = "superseded_by_import"
    WORK_ORDER_DELETED = "work_order_deleted"


# Frozen in migration 143 too (the migration test pins them equal).
STATUS_CHECK = (
    "(status = 'unmatched' AND part_id IS NULL) OR (status IN ('proposed', 'confirmed') AND part_id IS NOT NULL)"
)
CONFIRMED_CHECK = "status <> 'confirmed' OR confirmed_at IS NOT NULL"
MATCH_SOURCE_CHECK = "match_source IN (" + ", ".join(f"'{source.value}'" for source in NestPartMatchSource) + ")"
VERSION_CHECK = "version >= 1"
ROW_INDEX_CHECK = "row_index >= 1"
RECORD_EVENT_CHECK = "event IN (" + ", ".join(f"'{kind.value}'" for kind in NestPartRecordEvent) + ")"

REFUSE_MUTATION_FUNCTION = "laser_nest_part_records_refuse_mutation"
ROW_TRIGGER = "trg_laser_nest_part_records_no_update_delete"
TRUNCATE_TRIGGER = "trg_laser_nest_part_records_no_truncate"
IMMUTABLE_MESSAGE = "Laser nest part records are immutable; record a new event."

# Bounds shared by the parser, the schemas and the columns.
FIND_NUMBER_MAX = 20
REFERENCE_MAX = 255


class LaserNestPart(Base, TenantMixin):
    """One parts-table row of a laser nest, and the part it cuts (when known). See the module docstring."""

    __tablename__ = "laser_nest_parts"
    __table_args__ = (
        CheckConstraint(STATUS_CHECK, name="ck_laser_nest_parts_status"),
        CheckConstraint(CONFIRMED_CHECK, name="ck_laser_nest_parts_confirmed"),
        CheckConstraint(MATCH_SOURCE_CHECK, name="ck_laser_nest_parts_match_source"),
        CheckConstraint(VERSION_CHECK, name="ck_laser_nest_parts_version"),
        CheckConstraint(ROW_INDEX_CHECK, name="ck_laser_nest_parts_row_index"),
        UniqueConstraint("company_id", "laser_nest_id", "row_index", name="uq_laser_nest_parts_company_nest_row"),
        # The FK cascade's lookup on Postgres (the unique above leads with company_id).
        Index("ix_laser_nest_parts_laser_nest", "laser_nest_id"),
        # "Which nests cut this part" (the part's Nests tab, the 5b badge).
        Index("ix_laser_nest_parts_company_part", "company_id", "part_id"),
        # The unmatched worklist.
        Index("ix_laser_nest_parts_company_status", "company_id", "status"),
    )

    id = Column(Integer, primary_key=True)
    laser_nest_id = Column(
        Integer,
        ForeignKey("laser_nests.id", name="fk_laser_nest_parts_laser_nest", ondelete="CASCADE"),
        nullable=False,
    )
    # 1-based position in the PDF's parts table (the order printed).
    row_index = Column(Integer, nullable=False)

    # NULL = unmatched (kept for a planner pick).
    part_id = Column(Integer, ForeignKey("parts.id", name="fk_laser_nest_parts_part"), nullable=True)
    # The unit (assembly) whose BOM the find number was read against.
    unit_part_id = Column(Integer, ForeignKey("parts.id", name="fk_laser_nest_parts_unit_part"), nullable=True)
    bom_item_id = Column(
        Integer,
        ForeignKey("bom_items.id", name="fk_laser_nest_parts_bom_item", ondelete="SET NULL"),
        nullable=True,
    )

    # Snapshot of the find number read from the reference (leading dash dropped).
    find_number = Column(String(FIND_NUMBER_MAX), nullable=True)
    # Plain-string flags from the parser / matcher: dash_prefixed, maybe_truncated, ambiguous, ...
    find_flags = Column(JSON, nullable=False, default=list)
    # The Reference cell exactly as printed (a DXF file name, NOT a part number). Office-only:
    # never sent to a shop-floor payload.
    reference_raw = Column(String(REFERENCE_MAX), nullable=False)

    # Raw columns, stored as printed: ``Sheet`` = pieces this program makes across ALL its runs
    # (not per sheet); ``Total`` = the whole job's pieces, repeated on every nest that cuts the
    # part (never sum it across nests); ``Missing`` = pieces the program could not place.
    sheet_qty = Column(Integer, nullable=True)
    total_qty = Column(Integer, nullable=True)
    missing_qty = Column(Integer, nullable=True)
    # The header ``Quantity`` (runs) at parse time; per-sheet = sheet_qty / runs_at_parse when exact.
    runs_at_parse = Column(Integer, nullable=True)
    # ``QTY k PER UNIT`` when the reference states it -- a cross-check only, never authoritative.
    stated_qty_per_unit = Column(Integer, nullable=True)

    match_source = Column(String(20), nullable=False)
    status = Column(String(20), nullable=False)
    confirmed_by = Column(Integer, ForeignKey("users.id", name="fk_laser_nest_parts_confirmed_by"), nullable=True)
    confirmed_at = Column(DateTime, nullable=True)

    created_by = Column(Integer, ForeignKey("users.id", name="fk_laser_nest_parts_created_by"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    version = Column(Integer, nullable=False, default=1, server_default="1")

    nest = relationship("LaserNest", back_populates="parts")
    part = relationship("Part", foreign_keys=[part_id])
    unit_part = relationship("Part", foreign_keys=[unit_part_id])

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<LaserNestPart nest={self.laser_nest_id} row={self.row_index} {self.status}>"


class LaserNestPartRecord(Base, TenantMixin):
    """One event in a confirmed nest <-> part link's life. Append-only -- see the module docstring."""

    __tablename__ = "laser_nest_part_records"
    __table_args__ = (
        CheckConstraint(RECORD_EVENT_CHECK, name="ck_laser_nest_part_records_event"),
        # "Which programs cut this part", newest first.
        Index("ix_laser_nest_part_records_company_part", "company_id", "part_id", "created_at"),
        Index("ix_laser_nest_part_records_company_nest", "company_id", "laser_nest_id"),
        Index("ix_laser_nest_part_records_company_work_order", "company_id", "work_order_id"),
    )

    id = Column(Integer, primary_key=True)
    event = Column(String(30), nullable=False)

    # NO FOREIGN KEY, on purpose (module docstring): the record outlives the nest / work order.
    laser_nest_id = Column(Integer, nullable=True)
    work_order_id = Column(Integer, nullable=True)
    # Snapshots, readable after those rows are gone.
    work_order_number = Column(String(50), nullable=True)
    unit_number = Column(String(50), nullable=True)
    cnc_number = Column(String(100), nullable=True)
    nest_label = Column(String(255), nullable=False)
    nest_revision_label = Column(String(10), nullable=True)

    document_id = Column(Integer, ForeignKey("documents.id", name="fk_laser_nest_part_records_document"), nullable=True)
    part_id = Column(Integer, ForeignKey("parts.id", name="fk_laser_nest_part_records_part"), nullable=False)
    unit_part_id = Column(Integer, ForeignKey("parts.id", name="fk_laser_nest_part_records_unit_part"), nullable=True)

    find_number = Column(String(FIND_NUMBER_MAX), nullable=True)
    reference_raw = Column(String(REFERENCE_MAX), nullable=True)
    sheet_qty = Column(Integer, nullable=True)
    total_qty = Column(Integer, nullable=True)
    missing_qty = Column(Integer, nullable=True)
    planned_runs = Column(Integer, nullable=True)
    completed_runs = Column(Float, nullable=True)

    # Who confirmed the link this record describes (snapshot of the live row's stamp).
    link_confirmed_by = Column(
        Integer, ForeignKey("users.id", name="fk_laser_nest_part_records_link_confirmed_by"), nullable=True
    )
    link_confirmed_at = Column(DateTime, nullable=True)

    created_by = Column(Integer, ForeignKey("users.id", name="fk_laser_nest_part_records_created_by"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<LaserNestPartRecord {self.event} nest={self.laser_nest_id} part={self.part_id}>"


@event.listens_for(LaserNestPartRecord, "before_update")
@event.listens_for(LaserNestPartRecord, "before_delete")
def _refuse_record_mutation(_mapper, _connection, _target):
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


# Lock-step with migration 143. ``create_all`` is a supported bootstrap path, and mapper events
# alone do not protect bulk SQL or another connection. Postgres only: RLS / REVOKE on both tables
# (deny-by-default, zero policies; ``FROM PUBLIC`` too, per 113; Supabase roles only inside
# ``pg_roles`` checks) and the ledger's immutability trigger.
for _statement in _security_statements(LaserNestPart.__tablename__):
    event.listen(LaserNestPart.__table__, "after_create", DDL(_statement).execute_if(dialect="postgresql"))

_records = LaserNestPartRecord.__table__
for _statement in (
    *_security_statements(_records.name),
    f"""CREATE OR REPLACE FUNCTION {REFUSE_MUTATION_FUNCTION}() RETURNS TRIGGER
      LANGUAGE plpgsql SET search_path = '' AS $$ BEGIN
        RAISE EXCEPTION '{IMMUTABLE_MESSAGE}' USING ERRCODE = '23514';
        RETURN NULL;
      END; $$""",
    f"DROP TRIGGER IF EXISTS {ROW_TRIGGER} ON {_records.name}",
    f"CREATE TRIGGER {ROW_TRIGGER} BEFORE UPDATE OR DELETE ON {_records.name} "
    f"FOR EACH ROW EXECUTE FUNCTION {REFUSE_MUTATION_FUNCTION}()",
    f"DROP TRIGGER IF EXISTS {TRUNCATE_TRIGGER} ON {_records.name}",
    f"CREATE TRIGGER {TRUNCATE_TRIGGER} BEFORE TRUNCATE ON {_records.name} "
    f"FOR EACH STATEMENT EXECUTE FUNCTION {REFUSE_MUTATION_FUNCTION}()",
):
    event.listen(_records, "after_create", DDL(_statement).execute_if(dialect="postgresql"))
event.listen(
    _records,
    "after_drop",
    DDL(f"DROP FUNCTION IF EXISTS {REFUSE_MUTATION_FUNCTION}()").execute_if(dialect="postgresql"),
)
