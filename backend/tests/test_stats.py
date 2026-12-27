import json
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm
from sqlalchemy import Engine, event, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from app.api.main import create_app
from app.api.settings import ApiSettings
from app.db.settings import DatabaseSettings
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE
from tests.helpers import fake_jwks_server, get_closed_local_port, valid_claims


class _TestKey:
    def __init__(self, kid: str = "stats-key") -> None:
        self.kid = kid
        self.private_key = ec.generate_private_key(ec.SECP256R1())

    def public_jwk(self) -> dict[str, Any]:
        raw = json.loads(ECAlgorithm.to_jwk(self.private_key.public_key()))
        assert isinstance(raw, dict)
        return {**raw, "kid": self.kid, "alg": "ES256", "use": "sig", "key_ops": ["verify"]}

    def bearer_header(self, user_id: uuid.UUID, email: str = "stats@example.com") -> dict[str, str]:
        token = jwt.encode(
            valid_claims(sub=str(user_id), email=email),
            self.private_key,
            algorithm="ES256",
            headers={"kid": self.kid},
        )
        return {"Authorization": f"Bearer {token}"}


def _make_settings(auth_url: str, database_url: URL) -> ApiSettings:
    return ApiSettings(
        database=DatabaseSettings(url=database_url),
        auth_url=auth_url,
    )


@contextmanager
def _capture_sql(engine: Engine) -> Any:
    statements: list[str] = []

    def _listener(
        _conn: Any,
        _cursor: Any,
        statement: str,
        _parameters: Any,
        _context: Any,
        _executemany: Any,
    ) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _listener)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", _listener)


def _insert_recipe(
    engine: Engine,
    *,
    user_id: uuid.UUID,
    title: str,
    ingredients: list[str],
    dietary_tags: list[str],
    created_at: datetime | None = None,
    age_days: int | None = None,
    stars: int | None = None,
    rated_at: datetime | None = None,
    recipe_id: uuid.UUID | None = None,
) -> uuid.UUID:
    rid = uuid.uuid4() if recipe_id is None else recipe_id
    with engine.begin() as conn:
        if age_days is not None:
            conn.execute(
                text(
                    """
                    INSERT INTO app.recipes
                        (id, user_id, title, instructions, dietary_tags, servings, created_at)
                    VALUES
                        (:id, :uid, :title, 'Cook.', :tags, 2,
                         NOW() - make_interval(days => :age_days))
                    """
                ),
                {
                    "id": rid,
                    "uid": user_id,
                    "title": title,
                    "tags": dietary_tags,
                    "age_days": age_days,
                },
            )
        else:
            ts = datetime.now(UTC) if created_at is None else created_at
            conn.execute(
                text(
                    """
                    INSERT INTO app.recipes
                        (id, user_id, title, instructions, dietary_tags, servings, created_at)
                    VALUES (:id, :uid, :title, 'Cook.', :tags, 2, :ts)
                    """
                ),
                {"id": rid, "uid": user_id, "title": title, "tags": dietary_tags, "ts": ts},
            )
        for pos, name in enumerate(ingredients, start=1):
            conn.execute(
                text(
                    """
                    INSERT INTO app.recipe_ingredients (recipe_id, position, name, quantity)
                    VALUES (:rid, :pos, :name, '1')
                    """
                ),
                {"rid": rid, "pos": pos, "name": name},
            )
        if stars is not None:
            rt = datetime.now(UTC) if rated_at is None else rated_at
            conn.execute(
                text(
                    """
                    INSERT INTO app.ratings (recipe_id, stars, comment, updated_at)
                    VALUES (:rid, :stars, NULL, :rt)
                    """
                ),
                {"rid": rid, "stars": stars, "rt": rt},
            )
    return rid


def _insert_meal_plan(engine: Engine, *, user_id: uuid.UUID, title: str = "Plan") -> uuid.UUID:
    pid = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO app.meal_plans
                    (id, user_id, title, dietary_preferences, servings, created_at)
                VALUES (:id, :uid, :title, ARRAY[]::text[], 2, NOW())
                """
            ),
            {"id": pid, "uid": user_id, "title": title},
        )
    return pid


def test_ac_stat_01_new_user_gets_zeros_empty_lists_and_null(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-STAT-01, STAT-01: a new user receives zeros, empty lists, and null average_rating."""
    key = _TestKey()
    new_user = uuid.uuid4()

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client, _capture_sql(db_engine) as statements:
            resp = client.get("/api/stats", headers=key.bearer_header(new_user))

    assert resp.status_code == 200
    assert resp.json() == {
        "total_recipes": 0,
        "total_meal_plans": 0,
        "recipes_last_7_days": 0,
        "top_ingredients": [],
        "by_diet": [],
        "average_rating": None,
        "highest_rated": [],
    }
    assert len(statements) == 1


def test_ac_stat_02_two_users_totals_ingredients_diets_ratings_and_8_day_old_recipe(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-STAT-02, STAT-01: isolated per-user stats with ties, C collation, and 8-day-old recipe."""
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    t0 = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)

    # User A: 7 recipes (1 saved 8 days ago -> recipes_last_7_days = 6).
    # Ingredients include "Tomato" and "tomato" on the same recipe (counts once).
    # Tie on count=1 includes "a-b" vs "aa": in C collation '-' (0x2D) < 'a' (0x61).
    tie_low_id = uuid.UUID("00000000-0000-0000-0000-000000000001")
    tie_high_id = uuid.UUID("00000000-0000-0000-0000-000000000002")

    # 1. Old recipe (8 days ago), rated 5 (oldest of the 5-star ties)
    old_id = _insert_recipe(
        db_engine,
        user_id=user_a,
        title="Old Five",
        ingredients=["Tomato", "tomato", "onion"],
        dietary_tags=["vegan", "gluten_free"],
        age_days=8,
        stars=5,
        rated_at=t0 - timedelta(hours=5),
    )
    # 2. Recent, rated 5 (newer)
    r2_id = _insert_recipe(
        db_engine,
        user_id=user_a,
        title="Newer Five",
        ingredients=["tomato", "garlic"],
        dietary_tags=["vegan", "dairy_free"],
        age_days=1,
        stars=5,
        rated_at=t0 + timedelta(hours=1),
    )
    # 3. Recent, rated 5 (same rated_at as r4 -> lower UUID wins tie)
    _insert_recipe(
        db_engine,
        user_id=user_a,
        title="Tie Five Low",
        ingredients=["garlic", "basil"],
        dietary_tags=["vegan", "halal"],
        age_days=2,
        stars=5,
        rated_at=t0,
        recipe_id=tie_low_id,
    )
    # 4. Recent, rated 5 (same rated_at as r3 -> higher UUID comes after)
    _insert_recipe(
        db_engine,
        user_id=user_a,
        title="Tie Five High",
        ingredients=["a-b", "onion"],
        dietary_tags=["vegan", "kosher"],
        age_days=3,
        stars=5,
        rated_at=t0,
        recipe_id=tie_high_id,
    )
    # 5. Recent, rated 4 (most recent 4-star)
    r5_id = _insert_recipe(
        db_engine,
        user_id=user_a,
        title="Recent Four",
        ingredients=["aa", "zz"],
        dietary_tags=["vegetarian", "low_carb"],
        age_days=1,
        stars=4,
        rated_at=t0 + timedelta(hours=2),
    )
    # 6. Recent, rated 4 (older 4-star -> pushed out of top 5)
    _insert_recipe(
        db_engine,
        user_id=user_a,
        title="Older Four",
        ingredients=["carrot"],
        dietary_tags=["gluten_free"],
        age_days=1,
        stars=4,
        rated_at=t0 - timedelta(hours=1),
    )
    # 7. Recent, rated 3 (pushed out of top 5)
    _insert_recipe(
        db_engine,
        user_id=user_a,
        title="Three Star",
        ingredients=["celery"],
        dietary_tags=["nut_free"],
        age_days=1,
        stars=3,
        rated_at=t0 - timedelta(hours=2),
    )
    # User A: 2 meal plans
    _insert_meal_plan(db_engine, user_id=user_a, title="A1")
    _insert_meal_plan(db_engine, user_id=user_a, title="A2")

    # User B: 2 recipes, 1 meal plan, different ingredients/diets/ratings
    b_r1 = _insert_recipe(
        db_engine,
        user_id=user_b,
        title="User B Curry",
        ingredients=["Lentil", "lentil", "spinach"],
        dietary_tags=["pescatarian"],
        age_days=1,
        stars=2,
        rated_at=t0,
    )
    _insert_recipe(
        db_engine,
        user_id=user_b,
        title="User B Bread",
        ingredients=["flour"],
        dietary_tags=["pescatarian"],
        age_days=10,
        stars=None,
    )
    _insert_meal_plan(db_engine, user_id=user_b, title="B1")

    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            with _capture_sql(db_engine) as sql_a:
                resp_a = client.get("/api/stats", headers=key.bearer_header(user_a))
            with _capture_sql(db_engine) as sql_b:
                resp_b = client.get("/api/stats", headers=key.bearer_header(user_b))

    assert resp_a.status_code == 200
    assert resp_b.status_code == 200
    assert len(sql_a) == len(sql_b) == 1
    assert "NOW()" in sql_a[0].upper()
    assert 'COLLATE "C"' in sql_a[0].upper()

    stats_a = resp_a.json()
    assert stats_a["total_recipes"] == 7
    assert stats_a["total_meal_plans"] == 2
    assert stats_a["recipes_last_7_days"] == 6
    # Ingredient counts: garlic=2, onion=2, tomato=2 (Tomato+tomato deduped!),
    # then count=1 sorted by C collation: a-b, aa, basil, ...
    assert stats_a["top_ingredients"] == [
        {"name": "garlic", "count": 2},
        {"name": "onion", "count": 2},
        {"name": "tomato", "count": 2},
        {"name": "a-b", "count": 1},
        {"name": "aa", "count": 1},
    ]
    # All 8 used diets returned (not capped at 5), highest first then alphabetical.
    assert stats_a["by_diet"] == [
        {"name": "vegan", "count": 4},
        {"name": "gluten_free", "count": 2},
        {"name": "dairy_free", "count": 1},
        {"name": "halal", "count": 1},
        {"name": "kosher", "count": 1},
        {"name": "low_carb", "count": 1},
        {"name": "nut_free", "count": 1},
        {"name": "vegetarian", "count": 1},
    ]
    # Ratings: (5+5+5+5+4+4+3) / 7 = 31 / 7 = 4.4285... -> 4.4
    assert stats_a["average_rating"] == 4.4
    assert isinstance(stats_a["average_rating"], float)
    assert stats_a["highest_rated"] == [
        {"id": str(r2_id), "title": "Newer Five", "stars": 5},
        {"id": str(tie_low_id), "title": "Tie Five Low", "stars": 5},
        {"id": str(tie_high_id), "title": "Tie Five High", "stars": 5},
        {"id": str(old_id), "title": "Old Five", "stars": 5},
        {"id": str(r5_id), "title": "Recent Four", "stars": 4},
    ]

    stats_b = resp_b.json()
    assert stats_b == {
        "total_recipes": 2,
        "total_meal_plans": 1,
        "recipes_last_7_days": 1,
        "top_ingredients": [
            {"name": "flour", "count": 1},
            {"name": "lentil", "count": 1},
            {"name": "spinach", "count": 1},
        ],
        "by_diet": [{"name": "pescatarian", "count": 2}],
        "average_rating": 2.0,
        "highest_rated": [{"id": str(b_r1), "title": "User B Curry", "stars": 2}],
    }


def test_stats_average_rating_rounding_halves_4_25_and_4_35(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """STAT-01: PostgreSQL ROUND(numeric, 1) rounds halves away from zero (4.25->4.3, 4.35->4.4)."""
    user_425 = uuid.uuid4()
    user_435 = uuid.uuid4()
    user_unrated = uuid.uuid4()

    # Exact average 4.25: (4 + 4 + 4 + 5) / 4 = 17 / 4 = 4.25
    for idx, s in enumerate((4, 4, 4, 5)):
        _insert_recipe(
            db_engine,
            user_id=user_425,
            title=f"R425-{idx}",
            ingredients=["salt"],
            dietary_tags=[],
            stars=s,
        )

    # Exact average 4.35: (13 * 4 + 7 * 5) / 20 = 87 / 20 = 4.35
    for idx, s in enumerate([4] * 13 + [5] * 7):
        _insert_recipe(
            db_engine,
            user_id=user_435,
            title=f"R435-{idx}",
            ingredients=["salt"],
            dietary_tags=[],
            stars=s,
        )

    # User with a saved recipe but no ratings -> average_rating must be null.
    _insert_recipe(
        db_engine,
        user_id=user_unrated,
        title="Unrated",
        ingredients=["salt"],
        dietary_tags=[],
        stars=None,
    )

    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            r_425 = client.get("/api/stats", headers=key.bearer_header(user_425)).json()
            r_435 = client.get("/api/stats", headers=key.bearer_header(user_435)).json()
            r_none = client.get("/api/stats", headers=key.bearer_header(user_unrated)).json()

    assert r_425["average_rating"] == 4.3
    assert isinstance(r_425["average_rating"], float)
    assert r_435["average_rating"] == 4.4
    assert isinstance(r_435["average_rating"], float)
    assert r_none["average_rating"] is None


def test_stats_recipes_last_7_days_168_hour_boundary_with_fixed_time(
    db_engine: Engine,
    db_session: Session,
) -> None:
    """STAT-01: 168-hour boundary is inclusive (>= now - 168h) using a fixed reference time."""
    from app.domain.stats import get_stats

    user_id = uuid.uuid4()
    fixed_now = datetime(2026, 12, 27, 12, 0, 0, tzinfo=UTC)
    edge = fixed_now - timedelta(hours=168)

    # Just outside (168h + 1s ago) -> excluded.
    _insert_recipe(
        db_engine,
        user_id=user_id,
        title="Outside",
        ingredients=["salt"],
        dietary_tags=[],
        created_at=edge - timedelta(seconds=1),
    )
    s_outside = get_stats(db_session, user_id=user_id, reference_time=fixed_now)
    assert s_outside.total_recipes == 1
    assert s_outside.recipes_last_7_days == 0

    # Exactly at the edge (168h ago) -> included.
    _insert_recipe(
        db_engine,
        user_id=user_id,
        title="At Edge",
        ingredients=["salt"],
        dietary_tags=[],
        created_at=edge,
    )
    s_edge = get_stats(db_session, user_id=user_id, reference_time=fixed_now)
    assert s_edge.total_recipes == 2
    assert s_edge.recipes_last_7_days == 1

    # Just inside (168h - 1s ago) -> included.
    _insert_recipe(
        db_engine,
        user_id=user_id,
        title="Inside",
        ingredients=["salt"],
        dietary_tags=[],
        created_at=edge + timedelta(seconds=1),
    )
    s_inside = get_stats(db_session, user_id=user_id, reference_time=fixed_now)
    assert s_inside.total_recipes == 3
    assert s_inside.recipes_last_7_days == 2


def test_stats_requires_auth_and_returns_503_when_db_unavailable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GEN-03, GEN-04, GEN-08: /api/stats requires auth and returns 503 when DB is down."""
    port = get_closed_local_port()
    password = "stats-down-db-password"
    bad_url = URL.create(
        drivername="postgresql+psycopg",
        username="app",
        password=password,
        host="127.0.0.1",
        port=port,
        database="meal_planner_test",
    )
    key = _TestKey()
    headers = key.bearer_header(uuid.uuid4())

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, bad_url))
        with caplog.at_level("DEBUG"), TestClient(app) as client:
            unauth = client.get("/api/stats")
            assert unauth.status_code == 401
            assert unauth.json()["code"] == "not_authenticated"

            down = client.get("/api/stats", headers=headers)

    assert down.status_code == 503
    body = down.json()
    assert body["code"] == "service_unavailable"
    assert body["message"] == SERVICE_UNAVAILABLE_MESSAGE
    assert body["fields"] == []
    for leaked in (password, "SELECT", "Traceback"):
        assert leaked not in down.text
    assert password not in caplog.text
