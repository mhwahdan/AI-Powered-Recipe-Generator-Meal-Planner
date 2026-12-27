from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import DateTime, bindparam, text
from sqlalchemy.orm import Session


@dataclass(frozen=True)
class StatsNameCount:
    name: str
    count: int


@dataclass(frozen=True)
class StatsRatedRecipe:
    id: UUID
    title: str
    stars: int


@dataclass(frozen=True)
class UserStatsData:
    total_recipes: int
    total_meal_plans: int
    recipes_last_7_days: int
    top_ingredients: list[StatsNameCount]
    by_diet: list[StatsNameCount]
    average_rating: float | None
    highest_rated: list[StatsRatedRecipe]


# Single statement with CTEs so every figure sees one PostgreSQL snapshot and filters by user_id.
# - recipes_last_7_days: exact 168-hour edge is inclusive (>= now - 168 hours), using DB NOW()
#   unless a fixed reference_time is passed in.
# - average_rating: PostgreSQL ROUND(numeric, 1) rounds halves away from zero (half-up for the
#   positive 1..5 star range: 4.25 -> 4.3, 4.35 -> 4.4).
# - COLLATE "C" keeps alphabetical tie-breaks independent of the database locale.
# - ORDER BY is repeated inside json_agg(...) so PostgreSQL preserves array ordering.
_STATS_SQL = text(
    """
    WITH ref AS (
        SELECT COALESCE(:reference_time, NOW()) AS now_ts
    ),
    recipe_totals AS (
        SELECT
            COUNT(*)::int AS total_recipes,
            COUNT(*) FILTER (
                WHERE r.created_at >= ref.now_ts - INTERVAL '168 hours'
            )::int AS recipes_last_7_days
        FROM app.recipes AS r
        CROSS JOIN ref
        WHERE r.user_id = :user_id
    ),
    plan_totals AS (
        SELECT COUNT(*)::int AS total_meal_plans
        FROM app.meal_plans AS mp
        WHERE mp.user_id = :user_id
    ),
    rating_avg AS (
        SELECT ROUND(AVG(rt.stars)::numeric, 1) AS average_rating
        FROM app.ratings AS rt
        JOIN app.recipes AS r ON r.id = rt.recipe_id
        WHERE r.user_id = :user_id
    ),
    top_ing AS (
        SELECT
            lower(ri.name) AS name,
            COUNT(DISTINCT ri.recipe_id)::int AS count
        FROM app.recipe_ingredients AS ri
        JOIN app.recipes AS r ON r.id = ri.recipe_id
        WHERE r.user_id = :user_id
        GROUP BY lower(ri.name)
        ORDER BY count DESC, lower(ri.name) COLLATE "C" ASC
        LIMIT 5
    ),
    diets AS (
        SELECT
            tag AS name,
            COUNT(DISTINCT r.id)::int AS count
        FROM app.recipes AS r
        CROSS JOIN LATERAL unnest(r.dietary_tags) AS tag
        WHERE r.user_id = :user_id
        GROUP BY tag
        ORDER BY count DESC, tag COLLATE "C" ASC
    ),
    top_rated AS (
        SELECT
            r.id,
            r.title,
            rt.stars,
            rt.updated_at
        FROM app.ratings AS rt
        JOIN app.recipes AS r ON r.id = rt.recipe_id
        WHERE r.user_id = :user_id
        ORDER BY rt.stars DESC, rt.updated_at DESC, r.id ASC
        LIMIT 5
    )
    SELECT
        (SELECT total_recipes FROM recipe_totals) AS total_recipes,
        (SELECT total_meal_plans FROM plan_totals) AS total_meal_plans,
        (SELECT recipes_last_7_days FROM recipe_totals) AS recipes_last_7_days,
        COALESCE(
            (
                SELECT json_agg(
                    json_build_object('name', name, 'count', count)
                    ORDER BY count DESC, name COLLATE "C" ASC
                )
                FROM top_ing
            ),
            '[]'::json
        ) AS top_ingredients,
        COALESCE(
            (
                SELECT json_agg(
                    json_build_object('name', name, 'count', count)
                    ORDER BY count DESC, name COLLATE "C" ASC
                )
                FROM diets
            ),
            '[]'::json
        ) AS by_diet,
        (SELECT average_rating FROM rating_avg) AS average_rating,
        COALESCE(
            (
                SELECT json_agg(
                    json_build_object('id', id, 'title', title, 'stars', stars)
                    ORDER BY stars DESC, updated_at DESC, id ASC
                )
                FROM top_rated
            ),
            '[]'::json
        ) AS highest_rated
    """
).bindparams(bindparam("reference_time", type_=DateTime(timezone=True)))


def get_user_stats(
    session: Session,
    *,
    user_id: UUID,
    reference_time: datetime | None = None,
) -> UserStatsData:
    """Compute all dashboard stats for user_id in a single snapshot SQL statement."""
    row = session.execute(
        _STATS_SQL,
        {"user_id": user_id, "reference_time": reference_time},
    ).one()

    raw_avg = row.average_rating
    average_rating: float | None
    if raw_avg is None:
        average_rating = None
    elif isinstance(raw_avg, Decimal):
        average_rating = float(raw_avg)
    else:
        average_rating = float(raw_avg)

    return UserStatsData(
        total_recipes=int(row.total_recipes),
        total_meal_plans=int(row.total_meal_plans),
        recipes_last_7_days=int(row.recipes_last_7_days),
        top_ingredients=[
            StatsNameCount(name=str(item["name"]), count=int(item["count"]))
            for item in row.top_ingredients
        ],
        by_diet=[
            StatsNameCount(name=str(item["name"]), count=int(item["count"])) for item in row.by_diet
        ],
        average_rating=average_rating,
        highest_rated=[
            StatsRatedRecipe(
                id=UUID(str(item["id"])),
                title=str(item["title"]),
                stars=int(item["stars"]),
            )
            for item in row.highest_rated
        ],
    )
