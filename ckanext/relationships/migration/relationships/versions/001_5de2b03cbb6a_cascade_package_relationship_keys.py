"""Cascade package_relationship foreign keys

Revision ID: 5de2b03cbb6a
Revises:
Create Date: 2026-12-09 19:40:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "5de2b03cbb6a"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("package_relationship"):
        op.create_table(
            "package_relationship",
            sa.Column("id", sa.UnicodeText, primary_key=True),
            sa.Column(
                "subject_package_id",
                sa.UnicodeText,
                sa.ForeignKey("package.id", ondelete="CASCADE"),
            ),
            sa.Column(
                "object_package_id",
                sa.UnicodeText,
                sa.ForeignKey("package.id", ondelete="CASCADE"),
            ),
            sa.Column("type", sa.UnicodeText),
            sa.Column("comment", sa.UnicodeText),
            sa.Column("state", sa.UnicodeText),
        )
        return

    op.drop_constraint(
        "package_relationship_subject_package_id_fkey",
        "package_relationship",
        type_="foreignkey",
    )
    op.drop_constraint(
        "package_relationship_object_package_id_fkey",
        "package_relationship",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "package_relationship_subject_package_id_fkey",
        "package_relationship",
        "package",
        ["subject_package_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "package_relationship_object_package_id_fkey",
        "package_relationship",
        "package",
        ["object_package_id"],
        ["id"],
        ondelete="CASCADE",
    )


def downgrade():
    op.drop_constraint(
        "package_relationship_subject_package_id_fkey",
        "package_relationship",
        type_="foreignkey",
    )
    op.drop_constraint(
        "package_relationship_object_package_id_fkey",
        "package_relationship",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "package_relationship_subject_package_id_fkey",
        "package_relationship",
        "package",
        ["subject_package_id"],
        ["id"],
    )
    op.create_foreign_key(
        "package_relationship_object_package_id_fkey",
        "package_relationship",
        "package",
        ["object_package_id"],
        ["id"],
    )
