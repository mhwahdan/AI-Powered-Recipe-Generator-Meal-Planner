"""Add meal_plans, generation_jobs, and meal_plan_entries tables

Revision ID: 0003_meal_plans_tables
Revises: 0002_recipes_tables
Create Date: 2026-12-27 00:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0003_meal_plans_tables"
down_revision: str | Sequence[str] | None = "0002_recipes_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "meal_plans",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("dietary_preferences", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("servings", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "servings >= 1 AND servings <= 12",
            name=op.f("ck_meal_plans_servings_range"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_meal_plans")),
        schema="app",
    )
    op.create_index(
        "ix_meal_plans_user_id_created_at_id",
        "meal_plans",
        ["user_id", sa.literal_column("created_at DESC"), "id"],
        unique=False,
        schema="app",
    )
    op.create_table(
        "generation_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("input", sa.JSON(), nullable=False),
        sa.Column("meal_plan_id", sa.Uuid(), nullable=True),
        sa.Column("error", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name=op.f("ck_generation_jobs_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["meal_plan_id"],
            ["app.meal_plans.id"],
            name=op.f("fk_generation_jobs_meal_plan_id_meal_plans"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_generation_jobs")),
        schema="app",
    )
    op.create_index(
        "uq_generation_jobs_active_user",
        "generation_jobs",
        ["user_id"],
        unique=True,
        schema="app",
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    op.create_table(
        "meal_plan_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("meal_plan_id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Integer(), nullable=False),
        sa.Column("meal", sa.String(length=20), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("recipe_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "day >= 1 AND day <= 7",
            name=op.f("ck_meal_plan_entries_day_range"),
        ),
        sa.CheckConstraint(
            "meal IN ('breakfast', 'lunch', 'dinner')",
            name=op.f("ck_meal_plan_entries_meal_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["meal_plan_id"],
            ["app.meal_plans.id"],
            name=op.f("fk_meal_plan_entries_meal_plan_id_meal_plans"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["recipe_id"],
            ["app.recipes.id"],
            name=op.f("fk_meal_plan_entries_recipe_id_recipes"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_meal_plan_entries")),
        sa.UniqueConstraint(
            "meal_plan_id",
            "day",
            "meal",
            name=op.f("uq_meal_plan_entries_meal_plan_id_day_meal"),
        ),
        schema="app",
    )
    op.create_index(
        "ix_meal_plan_entries_recipe_id",
        "meal_plan_entries",
        ["recipe_id"],
        unique=False,
        schema="app",
    )


def downgrade() -> None:
    op.drop_index("ix_meal_plan_entries_recipe_id", table_name="meal_plan_entries", schema="app")
    op.drop_table("meal_plan_entries", schema="app")
    op.drop_index("uq_generation_jobs_active_user", table_name="generation_jobs", schema="app")
    op.drop_table("generation_jobs", schema="app")
    op.drop_index("ix_meal_plans_user_id_created_at_id", table_name="meal_plans", schema="app")
    op.drop_table("meal_plans", schema="app")
