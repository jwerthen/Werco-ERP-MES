"""Migration 145: ``part_same_as_groups`` + ``part_same_as_members`` (same-as groups, PR 10a).

Two new tenant tables with named, plain FKs (no ``ON DELETE`` anywhere -- groups and members are
deleted explicitly, one audit row each), named CHECKs, one composite unique and named indexes; on
Postgres only, RLS / REVOKE for each table and its ``_id_seq``, outside every table guard. Every
object is guarded on its own. Postgres-only DDL is asserted by rendering it offline (``as_sql``),
never by executing it on SQLite. The model half must mirror all of it. Every value is synthetic.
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
FILENAME = "145_part_same_as.py"
GROUPS = "part_same_as_groups"
MEMBERS = "part_same_as_members"
NOW = datetime(2026, 12, 11, 12, 0)
pytestmark = [pytest.mark.unit]

REFERENCED = ("companies", "users", "parts")


def module():
    spec = importlib.util.spec_from_file_location(FILENAME.removesuffix(".py"), VERSIONS / FILENAME)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _reflect(connection, name):
    return sa.Table(name, sa.MetaData(), autoload_with=connection)


@pytest.fixture
def local_migration(tmp_path):
    engine = sa.create_engine(f'sqlite:///{tmp_path / "part-same-as-migration.db"}')

    @sa.event.listens_for(engine, "connect")
    def _foreign_keys_on(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    with engine.begin() as connection:
        for table in REFERENCED:
            connection.execute(sa.text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
        for table in REFERENCED:
            connection.execute(sa.text(f"INSERT INTO {table} VALUES (1), (2), (3)"))
        migration = module()
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        yield connection, migration
    engine.dispose()


def _group_row(**overrides):
    row = {"company_id": 1, "label": "ZZ-100-TEST-A item 29", "created_by": 1, "created_at": NOW, "updated_at": NOW}
    return row | overrides


def _member_row(**overrides):
    row = {
        "company_id": 1,
        "group_id": 1,
        "part_id": 1,
        "added_by": 1,
        "added_at": NOW,
        "reason": "Same DXF, rev 2 drawing (TU-1000-A / TU-2000-B)",
    }
    return row | overrides


def test_revision_chain_is_the_assigned_one():
    migration = module()
    assert migration.revision == "145_part_same_as"
    assert migration.down_revision == "144_bom_per_revision"
    assert len(migration.revision) <= 32


def test_upgrade_creates_both_empty_tables_with_every_named_object(local_migration):
    connection, migration = local_migration
    inspector = sa.inspect(connection)
    for table, indexes, checks, fks in (
        (GROUPS, migration.GROUP_INDEXES, migration.GROUP_CHECKS, migration.GROUP_FKS),
        (MEMBERS, migration.MEMBER_INDEXES, migration.MEMBER_CHECKS, migration.MEMBER_FKS),
    ):
        assert connection.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar() == 0
        assert {i["name"]: tuple(i["column_names"]) for i in inspector.get_indexes(table)} == {
            name: tuple(columns) for name, columns in indexes
        }
        assert {c["name"]: " ".join(c["sqltext"].split()) for c in inspector.get_check_constraints(table)} == dict(
            checks
        )
        reflected = {
            (
                fk["name"],
                tuple(fk["constrained_columns"]),
                fk["referred_table"],
                (fk.get("options") or {}).get("ondelete"),
            )
            for fk in inspector.get_foreign_keys(table)
        }
        assert reflected == {(name, (local,), referred, ondelete) for name, local, referred, ondelete in fks} | {
            (None, ("company_id",), "companies", None)
        }
    # No ON DELETE anywhere: a group delete must never silently remove members (no audit row).
    for table in (GROUPS, MEMBERS):
        assert all(not (fk.get("options") or {}).get("ondelete") for fk in inspector.get_foreign_keys(table))
    assert {(u["name"], tuple(u["column_names"])) for u in inspector.get_unique_constraints(MEMBERS)} == {
        ("uq_part_same_as_members_company_part", ("company_id", "part_id"))
    }
    assert inspector.get_unique_constraints(GROUPS) == []
    version = {c["name"]: c for c in inspector.get_columns(GROUPS)}["version"]
    assert not version["nullable"] and (version["default"] or "").strip("'") == "1"


def test_a_part_is_in_at_most_one_group_and_reason_is_required(local_migration):
    connection, _ = local_migration
    groups, members = _reflect(connection, GROUPS), _reflect(connection, MEMBERS)
    connection.execute(groups.insert().values(**_group_row()))
    connection.execute(groups.insert().values(**_group_row(label=None)))
    assert connection.execute(sa.text(f"SELECT version FROM {GROUPS} WHERE id = 1")).scalar() == 1
    connection.execute(members.insert().values(**_member_row()))
    connection.execute(members.insert().values(**_member_row(part_id=2)))
    # The same part in another company's group is a different row (company_id leads the unique).
    connection.execute(members.insert().values(**_member_row(company_id=2, group_id=2)))
    for bad in (
        _member_row(group_id=2),  # part 1 already in a group (company 1)
        _member_row(part_id=3, reason=""),
        _member_row(part_id=3, reason="   "),
        _member_row(part_id=3, reason=None),
        _member_row(part_id=3, added_by=None),
        _member_row(part_id=3, group_id=99),  # no such group
        _member_row(part_id=99),  # no such part
    ):
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.execute(members.insert().values(**bad))
    for bad in (_group_row(version=0), _group_row(created_by=None)):
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.execute(groups.insert().values(**bad))


def test_group_and_part_deletes_are_refused_while_a_member_names_them(local_migration):
    connection, _ = local_migration
    connection.execute(_reflect(connection, GROUPS).insert().values(**_group_row()))
    connection.execute(_reflect(connection, MEMBERS).insert().values(**_member_row()))
    for statement in (f"DELETE FROM {GROUPS} WHERE id = 1", "DELETE FROM parts WHERE id = 1"):
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.execute(sa.text(statement))
    # The explicit order the service uses: members first, then the group.
    connection.execute(sa.text(f"DELETE FROM {MEMBERS} WHERE group_id = 1"))
    connection.execute(sa.text(f"DELETE FROM {GROUPS} WHERE id = 1"))
    assert connection.execute(sa.text(f"SELECT count(*) FROM {GROUPS}")).scalar() == 0


def test_replay_is_a_no_op_and_each_guard_is_independent(local_migration):
    connection, migration = local_migration
    migration.upgrade()
    connection.execute(sa.text("DROP INDEX ix_part_same_as_members_company_group"))
    connection.execute(sa.text("DROP INDEX ix_part_same_as_groups_company_id"))
    migration.upgrade()
    inspector = sa.inspect(connection)
    assert "ix_part_same_as_members_company_group" in {i["name"] for i in inspector.get_indexes(MEMBERS)}
    assert "ix_part_same_as_groups_company_id" in {i["name"] for i in inspector.get_indexes(GROUPS)}
    assert len(inspector.get_unique_constraints(MEMBERS)) == 1


def test_a_table_built_without_its_constraints_gets_them(tmp_path):
    engine = sa.create_engine(f'sqlite:///{tmp_path / "partial.db"}')
    migration = module()
    with engine.begin() as connection:
        for table in REFERENCED:
            connection.execute(sa.text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
        connection.execute(
            sa.text(
                "CREATE TABLE part_same_as_groups (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, "
                "label VARCHAR(200), note TEXT, created_by INTEGER NOT NULL, created_at DATETIME NOT NULL, "
                "updated_at DATETIME NOT NULL, version INTEGER DEFAULT '1' NOT NULL)"
            )
        )
        connection.execute(
            sa.text(
                "CREATE TABLE part_same_as_members (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, "
                "group_id INTEGER NOT NULL, part_id INTEGER NOT NULL, added_by INTEGER NOT NULL, "
                "added_at DATETIME NOT NULL, reason TEXT NOT NULL)"
            )
        )
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        inspector = sa.inspect(connection)
        assert {c["name"] for c in inspector.get_check_constraints(GROUPS)} == {n for n, _ in migration.GROUP_CHECKS}
        assert {fk["name"] for fk in inspector.get_foreign_keys(GROUPS)} == {n for n, *_ in migration.GROUP_FKS}
        assert {c["name"] for c in inspector.get_check_constraints(MEMBERS)} == {n for n, _ in migration.MEMBER_CHECKS}
        assert {fk["name"] for fk in inspector.get_foreign_keys(MEMBERS)} == {n for n, *_ in migration.MEMBER_FKS}
        assert {u["name"] for u in inspector.get_unique_constraints(MEMBERS)} == {migration.UNIQUE_COMPANY_PART[0]}
    engine.dispose()


def test_downgrade_removes_both_tables_and_reupgrade_rebuilds(local_migration):
    connection, migration = local_migration
    connection.execute(_reflect(connection, GROUPS).insert().values(**_group_row()))
    connection.execute(_reflect(connection, MEMBERS).insert().values(**_member_row()))
    migration.downgrade()
    migration.downgrade()  # a second downgrade is a no-op
    inspector = sa.inspect(connection)
    assert not inspector.has_table(GROUPS) and not inspector.has_table(MEMBERS)
    # The referenced tables are untouched.
    assert connection.execute(sa.text("SELECT count(*) FROM parts")).scalar() == 3
    migration.upgrade()
    assert sa.inspect(connection).has_table(GROUPS) and sa.inspect(connection).has_table(MEMBERS)


def _render(migration, step):
    output = io.StringIO()
    migration.op = Operations(
        MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
    )
    step()
    return output.getvalue()


def test_postgres_upgrade_renders_every_object_rls_and_revoke():
    migration = module()
    sql = _render(migration, migration.upgrade)
    assert "SET LOCAL lock_timeout = '5s'" in sql and "SET LOCAL lock_timeout = DEFAULT" in sql
    for table, checks, fks, indexes in (
        (GROUPS, migration.GROUP_CHECKS, migration.GROUP_FKS, migration.GROUP_INDEXES),
        (MEMBERS, migration.MEMBER_CHECKS, migration.MEMBER_FKS, migration.MEMBER_INDEXES),
    ):
        assert f"CREATE TABLE {table}" in sql
        for name, text in checks:
            assert f"CONSTRAINT {name} CHECK ({text})" in sql
        for name, local, referred, _ondelete in fks:
            clause = f"CONSTRAINT {name} FOREIGN KEY({local}) REFERENCES {referred} (id)"
            assert clause in sql, name
            assert (clause + " ON DELETE") not in sql, name
        for name, columns in indexes:
            assert f"CREATE INDEX {name} ON {table} ({', '.join(columns)})" in sql
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in sql
        for role in ("PUBLIC", "anon", "authenticated"):
            assert f"REVOKE ALL ON TABLE {table} FROM {role}" in sql
            assert f"REVOKE ALL ON SEQUENCE {table}_id_seq FROM {role}" in sql
    assert "ON DELETE" not in sql
    # Groups are created before members (members reference groups).
    assert sql.index(f"CREATE TABLE {GROUPS}") < sql.index(f"CREATE TABLE {MEMBERS}")
    assert "CONSTRAINT uq_part_same_as_members_company_part UNIQUE (company_id, part_id)" in sql
    for role in ("anon", "authenticated"):
        assert f"IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}')" in sql
    for line in sql.splitlines():
        if "FROM anon" in line or "FROM authenticated" in line:
            assert line.startswith(" "), line  # inside the pg_roles-guarded DO block
    assert "service_role" not in sql and "CREATE POLICY" not in sql
    assert "INSERT INTO" not in sql and "UPDATE " not in sql
    assert "audit_log" not in sql


def test_postgres_downgrade_drops_members_then_groups():
    migration = module()
    sql = _render(migration, migration.downgrade)
    positions = [sql.index(f"DROP TABLE {MEMBERS}"), sql.index(f"DROP TABLE {GROUPS}")]
    assert positions == sorted(positions)


def test_rls_is_outside_the_guards_in_source():
    source = (VERSIONS / FILENAME).read_text()
    upgrade_body = source[source.index("def upgrade()") : source.index("def downgrade()")]
    tail = upgrade_body[upgrade_body.index("# RLS / REVOKE") :]
    assert 'if _dialect() == "postgresql":' in tail
    assert "_security_statements(GROUPS)" in tail and "_security_statements(MEMBERS)" in tail
    assert "_has_table" not in tail
    body = source[source.index("import sqlalchemy") :]
    assert "INSERT" not in body and ".update(" not in body and "bulk_insert" not in body


# --- model lock-step ---------------------------------------------------------------------


def test_model_check_texts_equal_the_frozen_migration_copies():
    from app.models import part_same_as

    migration = module()
    assert dict(migration.GROUP_CHECKS) == {"ck_part_same_as_groups_version": part_same_as.GROUP_VERSION_CHECK}
    assert dict(migration.MEMBER_CHECKS) == {"ck_part_same_as_members_reason": part_same_as.MEMBER_REASON_CHECK}


@pytest.mark.parametrize("model_name,table", [("PartSameAsGroup", GROUPS), ("PartSameAsMember", MEMBERS)])
def test_model_tables_match_the_migration(local_migration, model_name, table):
    import app.models as models

    connection, _ = local_migration
    mapped = getattr(models, model_name).__table__
    assert mapped.name == table
    inspector = sa.inspect(connection)
    columns = {column["name"]: column for column in inspector.get_columns(table)}
    assert set(columns) == set(mapped.columns.keys())
    for column in mapped.columns:
        reflected = columns[column.name]
        assert reflected["nullable"] == column.nullable, column.name
        assert str(reflected["type"]) == str(column.type), column.name
        model_default = column.server_default.arg if column.server_default is not None else None
        reflected_default = (reflected["default"] or "").strip("'") or None
        assert reflected_default == model_default, column.name
    assert {row["name"]: tuple(row["column_names"]) for row in inspector.get_indexes(table)} == {
        index.name: tuple(column.name for column in index.columns) for index in mapped.indexes
    }
    assert {(u["name"], tuple(u["column_names"])) for u in inspector.get_unique_constraints(table)} == {
        (constraint.name, tuple(column.name for column in constraint.columns))
        for constraint in mapped.constraints
        if isinstance(constraint, sa.UniqueConstraint)
    }
    assert {c["name"]: " ".join(c["sqltext"].split()) for c in inspector.get_check_constraints(table)} == {
        constraint.name: str(constraint.sqltext)
        for constraint in mapped.constraints
        if isinstance(constraint, sa.CheckConstraint)
    }
    reflected_fks = {
        (fk["name"], tuple(fk["constrained_columns"]), fk["referred_table"], (fk.get("options") or {}).get("ondelete"))
        for fk in inspector.get_foreign_keys(table)
    }
    assert reflected_fks == {
        (fk.constraint.name, (fk.parent.name,), fk.column.table.name, fk.ondelete) for fk in mapped.foreign_keys
    }


def test_model_postgres_bootstrap_emits_the_same_security_ddl():
    from app.models import PartSameAsGroup, PartSameAsMember

    for model in (PartSameAsGroup, PartSameAsMember):
        statements = []
        engine = sa.create_mock_engine(
            "postgresql://",
            lambda statement, *args, **kwargs: statements.append(str(statement.compile(dialect=engine.dialect))),
        )
        model.__table__.create(engine, checkfirst=False)
        sql = " ".join(" ".join(statements).split())
        table = model.__tablename__
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in sql
        for role in ("PUBLIC", "anon", "authenticated"):
            assert f"REVOKE ALL ON TABLE {table} FROM {role}" in sql
            assert f"REVOKE ALL ON SEQUENCE {table}_id_seq FROM {role}" in sql
        for role in ("anon", "authenticated"):
            assert f"IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}')" in sql
        assert "service_role" not in sql and "CREATE POLICY" not in sql
        assert "ON DELETE" not in sql


def test_group_is_version_locked_and_members_do_not_cascade():
    from app.models import PartSameAsGroup

    mapper = sa.inspect(PartSameAsGroup)
    assert mapper.version_id_col is PartSameAsGroup.__table__.c.version
    cascade = PartSameAsGroup.members.property.cascade
    assert not cascade.delete and not cascade.delete_orphan
