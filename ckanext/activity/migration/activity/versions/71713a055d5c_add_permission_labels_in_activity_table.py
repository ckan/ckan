# encoding: utf-8

"""Add permission labels in activity table

Revision ID: 71713a055d5c
Revises:
Create Date: 2023-07-26 05:35:58.228599

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '71713a055d5c'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    activity_exists = inspector.has_table("activity")
    detail_exists = inspector.has_table("activity_detail")
    if activity_exists != detail_exists:
        raise RuntimeError(
            "Expected both activity and activity_detail tables, or neither"
        )
    if not activity_exists:
        op.create_table(
            "activity",
            sa.Column("id", sa.UnicodeText, primary_key=True),
            sa.Column("timestamp", sa.DateTime),
            sa.Column("user_id", sa.UnicodeText),
            sa.Column("object_id", sa.UnicodeText),
            sa.Column("activity_type", sa.UnicodeText),
            sa.Column("data", sa.UnicodeText),
        )
        op.create_table(
            "activity_detail",
            sa.Column("id", sa.UnicodeText, primary_key=True),
            sa.Column("activity_id", sa.UnicodeText, sa.ForeignKey("activity.id")),
            sa.Column("object_id", sa.UnicodeText),
            sa.Column("object_type", sa.UnicodeText),
            sa.Column("activity_type", sa.UnicodeText),
            sa.Column("data", sa.UnicodeText),
        )
        op.create_index("idx_activity_user_id", "activity", ["user_id", "timestamp"])
        op.create_index(
            "idx_activity_object_id", "activity", ["object_id", "timestamp"]
        )
        op.create_index(
            "idx_activity_detail_activity_id", "activity_detail", ["activity_id"]
        )
    op.add_column('activity', sa.Column(
        'permission_labels', sa.ARRAY(sa.Text)))


def downgrade():
    op.drop_column('activity', 'permission_labels')
