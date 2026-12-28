"""Create append-only fabrication rate books and normalized material catalog.

Revision ID: 161_fabrication_rate_books_and_material_catalog
Revises: 160_auth_cache_generations
"""

import sqlalchemy as sa

from alembic import op

revision = "161_fabrication_rate_books_and_material_catalog"
down_revision = "160_auth_cache_generations"
branch_labels = None
depends_on = None


def _offline() -> bool:
    return op.get_context().as_sql


def _inspector():
    return sa.inspect(op.get_bind())


def _has_table(table_name: str) -> bool:
    return _inspector().has_table(table_name)


def _has_index(table_name: str, index_name: str) -> bool:
    if not _has_table(table_name):
        return False
    return any(ix["name"] == index_name for ix in _inspector().get_indexes(table_name))


def _security(table: str) -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC")
        op.execute(f"REVOKE ALL ON SEQUENCE {table}_id_seq FROM PUBLIC")
        for role in ("anon", "authenticated"):
            op.execute(
                f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{role}') THEN REVOKE ALL ON TABLE {table} FROM {role}; REVOKE ALL ON SEQUENCE {table}_id_seq FROM {role}; END IF; END $$"
            )
        op.execute(
            f"CREATE OR REPLACE FUNCTION {table}_immutable() RETURNS TRIGGER LANGUAGE plpgsql SET search_path = '' AS $$ BEGIN RAISE EXCEPTION 'Quoting catalog records are immutable' USING ERRCODE='23514'; RETURN NULL; END; $$"
        )
        for action in ("update", "delete", "truncate"):
            op.execute(f"DROP TRIGGER IF EXISTS tr_{table}_{action} ON {table}")
            op.execute(
                f"CREATE TRIGGER tr_{table}_{action} BEFORE {action.upper()} ON {table} FOR EACH {'STATEMENT' if action == 'truncate' else 'ROW'} EXECUTE FUNCTION {table}_immutable()"
            )
    elif op.get_bind().dialect.name == "sqlite":
        for action in ("update", "delete"):
            op.execute(
                f"CREATE TRIGGER IF NOT EXISTS tr_{table}_{action} BEFORE {action.upper()} ON {table} BEGIN SELECT RAISE(ABORT, 'Quoting catalog records are immutable'); END"
            )


def upgrade():
    offline = _offline()

    if offline or not _has_table("fabrication_rate_books"):
        op.create_table(
            "fabrication_rate_books",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("key", sa.String(36), nullable=False),
            sa.Column("revision", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(200), nullable=False),
            sa.Column("currency", sa.String(3), nullable=False),
            sa.Column("effective_from", sa.Date(), nullable=False),
            sa.Column("valid_until", sa.Date(), nullable=True),
            sa.Column("calibration_status", sa.String(32), nullable=False),
            sa.Column("rates_json", sa.JSON(), nullable=False),
            sa.Column("evidence_note", sa.Text(), nullable=False),
            sa.Column("content_sha256", sa.String(64), nullable=False),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", "key", "revision", name="uq_frb_revision"),
            sa.CheckConstraint("revision >= 1", name="ck_frb_revision"),
            sa.CheckConstraint("valid_until IS NULL OR valid_until >= effective_from", name="ck_frb_valid_window"),
            sa.CheckConstraint(
                "calibration_status IN ('uncalibrated_guardrail', 'shop_reviewed', 'calibrated')",
                name="ck_frb_calibration_status",
            ),
        )
    for name, columns in [
        ("ix_fabrication_rate_books_company_id", ["company_id"]),
        ("ix_frb_company_effective", ["company_id", "effective_from", "name"]),
    ]:
        if offline or not _has_index("fabrication_rate_books", name):
            op.create_index(name, "fabrication_rate_books", columns)
    _security("fabrication_rate_books")

    if offline or not _has_table("fabrication_material_catalog"):
        op.create_table(
            "fabrication_material_catalog",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
            sa.Column("key", sa.String(36), nullable=False),
            sa.Column("revision", sa.Integer(), nullable=False),
            sa.Column("sku_code", sa.String(80), nullable=False),
            sa.Column("material_family", sa.String(64), nullable=False),
            sa.Column("alloy", sa.String(64), nullable=False),
            sa.Column("spec", sa.String(100), nullable=True),
            sa.Column("form", sa.String(40), nullable=False),
            sa.Column("gauge_label", sa.String(32), nullable=True),
            sa.Column("nominal_thickness_mm", sa.Numeric(24, 9), nullable=False),
            sa.Column("thickness_tolerance_mm", sa.Numeric(24, 9), nullable=True),
            sa.Column("sheet_width_mm", sa.Numeric(24, 9), nullable=True),
            sa.Column("sheet_height_mm", sa.Numeric(24, 9), nullable=True),
            sa.Column("density_kg_m3", sa.Numeric(24, 9), nullable=True),
            sa.Column("currency", sa.String(3), nullable=False),
            sa.Column("base_unit_price", sa.Numeric(24, 9), nullable=False),
            sa.Column("alloy_surcharge", sa.Numeric(24, 9), nullable=False),
            sa.Column("freight_per_unit", sa.Numeric(24, 9), nullable=False),
            sa.Column("scrap_credit_pct", sa.Numeric(10, 6), nullable=False),
            sa.Column("price_unit", sa.String(16), nullable=False),
            sa.Column("effective_from", sa.Date(), nullable=False),
            sa.Column("valid_until", sa.Date(), nullable=True),
            sa.Column("supplier_name", sa.String(200), nullable=True),
            sa.Column("is_stocked", sa.Boolean(), nullable=False),
            sa.Column("grain_restricted", sa.Boolean(), nullable=False),
            sa.Column("evidence_note", sa.Text(), nullable=False),
            sa.Column("content_sha256", sa.String(64), nullable=False),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("company_id", "key", "revision", name="uq_fmc_revision"),
            sa.CheckConstraint("revision >= 1", name="ck_fmc_revision"),
            sa.CheckConstraint("nominal_thickness_mm > 0", name="ck_fmc_thickness"),
            sa.CheckConstraint("thickness_tolerance_mm IS NULL OR thickness_tolerance_mm >= 0", name="ck_fmc_tol"),
            sa.CheckConstraint("sheet_width_mm IS NULL OR sheet_width_mm > 0", name="ck_fmc_width"),
            sa.CheckConstraint("sheet_height_mm IS NULL OR sheet_height_mm > 0", name="ck_fmc_height"),
            sa.CheckConstraint("density_kg_m3 IS NULL OR density_kg_m3 > 0", name="ck_fmc_density"),
            sa.CheckConstraint("base_unit_price >= 0", name="ck_fmc_base_price"),
            sa.CheckConstraint("alloy_surcharge >= 0", name="ck_fmc_surcharge"),
            sa.CheckConstraint("freight_per_unit >= 0", name="ck_fmc_freight"),
            sa.CheckConstraint("scrap_credit_pct >= 0 AND scrap_credit_pct <= 1", name="ck_fmc_scrap_credit"),
            sa.CheckConstraint("valid_until IS NULL OR valid_until >= effective_from", name="ck_fmc_valid_window"),
        )
    for name, columns in [
        ("ix_fabrication_material_catalog_company_id", ["company_id"]),
        ("ix_fmc_company_material", ["company_id", "material_family", "alloy", "nominal_thickness_mm"]),
    ]:
        if offline or not _has_index("fabrication_material_catalog", name):
            op.create_index(name, "fabrication_material_catalog", columns)
    _security("fabrication_material_catalog")


def downgrade():
    for table in ("fabrication_material_catalog", "fabrication_rate_books"):
        if _offline() or _has_table(table):
            op.drop_table(table)
        if op.get_bind().dialect.name == "postgresql":
            op.execute(f"DROP FUNCTION IF EXISTS {table}_immutable()")
