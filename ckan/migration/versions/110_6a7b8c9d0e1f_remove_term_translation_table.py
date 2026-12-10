"""Remove term translation table

Revision ID: 6a7b8c9d0e1f
Revises: 9445ce34fc23
Create Date: 2026-12-01

"""

from alembic import op
import sqlalchemy as sa


revision = "6a7b8c9d0e1f"
down_revision = "9445ce34fc23"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_table("term_translation")


def downgrade():
    op.create_table(
        "term_translation",
        sa.Column("term", sa.UnicodeText(), nullable=False),
        sa.Column("term_translation", sa.UnicodeText(), nullable=False),
        sa.Column("lang_code", sa.UnicodeText(), nullable=False),
    )
    op.create_index("term_lang", "term_translation", ["term", "lang_code"])
    op.create_index("term", "term_translation", ["term"])
