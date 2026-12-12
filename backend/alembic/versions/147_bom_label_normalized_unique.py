"""BOM label normalized unique: (company_id, part_id, upper(trim(revision)))

Revision ID: 147_bom_label_normalized_unique
Revises: 146_part_change_carried_from
Create Date: 2026-12-12

Context
-------
PR 12a of the unit change log plan. Since ``144`` a part can carry one BOM per customer revision,
keyed by ``uq_boms_company_part_revision`` -- ``UNIQUE (company_id, part_id, revision)`` on the RAW
label. The service probe (``upper(trim(revision)) == label``) and the new shared label helper both
compare the NORMALIZED label, so two rows whose labels differ only in case or surrounding spaces
(``"B"`` vs ``" b"``) pass the raw key; a rename racing a copy could store exactly that pair. PR 12a
closes the race with a part lock and stores every label normalized; this revision is the database
backstop CI can actually pin (SQLite ignores ``FOR UPDATE``), and it also holds against any door
added later that forgets the helper:

``uq_boms_company_part_revision_norm`` -- a UNIQUE EXPRESSION index on
``(company_id, part_id, upper(trim(revision)))``.

- FULL, no partial predicate: a soft-deleted revision keeps its label and is restored, not
  re-created (the ``144`` / ``116`` stance), so a tombstone and a live twin collide too.
- NULL labels stay distinct (``upper(trim(NULL))`` is NULL), as on the raw key. There is
  deliberately NO backfill of existing labels: rewriting ``boms.revision`` would edit released
  quality records with no audit row (invariants 2 and 5).
- The raw ``uq_boms_company_part_revision`` stays. The normalized key implies it, but ``144``'s
  tests and ``_is_active_bom_clash``'s exact SQLite message match lean on the raw one.
- ``trim``, never ``btrim``: SQLite has no ``btrim``. PostgreSQL may display the stored
  expression as ``btrim(...)`` or ``TRIM(BOTH FROM ...)`` depending on the server version; the
  index is the same either way. Both dialects' ``trim()`` strip SPACES ONLY, while the Python helper strips all
  whitespace. That is safe one way: every new write is fully stripped, so a legacy ``"B\\t"`` (if
  one exists) is the only label the index can miss; the runbook's census query 2 finds those.
- Built on BOTH dialects (SQLite supports expression indexes), so a stale local dev DB upgraded
  with alembic gets it too.

Pre-flight (online only)
------------------------
Before any DDL, ``upgrade()`` runs the duplicate query the index would trip over (same expression,
spaces-only trim, deleted rows included, NULL labels excluded). If any (company, part, normalized
label) group holds more than one row it RAISES, naming the group count and the BOM ids of each
group -- never a part number, never a label -- and creates nothing. It runs only when the index is
absent (an existing unique index already proves there are none). Offline ``--sql`` mode has no
database to query, so it SKIPS the pre-flight and only renders the DDL; whoever applies rendered
SQL must run the runbook's census query first (``docs/DEPLOYMENT_RUNBOOK.md``).

A refusing migration stops the API boot (``start.sh`` runs under ``set -e``), so the LANDING GATE
for the PR carrying this revision is: a person runs the census query against production first.
Resolving a twin is a person's decision (rename or restore one of them through the audited verbs);
this revision will not choose which BOM to change.

Shape / compliance
------------------
- No new table, so the RLS / REVOKE new-table convention does not apply (``boms`` has had RLS
  since ``059``), and no Supabase role is named anywhere.
- Nothing here writes a business row; the pre-flight is a read. The ``audit_log`` chain is
  untouched.
- Model lock-step: ``BOM.__table_args__`` declares the identical index from
  ``app.models.bom.BOM_LABEL_KEY_SQL``; ``LABEL_KEY_SQL`` below is its frozen copy, pinned equal by
  the migration test, so the ``create_all`` bootstrap builds byte-identical stored DDL (the
  ``uq_oee_company_wc_date_shift`` / ``063`` precedent).

SQLite rebuild hazard
---------------------
SQLAlchemy cannot reflect an expression index on SQLite (it warns "Skipped unsupported reflection
of expression-based index" and omits it), so a later ``batch_alter_table`` rebuild of ``boms`` on
SQLite would silently DROP this index. A future revision that rebuilds ``boms`` must drop and
re-create it around the batch. (``144``'s own downgrade rebuilds ``boms``; it runs after this
revision's downgrade has already dropped the index, so it loses nothing.)

Idempotent and reversible
-------------------------
- The index is guarded on its own (``144``'s ``_has_index``: stored DDL on SQLite, where the
  inspector cannot see an expression index). Over a ``create_all``-bootstrapped schema and on a
  re-run the upgrade emits nothing and runs no pre-flight.
- ``downgrade()`` drops the index when present (``DROP INDEX IF EXISTS`` on PostgreSQL). Nothing
  else to undo: no row was touched.

Locking / operations note
-------------------------
``CREATE UNIQUE INDEX`` holds SHARE on ``boms`` (blocks BOM writes, not reads) for the instant of
the build; the table is small. Not ``CONCURRENTLY``, so the revision stays one transaction. On
PostgreSQL the upgrade takes that same SHARE lock explicitly (``LOCK TABLE boms IN SHARE MODE``)
BEFORE the pre-flight, so no BOM write can commit between the pre-flight and the build and the two
see the same rows (READ COMMITTED alone would not guarantee that). ``SET LOCAL lock_timeout = '5s'``
is taken around the lock, the pre-flight and the DDL and handed back afterwards (precedent ``114``-``146``), so a long transaction on ``boms`` fails
the deploy fast instead of queueing BOM writes behind it. Apply BEFORE (or with) the release that
ships PR 12a: the new rename path maps this index's ``IntegrityError`` to a 409.

Revision id ``147_bom_label_normalized_unique`` is 31 chars (<= 32, ``alembic_version.version_num``).
"""

from contextlib import contextmanager
from typing import Dict, Iterator, List, Tuple

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "147_bom_label_normalized_unique"
down_revision = "146_part_change_carried_from"
branch_labels = None
depends_on = None

BOMS = "boms"
NORMALIZED_INDEX = "uq_boms_company_part_revision_norm"
# Frozen copy of ``app.models.bom.BOM_LABEL_KEY_SQL`` (the migration test pins them equal).
LABEL_KEY_SQL = "upper(trim(revision))"

LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = '5s'"
RESET_LOCK_TIMEOUT_SQL = "SET LOCAL lock_timeout = DEFAULT"
LOCK_BOMS_SQL = f"LOCK TABLE {BOMS} IN SHARE MODE"

# The BOM ids of every (company, part, normalized label) group the index would refuse. Deleted
# rows count (the index is full); NULL labels are distinct, so they never form a group.
_DUPLICATE_IDS_SQL = (
    f"SELECT b.id, b.company_id, b.part_id, upper(trim(b.revision)) AS label_key FROM {BOMS} b "
    f"JOIN (SELECT company_id, part_id, {LABEL_KEY_SQL} AS label_key FROM {BOMS} "
    f"WHERE revision IS NOT NULL GROUP BY company_id, part_id, {LABEL_KEY_SQL} HAVING count(*) > 1) g "
    "ON g.company_id = b.company_id AND g.part_id = b.part_id AND g.label_key = upper(trim(b.revision)) "
    "ORDER BY b.id"
)


def _offline() -> bool:
    # ``--sql`` has no database to inspect: emit every statement, skip the pre-flight.
    return bool(op.get_context().as_sql)


def _dialect() -> str:
    return op.get_context().dialect.name


def _has_table(table: str) -> bool:
    return not _offline() and sa.inspect(op.get_bind()).has_table(table)


def _has_index(table: str, name: str) -> bool:
    if not _has_table(table):
        return False
    if _dialect() == "sqlite":
        # The stored DDL, not the inspector: SQLite reflection skips expression indexes.
        row = (
            op.get_bind()
            .execute(sa.text("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = :name"), {"name": name})
            .first()
        )
        return row is not None
    return any(index["name"] == name for index in sa.inspect(op.get_bind()).get_indexes(table))


@contextmanager
def _lock_timeout() -> Iterator[None]:
    postgres = _dialect() == "postgresql"
    if postgres:
        op.execute(LOCK_TIMEOUT_SQL)
    yield
    if postgres:
        op.execute(RESET_LOCK_TIMEOUT_SQL)


def _duplicate_id_groups() -> List[List[int]]:
    """BOM ids of every group the normalized index would refuse, one sorted list per group."""
    groups: Dict[Tuple[int, int, str], List[int]] = {}
    for bom_id, company_id, part_id, label_key in op.get_bind().execute(sa.text(_DUPLICATE_IDS_SQL)):
        groups.setdefault((company_id, part_id, label_key), []).append(int(bom_id))
    return sorted(sorted(ids) for ids in groups.values())


def _refuse_normalized_label_twins() -> None:
    """Raise before any DDL when two BOMs of one part share a normalized label (online only)."""
    groups = _duplicate_id_groups()
    if groups:
        listed = "; ".join("[" + ", ".join(str(i) for i in group) + "]" for group in groups)
        raise RuntimeError(
            f"Cannot upgrade to {revision}: {len(groups)} group(s) of {BOMS} rows share a part and a label "
            f"that differs only in case or surrounding spaces (deleted rows included), so {NORMALIZED_INDEX} "
            f"cannot be built. BOM ids per group: {listed}. Rename or restore them through the audited BOM "
            "verbs first; this revision will not choose which BOM to change. Nothing was created."
        )


def upgrade() -> None:
    offline = _offline()
    if not offline and not _has_table(BOMS):
        return  # no table at all: create_all builds it (and this index) from the model
    if not offline and _has_index(BOMS, NORMALIZED_INDEX):
        return  # already built (create_all bootstrap or a re-run): no DDL, no pre-flight needed
    with _lock_timeout():
        if _dialect() == "postgresql":
            # The SHARE lock the CREATE UNIQUE INDEX takes anyway, taken FIRST so no BOM write can
            # commit between the pre-flight and the build (READ COMMITTED would otherwise let a twin
            # slip in and surface as a raw UniqueViolation instead of the ids-only refusal below).
            op.execute(LOCK_BOMS_SQL)
        if not offline:
            # Before any DDL, so a refused upgrade leaves the schema untouched.
            _refuse_normalized_label_twins()
        op.create_index(
            NORMALIZED_INDEX,
            BOMS,
            ["company_id", "part_id", sa.text(LABEL_KEY_SQL)],
            unique=True,
        )


def downgrade() -> None:
    offline = _offline()
    if not offline and not _has_index(BOMS, NORMALIZED_INDEX):
        return
    with _lock_timeout():
        op.drop_index(NORMALIZED_INDEX, table_name=BOMS, if_exists=True)
