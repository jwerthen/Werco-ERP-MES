"""Same-as groups (migration 145): parts a person has asserted are the identical physical item.

Two units of one drawing family can carry the same cut part under two part numbers (the find
number shifts between units, and the ERP has no geometry hash to compare). A person -- never the
system -- asserts that such parts are the SAME physical item, with a required reason ("same DXF,
rev 2 drawing"), and the part pages can then show the change log and laser-nest history of every
member together. Display only: verification, carry-forward, the floor "changed -- verify" chip,
the laser nest parts matcher, MRP, inventory and costing never read a group.

``part_same_as_groups`` -- one row per group
--------------------------------------------
A SYMMETRIC group, not pairwise links: "same physical item" is an equivalence, so linking A~B
and B~C puts A, B and C in one group and no reader ever walks a graph. ``version`` is the
mapper's ``version_id_col`` (invariant 4's contended-path shape): every member change bumps it
through an ORM update of the group row, so a stale concurrent write raises ``StaleDataError``,
and the write verbs also compare it against the caller's explicit ``expected_version``.

``part_same_as_members`` -- one row per member part
----------------------------------------------------
``UniqueConstraint(company_id, part_id)`` -- a part is in at most one group. This is a RESOLVER
INDEX, not the record (the ``PartNumberAlias`` posture): there is no soft-delete mask, unlink
physically deletes the member row, and the required ``audit_log`` row written in the same
transaction (group id, part id, part-number snapshot, reason) is the record.

* ``group_id`` is a plain FK with NO ``ON DELETE``: the service deletes the member rows and then
  the group explicitly, one audit row each. A ``CASCADE`` would let a stray group delete remove
  members with no audit row; the relationship below therefore carries no delete cascade either.
* ``part_id`` is a plain FK with NO ``ON DELETE``: parts are soft-deleted (a deleted or inactive
  member stays in its group), and the hard-delete door refuses a member part until it is
  unlinked, so the FK never surfaces as a database error.

Both tables are tenant data (``TenantMixin``). Postgres only: RLS enabled with zero policies and
``REVOKE ALL ... FROM PUBLIC`` on each table and its ``_id_seq``, the Supabase roles only inside
``pg_roles`` checks -- in lock-step with the migration.
"""

from datetime import datetime

from sqlalchemy import (
    DDL,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import relationship

from app.db.database import Base
from app.db.mixins import TenantMixin

# Frozen in migration 145 too (the migration test pins them equal).
GROUP_VERSION_CHECK = "version >= 1"
MEMBER_REASON_CHECK = "length(trim(reason)) > 0"

LABEL_MAX = 200


class PartSameAsGroup(Base, TenantMixin):
    """A set of parts asserted to be the identical physical item. See the module docstring."""

    __tablename__ = "part_same_as_groups"
    __table_args__ = (CheckConstraint(GROUP_VERSION_CHECK, name="ck_part_same_as_groups_version"),)

    id = Column(Integer, primary_key=True)
    label = Column(String(LABEL_MAX), nullable=True)
    note = Column(Text, nullable=True)

    created_by = Column(Integer, ForeignKey("users.id", name="fk_part_same_as_groups_created_by"), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    version = Column(Integer, nullable=False, default=1, server_default="1")

    __mapper_args__ = {"version_id_col": version}

    # No delete cascade, on purpose: members are deleted explicitly, one audit row each.
    members = relationship("PartSameAsMember", back_populates="group", order_by="PartSameAsMember.id")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<PartSameAsGroup {self.id} v{self.version}>"


class PartSameAsMember(Base, TenantMixin):
    """One part's membership in a same-as group. Physically deleted on unlink (the audit row is the record)."""

    __tablename__ = "part_same_as_members"
    __table_args__ = (
        CheckConstraint(MEMBER_REASON_CHECK, name="ck_part_same_as_members_reason"),
        # A part is in at most one group.
        UniqueConstraint("company_id", "part_id", name="uq_part_same_as_members_company_part"),
        # "Every member of this group."
        Index("ix_part_same_as_members_company_group", "company_id", "group_id"),
    )

    id = Column(Integer, primary_key=True)
    # Plain FK, NO ON DELETE (module docstring).
    group_id = Column(
        Integer, ForeignKey("part_same_as_groups.id", name="fk_part_same_as_members_group"), nullable=False
    )
    # Plain FK, NO ON DELETE (module docstring).
    part_id = Column(Integer, ForeignKey("parts.id", name="fk_part_same_as_members_part"), nullable=False)

    added_by = Column(Integer, ForeignKey("users.id", name="fk_part_same_as_members_added_by"), nullable=False)
    added_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    # Why a person asserted this part is the same physical item. Required, never blank.
    reason = Column(Text, nullable=False)

    group = relationship("PartSameAsGroup", back_populates="members")
    part = relationship("Part", foreign_keys=[part_id])

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<PartSameAsMember group={self.group_id} part={self.part_id}>"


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


# Lock-step with migration 145. ``create_all`` is a supported bootstrap path. Postgres only:
# RLS / REVOKE on both tables (deny-by-default, zero policies; ``FROM PUBLIC`` too, per 113;
# Supabase roles only inside ``pg_roles`` checks).
for _model in (PartSameAsGroup, PartSameAsMember):
    for _statement in _security_statements(_model.__tablename__):
        event.listen(_model.__table__, "after_create", DDL(_statement).execute_if(dialect="postgresql"))
