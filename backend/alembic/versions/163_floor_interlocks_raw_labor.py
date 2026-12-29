"""Shop-floor qualification/calibration interlock flags & immutable raw labor timestamps.

Revision ID: 163_floor_interlocks_raw_labor
Revises: 162_fab_quote_commercial
Create Date: 2026-12-29

Adds:
- ``companies.enforce_qualification_interlock`` (Boolean NOT NULL, server_default='false')
- ``companies.enforce_calibration_interlock``   (Boolean NOT NULL, server_default='false')
- ``time_entries.raw_clock_in``                 (DateTime nullable; stamped once at floor punch)
- ``time_entries.raw_clock_out``                (DateTime nullable; stamped once at first close)

Revision ID ``163_floor_interlocks_raw_labor`` is 30 characters (<= 32).
"""

import sqlalchemy as sa

from alembic import op

revision = "163_floor_interlocks_raw_labor"
down_revision = "162_fab_quote_commercial"
branch_labels = None
depends_on = None


def _is_sqlite() -> bool:
    return op.get_bind().dialect.name == "sqlite"


def _has_column(table: str, column: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return any(col["name"] == column for col in inspector.get_columns(table))


def upgrade() -> None:
    if not _has_column("companies", "enforce_qualification_interlock"):
        op.add_column(
            "companies",
            sa.Column(
                "enforce_qualification_interlock",
                sa.Boolean(),
                nullable=False,
                server_default="false",
            ),
        )
        if _is_sqlite():
            op.execute(
                "UPDATE companies SET enforce_qualification_interlock = 0 "
                "WHERE enforce_qualification_interlock = 'false'"
            )

    if not _has_column("companies", "enforce_calibration_interlock"):
        op.add_column(
            "companies",
            sa.Column(
                "enforce_calibration_interlock",
                sa.Boolean(),
                nullable=False,
                server_default="false",
            ),
        )
        if _is_sqlite():
            op.execute(
                "UPDATE companies SET enforce_calibration_interlock = 0 "
                "WHERE enforce_calibration_interlock = 'false'"
            )

    if not _has_column("time_entries", "raw_clock_in"):
        op.add_column("time_entries", sa.Column("raw_clock_in", sa.DateTime(), nullable=True))

    if not _has_column("time_entries", "raw_clock_out"):
        op.add_column("time_entries", sa.Column("raw_clock_out", sa.DateTime(), nullable=True))


def downgrade() -> None:
    if _has_column("time_entries", "raw_clock_out"):
        op.drop_column("time_entries", "raw_clock_out")
    if _has_column("time_entries", "raw_clock_in"):
        op.drop_column("time_entries", "raw_clock_in")
    if _has_column("companies", "enforce_calibration_interlock"):
        op.drop_column("companies", "enforce_calibration_interlock")
    if _has_column("companies", "enforce_qualification_interlock"):
        op.drop_column("companies", "enforce_qualification_interlock")
