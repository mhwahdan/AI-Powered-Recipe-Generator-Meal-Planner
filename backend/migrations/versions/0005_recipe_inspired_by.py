"""Add inspired_by column to recipes

Revision ID: 0005_recipe_inspired_by
Revises: 0004_ratings_table
Create Date: 2026-12-28 00:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005_recipe_inspired_by"
down_revision: str | Sequence[str] | None = "0004_ratings_table"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "recipes",
        sa.Column(
            "inspired_by",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'::json"),
        ),
        schema="app",
    )


def downgrade() -> None:
    op.drop_column("recipes", "inspired_by", schema="app")
