"""Align tracking tables created by older model-based initialization.

Revision ID: 8bb802dc2641
Revises: ff5149c1acc9
"""

from alembic import op
import sqlalchemy as sa


revision = "8bb802dc2641"
down_revision = "ff5149c1acc9"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    primary_key = inspector.get_pk_constraint("tracking_summary")
    columns = primary_key["constrained_columns"]
    if columns == ["url"]:
        op.drop_constraint(primary_key["name"], "tracking_summary", type_="primary")
    elif columns:
        raise RuntimeError(
            f"Unexpected tracking_summary primary key: {columns}"
        )

    raw_columns = {
        column["name"]: column for column in inspector.get_columns("tracking_raw")
    }
    if raw_columns["access_timestamp"]["default"] is None:
        op.alter_column(
            "tracking_raw", "access_timestamp",
            server_default=sa.func.current_timestamp(),
        )

    for table, name, column in (
        ("tracking_raw", "tracking_raw_access_timestamp", "access_timestamp"),
        ("tracking_summary", "tracking_summary_date", "tracking_date"),
    ):
        indexes = {index["name"] for index in inspector.get_indexes(table)}
        if name not in indexes:
            op.create_index(name, table, [column])


def downgrade():
    # Restoring the old URL-only key would reject valid historical data.
    pass
