from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    desc,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import APP_SCHEMA, Base


class RecipeModel(Base):
    __tablename__ = "recipes"
    __table_args__ = (
        CheckConstraint("servings >= 1 AND servings <= 12", name="servings_range"),
        CheckConstraint(
            "total_minutes IS NULL OR (total_minutes >= 1 AND total_minutes <= 10080)",
            name="total_minutes_range",
        ),
        Index("ix_recipes_user_id_created_at_id", "user_id", desc("created_at"), "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    instructions: Mapped[str] = mapped_column(Text, nullable=False)
    dietary_tags: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    servings: Mapped[int] = mapped_column(Integer, nullable=False)
    total_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    ingredients: Mapped[list["RecipeIngredientModel"]] = relationship(
        back_populates="recipe",
        order_by="RecipeIngredientModel.position",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class RecipeIngredientModel(Base):
    __tablename__ = "recipe_ingredients"
    __table_args__ = (CheckConstraint("position >= 1", name="position_min"),)

    recipe_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(f"{APP_SCHEMA}.recipes.id", ondelete="CASCADE"),
        primary_key=True,
    )
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    quantity: Mapped[str | None] = mapped_column(String(60), nullable=True)

    recipe: Mapped[RecipeModel] = relationship(back_populates="ingredients")
