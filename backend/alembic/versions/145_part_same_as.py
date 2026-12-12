"""Part same-as groups: part_same_as_groups + part_same_as_members

Revision ID: 145_part_same_as
Revises: 144_bom_per_revision
Create Date: 2026-12-11

Context
-------
PR 10a of the unit change log plan: a person asserts, with a required reason, that two or more
manufactured parts on different units are the identical physical item, so the part pages can show
their change log and laser-nest history together. A SYMMETRIC group, not pairwise links (an
equivalence: A~B and B~C put all three in one group). Columns and the reasons behind each FK are
documented on the models (``app/models/part_same_as.py``):

1. ``part_same_as_groups`` -- one row per group. ``version`` is the mapper's ``version_id_col``
   (server default 1, ``ck_part_same_as_groups_version``).
2. ``part_same_as_members`` -- one row per member part. ``uq_part_same_as_members_company_part``
   is ``UniqueConstraint(company_id, part_id)`` (a part is in at most one group) -- never a
   column ``unique=True``. ``fk_part_same_as_members_group`` and ``fk_part_same_as_members_part``
   are plain FKs with NO ``ON DELETE``: members and groups are deleted explicitly by the service,
   one required audit row each, and parts are only soft-deleted (the hard-delete door refuses a
   member). ``ck_part_same_as_members_reason`` requires a non-blank reason.

Shape / compliance
------------------
- Both tables carry ``TenantMixin``'s ``company_id`` (Integer, unnamed FK ``companies.id`` as
  ``create_all`` emits it, NOT NULL, indexed ``ix_<table>_company_id``).
- RLS / REVOKE (each table and its ``_id_seq``) run under the dialect check ONLY, never under a
  table guard (``create_all`` may build the tables before this revision runs), and are idempotent.
  The Supabase roles are named only inside ``pg_roles`` existence checks. Deny-by-default with
  zero policies; ``FROM PUBLIC`` too, per ``113``.
- Nothing here reads or writes a row: both tables start empty (no backfill; no link is ever made
  automatically). ``audit_log`` is untouched.
- Model lock-step: ``PartSameAsGroup`` / ``PartSameAsMember`` carry identical names, types, CHECK
  texts (frozen copies below, pinned equal by the migration test), indexes, FKs and DDL.

Idempotent and reversible
-------------------------
- Every object is guarded independently (``088`` style): each table, each index, the unique
  constraint, each CHECK and each named FK. Over a ``create_all``-bootstrapped schema and on a
  re-run the upgrade emits nothing but the idempotent RLS / REVOKE DDL.
- ``--sql`` (offline) has no database to inspect: it renders the canonical statements.

Downgrade is LOSSY
------------------
It drops ``part_same_as_members`` and then ``part_same_as_groups`` (every link), each guarded by
existence. The audit rows every link / unlink produced stay on the hash chain, so the links can be
reconstructed from them. For a CODE rollback prefer a STAMP to ``144_bom_per_revision``: pre-145
code ignores both tables, and a re-upgrade is a guarded no-op that keeps every link.

Locking / operations note
-------------------------
Two new, empty tables. The FKs take SHARE ROW EXCLUSIVE on their referenced tables (``parts``,
``users``, ``companies``) for the instant of the CREATE; nothing is scanned.
``SET LOCAL lock_timeout = '5s'`` is taken around the DDL and handed back afterwards (precedent
``114``-``144``). Apply BEFORE (or with) the release that ships it.

Revision id ``145_part_same_as`` is 16 chars (<= 32, ``alembic_version.version_num``).
"""

from contextlib import contextmanager
from typing import Iterator, List, Optional, Tuple

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "145_part_same_as"
down_revision = "144_bom_per_revision"
branch_labels = None
depends_on = None

GROUPS = "part_same_as_groups"
MEMBERS = "part_same_as_members"

# Frozen copies of the CHECK texts in ``app.models.part_same_as`` (the migration test pins them equal).
GROUP_CHECKS: Tuple[Tuple[str, str], ...] = (("ck_part_same_as_groups_version", "version >= 1"),)
MEMBER_CHECKS: Tuple[Tuple[str, str], ...] = (("ck_part_same_as_members_reason", "length(trim(reason)) > 0"),)

UNIQUE_COMPANY_PART = ("uq_part_same_as_members_company_part", ["company_id", "part_id"])

# (name, local column, referred table, ondelete) -- every one plain, NO ON DELETE (module docstring).
GROUP_FKS: Tuple[Tuple[str, str, str, Optional[str]], ...] = (
    ("fk_part_same_as_groups_created_by", "created_by", "users", None),
)
MEMBER_FKS: Tuple[Tuple[str, str, str, Optional[str]], ...] = (
    ("fk_part_same_as_members_group", "group_id", GROUPS, None),
    ("fk_part_same_as_members_part", "part_id", "parts", None),
    ("fk_part_same_as_members_added_by", "added_by", "users", None),
)

GROUP_INDEXES: Tuple[Tuple[str, List[str]], ...] = (("ix_part_same_as_groups_company_id", ["company_id"]),)
MEMBER_INDEXES: Tuple[Tuple[str, List[str]], ...] = (
    ("ix_part_same_as_members_company_id", ["company_id"]),
    ("ix_part_same_as_members_company_group", ["company_id", "group_id"]),
)

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"


def _offline() -> bool:
    # ``--sql`` has no database to inspect: emit every statement.
    return bool(op.get_context().as_sql)


def _dialect() -> str:
    return op.get_context().dialect.name


def _inspector():
    return sa.inspect(op.get_bind())


def _has_table(table: str) -> bool:
    return not _offline() and _inspector().has_table(table)


def _has_index(table: str, name: str) -> bool:
    return _has_table(table) and any(index["name"] == name for index in _inspector().get_indexes(table))


def _has_unique(table: str, name: str) -> bool:
    return _has_table(table) and any(u.get("name") == name for u in _inspector().get_unique_constraints(table))


def _has_check(table: str, name: str) -> bool:
    return _has_table(table) and any(ck.get("name") == name for ck in _inspector().get_check_constraints(table))


def _has_foreign_key(table: str, name: str) -> bool:
    return _has_table(table) and any(fk.get("name") == name for fk in _inspector().get_foreign_keys(table))


@contextmanager
def _lock_timeout() -> Iterator[None]:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    yield
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def _fk_column(fks, column: str, *, nullable: bool = False) -> sa.Column:
    for name, local, referred, ondelete in fks:
        if local == column:
            return sa.Column(
                local, sa.Integer(), sa.ForeignKey(f"{referred}.id", name=name, ondelete=ondelete), nullable=nullable
            )
    raise KeyError(column)  # pragma: no cover - a typo in this module


def _create_groups_table() -> None:
    if _has_table(GROUPS):
        return
    op.create_table(
        GROUPS,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        sa.Column("label", sa.String(length=200), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        _fk_column(GROUP_FKS, "created_by"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        *(sa.CheckConstraint(text, name=name) for name, text in GROUP_CHECKS),
    )


def _create_members_table() -> None:
    if _has_table(MEMBERS):
        return
    op.create_table(
        MEMBERS,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        _fk_column(MEMBER_FKS, "group_id"),
        _fk_column(MEMBER_FKS, "part_id"),
        _fk_column(MEMBER_FKS, "added_by"),
        sa.Column("added_at", sa.DateTime(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        *(sa.CheckConstraint(text, name=name) for name, text in MEMBER_CHECKS),
        sa.UniqueConstraint(*UNIQUE_COMPANY_PART[1], name=UNIQUE_COMPANY_PART[0]),
    )


def _ensure_indexes(table: str, indexes) -> None:
    for name, columns in indexes:
        if _offline() or not _has_index(table, name):
            op.create_index(name, table, columns)


def _ensure_constraints(table: str, checks, fks, unique: Optional[Tuple[str, List[str]]] = None) -> None:
    """Add any CHECK / FK / unique missing from an existing table (each guarded on its own, ``088`` style).

    Online only: offline the CREATE TABLE above rendered every constraint inline.
    """
    if _offline() or not _has_table(table):
        return
    missing_checks = [(name, text) for name, text in checks if not _has_check(table, name)]
    missing_fks = [fk for fk in fks if not _has_foreign_key(table, fk[0])]
    add_unique = unique is not None and not _has_unique(table, unique[0])
    if not (missing_checks or missing_fks or add_unique):
        return
    with op.batch_alter_table(table) as batch:
        for name, text in missing_checks:
            batch.create_check_constraint(name, sa.text(text))
        for name, local, referred, ondelete in missing_fks:
            batch.create_foreign_key(name, referred, [local], ["id"], ondelete=ondelete)
        if add_unique and unique is not None:
            batch.create_unique_constraint(unique[0], unique[1])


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
    END $$""",  # nosec B608 - module constants only, never input
    )


def upgrade() -> None:
    with _lock_timeout():
        _create_groups_table()
        _ensure_constraints(GROUPS, GROUP_CHECKS, GROUP_FKS)
        _ensure_indexes(GROUPS, GROUP_INDEXES)
        _create_members_table()
        _ensure_constraints(MEMBERS, MEMBER_CHECKS, MEMBER_FKS, UNIQUE_COMPANY_PART)
        _ensure_indexes(MEMBERS, MEMBER_INDEXES)

    # RLS / REVOKE under the dialect check only -- never under a table guard -- because create_all
    # can build the tables before this revision runs (Postgres-only; every statement is idempotent).
    if _dialect() == "postgresql":
        for statement in _security_statements(GROUPS) + _security_statements(MEMBERS):
            op.execute(statement)


def downgrade() -> None:
    # LOSSY -- see the module docstring before running it. Members first: they reference groups.
    members_present = _offline() or _has_table(MEMBERS)
    groups_present = _offline() or _has_table(GROUPS)
    with _lock_timeout():
        if members_present:
            op.drop_table(MEMBERS)  # its indexes and constraints go with it
        if groups_present:
            op.drop_table(GROUPS)
