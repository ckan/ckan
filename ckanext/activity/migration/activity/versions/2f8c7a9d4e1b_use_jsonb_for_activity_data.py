"""Use JSONB for activity data column.

Revision ID: 2f8c7a9d4e1b
Revises: fab3bfdcf830
Create Date: 2026-12-05 21:20:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "2f8c7a9d4e1b"
down_revision = "fab3bfdcf830"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column(
        "activity",
        "data",
        existing_type=sa.TEXT(),
        type_=postgresql.JSONB(astext_type=sa.Text()),
        postgresql_using="NULLIF(data, '')::jsonb",
        existing_nullable=True,
    )
    op.create_check_constraint(
        "activity_data_object",
        "activity",
        "jsonb_typeof(data) = 'object'",
    )


def downgrade():
    op.drop_constraint(
        "activity_data_object",
        "activity",
        type_="check",
    )
    op.alter_column(
        "activity",
        "data",
        existing_type=postgresql.JSONB(astext_type=sa.Text()),
        type_=sa.TEXT(),
        existing_nullable=True,
    )
