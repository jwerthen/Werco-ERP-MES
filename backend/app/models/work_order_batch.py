"""Batch-release group: one housing release, its grouped children, and its unit jobs.

``parent_work_order_id`` stays the laser-child link. A shared brake job cannot name four
unit parents, and pointing unit jobs at a batch header would make
``find_parent_to_advance`` report the children complete the first time any unit finishes.
The group is a star: every unit depends on every batch child, recorded as members.

Lock-step with migration ``150_work_order_batches``.
"""

from datetime import datetime, timezone

from sqlalchemy import (
    DDL,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import relationship

from app.db.database import Base
from app.db.mixins import TenantMixin

MEMBER_ROLE_BATCH_CHILD = "batch_child"
MEMBER_ROLE_UNIT = "unit"
MEMBER_ROLES = (MEMBER_ROLE_BATCH_CHILD, MEMBER_ROLE_UNIT)

BATCH_MEMBER_ROLE_CHECK = (
    "CASE "
    "WHEN member_role = 'unit' AND release_group IS NULL THEN 1 "
    "WHEN member_role = 'batch_child' AND release_group IS NOT NULL "
    "AND length(trim(release_group)) >= 1 AND length(trim(release_group)) <= 50 THEN 1 "
    "ELSE 0 END = 1"
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class WorkOrderBatch(Base, TenantMixin):
    __tablename__ = "work_order_batches"
    __table_args__ = (CheckConstraint("batch_quantity >= 1", name="ck_work_order_batches_quantity_positive"),)

    id = Column(Integer, primary_key=True)
    part_id = Column(Integer, ForeignKey("parts.id"), nullable=False, index=True)
    batch_quantity = Column(Integer, nullable=False)
    customer_po = Column(String(100), nullable=True)
    due_date = Column(Date, nullable=True)
    customer_name = Column(String(255), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)

    members = relationship("WorkOrderBatchMember", back_populates="batch", order_by="WorkOrderBatchMember.id")


class WorkOrderBatchMember(Base, TenantMixin):
    __tablename__ = "work_order_batch_members"
    __table_args__ = (
        UniqueConstraint("batch_id", "work_order_id", name="uq_work_order_batch_members_batch_wo"),
        UniqueConstraint("work_order_id", name="uq_work_order_batch_members_work_order"),
        CheckConstraint(BATCH_MEMBER_ROLE_CHECK, name="ck_work_order_batch_members_role"),
    )

    id = Column(Integer, primary_key=True)
    batch_id = Column(Integer, ForeignKey("work_order_batches.id"), nullable=False, index=True)
    work_order_id = Column(Integer, ForeignKey("work_orders.id"), nullable=False, index=True)
    member_role = Column(String(20), nullable=False)
    release_group = Column(String(50), nullable=True)

    batch = relationship("WorkOrderBatch", back_populates="members")
    work_order = relationship("WorkOrder")


def security_sql(table: str) -> tuple[str, ...]:
    """RLS / REVOKE DDL. Migration 150 carries its own frozen copy; a test pins them equal."""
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


for _model in (WorkOrderBatch, WorkOrderBatchMember):
    for _statement in security_sql(_model.__tablename__):
        event.listen(_model.__table__, "after_create", DDL(_statement).execute_if(dialect="postgresql"))
