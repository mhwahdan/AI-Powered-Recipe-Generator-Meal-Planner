from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Integer, String, bindparam, delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.db.models import RatingModel, RecipeModel


@dataclass(frozen=True)
class RatingRow:
    recipe_id: UUID
    stars: int
    comment: str | None
    updated_at: datetime


def upsert_rating(
    session: Session,
    *,
    user_id: UUID,
    recipe_id: UUID,
    stars: int,
    comment: str | None,
    updated_at: datetime,
) -> RatingRow | None:
    """Add or replace a rating in one statement, checking recipe ownership in the SELECT."""
    ins = pg_insert(RatingModel).from_select(
        ["recipe_id", "stars", "comment", "updated_at"],
        select(
            RecipeModel.id,
            bindparam("stars", stars, type_=Integer),
            bindparam("comment", comment, type_=String(1000)),
            bindparam("updated_at", updated_at, type_=DateTime(timezone=True)),
        ).where(RecipeModel.id == recipe_id, RecipeModel.user_id == user_id),
    )
    stmt = ins.on_conflict_do_update(
        index_elements=[RatingModel.recipe_id],
        set_={
            "stars": ins.excluded.stars,
            "comment": ins.excluded.comment,
            "updated_at": ins.excluded.updated_at,
        },
    ).returning(
        RatingModel.recipe_id,
        RatingModel.stars,
        RatingModel.comment,
        RatingModel.updated_at,
    )
    row = session.execute(stmt).one_or_none()
    if row is None:
        return None
    return RatingRow(
        recipe_id=row.recipe_id,
        stars=row.stars,
        comment=row.comment,
        updated_at=row.updated_at,
    )


def delete_rating(
    session: Session,
    *,
    user_id: UUID,
    recipe_id: UUID,
) -> bool:
    """Remove a rating in one statement; returns False only if the recipe is not owned."""
    owned = (
        select(RecipeModel.id)
        .where(RecipeModel.id == recipe_id, RecipeModel.user_id == user_id)
        .cte("owned")
    )
    removed = (
        delete(RatingModel)
        .where(RatingModel.recipe_id.in_(select(owned.c.id)))
        .returning(RatingModel.recipe_id)
        .cte("removed")
    )
    stmt = select(owned.c.id).outerjoin(removed, removed.c.recipe_id == owned.c.id)
    return session.execute(stmt).scalar_one_or_none() is not None
