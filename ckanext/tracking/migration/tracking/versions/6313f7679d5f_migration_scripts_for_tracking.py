"""Migration scripts for tracking

Revision ID: 6313f7679d5f
Revises:
Create Date: 2024-10-11 19:21:29.449298

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '6313f7679d5f'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    raw_exists = inspector.has_table("tracking_raw")
    summary_exists = inspector.has_table("tracking_summary")
    if raw_exists != summary_exists:
        raise RuntimeError(
            "Expected both tracking_raw and tracking_summary tables, or neither"
        )
    if not raw_exists:
        op.create_table(
            "tracking_raw",
            sa.Column("user_key", sa.String(100), nullable=False),
            sa.Column("url", sa.UnicodeText, nullable=False),
            sa.Column("tracking_type", sa.String(10), nullable=False),
            sa.Column("access_timestamp", sa.TIMESTAMP,
                      server_default=sa.func.current_timestamp()),
        )
        op.create_index("tracking_raw_url", "tracking_raw", ["url"])
        op.create_index("tracking_raw_user_key", "tracking_raw", ["user_key"])
        op.create_index(
            "tracking_raw_access_timestamp", "tracking_raw", ["access_timestamp"]
        )
        op.create_table(
            "tracking_summary",
            sa.Column("url", sa.UnicodeText, nullable=False),
            sa.Column("package_id", sa.UnicodeText),
            sa.Column("tracking_type", sa.String(10), nullable=False),
            sa.Column("count", sa.Integer, nullable=False),
            sa.Column("running_total", sa.Integer, nullable=False, server_default="0"),
            sa.Column("recent_views", sa.Integer, nullable=False, server_default="0"),
            sa.Column("tracking_date", sa.Date),
        )
        op.create_index("tracking_summary_url", "tracking_summary", ["url"])
        op.create_index(
            "tracking_summary_package_id", "tracking_summary", ["package_id"]
        )
        op.create_index("tracking_summary_date", "tracking_summary", ["tracking_date"])
    # add composite primary key
    op.create_primary_key(
        'tracking_raw_pkey', 'tracking_raw', ['user_key', 'url', 'access_timestamp']
    )


def downgrade():
    op.drop_constraint('tracking_raw_pkey', 'tracking_raw')
