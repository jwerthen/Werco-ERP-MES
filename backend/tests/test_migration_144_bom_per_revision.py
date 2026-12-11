"""Migration 144: a BOM per revision, at most one active per part, and the work-order BOM pin.

The global ``boms.part_id`` unique (unnamed: ``create_all`` made it) is replaced by
``UNIQUE (company_id, part_id, revision)`` plus the partial ``uq_boms_company_part_active``
on ``(company_id, part_id) WHERE is_active``; ``work_orders`` gains a nullable, named-FK,
indexed ``bom_id``. Every object is guarded on its own, the downgrade refuses before any DDL
while a part holds more than one BOM row, and Postgres-only DDL is asserted by rendering it
offline (``as_sql``), never by executing it on SQLite. The model half must mirror all of it so
``create_all`` builds the same schema (``test_migration_fresh_bootstrap.py`` diffs the full
round trip; these tests pin names and the frozen predicate). Fictitious data only.
"""

import importlib.util
import io
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex

from alembic.migration import MigrationContext
from alembic.operations import Operations

VERSIONS = Path(__file__).parents[1] / "alembic/versions"
FILENAME = "144_bom_per_revision.py"
pytestmark = [pytest.mark.unit]


def module():
    spec = importlib.util.spec_from_file_location(FILENAME.removesuffix(".py"), VERSIONS / FILENAME)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _columns(connection, name):
    return {c["name"]: c for c in sa.inspect(connection).get_columns(name)}


def _uniques(connection, table):
    return {(u["name"], tuple(u["column_names"])) for u in sa.inspect(connection).get_unique_constraints(table)}


def _index_sql(connection, name):
    row = connection.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :n"), {"n": name}
    ).first()
    return None if row is None else row[0]


def _fks(connection, table):
    return {fk["name"]: fk for fk in sa.inspect(connection).get_foreign_keys(table)}


def _insert_bom(connection, bom_id, part_id, revision, *, company_id=1, is_active=1, is_deleted=0):
    connection.execute(
        sa.text(
            "INSERT INTO boms (id, company_id, part_id, revision, is_active, is_deleted) "
            "VALUES (:id, :company, :part, :rev, :active, :deleted)"
        ),
        {
            "id": bom_id,
            "company": company_id,
            "part": part_id,
            "rev": revision,
            "active": is_active,
            "deleted": is_deleted,
        },
    )


@pytest.fixture
def local_migration(tmp_path):
    # The pre-144 create_all shape: an UNNAMED global unique on boms.part_id. ``PRAGMA
    # foreign_keys`` stays OFF, as on alembic's own engine.
    engine = sa.create_engine(f'sqlite:///{tmp_path / "bom-per-revision.db"}')
    with engine.begin() as connection:
        for ddl in (
            "CREATE TABLE companies (id INTEGER PRIMARY KEY, name TEXT)",
            "CREATE TABLE parts (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies (id), "
            "part_number VARCHAR(50) NOT NULL, revision VARCHAR(20))",
            "CREATE TABLE boms (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies (id), "
            "part_id INTEGER NOT NULL REFERENCES parts (id), revision VARCHAR(20), is_active BOOLEAN, "
            "is_deleted BOOLEAN NOT NULL DEFAULT 0, UNIQUE (part_id))",
            "CREATE TABLE work_orders (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies (id), "
            "work_order_number VARCHAR(50) NOT NULL, part_id INTEGER REFERENCES parts (id))",
        ):
            connection.execute(sa.text(ddl))
        connection.execute(sa.text("INSERT INTO companies VALUES (1, 'A'), (2, 'B')"))
        connection.execute(
            sa.text(
                "INSERT INTO parts VALUES (1, 1, 'ZZ-100-TEST-A', '0'), (2, 1, 'ZZ-200-TEST-B', 'A'), "
                "(3, 2, 'ZZ-100-TEST-A', '0')"
            )
        )
        _insert_bom(connection, 1, 1, "0")
        connection.execute(sa.text("INSERT INTO work_orders VALUES (1, 1, 'WO-TEST-0001', 1)"))
        migration = module()
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        yield connection, migration
    engine.dispose()


def test_revision_chain_is_the_assigned_one():
    migration = module()
    assert migration.revision == "144_bom_per_revision"
    assert migration.down_revision == "143_laser_nest_parts"
    assert len(migration.revision) <= 32


def test_global_unique_is_replaced_by_the_per_revision_unique_and_the_partial_active_index(local_migration):
    connection, _ = local_migration
    assert _uniques(connection, "boms") == {("uq_boms_company_part_revision", ("company_id", "part_id", "revision"))}
    assert _index_sql(connection, "uq_boms_company_part_active") == (
        "CREATE UNIQUE INDEX uq_boms_company_part_active ON boms (company_id, part_id) WHERE is_active"
    )
    # Rev 1 of the same part, inactive: allowed now.
    _insert_bom(connection, 2, 1, "1", is_active=0)
    # Two tenants each hold rev 0 of their own part (the old global key was per part id only,
    # but per company is what the business key means).
    _insert_bom(connection, 3, 3, "0", company_id=2)
    # A second ACTIVE BOM for part 1 is refused.
    with pytest.raises(IntegrityError), connection.begin_nested():
        _insert_bom(connection, 4, 1, "2", is_active=1)
    # The same revision label twice is refused, deleted or not.
    with pytest.raises(IntegrityError), connection.begin_nested():
        _insert_bom(connection, 5, 1, "1", is_active=0, is_deleted=1)
    # A soft-deleted row that is still is_active counts toward the active key (predicate is
    # is_active alone).
    with pytest.raises(IntegrityError), connection.begin_nested():
        _insert_bom(connection, 6, 1, "3", is_active=1, is_deleted=1)
    # NULL is_active falls out of the predicate.
    _insert_bom(connection, 7, 1, "4", is_active=None)


def test_work_orders_gain_a_nullable_named_fk_pin_and_index_and_keep_every_row(local_migration):
    connection, _ = local_migration
    column = _columns(connection, "work_orders")["bom_id"]
    assert column["nullable"] is True
    fk = _fks(connection, "work_orders")["fk_work_orders_bom_id"]
    assert fk["constrained_columns"] == ["bom_id"]
    assert fk["referred_table"] == "boms"
    assert (
        _index_sql(connection, "ix_work_orders_bom_id") == "CREATE INDEX ix_work_orders_bom_id ON work_orders (bom_id)"
    )
    # No backfill: the pre-existing job stays NULL ("follow the active BOM").
    assert connection.execute(sa.text("SELECT id, work_order_number, part_id, bom_id FROM work_orders")).all() == [
        (1, "WO-TEST-0001", 1, None)
    ]
    # No backfill of the BOM rows either.
    assert connection.execute(sa.text("SELECT id, part_id, revision, is_active FROM boms")).all() == [(1, 1, "0", 1)]


def test_replay_is_a_no_op_and_each_guard_is_independent(local_migration):
    connection, migration = local_migration
    migration.upgrade()
    connection.execute(sa.text("DROP INDEX uq_boms_company_part_active"))
    connection.execute(sa.text("DROP INDEX ix_work_orders_bom_id"))
    migration.upgrade()  # a partial schema recovers exactly the missing objects
    assert _index_sql(connection, "uq_boms_company_part_active") is not None
    assert _index_sql(connection, "ix_work_orders_bom_id") is not None
    assert len(_uniques(connection, "boms")) == 1


def test_a_named_legacy_unique_on_part_id_is_found_and_dropped(tmp_path):
    engine = sa.create_engine(f'sqlite:///{tmp_path / "named-legacy.db"}')
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "CREATE TABLE boms (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, part_id INTEGER NOT NULL, "
                "revision VARCHAR(20), is_active BOOLEAN, CONSTRAINT boms_part_id_key UNIQUE (part_id))"
            )
        )
        migration = module()
        migration.op = Operations(MigrationContext.configure(connection))
        migration._upgrade_boms()
        assert _uniques(connection, "boms") == {
            ("uq_boms_company_part_revision", ("company_id", "part_id", "revision"))
        }
    engine.dispose()


def test_downgrade_refuses_before_any_ddl_when_a_part_has_two_boms(local_migration):
    connection, migration = local_migration
    _insert_bom(connection, 2, 1, "1", is_active=0)
    with pytest.raises(RuntimeError, match=r"1 part\(s\) have more than one boms row"):
        migration.downgrade()
    # Nothing was touched.
    assert "bom_id" in _columns(connection, "work_orders")
    assert _index_sql(connection, "uq_boms_company_part_active") is not None
    assert _index_sql(connection, "ix_work_orders_bom_id") is not None


def test_downgrade_refusal_counts_deleted_rows_and_names_no_part(local_migration):
    connection, migration = local_migration
    _insert_bom(connection, 2, 1, "1", is_active=0, is_deleted=1)
    with pytest.raises(RuntimeError) as refused:
        migration.downgrade()
    assert "ZZ-100-TEST-A" not in str(refused.value)


def test_downgrade_removes_every_object_and_reupgrade_rebuilds(local_migration):
    connection, migration = local_migration
    connection.execute(sa.text("UPDATE work_orders SET bom_id = 1"))
    migration.downgrade()
    migration.downgrade()  # a second downgrade is a no-op
    assert "bom_id" not in _columns(connection, "work_orders")
    assert "fk_work_orders_bom_id" not in _fks(connection, "work_orders")
    assert _index_sql(connection, "ix_work_orders_bom_id") is None
    assert _index_sql(connection, "uq_boms_company_part_active") is None
    assert _uniques(connection, "boms") == {("uq_boms_part_id", ("part_id",))}
    # Every row survives the SQLite rebuilds.
    assert connection.execute(sa.text("SELECT id, part_id, revision FROM boms")).all() == [(1, 1, "0")]
    assert connection.execute(sa.text("SELECT id, work_order_number FROM work_orders")).all() == [(1, "WO-TEST-0001")]
    migration.upgrade()
    assert _uniques(connection, "boms") == {("uq_boms_company_part_revision", ("company_id", "part_id", "revision"))}
    # The pin comes back NULL: a downgrade loses every pin.
    assert connection.execute(sa.text("SELECT bom_id FROM work_orders")).all() == [(None,)]


def _render(migration, step):
    output = io.StringIO()
    migration.op = Operations(
        MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
    )
    step()
    return output.getvalue()


def test_postgres_upgrade_renders_every_object_under_the_lock_timeout():
    migration = module()
    sql = _render(migration, migration.upgrade)
    assert sql.index("SET LOCAL lock_timeout = '5s'") < sql.index("ALTER TABLE boms DROP CONSTRAINT")
    assert "ALTER TABLE boms DROP CONSTRAINT IF EXISTS boms_part_id_key" in sql
    assert "ALTER TABLE boms ADD CONSTRAINT uq_boms_company_part_revision UNIQUE (company_id, part_id, revision)" in sql
    assert "CREATE UNIQUE INDEX uq_boms_company_part_active ON boms (company_id, part_id) WHERE is_active" in sql
    assert "ALTER TABLE work_orders ADD COLUMN bom_id INTEGER" in sql
    assert (
        "ALTER TABLE work_orders ADD CONSTRAINT fk_work_orders_bom_id FOREIGN KEY(bom_id) REFERENCES boms (id)" in sql
    )
    assert "CREATE INDEX ix_work_orders_bom_id ON work_orders (bom_id)" in sql
    assert "SET LOCAL lock_timeout = DEFAULT" in sql
    # No new table: nothing about RLS, REVOKE or a Supabase role.
    for word in ("ROW LEVEL SECURITY", "REVOKE", "anon", "authenticated", "service_role", "UPDATE boms"):
        assert word not in sql


def test_postgres_downgrade_drops_the_pin_then_restores_the_global_unique():
    migration = module()
    sql = _render(migration, migration.downgrade)
    assert sql.index("DROP INDEX ix_work_orders_bom_id") < sql.index("DROP CONSTRAINT fk_work_orders_bom_id")
    assert "ALTER TABLE work_orders DROP COLUMN bom_id" in sql
    assert "DROP INDEX uq_boms_company_part_active" in sql
    assert "ALTER TABLE boms DROP CONSTRAINT uq_boms_company_part_revision" in sql
    assert "ALTER TABLE boms ADD CONSTRAINT boms_part_id_key UNIQUE (part_id)" in sql
    assert sql.index("DROP COLUMN bom_id") < sql.index("DROP CONSTRAINT uq_boms_company_part_revision")


def test_the_postgres_legacy_unique_is_looked_up_in_pg_constraint_by_its_key():
    migration = module()
    query = migration._LEGACY_UNIQUE_SQL
    assert "pg_constraint" in query and "contype = 'u'" in query
    assert "c.conkey = ARRAY[a.attnum]::smallint[]" in query


def test_model_mirrors_the_migration():
    from app.models.bom import ACTIVE_BOM_PREDICATE, BOM, UNIQUE_ACTIVE_BOM, UNIQUE_BOM_REVISION
    from app.models.work_order import WorkOrder

    migration = module()
    assert ACTIVE_BOM_PREDICATE == migration.ACTIVE_PREDICATE
    assert UNIQUE_BOM_REVISION == migration.REVISION_UNIQUE
    assert UNIQUE_ACTIVE_BOM == migration.ACTIVE_INDEX

    table = BOM.__table__
    assert not table.c.part_id.unique
    uniques = {c.name: [col.name for col in c.columns] for c in table.constraints if isinstance(c, sa.UniqueConstraint)}
    assert uniques == {migration.REVISION_UNIQUE: migration.REVISION_UNIQUE_COLUMNS}
    index = next(i for i in table.indexes if i.name == migration.ACTIVE_INDEX)
    assert index.unique and [c.name for c in index.columns] == migration.ACTIVE_INDEX_COLUMNS
    # The predicate is declared for BOTH dialects; dialect-compiled, never executed.
    assert str(CreateIndex(index).compile(dialect=postgresql.dialect())).strip().endswith("WHERE is_active")
    assert str(CreateIndex(index).compile(dialect=sqlite.dialect())).strip().endswith("WHERE is_active")

    pin = WorkOrder.__table__.c.bom_id
    assert pin.nullable
    (fk,) = pin.foreign_keys
    assert fk.name == migration.PIN_FK and fk.target_fullname == "boms.id" and fk.ondelete is None
    assert any(i.name == migration.PIN_INDEX and [c.name for c in i.columns] == ["bom_id"] for i in pin.table.indexes)
