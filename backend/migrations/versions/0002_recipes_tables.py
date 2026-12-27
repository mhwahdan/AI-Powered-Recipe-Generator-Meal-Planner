"""Add recipes and recipe_ingredients tables

Revision ID: 0002_recipes_tables
Revises: 0001_initial_empty
Create Date: 2026-12-27 00:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0002_recipes_tables"
down_revision: str | Sequence[str] | None = "0001_initial_empty"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "recipes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("dietary_tags", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("servings", sa.Integer(), nullable=False),
        sa.Column("total_minutes", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "servings >= 1 AND servings <= 12",
            name=op.f("ck_recipes_servings_range"),
        ),
        sa.CheckConstraint(
            "total_minutes IS NULL OR (total_minutes >= 1 AND total_minutes <= 10080)",
            name=op.f("ck_recipes_total_minutes_range"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recipes")),
        schema="app",
    )
    op.create_index(
        "ix_recipes_user_id_created_at_id",
        "recipes",
        ["user_id", sa.literal_column("created_at DESC"), "id"],
        unique=False,
        schema="app",
    )
    op.create_table(
        "recipe_ingredients",
        sa.Column("recipe_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("quantity", sa.String(length=60), nullable=True),
        sa.CheckConstraint("position >= 1", name=op.f("ck_recipe_ingredients_position_min")),
        sa.ForeignKeyConstraint(
            ["recipe_id"],
            ["app.recipes.id"],
            name=op.f("fk_recipe_ingredients_recipe_id_recipes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("recipe_id", "position", name=op.f("pk_recipe_ingredients")),
        schema="app",
    )


def downgrade() -> None:
    op.drop_table("recipe_ingredients", schema="app")
    op.drop_index("ix_recipes_user_id_created_at_id", table_name="recipes", schema="app")
    op.drop_table("recipes", schema="app")
