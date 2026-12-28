"""Add photo of a similar dish to recipes

Revision ID: 0007_recipe_photo
Revises: 0006_calories_per_serving
Create Date: 2026-12-28 19:50:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0007_recipe_photo"
down_revision: str | Sequence[str] | None = "0006_calories_per_serving"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("recipes", sa.Column("photo", sa.JSON(), nullable=True), schema="app")


def downgrade() -> None:
    op.drop_column("recipes", "photo", schema="app")
