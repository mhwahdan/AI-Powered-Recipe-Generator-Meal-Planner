"""Add estimated calories per serving to recipes and planned meals

Revision ID: 0006_calories_per_serving
Revises: 0005_recipe_inspired_by
Create Date: 2026-12-28 19:40:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0006_calories_per_serving"
down_revision: str | Sequence[str] | None = "0005_recipe_inspired_by"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("recipes", "meal_plan_entries")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(
            table,
            sa.Column("calories_per_serving", sa.Integer(), nullable=True),
            schema="app",
        )
        op.create_check_constraint(
            op.f(f"ck_{table}_calories_per_serving_range"),
            table,
            "calories_per_serving IS NULL OR "
            "(calories_per_serving >= 1 AND calories_per_serving <= 5000)",
            schema="app",
        )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_constraint(
            op.f(f"ck_{table}_calories_per_serving_range"), table, type_="check", schema="app"
        )
        op.drop_column(table, "calories_per_serving", schema="app")
