from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    case,
    desc,
    text,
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
        CheckConstraint(
            "calories_per_serving IS NULL OR "
            "(calories_per_serving >= 1 AND calories_per_serving <= 5000)",
            name="calories_per_serving_range",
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
    calories_per_serving: Mapped[int | None] = mapped_column(Integer, nullable=True)
    inspired_by: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON,
        nullable=False,
        server_default=text("'[]'::json"),
    )
    photo: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    ingredients: Mapped[list["RecipeIngredientModel"]] = relationship(
        back_populates="recipe",
        order_by="RecipeIngredientModel.position",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    rating: Mapped["RatingModel | None"] = relationship(
        back_populates="recipe",
        uselist=False,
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


class RatingModel(Base):
    __tablename__ = "ratings"
    __table_args__ = (CheckConstraint("stars >= 1 AND stars <= 5", name="stars_range"),)

    recipe_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(f"{APP_SCHEMA}.recipes.id", ondelete="CASCADE"),
        primary_key=True,
    )
    stars: Mapped[int] = mapped_column(Integer, nullable=False)
    comment: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    recipe: Mapped[RecipeModel] = relationship(back_populates="rating")


def _meal_plan_entry_order() -> tuple[Any, Any]:
    return (
        MealPlanEntryModel.day,
        case(
            {"breakfast": 0, "lunch": 1, "dinner": 2},
            value=MealPlanEntryModel.meal,
            else_=3,
        ),
    )


class MealPlanModel(Base):
    __tablename__ = "meal_plans"
    __table_args__ = (
        CheckConstraint("servings >= 1 AND servings <= 12", name="servings_range"),
        Index("ix_meal_plans_user_id_created_at_id", "user_id", desc("created_at"), "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    dietary_preferences: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    servings: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    entries: Mapped[list["MealPlanEntryModel"]] = relationship(
        back_populates="meal_plan",
        order_by=_meal_plan_entry_order,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class GenerationJobModel(Base):
    __tablename__ = "generation_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name="status_valid",
        ),
        Index(
            "uq_generation_jobs_active_user",
            "user_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    input: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    meal_plan_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(f"{APP_SCHEMA}.meal_plans.id", ondelete="SET NULL"),
        nullable=True,
    )
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MealPlanEntryModel(Base):
    __tablename__ = "meal_plan_entries"
    __table_args__ = (
        CheckConstraint("day >= 1 AND day <= 7", name="day_range"),
        CheckConstraint("meal IN ('breakfast', 'lunch', 'dinner')", name="meal_valid"),
        CheckConstraint(
            "calories_per_serving IS NULL OR "
            "(calories_per_serving >= 1 AND calories_per_serving <= 5000)",
            name="calories_per_serving_range",
        ),
        UniqueConstraint("meal_plan_id", "day", "meal"),
        Index("ix_meal_plan_entries_recipe_id", "recipe_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    meal_plan_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(f"{APP_SCHEMA}.meal_plans.id", ondelete="CASCADE"),
        nullable=False,
    )
    day: Mapped[int] = mapped_column(Integer, nullable=False)
    meal: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    calories_per_serving: Mapped[int | None] = mapped_column(Integer, nullable=True)
    recipe_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(f"{APP_SCHEMA}.recipes.id", ondelete="RESTRICT"),
        nullable=True,
    )

    meal_plan: Mapped[MealPlanModel] = relationship(back_populates="entries")
