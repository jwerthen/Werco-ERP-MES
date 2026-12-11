"""Migration 139: part revision history, part -> customer link, BOM sourcing, per-company ECO numbers, CAD.

One new append-only tenant table (``part_revisions``) with named FKs, a three-column unique and,
on Postgres only, RLS / REVOKE and an immutability function + two triggers that run outside every
table guard; ``parts.customer_id`` (named FK + index); ``bom_items.sourcing`` (NOT NULL, constant
server default, CHECK) and ``bom_items.splice_group``; the ECO number's global unique swapped for
``UNIQUE (company_id, eco_number)``; and the ``'CAD'`` label on the native ``documenttype`` enum.
Every object is guarded on its own. Postgres-only DDL is asserted by rendering it offline
(``as_sql``), never by executing it on SQLite. The model half must mirror all of it so
``create_all`` builds the same schema (``test_migration_fresh_bootstrap.py`` diffs the full
round-trip; these tests pin names and the frozen CHECK text).
"""

import importlib.util
import io
from datetime import datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from alembic.migration import MigrationContext
from alembic.operations import Operations

VERSIONS = Path(__file__).parents[1] / "alembic/versions"
FILENAME = "139_part_revisions_customer_bom_sourcing.py"
TABLE = "part_revisions"
NAMED_FKS = {
    ("fk_part_revisions_part", ("part_id",), "parts"),
    ("fk_part_revisions_source_document", ("source_document_id",), "documents"),
    ("fk_part_revisions_eco", ("eco_id",), "engineering_change_orders"),
    ("fk_part_revisions_created_by", ("created_by",), "users"),
}
NOW = datetime(2026, 12, 10, 12, 0)
pytestmark = [pytest.mark.unit]


def module():
    spec = importlib.util.spec_from_file_location(FILENAME.removesuffix(".py"), VERSIONS / FILENAME)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _columns(connection, name):
    return {c["name"]: c for c in sa.inspect(connection).get_columns(name)}


def _reflect(connection, name):
    return sa.Table(name, sa.MetaData(), autoload_with=connection)


def _index_sql(connection, name):
    row = connection.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :n"), {"n": name}
    ).first()
    return None if row is None else row[0]


@pytest.fixture
def local_migration(tmp_path):
    # ``PRAGMA foreign_keys`` stays OFF, as on alembic's own engine (``alembic/env.py``): the SQLite
    # rebuild of ``parts`` is SQLite's 12-step ALTER, which requires it. FK enforcement is asserted
    # with ``PRAGMA foreign_key_check`` instead (``_fk_violations``).
    engine = sa.create_engine(f'sqlite:///{tmp_path / "part-revisions-migration.db"}')

    with engine.begin() as connection:
        for ddl in (
            "CREATE TABLE companies (id INTEGER PRIMARY KEY, name TEXT)",
            "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)",
            "CREATE TABLE customers (id INTEGER PRIMARY KEY, company_id INTEGER REFERENCES companies (id), "
            "name TEXT)",
            "CREATE TABLE parts (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies (id), "
            "part_number VARCHAR(50) NOT NULL, revision VARCHAR(20), customer_name VARCHAR(255))",
            "CREATE TABLE documents (id INTEGER PRIMARY KEY, company_id INTEGER REFERENCES companies (id), "
            "title TEXT)",
            "CREATE TABLE boms (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL)",
            "CREATE TABLE bom_items (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, "
            "bom_id INTEGER NOT NULL REFERENCES boms (id), component_part_id INTEGER NOT NULL REFERENCES parts (id), "
            "item_number INTEGER NOT NULL, item_type VARCHAR(20) NOT NULL, find_number VARCHAR(20))",
            # The create_all / 024 shape: a GLOBAL unique index on eco_number.
            "CREATE TABLE engineering_change_orders (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL "
            "REFERENCES companies (id), eco_number VARCHAR(50) NOT NULL, title VARCHAR(255))",
            "CREATE UNIQUE INDEX ix_engineering_change_orders_eco_number ON engineering_change_orders (eco_number)",
        ):
            connection.execute(sa.text(ddl))
        connection.execute(sa.text("INSERT INTO companies VALUES (1, 'A'), (2, 'B')"))
        connection.execute(sa.text("INSERT INTO users VALUES (1, 'Admin')"))
        connection.execute(sa.text("INSERT INTO customers VALUES (5, 1, 'ACME')"))
        connection.execute(
            sa.text("INSERT INTO parts VALUES (1, 1, 'UNIT-100-A', 'A', 'ACME'), (2, 1, 'P-2', 'B', NULL)")
        )
        connection.execute(sa.text("INSERT INTO documents VALUES (10, 1, 'UNIT-100-A rev A.pdf')"))
        connection.execute(sa.text("INSERT INTO boms VALUES (1, 1)"))
        connection.execute(sa.text("INSERT INTO bom_items VALUES (1, 1, 1, 2, 10, 'buy', '27-1')"))
        connection.execute(sa.text("INSERT INTO engineering_change_orders VALUES (1, 1, 'ECO-20261210-001', 'x')"))
        migration = module()
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        yield connection, migration
    engine.dispose()


def _fk_violations(connection, table):
    return connection.execute(sa.text(f"PRAGMA foreign_key_check({table})")).all()


def _revision_row(**overrides):
    row = {
        "company_id": 1,
        "part_id": 1,
        "revision": "B",
        "previous_revision": "A",
        "effective_at": NOW,
        "reason": "Customer drawing revised.",
        "source_document_id": 10,
        "eco_id": 1,
        "created_by": 1,
        "created_at": NOW,
    }
    return row | overrides


def test_revision_chain_is_the_assigned_one():
    migration = module()
    assert migration.revision == "139_part_revisions_customer_bom"
    assert migration.down_revision == "138_laser_nest_revisions"
    assert len(migration.revision) <= 32


def test_upgrade_creates_the_empty_history_table_with_no_sqlite_trigger(local_migration):
    connection, _ = local_migration
    inspector = sa.inspect(connection)
    assert inspector.has_table(TABLE)
    assert connection.execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar() == 0  # no backfill
    assert {row["name"]: tuple(row["column_names"]) for row in inspector.get_indexes(TABLE)} == {
        "ix_part_revisions_company_id": ("company_id",)
    }
    assert {(u["name"], tuple(u["column_names"])) for u in inspector.get_unique_constraints(TABLE)} == {
        ("uq_part_revisions_company_part_revision", ("company_id", "part_id", "revision"))
    }
    reflected = {
        (fk["name"], tuple(fk["constrained_columns"]), fk["referred_table"]) for fk in inspector.get_foreign_keys(TABLE)
    }
    assert reflected == NAMED_FKS | {(None, ("company_id",), "companies")}
    triggers = connection.execute(
        sa.text("SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = :t"), {"t": TABLE}
    )
    assert triggers.all() == []


def test_history_constraints(local_migration):
    connection, _ = local_migration
    table = _reflect(connection, TABLE)
    connection.execute(table.insert().values(**_revision_row(revision="A", previous_revision=None, eco_id=None)))
    connection.execute(table.insert().values(**_revision_row()))
    # The same label on another part, or in another company, is fine.
    connection.execute(table.insert().values(**_revision_row(part_id=2)))
    for bad in (
        _revision_row(),  # a label the part has already been at
        _revision_row(revision="C", reason=None),
        _revision_row(revision="C", company_id=None),
        _revision_row(revision="C", effective_at=None),
    ):
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(table.insert().values(**bad))
            pytest.fail(f"accepted an invalid row: {bad}")
    assert _fk_violations(connection, TABLE) == []
    # Every FK is real: each dangling reference is reported against the named constraint's column.
    for column in ("part_id", "source_document_id", "eco_id", "created_by", "company_id"):
        with connection.begin_nested() as savepoint:
            connection.execute(table.insert().values(**_revision_row(revision="C", **{column: 404})))
            assert len(_fk_violations(connection, TABLE)) == 1, column
            savepoint.rollback()


def test_parts_gain_a_named_customer_fk_and_index_and_keep_every_row(local_migration):
    connection, _ = local_migration
    column = _columns(connection, "parts")["customer_id"]
    assert column["nullable"] is True and column["default"] is None
    assert {
        (fk["name"], tuple(fk["constrained_columns"])) for fk in sa.inspect(connection).get_foreign_keys("parts")
    } >= {("fk_parts_customer_id", ("customer_id",))}
    assert _index_sql(connection, "ix_parts_customer_id") is not None
    # No backfill: the free-text name is untouched, the link is NULL.
    assert connection.execute(sa.text("SELECT id, customer_name, customer_id FROM parts ORDER BY id")).all() == [
        (1, "ACME", None),
        (2, None, None),
    ]
    connection.execute(sa.text("UPDATE parts SET customer_id = 5 WHERE id = 1"))
    assert _fk_violations(connection, "parts") == []
    connection.execute(sa.text("UPDATE parts SET customer_id = 404 WHERE id = 2"))
    assert [(row[0], row[2]) for row in _fk_violations(connection, "parts")] == [("parts", "customers")]


def test_bom_items_default_to_in_house_and_check_the_sourcing_vocabulary(local_migration):
    connection, migration = local_migration
    columns = _columns(connection, "bom_items")
    assert columns["sourcing"]["nullable"] is False
    assert str(columns["sourcing"]["type"]) == "VARCHAR(20)"
    assert str(columns["sourcing"]["default"]).strip("'()") == "in_house"
    assert columns["splice_group"]["nullable"] is True and str(columns["splice_group"]["type"]) == "VARCHAR(20)"
    assert connection.execute(sa.text("SELECT sourcing, splice_group, find_number FROM bom_items")).all() == [
        ("in_house", None, "27-1")
    ]
    for value in ("outsourced", "customer_supplied"):
        connection.execute(sa.text("UPDATE bom_items SET sourcing = :v"), {"v": value})
    for bad in ("bought", None):
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(sa.text("UPDATE bom_items SET sourcing = :v"), {"v": bad})
    checks = {
        row["name"]: " ".join(row["sqltext"].split())
        for row in sa.inspect(connection).get_check_constraints("bom_items")
    }
    assert checks == {"ck_bom_items_sourcing": migration.SOURCING_CHECK}


def test_eco_number_is_unique_per_company_not_globally(local_migration):
    connection, _ = local_migration
    assert _index_sql(connection, "ix_engineering_change_orders_eco_number").startswith("CREATE INDEX")
    assert {
        (u["name"], tuple(u["column_names"]))
        for u in sa.inspect(connection).get_unique_constraints("engineering_change_orders")
    } == {("uq_engineering_change_orders_company_eco_number", ("company_id", "eco_number"))}
    # A second company's first ECO of the day gets the same number.
    connection.execute(sa.text("INSERT INTO engineering_change_orders VALUES (2, 2, 'ECO-20261210-001', 'y')"))
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(sa.text("INSERT INTO engineering_change_orders VALUES (3, 1, 'ECO-20261210-001', 'z')"))


def test_a_legacy_named_unique_constraint_on_eco_number_is_dropped(tmp_path):
    engine = sa.create_engine(f'sqlite:///{tmp_path / "eco-legacy.db"}')
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE companies (id INTEGER PRIMARY KEY)"))
        connection.execute(
            sa.text(
                "CREATE TABLE engineering_change_orders (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, "
                "eco_number VARCHAR(50) NOT NULL, "
                "CONSTRAINT engineering_change_orders_eco_number_key UNIQUE (eco_number))"
            )
        )
        migration = module()
        migration.op = Operations(MigrationContext.configure(connection))
        migration._upgrade_ecos()
        names = {u["name"] for u in sa.inspect(connection).get_unique_constraints("engineering_change_orders")}
        assert names == {"uq_engineering_change_orders_company_eco_number"}
        assert _index_sql(connection, "ix_engineering_change_orders_eco_number").startswith("CREATE INDEX")
    engine.dispose()


def test_replay_is_a_no_op_and_each_guard_is_independent(local_migration):
    connection, migration = local_migration
    migration.upgrade()
    connection.execute(sa.text("DROP INDEX ix_parts_customer_id"))
    connection.execute(sa.text("DROP INDEX ix_part_revisions_company_id"))
    migration.upgrade()  # a partial schema recovers exactly the missing objects
    assert _index_sql(connection, "ix_parts_customer_id") is not None
    assert _index_sql(connection, "ix_part_revisions_company_id") is not None
    # The ECO index rebuilt plain once stays plain; the per-company key is not duplicated.
    assert _index_sql(connection, "ix_engineering_change_orders_eco_number").startswith("CREATE INDEX")
    assert len(sa.inspect(connection).get_unique_constraints("engineering_change_orders")) == 1


def test_downgrade_removes_every_object_and_reupgrade_rebuilds(local_migration):
    connection, migration = local_migration
    connection.execute(_reflect(connection, TABLE).insert().values(**_revision_row()))
    connection.execute(sa.text("UPDATE parts SET customer_id = 5 WHERE id = 1"))
    migration.downgrade()
    migration.downgrade()  # a second downgrade is a no-op
    inspector = sa.inspect(connection)
    assert not inspector.has_table(TABLE)
    assert "customer_id" not in _columns(connection, "parts")
    assert _index_sql(connection, "ix_parts_customer_id") is None
    assert {"sourcing", "splice_group"}.isdisjoint(_columns(connection, "bom_items"))
    assert inspector.get_check_constraints("bom_items") == []
    assert inspector.get_unique_constraints("engineering_change_orders") == []
    assert _index_sql(connection, "ix_engineering_change_orders_eco_number").startswith("CREATE UNIQUE INDEX")
    # Every row survives the SQLite rebuilds.
    assert connection.execute(
        sa.text("SELECT id, part_number, revision, customer_name FROM parts ORDER BY id")
    ).all() == [
        (1, "UNIT-100-A", "A", "ACME"),
        (2, "P-2", "B", None),
    ]
    assert connection.execute(sa.text("SELECT id, find_number FROM bom_items")).all() == [(1, "27-1")]
    migration.upgrade()
    assert sa.inspect(connection).has_table(TABLE)
    assert connection.execute(sa.text("SELECT sourcing FROM bom_items")).all() == [("in_house",)]


def test_downgrade_refuses_before_any_ddl_when_two_companies_share_an_eco_number(local_migration):
    connection, migration = local_migration
    connection.execute(sa.text("INSERT INTO engineering_change_orders VALUES (2, 2, 'ECO-20261210-001', 'y')"))
    with pytest.raises(RuntimeError, match="1 engineering_change_orders.eco_number value"):
        migration.downgrade()
    assert sa.inspect(connection).has_table(TABLE)
    assert "customer_id" in _columns(connection, "parts")


def _render(migration, step):
    output = io.StringIO()
    migration.op = Operations(
        MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
    )
    step()
    return output.getvalue()


def test_postgres_upgrade_renders_every_object_rls_revoke_and_immutability():
    migration = module()
    sql = _render(migration, migration.upgrade)
    # The enum add runs first, in its own autocommit block.
    assert "ALTER TYPE documenttype ADD VALUE IF NOT EXISTS 'CAD'" in sql
    assert sql.index("ALTER TYPE documenttype") < sql.index("SET LOCAL lock_timeout = '5s'")
    assert "SET LOCAL lock_timeout = DEFAULT" in sql
    assert "ALTER TABLE parts ADD COLUMN customer_id INTEGER" in sql
    assert (
        "ALTER TABLE parts ADD CONSTRAINT fk_parts_customer_id FOREIGN KEY(customer_id) REFERENCES customers (id)"
        in sql
    )
    assert "CREATE INDEX ix_parts_customer_id ON parts (customer_id)" in sql
    assert "ALTER TABLE bom_items ADD COLUMN sourcing VARCHAR(20) DEFAULT 'in_house' NOT NULL" in sql
    assert "ALTER TABLE bom_items ADD COLUMN splice_group VARCHAR(20)" in sql
    assert f"ALTER TABLE bom_items ADD CONSTRAINT ck_bom_items_sourcing CHECK ({migration.SOURCING_CHECK})" in sql
    assert (
        "ALTER TABLE engineering_change_orders ADD CONSTRAINT uq_engineering_change_orders_company_eco_number "
        "UNIQUE (company_id, eco_number)"
    ) in sql
    assert "DROP INDEX ix_engineering_change_orders_eco_number" in sql
    assert "CREATE INDEX ix_engineering_change_orders_eco_number ON engineering_change_orders (eco_number)" in sql
    assert f"CREATE TABLE {TABLE}" in sql
    assert "CONSTRAINT uq_part_revisions_company_part_revision UNIQUE (company_id, part_id, revision)" in sql
    for name, _, _ in NAMED_FKS:
        assert f"CONSTRAINT {name} FOREIGN KEY" in sql
    assert f"CREATE INDEX ix_part_revisions_company_id ON {TABLE} (company_id)" in sql
    assert f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY" in sql
    for role in ("PUBLIC", "anon", "authenticated"):
        assert f"REVOKE ALL ON TABLE {TABLE} FROM {role}" in sql
        assert f"REVOKE ALL ON SEQUENCE {TABLE}_id_seq FROM {role}" in sql
    for role in ("anon", "authenticated"):
        assert f"IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}')" in sql
    for line in sql.splitlines():
        if "FROM anon" in line or "FROM authenticated" in line:
            assert line.startswith(" "), line  # inside the pg_roles-guarded DO block
    assert "CREATE OR REPLACE FUNCTION part_revisions_refuse_mutation() RETURNS TRIGGER" in sql
    assert "SET search_path = ''" in sql and "RAISE EXCEPTION" in sql
    assert (
        f"CREATE TRIGGER trg_part_revisions_no_update_delete BEFORE UPDATE OR DELETE ON {TABLE} "
        "FOR EACH ROW EXECUTE FUNCTION part_revisions_refuse_mutation()"
    ) in sql
    assert (
        f"CREATE TRIGGER trg_part_revisions_no_truncate BEFORE TRUNCATE ON {TABLE} "
        "FOR EACH STATEMENT EXECUTE FUNCTION part_revisions_refuse_mutation()"
    ) in sql
    for trigger in ("no_update_delete", "no_truncate"):
        assert sql.index(f"DROP TRIGGER IF EXISTS trg_part_revisions_{trigger}") < sql.index(
            f"CREATE TRIGGER trg_part_revisions_{trigger}"
        )
    assert "service_role" not in sql and "CREATE POLICY" not in sql
    assert "INSERT INTO" not in sql and "UPDATE " not in sql.replace("BEFORE UPDATE", "")


def test_postgres_downgrade_drops_triggers_then_table_then_columns():
    migration = module()
    sql = _render(migration, migration.downgrade)
    order = [
        f"DROP TRIGGER IF EXISTS trg_part_revisions_no_truncate ON {TABLE}",
        f"DROP TRIGGER IF EXISTS trg_part_revisions_no_update_delete ON {TABLE}",
        "DROP FUNCTION IF EXISTS part_revisions_refuse_mutation()",
        f"DROP TABLE {TABLE}",
        "ALTER TABLE engineering_change_orders DROP CONSTRAINT uq_engineering_change_orders_company_eco_number",
        "CREATE UNIQUE INDEX ix_engineering_change_orders_eco_number ON engineering_change_orders (eco_number)",
        "ALTER TABLE bom_items DROP CONSTRAINT ck_bom_items_sourcing",
        "ALTER TABLE bom_items DROP COLUMN sourcing",
        "DROP INDEX ix_parts_customer_id",
        "ALTER TABLE parts DROP CONSTRAINT fk_parts_customer_id",
        "ALTER TABLE parts DROP COLUMN customer_id",
    ]
    positions = [sql.index(statement) for statement in order]
    assert positions == sorted(positions)
    assert "documenttype" not in sql  # an enum label is never dropped


def test_rls_and_triggers_are_outside_the_guards_in_source():
    source = (VERSIONS / FILENAME).read_text()
    upgrade_body = source[source.index("def upgrade()") : source.index("def downgrade()")]
    tail = upgrade_body[upgrade_body.index("# RLS / REVOKE") :]
    assert 'if _dialect() == "postgresql":' in tail
    assert "_security_statements()" in tail and "_immutability_statements()" in tail
    assert "_has_table" not in tail
    body = source[source.index("import sqlalchemy") :]
    assert "INSERT" not in body and ".update(" not in body and "bulk_insert" not in body


# --- model lock-step ---------------------------------------------------------------------


def test_model_history_table_matches_the_migration(local_migration):
    from app.models import PartRevision

    connection, _ = local_migration
    mapped = PartRevision.__table__
    assert mapped.name == TABLE
    inspector = sa.inspect(connection)
    columns = {column["name"]: column for column in inspector.get_columns(TABLE)}
    assert set(columns) == set(mapped.columns.keys())
    for column in mapped.columns:
        reflected = columns[column.name]
        assert reflected["nullable"] == column.nullable, column.name
        assert str(reflected["type"]) == str(column.type), column.name
        assert reflected["default"] is None and column.server_default is None, column.name
    assert {row["name"]: tuple(row["column_names"]) for row in inspector.get_indexes(TABLE)} == {
        index.name: tuple(column.name for column in index.columns) for index in mapped.indexes
    }
    assert {(u["name"], tuple(u["column_names"])) for u in inspector.get_unique_constraints(TABLE)} == {
        (constraint.name, tuple(column.name for column in constraint.columns))
        for constraint in mapped.constraints
        if isinstance(constraint, sa.UniqueConstraint)
    }
    reflected_fks = {
        (fk["name"], tuple(fk["constrained_columns"]), fk["referred_table"], (fk.get("options") or {}).get("ondelete"))
        for fk in inspector.get_foreign_keys(TABLE)
    }
    assert reflected_fks == {
        (fk.constraint.name, (fk.parent.name,), fk.column.table.name, fk.ondelete) for fk in mapped.foreign_keys
    }


def test_model_columns_and_constraints_on_existing_tables_match_the_migration():
    from app.models.bom import BOM_SOURCING_CHECK, BOMItem
    from app.models.document import DocumentType
    from app.models.engineering_change import EngineeringChangeOrder
    from app.models.part import Part

    migration = module()
    customer = Part.__table__.c.customer_id
    assert customer.nullable is True and customer.index is True
    assert {fk.constraint.name for fk in customer.foreign_keys} == {"fk_parts_customer_id"}
    assert {fk.column.table.name for fk in customer.foreign_keys} == {"customers"}

    sourcing = BOMItem.__table__.c.sourcing
    assert sourcing.nullable is False and str(sourcing.type) == "VARCHAR(20)"
    assert str(sourcing.server_default.arg) == migration.SOURCING_DEFAULT
    assert BOM_SOURCING_CHECK == migration.SOURCING_CHECK
    assert {c.name for c in BOMItem.__table__.constraints if isinstance(c, sa.CheckConstraint)} >= {
        "ck_bom_items_sourcing"
    }
    splice = BOMItem.__table__.c.splice_group
    assert splice.nullable is True and str(splice.type) == "VARCHAR(20)"

    eco = EngineeringChangeOrder.__table__
    assert eco.c.eco_number.unique is not True and eco.c.eco_number.index is True
    assert {
        (c.name, tuple(col.name for col in c.columns)) for c in eco.constraints if isinstance(c, sa.UniqueConstraint)
    } == {("uq_engineering_change_orders_company_eco_number", ("company_id", "eco_number"))}

    # The native enum stores the member NAME; CAD is declared last, as ADD VALUE appends it.
    from app.models.document import Document

    enum_type = Document.__table__.c.document_type.type
    assert enum_type.enums[-1] == migration.NEW_ENUM_LABEL == DocumentType.CAD.name
    assert DocumentType.CAD.value == "cad"


def test_model_postgres_bootstrap_emits_the_same_security_and_immutability_ddl():
    from app.models import PartRevision

    statements = []
    engine = sa.create_mock_engine(
        "postgresql://",
        lambda statement, *args, **kwargs: statements.append(str(statement.compile(dialect=engine.dialect))),
    )
    PartRevision.__table__.create(engine, checkfirst=False)
    sql = " ".join(" ".join(statements).split())
    assert f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY" in sql
    for role in ("PUBLIC", "anon", "authenticated"):
        assert f"REVOKE ALL ON TABLE {TABLE} FROM {role}" in sql
        assert f"REVOKE ALL ON SEQUENCE {TABLE}_id_seq FROM {role}" in sql
    for role in ("anon", "authenticated"):
        assert f"IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}')" in sql
    assert "service_role" not in sql and "CREATE POLICY" not in sql
    assert "CREATE OR REPLACE FUNCTION part_revisions_refuse_mutation() RETURNS TRIGGER" in sql
    assert (
        f"CREATE TRIGGER trg_part_revisions_no_update_delete BEFORE UPDATE OR DELETE ON {TABLE} "
        "FOR EACH ROW EXECUTE FUNCTION part_revisions_refuse_mutation()"
    ) in sql
    assert (
        f"CREATE TRIGGER trg_part_revisions_no_truncate BEFORE TRUNCATE ON {TABLE} "
        "FOR EACH STATEMENT EXECUTE FUNCTION part_revisions_refuse_mutation()"
    ) in sql


def test_orm_refuses_update_and_delete_of_a_history_row():
    from app.models import PartRevision
    from app.models.part_revision import IMMUTABLE_MESSAGE

    # The mapper events fire before any SQL, so no real parent rows are needed to prove them.
    row = PartRevision(company_id=1, part_id=1, revision="B", reason="x", effective_at=NOW)
    for refused in ("before_update", "before_delete"):
        listeners = sa.event.contains(PartRevision, refused, _guard())
        assert listeners, refused
    with pytest.raises(ValueError, match=IMMUTABLE_MESSAGE):
        _guard()(None, None, row)


def _guard():
    from app.models import part_revision

    return part_revision._refuse_revision_mutation
