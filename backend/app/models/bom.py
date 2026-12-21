import enum
from datetime import datetime
from typing import Dict, Iterable, Set, Tuple

from sqlalchemy import (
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
    UniqueConstraint,
    and_,
    case,
    text,
)
from sqlalchemy.orm import relationship

from app.db.database import Base
from app.db.mixins import SoftDeleteMixin, TenantMixin


class BOMItemType(str, enum.Enum):
    MAKE = "make"  # Parts we manufacture
    BUY = "buy"  # Parts we purchase
    PHANTOM = "phantom"  # Sub-assembly that explodes into its components


class BOMSourcing(str, enum.Enum):
    """Where a BOM line's component comes from (migration 139, ``bom_items.sourcing``).

    Stored as a plain ``String(20)`` with the ``ck_bom_items_sourcing`` CHECK, never a native
    enum, so a new value is a CHECK swap rather than an ``ALTER TYPE``.
    """

    IN_HOUSE = "in_house"  # the default: every pre-139 line reads this
    OUTSOURCED = "outsourced"  # bought finished (requires item_type 'buy'; validated in the service)
    CUSTOMER_SUPPLIED = "customer_supplied"  # mirrors Part.customer_supplied (validated in the service)


# The one spelling of ``ck_bom_items_sourcing``. Migration 139 carries its own frozen copy of this
# text; change the two together.
BOM_SOURCING_CHECK = "sourcing IN (" + ", ".join(f"'{value.value}'" for value in BOMSourcing) + ")"


class BOMReleaseMode(str, enum.Enum):
    """How a later batch release treats this BOM line (migration 149).

    Stored as a plain ``String(20)`` with ``ck_bom_items_release``. There is no third mode:
    ``NULL`` is unset, not a choice. ``batch`` lines that share a ``release_group`` on one BOM
    are the lines a later release would put on one child work order. ``skip`` stays off those
    children. This slice stores the mark only; it does not create work orders.
    """

    BATCH = "batch"
    SKIP = "skip"


# Frozen with migration 149. Unset is both columns NULL. Skip carries no group. Batch requires
# a group of 1–50 characters. No server default, so an existing line stays unset.
# A CHECK passes when its expression is NULL, so a boolean OR is not enough: a NULL mode
# compared with ``=`` makes the whole OR unknown and the row would be accepted. The CASE
# is 1 or 0, never unknown.
BOM_RELEASE_CHECK = (
    "CASE "
    "WHEN release_mode IS NULL AND release_group IS NULL THEN 1 "
    "WHEN release_mode = 'skip' AND release_group IS NULL THEN 1 "
    "WHEN release_mode = 'batch' AND release_group IS NOT NULL "
    "AND length(trim(release_group)) >= 1 AND length(trim(release_group)) <= 50 THEN 1 "
    "ELSE 0 END = 1"
)
RELEASE_GROUP_MAX_LENGTH = 50


class BOMLineType(str, enum.Enum):
    """Line type for BOM items - determines how item is treated in production"""

    COMPONENT = "component"  # Standard manufactured or purchased component
    HARDWARE = "hardware"  # COTS hardware (bolts, nuts, washers, etc.)
    CONSUMABLE = "consumable"  # Consumables (adhesives, lubricants, etc.)
    REFERENCE = "reference"  # Reference only - not consumed (documentation, tooling)


# The predicate of ``uq_boms_company_part_active`` (migration 144 carries a frozen copy; the
# migration test pins them equal). ``is_active`` alone, NOT ``... AND NOT is_deleted``: the two
# ``include_deleted=True`` resolver callers (backflush) must also see at most one row, and
# ``DELETE /bom/{id}`` clears ``is_active`` with the tombstone. One string compiles on both
# dialects; a NULL ``is_active`` falls out of the predicate and out of every ``== True`` reader.
ACTIVE_BOM_PREDICATE = "is_active"

UNIQUE_BOM_REVISION = "uq_boms_company_part_revision"
UNIQUE_ACTIVE_BOM = "uq_boms_company_part_active"

# The normalized BOM label key (migration 147 carries a frozen copy; the migration test pins them
# equal). ``trim``, never ``btrim``: SQLite has no ``btrim`` (PostgreSQL may display the stored
# expression as ``btrim(...)`` or ``TRIM(BOTH FROM ...)``, depending on version). Both dialects' ``trim()`` strip SPACES only (Python ``.strip()`` strips all
# whitespace); every new write is fully stripped and upper-cased, so only a legacy ``"B\t"`` could
# slip past the index. The ``_bom_at_label`` probe compares the same expression.
BOM_LABEL_KEY_SQL = "upper(trim(revision))"
UNIQUE_BOM_REVISION_NORMALIZED = "uq_boms_company_part_revision_norm"


class BOM(Base, SoftDeleteMixin, TenantMixin):
    """Bill of Materials - Top level BOM for a part/assembly.

    One BOM per (company, part, revision), at most ONE of them active (migration 144, D18). The
    creation doors (``POST /bom/``, the importers) still refuse a second BOM row for a part; the
    verbs that add a new customer revision's BOM are PR 7b. "The BOM" of a part is the active
    one (``work_orders._get_active_bom``); "the BOM a work order was built from" is
    ``WorkOrder.bom_id`` (``work_orders.bom_for_work_order``).
    """

    __tablename__ = "boms"
    __table_args__ = (
        # Lock-step with migration 144 (the 042/078/079/080 convention). Replaces the GLOBAL
        # ``unique=True`` that ``part_id`` used to carry.
        UniqueConstraint("company_id", "part_id", "revision", name=UNIQUE_BOM_REVISION),
        # At most one active BOM per part. Both dialects (074/076/087 convention): a
        # ``postgresql_where`` alone degrades to a FULL unique on SQLite. Not deferrable (no
        # partial index can be), so switching the active revision must clear the old row and
        # flush BEFORE setting the new one.
        Index(
            UNIQUE_ACTIVE_BOM,
            "company_id",
            "part_id",
            unique=True,
            postgresql_where=text(ACTIVE_BOM_PREDICATE),
            sqlite_where=text(ACTIVE_BOM_PREDICATE),
        ),
        # Lock-step with migration 147: one label per part up to case and surrounding spaces. FULL
        # (tombstones count, as the raw key above), NULL labels distinct. Expression index, the
        # ``uq_oee_company_wc_date_shift`` shape, so create_all builds the same stored DDL on
        # both dialects. A SQLite ``batch_alter_table`` rebuild of ``boms`` would silently drop it
        # (reflection skips expression indexes): a revision that rebuilds ``boms`` must re-create it.
        Index(
            UNIQUE_BOM_REVISION_NORMALIZED,
            "company_id",
            "part_id",
            text(BOM_LABEL_KEY_SQL),
            unique=True,
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    part_id = Column(Integer, ForeignKey("parts.id"), nullable=False)
    revision = Column(String(20), default="A")
    description = Column(Text)

    # Status
    status = Column(String(50), default="draft")  # draft, released, obsolete
    is_active = Column(Boolean, default=True)

    # BOM Type for multi-level support
    bom_type = Column(String(50), default="standard")  # standard, phantom, configurable

    # Effectivity dates for AS9100D
    effective_date = Column(DateTime, nullable=True)
    obsolete_date = Column(DateTime, nullable=True)

    # Audit fields
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    # Lineage FKs mirror migration 080 (originally 003; skipped by the
    # create_all+stamp bootstrap).
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL", name="fk_boms_created_by"), nullable=True)
    approved_by = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL", name="fk_boms_approved_by"), nullable=True
    )
    approved_at = Column(DateTime, nullable=True)

    # Relationships
    part = relationship("Part", back_populates="boms")
    items = relationship("BOMItem", back_populates="bom", cascade="all, delete-orphan", order_by="BOMItem.item_number")


def live_active_bom_first() -> tuple:
    """``ORDER BY`` clauses for "which of this part's BOM rows do I mean" (migration 144).

    The live ACTIVE BOM first, then any other live row, then tombstones; newest id first within
    each. For the probes that used to rely on ``boms.part_id`` being unique and took
    ``.first()``: with a single row per part (all a creation door can make today) the order is
    moot, and once a part holds a BOM per revision it makes the answer deterministic and the
    active revision.
    """
    return (
        case(
            (and_(BOM.is_active == True, BOM.is_deleted == False), 0),  # noqa: E712
            (BOM.is_deleted == False, 1),  # noqa: E712
            else_=2,
        ),
        BOM.id.desc(),
    )


def representative_bom_ids(boms: Iterable["BOM"]) -> Set[int]:
    """One BOM id per part out of ``boms``: the active one, else the newest (migration 144).

    The where-used reads list each parent ASSEMBLY once. Once a parent holds a BOM per
    revision, its lines would otherwise repeat once per revision; the row kept is labelled with
    its ``bom_revision``. Pure: the caller has already applied every tenant and tombstone
    predicate.
    """
    chosen: Dict[int, Tuple[Tuple[int, int], int]] = {}
    for bom in boms:
        rank = (0 if bom.is_active else 1, -int(bom.id))
        current = chosen.get(bom.part_id)
        if current is None or rank < current[0]:
            chosen[bom.part_id] = (rank, int(bom.id))
    return {bom_id for _, bom_id in chosen.values()}


class BOMItem(Base, TenantMixin):
    """Individual line item in a BOM - supports multi-level nesting"""

    __tablename__ = "bom_items"
    # Lock-step with migration 080_restore_stamped_over_con (originally
    # migration 003, which the create_all+stamp bootstrap skipped). 003's
    # chk_bom_items_quantity_positive is DELIBERATELY not restored: a BOM line
    # with quantity <= 0 is a designed, representable state -- surfaced by the
    # blocking zero_bom_quantity / negative_bom_quantity backflush diagnostics
    # and corrected by a human, never made unrepresentable at the DB. See
    # migration 080's DELIBERATE EXCLUSIONS.
    __table_args__ = (
        CheckConstraint("scrap_factor >= 0 AND scrap_factor <= 1", name="chk_bom_items_scrap_factor_range"),
        # Lock-step with migration 139.
        CheckConstraint(BOM_SOURCING_CHECK, name="ck_bom_items_sourcing"),
        CheckConstraint(BOM_RELEASE_CHECK, name="ck_bom_items_release"),
    )

    id = Column(Integer, primary_key=True, index=True)
    bom_id = Column(Integer, ForeignKey("boms.id"), nullable=False, index=True)
    component_part_id = Column(Integer, ForeignKey("parts.id"), nullable=False, index=True)

    # Item details
    item_number = Column(Integer, nullable=False)  # Line item number (10, 20, 30...)
    quantity = Column(Float, nullable=False, default=1.0)
    # Use String to bypass SQLAlchemy's enum handling - PostgreSQL cast will handle it
    item_type = Column(String(20), nullable=False)  # stores: 'make', 'buy', 'phantom'
    line_type = Column(String(20), nullable=False, default='component')  # stores: 'component', 'hardware', etc.

    # Unit of measure for this line (may differ from part UOM)
    unit_of_measure = Column(String(20), default="each")

    # Hardware-specific fields
    torque_spec = Column(String(100), nullable=True)  # e.g., "25 ft-lbs"
    installation_notes = Column(Text, nullable=True)  # Assembly instructions

    # Reference designator for assemblies (e.g., "R1, R2, R3" for resistors)
    reference_designator = Column(String(255))

    # Find number - used in drawings (1, 2, 3...)
    find_number = Column(String(20))

    # Notes/instructions
    notes = Column(Text)

    # Where the component comes from (migration 139): a ``BOMSourcing`` value. NOT NULL with a
    # constant server default, so every pre-139 line reads ``in_house`` with no UPDATE. The
    # consistency rules (customer_supplied <-> Part.customer_supplied, outsourced -> item_type
    # 'buy') are validated in the BOM item service, never inferred or rewritten.
    sourcing = Column(String(20), nullable=False, server_default="in_house", default=BOMSourcing.IN_HOUSE.value)
    # Display grouping for spliced pieces on a FLAT unit BOM (migration 139): the parent find #
    # a piece belongs to (``'27'`` for find #s ``27-1``..``27-4``). Each piece is its own Part.
    # NOT a second hierarchy -- a real sub-assembly uses the existing multi-level BOM.
    splice_group = Column(String(20), nullable=True)
    # Migration 149. Nullable on purpose: NULL is unset, not a mode, and there is no server
    # default and no backfill. ``batch`` requires ``release_group``; ``skip`` forbids one
    # (``ck_bom_items_release``). The group is a planner-typed key (BRAKE, ROLL, WELD-SUB).
    release_mode = Column(String(20), nullable=True)
    release_group = Column(String(RELEASE_GROUP_MAX_LENGTH), nullable=True)
    # Migration 154. Optional planner tags, comma-separated, written only through
    # ``services.bom_line_tags``. NULL is untagged.
    tags = Column(String(263), nullable=True)

    # Optional machine for this line. Batch release uses it when the component
    # has no released routing: the child operation takes this work center, then
    # the request's group default. Null is unset. The column already existed;
    # Upgrade 1 exposes it on the BOM editor rather than adding a second name.
    work_center_id = Column(Integer, ForeignKey("work_centers.id"), nullable=True)
    operation_sequence = Column(Integer, default=10)  # 10, 20, 30...

    # Scrap factor for material planning
    scrap_factor = Column(Float, default=0.0)  # 0.05 = 5% scrap allowance

    # Lead time offset (days before parent is needed)
    lead_time_offset = Column(Integer, default=0)

    # Optional/alternate part flags
    is_optional = Column(Boolean, default=False)
    is_alternate = Column(Boolean, default=False)
    alternate_group = Column(String(50), nullable=True)  # Groups alternates together

    # Audit fields
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    bom = relationship("BOM", back_populates="items")
    component_part = relationship("Part", foreign_keys=[component_part_id])
    work_center = relationship("WorkCenter")
