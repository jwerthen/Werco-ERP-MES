import enum
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, Float, ForeignKey, Integer, String, Text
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


class BOMLineType(str, enum.Enum):
    """Line type for BOM items - determines how item is treated in production"""

    COMPONENT = "component"  # Standard manufactured or purchased component
    HARDWARE = "hardware"  # COTS hardware (bolts, nuts, washers, etc.)
    CONSUMABLE = "consumable"  # Consumables (adhesives, lubricants, etc.)
    REFERENCE = "reference"  # Reference only - not consumed (documentation, tooling)


class BOM(Base, SoftDeleteMixin, TenantMixin):
    """Bill of Materials - Top level BOM for a part/assembly"""

    __tablename__ = "boms"

    id = Column(Integer, primary_key=True, index=True)
    part_id = Column(Integer, ForeignKey("parts.id"), nullable=False, unique=True)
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
    part = relationship("Part", back_populates="bom")
    items = relationship("BOMItem", back_populates="bom", cascade="all, delete-orphan", order_by="BOMItem.item_number")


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

    # For operations - which work center processes this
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
