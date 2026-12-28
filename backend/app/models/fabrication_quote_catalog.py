"""Append-only, effective-dated rate books and normalized sheet/raw material catalogs.

Every row is immutable once written: changing a rate or material price appends a
new revision under the same `(company_id, key)`. Historical quotes keep exact
reproducibility against their `as_of` date and pinned catalog/rate-book revisions.
"""

from datetime import datetime

from sqlalchemy import (
    DDL,
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    event,
)

from app.db.database import Base
from app.db.mixins import TenantMixin


class FabricationRateBook(Base, TenantMixin):
    __tablename__ = "fabrication_rate_books"
    __table_args__ = (
        UniqueConstraint("company_id", "key", "revision", name="uq_frb_revision"),
        CheckConstraint("revision >= 1", name="ck_frb_revision"),
        CheckConstraint("valid_until IS NULL OR valid_until >= effective_from", name="ck_frb_valid_window"),
        CheckConstraint(
            "calibration_status IN ('uncalibrated_guardrail', 'shop_reviewed', 'calibrated')",
            name="ck_frb_calibration_status",
        ),
        Index("ix_frb_company_effective", "company_id", "effective_from", "name"),
    )

    id = Column(Integer, primary_key=True)
    key = Column(String(36), nullable=False)
    revision = Column(Integer, nullable=False)
    name = Column(String(200), nullable=False)
    currency = Column(String(3), nullable=False)
    effective_from = Column(Date, nullable=False)
    valid_until = Column(Date, nullable=True)
    calibration_status = Column(String(32), nullable=False, default="uncalibrated_guardrail")
    rates_json = Column(JSON, nullable=False)
    evidence_note = Column(Text, nullable=False)
    content_sha256 = Column(String(64), nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class FabricationMaterialCatalog(Base, TenantMixin):
    __tablename__ = "fabrication_material_catalog"
    __table_args__ = (
        UniqueConstraint("company_id", "key", "revision", name="uq_fmc_revision"),
        CheckConstraint("revision >= 1", name="ck_fmc_revision"),
        CheckConstraint("nominal_thickness_mm > 0", name="ck_fmc_thickness"),
        CheckConstraint("thickness_tolerance_mm IS NULL OR thickness_tolerance_mm >= 0", name="ck_fmc_tol"),
        CheckConstraint("sheet_width_mm IS NULL OR sheet_width_mm > 0", name="ck_fmc_width"),
        CheckConstraint("sheet_height_mm IS NULL OR sheet_height_mm > 0", name="ck_fmc_height"),
        CheckConstraint("density_kg_m3 IS NULL OR density_kg_m3 > 0", name="ck_fmc_density"),
        CheckConstraint("base_unit_price >= 0", name="ck_fmc_base_price"),
        CheckConstraint("alloy_surcharge >= 0", name="ck_fmc_surcharge"),
        CheckConstraint("freight_per_unit >= 0", name="ck_fmc_freight"),
        CheckConstraint("scrap_credit_pct >= 0 AND scrap_credit_pct <= 1", name="ck_fmc_scrap_credit"),
        CheckConstraint("valid_until IS NULL OR valid_until >= effective_from", name="ck_fmc_valid_window"),
        Index("ix_fmc_company_material", "company_id", "material_family", "alloy", "nominal_thickness_mm"),
    )

    id = Column(Integer, primary_key=True)
    key = Column(String(36), nullable=False)
    revision = Column(Integer, nullable=False)
    sku_code = Column(String(80), nullable=False)
    material_family = Column(String(64), nullable=False)
    alloy = Column(String(64), nullable=False)
    spec = Column(String(100), nullable=True)
    form = Column(String(40), nullable=False, default="sheet")
    gauge_label = Column(String(32), nullable=True)
    nominal_thickness_mm = Column(Numeric(24, 9), nullable=False)
    thickness_tolerance_mm = Column(Numeric(24, 9), nullable=True)
    sheet_width_mm = Column(Numeric(24, 9), nullable=True)
    sheet_height_mm = Column(Numeric(24, 9), nullable=True)
    density_kg_m3 = Column(Numeric(24, 9), nullable=True)
    currency = Column(String(3), nullable=False)
    base_unit_price = Column(Numeric(24, 9), nullable=False)
    alloy_surcharge = Column(Numeric(24, 9), nullable=False, default=0)
    freight_per_unit = Column(Numeric(24, 9), nullable=False, default=0)
    scrap_credit_pct = Column(Numeric(10, 6), nullable=False, default=0)
    price_unit = Column(String(16), nullable=False, default="sheet")
    effective_from = Column(Date, nullable=False)
    valid_until = Column(Date, nullable=True)
    supplier_name = Column(String(200), nullable=True)
    is_stocked = Column(Boolean, nullable=False, default=True)
    grain_restricted = Column(Boolean, nullable=False, default=False)
    evidence_note = Column(Text, nullable=False)
    content_sha256 = Column(String(64), nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


def _deny_mutation(_mapper, _connection, _target):
    raise ValueError("Quoting catalog records are immutable; append a new revision.")


def integrity_ddl(table: str, dialect: str) -> list[str]:
    if dialect == "sqlite":
        return [
            f"CREATE TRIGGER IF NOT EXISTS tr_{table}_{action} BEFORE {action.upper()} ON {table} BEGIN SELECT RAISE(ABORT, 'Quoting catalog records are immutable'); END"
            for action in ("update", "delete")
        ]
    if dialect != "postgresql":
        raise ValueError("Unsupported quoting catalog storage dialect")
    statements = [
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
        f"REVOKE ALL ON TABLE {table} FROM PUBLIC",
        f"REVOKE ALL ON SEQUENCE {table}_id_seq FROM PUBLIC",
    ]
    for role in ("anon", "authenticated"):
        statements.append(
            f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{role}') THEN REVOKE ALL ON TABLE {table} FROM {role}; REVOKE ALL ON SEQUENCE {table}_id_seq FROM {role}; END IF; END $$"  # nosec B608
        )
    statements.append(
        f"CREATE OR REPLACE FUNCTION {table}_immutable() RETURNS TRIGGER LANGUAGE plpgsql SET search_path = '' AS $$ BEGIN RAISE EXCEPTION 'Quoting catalog records are immutable' USING ERRCODE='23514'; RETURN NULL; END; $$"
    )
    for action in ("update", "delete", "truncate"):
        statements.extend(
            [
                f"DROP TRIGGER IF EXISTS tr_{table}_{action} ON {table}",
                f"CREATE TRIGGER tr_{table}_{action} BEFORE {action.upper()} ON {table} FOR EACH {'STATEMENT' if action == 'truncate' else 'ROW'} EXECUTE FUNCTION {table}_immutable()",
            ]
        )
    return statements


for _model in (FabricationRateBook, FabricationMaterialCatalog):
    event.listen(_model, "before_update", _deny_mutation)
    event.listen(_model, "before_delete", _deny_mutation)
    for _dialect in ("sqlite", "postgresql"):
        for _stmt in integrity_ddl(_model.__tablename__, _dialect):
            event.listen(
                _model.__table__,
                "after_create",
                DDL(_stmt).execute_if(dialect=_dialect),
            )
