"""Add ratings table

Revision ID: 0004_ratings_table
Revises: 0003_meal_plans_tables
Create Date: 2026-12-27 00:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004_ratings_table"
down_revision: str | Sequence[str] | None = "0003_meal_plans_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ratings",
        sa.Column("recipe_id", sa.Uuid(), nullable=False),
        sa.Column("stars", sa.Integer(), nullable=False),
        sa.Column("comment", sa.String(length=1000), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("stars >= 1 AND stars <= 5", name=op.f("ck_ratings_stars_range")),
        sa.ForeignKeyConstraint(
            ["recipe_id"],
            ["app.recipes.id"],
            name=op.f("fk_ratings_recipe_id_recipes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("recipe_id", name=op.f("pk_ratings")),
        schema="app",
    )


def downgrade() -> None:
    op.drop_table("ratings", schema="app")
