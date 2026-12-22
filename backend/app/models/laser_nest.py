from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import relationship

from app.db.database import Base
from app.db.mixins import SoftDeleteMixin, TenantMixin

# The largest run count one nest may carry. A DESIGN DEFAULT the owner accepted on
# 2026-11-09 and can still change: no real nest runs anywhere near this many sheets, so
# anything above it is a misread, not a plan. It is enforced at every door that writes
# ``LaserNest.planned_runs`` -- manual create and PATCH (422), the package import rows
# (400), the MCP ``add_laser_nest`` schema (``maximum``) -- and an AI-extracted count above
# it is treated as NOT READ (floored to 1, low confidence, with a warning) rather than
# passed through. Before the bound, a count from 10,000 up to int4's 2,147,483,647 was
# stored without complaint, and only a count past 2,147,483,647 (an 11-digit misread, say)
# overflowed this ``Integer`` column as a 500 on Postgres. No migration: the column is
# unchanged, and a row stored above the bound before it existed keeps its value. The
# bound bites that row only when a write sends ``planned_runs`` -- the manual modal's
# edit always does -- and then the count must come down to 9,999 or less (422 otherwise).
MAX_PLANNED_RUNS = 9_999


class LaserNestPackage(Base, TenantMixin):
    """Imported laser nest package.

    Classic flow: tied to a parent assembly work order (``parent_work_order_id``
    set) with the nests built onto a LASER_CUTTING child WO. Standalone flow:
    the package is imported straight into a part-less laser-cutting WO with no
    parent, so ``parent_work_order_id`` is NULL and ``child_work_order_id``
    points at the standalone nest WO.
    """

    __tablename__ = "laser_nest_packages"

    id = Column(Integer, primary_key=True, index=True)
    # NULLABLE: standalone nest packages have no parent assembly work order.
    parent_work_order_id = Column(Integer, ForeignKey("work_orders.id"), nullable=True, index=True)
    child_work_order_id = Column(Integer, ForeignKey("work_orders.id"), nullable=True, index=True)
    # Shared assembly default for the package (migration 155). Set when every live
    # nest names the same unit; NULL when nests disagree or none is tagged.
    unit_part_id = Column(
        Integer, ForeignKey("parts.id", name="fk_laser_nest_packages_unit_part"), nullable=True, index=True
    )
    package_name = Column(String(255), nullable=False)
    source_path = Column(String(1000), nullable=True)
    import_status = Column(String(50), default="imported", nullable=False, index=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    parent_work_order = relationship("WorkOrder", foreign_keys=[parent_work_order_id])
    child_work_order = relationship("WorkOrder", foreign_keys=[child_work_order_id])
    unit_part = relationship("Part", foreign_keys=[unit_part_id])
    nests = relationship("LaserNest", back_populates="package", cascade="all, delete-orphan", order_by="LaserNest.id")


class LaserNest(Base, TenantMixin, SoftDeleteMixin):
    """One nest sheet/run plan represented as one shop-floor operation.

    A nest is either *imported* (parsed from an uploaded laser package, so it
    carries a ``cnc_file_name``) or *manual* (an operator-keyed program with no
    uploaded file, so ``cnc_file_name`` is NULL). The manual case is why
    ``cnc_file_name`` is nullable. ``SoftDeleteMixin`` lets a manually-created
    nest be (soft) deleted without breaking traceability or the package's run
    history -- queries against laser nests must filter ``is_deleted == False``.
    """

    __tablename__ = "laser_nests"
    __table_args__ = (
        UniqueConstraint("work_order_operation_id", name="uq_laser_nests_operation"),
        # Per-package uniqueness of (nest_name, cnc_file_name). On Postgres NULLs
        # are distinct, so manual nests (cnc_file_name IS NULL) never false-collide
        # with each other on this constraint even within the same package.
        UniqueConstraint("package_id", "nest_name", "cnc_file_name", name="uq_laser_nests_package_file"),
    )

    id = Column(Integer, primary_key=True, index=True)
    package_id = Column(Integer, ForeignKey("laser_nest_packages.id"), nullable=False, index=True)
    work_order_operation_id = Column(Integer, ForeignKey("work_order_operations.id"), nullable=True, index=True)
    nest_name = Column(String(255), nullable=False)
    # NULLABLE: manual nests have no uploaded CNC file. Imported nests still set it.
    cnc_file_name = Column(String(255), nullable=True)
    cnc_file_path = Column(String(1000), nullable=True)
    # Operator-/machine-facing program number keyed on the laser. NOT unique --
    # the same program number recurs across jobs/materials. Indexed for lookup.
    cnc_number = Column(String(100), nullable=True, index=True)
    # Optional reference PDF stored via the existing Document model ("documents").
    # Mirrors Shipment.label_document_id in app/models/shipping.py.
    document_id = Column(Integer, ForeignKey("documents.id"), nullable=True, index=True)
    # The assembly / unit this nest is cutting for (migration 155). Office tag;
    # kept in sync with laser_nest_parts.unit_part_id on import, backfill and edits.
    # NULL means untagged. No ON DELETE: parts are only soft-deleted.
    unit_part_id = Column(Integer, ForeignKey("parts.id", name="fk_laser_nests_unit_part"), nullable=True, index=True)
    # Office clear of the assembly tag (migration 156). When true, nest_units
    # does not fall back to parts-row units or the parent / own part.
    unit_assembly_cleared = Column(Boolean, nullable=False, default=False, server_default="false")
    planned_runs = Column(Integer, default=1, nullable=False)
    completed_runs = Column(Float, default=0.0, nullable=False)
    material = Column(String(100), nullable=True)
    thickness = Column(String(50), nullable=True)
    sheet_size = Column(String(100), nullable=True)
    # The nest's current revision label (migration 138). Every nest starts at ``A``; each
    # replacement (``POST /laser-nests/{id}/replace``) advances it A -> B -> ... -> Z -> AA
    # (``laser_nest_revision_service.next_revision_label``) and appends an immutable
    # ``laser_nest_revisions`` row recording what changed. It describes the PROGRAM, so a
    # duplicate / template build carries it rather than restarting at ``A``. Written only by
    # the replace verbs and by the copy engine; never on a create/update request schema.
    revision = Column(String(10), nullable=False, default="A", server_default="A")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    package = relationship("LaserNestPackage", back_populates="nests")
    operation = relationship("WorkOrderOperation", back_populates="laser_nest")
    document = relationship("Document")
    unit_part = relationship("Part", foreign_keys=[unit_part_id])
    # The parts-table rows (migration 143) -- THE nest <-> part link. ORM cascade on purpose: the
    # DB's ON DELETE CASCADE does not fire on SQLite (foreign keys are never enabled there), and a
    # package re-import physically deletes nests through the package's own ORM cascade.
    parts = relationship(
        "LaserNestPart",
        back_populates="nest",
        cascade="all, delete-orphan",
        order_by="LaserNestPart.row_index",
    )

    @property
    def remaining_runs(self) -> float:
        return max(0.0, float(self.planned_runs or 0) - float(self.completed_runs or 0))
