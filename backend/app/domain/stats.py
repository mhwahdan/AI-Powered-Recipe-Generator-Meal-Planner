from datetime import datetime
from uuid import UUID

from sqlalchemy.orm import Session

from app.db.stats import get_user_stats
from app.domain.recipes import ensure_utc
from app.shared.schemas import NameCount, RatedRecipe, Stats


def get_stats(
    session: Session,
    *,
    user_id: UUID,
    reference_time: datetime | None = None,
) -> Stats:
    """Return usage and rating statistics for user_id calculated by PostgreSQL."""
    resolved_ref = ensure_utc(reference_time) if reference_time is not None else None
    data = get_user_stats(session, user_id=user_id, reference_time=resolved_ref)
    return Stats(
        total_recipes=data.total_recipes,
        total_meal_plans=data.total_meal_plans,
        recipes_last_7_days=data.recipes_last_7_days,
        top_ingredients=[
            NameCount(name=item.name, count=item.count) for item in data.top_ingredients
        ],
        by_diet=[NameCount(name=item.name, count=item.count) for item in data.by_diet],
        average_rating=data.average_rating,
        highest_rated=[
            RatedRecipe(id=item.id, title=item.title, stars=item.stars)
            for item in data.highest_rated
        ],
    )
