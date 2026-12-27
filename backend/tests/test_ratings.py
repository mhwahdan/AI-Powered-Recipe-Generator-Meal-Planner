import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm
from sqlalchemy import Engine, event, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError

from app.api.main import create_app
from app.api.settings import ApiSettings
from app.db.session import create_db_engine, create_session_factory
from app.db.settings import DatabaseSettings
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE
from app.shared.schemas import MealType
from tests.helpers import fake_jwks_server, get_closed_local_port, valid_claims


class _TestKey:
    def __init__(self, kid: str = "ratings-key") -> None:
        self.kid = kid
        self.private_key = ec.generate_private_key(ec.SECP256R1())

    def public_jwk(self) -> dict[str, Any]:
        raw = json.loads(ECAlgorithm.to_jwk(self.private_key.public_key()))
        assert isinstance(raw, dict)
        return {**raw, "kid": self.kid, "alg": "ES256", "use": "sig", "key_ops": ["verify"]}

    def bearer_header(self, user_id: uuid.UUID, email: str = "rater@example.com") -> dict[str, str]:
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


def _sample_recipe_payload(title: str = "Tomato Soup") -> dict[str, Any]:
    return {
        "title": title,
        "instructions": "Simmer.\nServe warm.",
        "ingredients": [
            {"name": "tomato", "quantity": "4"},
            {"name": "garlic", "quantity": "2 cloves"},
        ],
        "dietary_tags": ["vegan"],
        "servings": 2,
        "total_minutes": 25,
    }


def _assert_error(response: Any, *, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code
    body = response.json()
    assert isinstance(body, dict)
    assert set(body.keys()) == {"code", "message", "fields"}
    assert body["code"] == code
    assert isinstance(body["message"], str) and body["message"].strip() != ""
    assert isinstance(body["fields"], list)
    return body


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


def _insert_raw_plan_with_linked_recipe(
    engine: Engine,
    *,
    user_id: uuid.UUID,
    recipe_id: uuid.UUID,
) -> tuple[uuid.UUID, uuid.UUID]:
    plan_id = uuid.uuid4()
    entry_id = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO app.meal_plans
                    (id, user_id, title, dietary_preferences, servings, created_at)
                VALUES (:id, :uid, 'Weekly Plan', ARRAY['vegan']::text[], 2, NOW())
                """
            ),
            {"id": plan_id, "uid": user_id},
        )
        for day in range(1, 8):
            for meal in MealType:
                is_target = day == 1 and meal == MealType.DINNER
                conn.execute(
                    text(
                        """
                        INSERT INTO app.meal_plan_entries
                            (id, meal_plan_id, day, meal, title, description, recipe_id)
                        VALUES (:id, :pid, :day, :meal, 'Meal', 'Desc', :rid)
                        """
                    ),
                    {
                        "id": entry_id if is_target else uuid.uuid4(),
                        "pid": plan_id,
                        "day": day,
                        "meal": meal.value,
                        "rid": recipe_id if is_target else None,
                    },
                )
    return plan_id, entry_id


def _insert_raw_rated_recipe(
    engine: Engine,
    *,
    user_id: uuid.UUID,
    title: str,
    created_at: datetime,
    stars: int,
    comment: str | None = "Tasty",
) -> uuid.UUID:
    rid = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO app.recipes
                    (id, user_id, title, instructions, dietary_tags,
                     servings, total_minutes, created_at)
                VALUES (:id, :uid, :title, 'Cook.', ARRAY['vegan']::text[], 2, 20, :created_at)
                """
            ),
            {"id": rid, "uid": user_id, "title": title, "created_at": created_at},
        )
        conn.execute(
            text(
                """
                INSERT INTO app.recipe_ingredients (recipe_id, position, name, quantity)
                VALUES (:rid, 1, 'tomato', '2'), (:rid, 2, 'salt', '1 tsp')
                """
            ),
            {"rid": rid},
        )
        conn.execute(
            text(
                """
                INSERT INTO app.ratings (recipe_id, stars, comment, updated_at)
                VALUES (:rid, :stars, :comment, :updated_at)
                """
            ),
            {"rid": rid, "stars": stars, "comment": comment, "updated_at": created_at},
        )
    return rid


def test_ac_rate_01_rate_twice_replaces_and_appears_in_all_recipe_responses(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-RATE-01, RATE-01, RATE-03: upsert replaces rating and surfaces on all recipe reads."""
    key = _TestKey()
    user_id = uuid.uuid4()
    headers = key.bearer_header(user_id)

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            created = client.post(
                "/api/recipes",
                headers=headers,
                json=_sample_recipe_payload(),
            )
            assert created.status_code == 201
            recipe = created.json()
            assert recipe["rating"] is None
            recipe_id = recipe["id"]

            plan_id, entry_id = _insert_raw_plan_with_linked_recipe(
                db_engine, user_id=user_id, recipe_id=uuid.UUID(recipe_id)
            )

            with _capture_sql(db_engine) as upsert_sql:
                first = client.put(
                    f"/api/recipes/{recipe_id}/rating",
                    headers=headers,
                    json={"stars": 3, "comment": "  Nice dish  "},
                )
            assert first.status_code == 200
            r1 = first.json()
            assert r1["stars"] == 3
            assert r1["comment"] == "Nice dish"
            updated_at = datetime.fromisoformat(r1["updated_at"])
            assert updated_at.tzinfo is not None and updated_at.utcoffset() == timedelta(0)

            assert len(upsert_sql) == 1
            sql_upper = upsert_sql[0].upper()
            assert "INSERT INTO APP.RATINGS" in sql_upper
            assert "ON CONFLICT" in sql_upper
            assert "DO UPDATE" in sql_upper
            assert "USER_ID" in sql_upper
            assert "RECIPES.ID" in sql_upper

            second = client.put(
                f"/api/recipes/{recipe_id}/rating",
                headers=headers,
                json={"stars": 5, "comment": "Even better"},
            )
            assert second.status_code == 200
            r2 = second.json()
            assert r2["stars"] == 5
            assert r2["comment"] == "Even better"

            with db_engine.connect() as conn:
                count = conn.execute(
                    text("SELECT COUNT(*) FROM app.ratings WHERE recipe_id = :rid"),
                    {"rid": uuid.UUID(recipe_id)},
                ).scalar_one()
            assert count == 1

            # GET single recipe uses one statement with joinedload.
            with _capture_sql(db_engine) as get_sql:
                fetched = client.get(f"/api/recipes/{recipe_id}", headers=headers)
            assert fetched.status_code == 200
            assert fetched.json()["rating"] == r2
            assert len(get_sql) == 1
            assert "LEFT OUTER JOIN" in get_sql[0].upper()

            # GET recipes list includes rating.
            listed = client.get("/api/recipes", headers=headers)
            assert listed.status_code == 200
            assert listed.json()["items"][0]["rating"] == r2

            # Planned meal recipe endpoint returns the linked recipe with its rating.
            from_plan = client.post(
                f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
                headers=headers,
            )
            assert from_plan.status_code == 200
            assert from_plan.json()["id"] == recipe_id
            assert from_plan.json()["rating"] == r2

            # Replacing without comment clears the old comment.
            cleared = client.put(
                f"/api/recipes/{recipe_id}/rating",
                headers=headers,
                json={"stars": 4},
            )
            assert cleared.status_code == 200
            assert cleared.json()["stars"] == 4
            assert cleared.json()["comment"] is None

            # Blank, empty, and null comments all store as NULL.
            for empty_comment in ("", "   ", None):
                with_comment = client.put(
                    f"/api/recipes/{recipe_id}/rating",
                    headers=headers,
                    json={"stars": 2, "comment": "Temporary"},
                )
                assert with_comment.status_code == 200
                resp = client.put(
                    f"/api/recipes/{recipe_id}/rating",
                    headers=headers,
                    json={"stars": 4, "comment": empty_comment},
                )
                assert resp.status_code == 200
                assert resp.json()["comment"] is None
                with db_engine.connect() as conn:
                    stored = conn.execute(
                        text("SELECT comment FROM app.ratings WHERE recipe_id = :rid"),
                        {"rid": uuid.UUID(recipe_id)},
                    ).scalar_one()
                assert stored is None


@pytest.mark.parametrize(
    ("payload", "expected_field"),
    [
        ({"stars": 0}, "stars"),
        ({"stars": 6}, "stars"),
        ({"stars": -1}, "stars"),
        ({"stars": 4.5}, "stars"),
        ({"stars": "4"}, "stars"),
        ({"stars": True}, "stars"),
        ({"stars": False}, "stars"),
        ({"stars": None}, "stars"),
        ({}, "stars"),
        ({"stars": 4, "comment": "a" * 1001}, "comment"),
        ({"stars": 4, "comment": "bad\x00comment"}, "comment"),
        ({"stars": 4, "comment": 123}, "comment"),
    ],
)
def test_ac_rate_02_validation_errors_stars_and_comment(
    db_engine: Engine,
    test_database_url: URL,
    payload: dict[str, Any],
    expected_field: str,
) -> None:
    """AC-RATE-02, RATE-01, REC-14: invalid stars and comments return 422 naming the field."""
    key = _TestKey()
    user_id = uuid.uuid4()
    headers = key.bearer_header(user_id)

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            recipe_id = client.post(
                "/api/recipes",
                headers=headers,
                json=_sample_recipe_payload(),
            ).json()["id"]

            resp = client.put(f"/api/recipes/{recipe_id}/rating", headers=headers, json=payload)

    body = _assert_error(resp, status_code=422, code="validation_error")
    assert expected_field in {entry["field"] for entry in body["fields"]}


@pytest.mark.parametrize(
    "raw_json",
    [
        b'{"stars":4,"comment":"\\ud800"}',
        b'{"stars":4,"comment":"\\udfff"}',
    ],
)
def test_ac_rate_02_rejects_lone_surrogates_in_comment(
    db_engine: Engine,
    test_database_url: URL,
    raw_json: bytes,
) -> None:
    """AC-RATE-02, REC-14: lone surrogates in comment return 422 valid UTF-8 JSON."""
    key = _TestKey()
    user_id = uuid.uuid4()
    headers = {**key.bearer_header(user_id), "Content-Type": "application/json"}

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            recipe_id = client.post(
                "/api/recipes",
                headers=key.bearer_header(user_id),
                json=_sample_recipe_payload(),
            ).json()["id"]

            resp = client.put(
                f"/api/recipes/{recipe_id}/rating",
                headers=headers,
                content=raw_json,
            )

    parsed = json.loads(resp.content.decode("utf-8"))
    assert resp.status_code == 422
    assert parsed["code"] == "validation_error"
    assert "comment" in {entry["field"] for entry in parsed["fields"]}


def test_ac_rate_02_boundary_stars_comment_and_invalid_uuid(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-RATE-02, RATE-01, REC-14: 1/5 stars and 1000-char trimmed comment pass; bad UUID 422."""
    key = _TestKey()
    user_id = uuid.uuid4()
    headers = key.bearer_header(user_id)
    max_comment = "a" * 1000

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            recipe_id = client.post(
                "/api/recipes",
                headers=headers,
                json=_sample_recipe_payload(),
            ).json()["id"]

            r_min = client.put(
                f"/api/recipes/{recipe_id}/rating",
                headers=headers,
                json={"stars": 1, "comment": f"  {max_comment}  "},
            )
            assert r_min.status_code == 200
            assert r_min.json()["stars"] == 1
            assert r_min.json()["comment"] == max_comment

            r_max = client.put(
                f"/api/recipes/{recipe_id}/rating",
                headers=headers,
                json={"stars": 5, "comment": "Perfect"},
            )
            assert r_max.status_code == 200
            assert r_max.json()["stars"] == 5

            for resp in (
                client.put("/api/recipes/not-a-uuid/rating", headers=headers, json={"stars": 3}),
                client.delete("/api/recipes/not-a-uuid/rating", headers=headers),
            ):
                body = _assert_error(resp, status_code=422, code="validation_error")
                assert "recipe_id" in {entry["field"] for entry in body["fields"]}


def test_ac_rate_03_isolation_other_user_missing_and_unsaved_give_identical_404(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-RATE-03, GEN-02: other user's recipe, missing ID, and unsaved ID return identical 404."""
    key = _TestKey()
    owner_id = uuid.uuid4()
    other_id = uuid.uuid4()
    missing_id = uuid.uuid4()
    unsaved_id = uuid.uuid4()

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            owner_headers = key.bearer_header(owner_id)
            other_headers = key.bearer_header(other_id)

            recipe_id = client.post(
                "/api/recipes",
                headers=owner_headers,
                json=_sample_recipe_payload(),
            ).json()["id"]
            rated = client.put(
                f"/api/recipes/{recipe_id}/rating",
                headers=owner_headers,
                json={"stars": 5, "comment": "Owner favorite"},
            )
            assert rated.status_code == 200
            original_rating = rated.json()

            put_other = client.put(
                f"/api/recipes/{recipe_id}/rating",
                headers=other_headers,
                json={"stars": 1, "comment": "Attack"},
            )
            put_missing = client.put(
                f"/api/recipes/{missing_id}/rating",
                headers=other_headers,
                json={"stars": 1, "comment": "Attack"},
            )
            put_unsaved = client.put(
                f"/api/recipes/{unsaved_id}/rating",
                headers=owner_headers,
                json={"stars": 1, "comment": "Attack"},
            )
            _assert_error(put_other, status_code=404, code="not_found")
            assert put_other.json() == put_missing.json() == put_unsaved.json()

            del_other = client.delete(f"/api/recipes/{recipe_id}/rating", headers=other_headers)
            del_missing = client.delete(f"/api/recipes/{missing_id}/rating", headers=other_headers)
            del_unsaved = client.delete(f"/api/recipes/{unsaved_id}/rating", headers=owner_headers)
            _assert_error(del_other, status_code=404, code="not_found")
            assert del_other.json() == del_missing.json() == del_unsaved.json()

            owner_after = client.get(f"/api/recipes/{recipe_id}", headers=owner_headers)
            assert owner_after.status_code == 200
            assert owner_after.json()["rating"] == original_rating


def test_ac_rate_04_delete_rating_idempotent_single_statement_and_recipe_delete_cascades(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-RATE-04, RATE-02, RATE-04: delete is 1 statement, 204 even if absent, cascades."""
    key = _TestKey()
    user_id = uuid.uuid4()
    headers = key.bearer_header(user_id)

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            recipe_id = client.post(
                "/api/recipes",
                headers=headers,
                json=_sample_recipe_payload(),
            ).json()["id"]

            # Deleting when no rating exists still returns 204 in 1 statement.
            with _capture_sql(db_engine) as unrated_del_sql:
                unrated_del = client.delete(f"/api/recipes/{recipe_id}/rating", headers=headers)
            assert unrated_del.status_code == 204 and unrated_del.content == b""
            assert len(unrated_del_sql) == 1

            # Rate, then remove twice -> both return 204 in 1 statement.
            assert (
                client.put(
                    f"/api/recipes/{recipe_id}/rating",
                    headers=headers,
                    json={"stars": 4, "comment": "Good"},
                ).status_code
                == 200
            )

            for _ in range(2):
                with _capture_sql(db_engine) as del_sql:
                    resp = client.delete(f"/api/recipes/{recipe_id}/rating", headers=headers)
                assert resp.status_code == 204 and resp.content == b""
                assert len(del_sql) == 1

            assert client.get(f"/api/recipes/{recipe_id}", headers=headers).json()["rating"] is None

            # Rate again, then delete the recipe -> rating row cascades away.
            assert (
                client.put(
                    f"/api/recipes/{recipe_id}/rating",
                    headers=headers,
                    json={"stars": 5, "comment": "Keep?"},
                ).status_code
                == 200
            )
            assert client.delete(f"/api/recipes/{recipe_id}", headers=headers).status_code == 204

    with db_engine.connect() as conn:
        remaining = conn.execute(
            text("SELECT COUNT(*) FROM app.ratings WHERE recipe_id = :rid"),
            {"rid": uuid.UUID(recipe_id)},
        ).scalar_one()
    assert remaining == 0


def test_concurrent_rate_recipe_two_real_connections_never_500(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-RATE-01, RATE-01: two concurrent ratings leave one complete rating and never 500."""
    key = _TestKey()
    user_id = uuid.uuid4()
    headers = key.bearer_header(user_id)
    dedicated_engine = create_db_engine(database_url=test_database_url)

    try:
        with fake_jwks_server([key.public_jwk()]) as jwks:
            app = create_app(
                settings=_make_settings(jwks.url, test_database_url),
                db_engine=dedicated_engine,
            )
            with TestClient(app) as client:
                recipe_id = client.post(
                    "/api/recipes",
                    headers=headers,
                    json=_sample_recipe_payload(),
                ).json()["id"]

            barrier = threading.Barrier(2)
            payloads = [
                {"stars": 2, "comment": "first"},
                {"stars": 5, "comment": "second"},
            ]

            def _rate(payload: dict[str, Any]) -> int:
                with TestClient(app) as thread_client:
                    barrier.wait(timeout=5.0)
                    return thread_client.put(
                        f"/api/recipes/{recipe_id}/rating",
                        headers=headers,
                        json=payload,
                    ).status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                statuses = list(pool.map(_rate, payloads))

        assert statuses == [200, 200]
        with db_engine.connect() as conn:
            rows = conn.execute(
                text("SELECT stars, comment FROM app.ratings WHERE recipe_id = :rid"),
                {"rid": uuid.UUID(recipe_id)},
            ).all()
        assert len(rows) == 1
        assert (rows[0][0], rows[0][1]) in {(2, "first"), (5, "second")}
    finally:
        dedicated_engine.dispose()


def test_rate_recipe_concurrent_recipe_delete_fk_race_returns_404(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """RATE-01: deleting the recipe mid-upsert triggers FK error mapped to 404, never 500."""
    key = _TestKey()
    user_id = uuid.uuid4()
    headers = key.bearer_header(user_id)
    delete_engine = create_db_engine(database_url=test_database_url)
    rate_engine = create_db_engine(database_url=test_database_url)
    monitor_engine = create_db_engine(database_url=test_database_url)

    try:
        with fake_jwks_server([key.public_jwk()]) as jwks:
            app = create_app(
                settings=_make_settings(jwks.url, test_database_url),
                db_engine=rate_engine,
            )
            with TestClient(app) as client:
                recipe_id = uuid.UUID(
                    client.post(
                        "/api/recipes",
                        headers=headers,
                        json=_sample_recipe_payload(),
                    ).json()["id"]
                )

            with delete_engine.connect() as del_conn:
                del_tx = del_conn.begin()
                del_conn.execute(
                    text("DELETE FROM app.recipes WHERE id = :rid"),
                    {"rid": recipe_id},
                )
                del_pid = del_conn.execute(text("SELECT pg_backend_pid()")).scalar_one()

                def _send_rate() -> tuple[int, dict[str, Any]]:
                    with TestClient(app, raise_server_exceptions=False) as thread_client:
                        resp = thread_client.put(
                            f"/api/recipes/{recipe_id}/rating",
                            headers=headers,
                            json={"stars": 4, "comment": "Racing delete"},
                        )
                        return resp.status_code, resp.json()

                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(_send_rate)

                    deadline = time.monotonic() + 5.0
                    blocked = False
                    while time.monotonic() < deadline:
                        with monitor_engine.connect() as mon_conn:
                            waiting = mon_conn.execute(
                                text(
                                    """
                                    SELECT 1
                                    FROM pg_stat_activity
                                    WHERE wait_event_type = 'Lock'
                                      AND :del_pid = ANY(pg_blocking_pids(pid))
                                    """
                                ),
                                {"del_pid": del_pid},
                            ).first()
                        if waiting is not None:
                            blocked = True
                            break
                        time.sleep(0.02)

                    assert blocked is True
                    del_tx.commit()
                    status_code, body = future.result(timeout=5.0)

        assert status_code == 404
        assert body["code"] == "not_found"
        with db_engine.connect() as conn:
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM app.ratings WHERE recipe_id = :rid"),
                    {"rid": recipe_id},
                ).scalar_one()
                == 0
            )
    finally:
        monitor_engine.dispose()
        rate_engine.dispose()
        delete_engine.dispose()


@pytest.mark.parametrize("constraint_name", ["fk_some_other_constraint", None])
def test_rate_recipe_other_integrity_error_is_not_swallowed(
    db_engine: Engine,
    constraint_name: str | None,
) -> None:
    """RATE-01: only fk_ratings_recipe_id_recipes maps to RecipeNotFoundError."""
    from app.domain.recipes import rate_recipe as domain_rate_recipe
    from app.shared.schemas import RatingInput

    class _FakeDiag:
        def __init__(self, name: str | None) -> None:
            self.constraint_name = name

    class _FakeOrig(Exception):
        def __init__(self, name: str | None) -> None:
            super().__init__("integrity failure")
            self.diag = _FakeDiag(name)

    fake_exc = IntegrityError("INSERT ...", {}, _FakeOrig(constraint_name))
    session = create_session_factory(db_engine)()
    try:
        with (
            patch("app.domain.recipes.upsert_rating", side_effect=fake_exc),
            pytest.raises(IntegrityError),
        ):
            domain_rate_recipe(
                session,
                user_id=uuid.uuid4(),
                recipe_id=uuid.uuid4(),
                payload=RatingInput(stars=4, comment="x"),
            )
    finally:
        session.close()


def test_list_recipes_with_ratings_uses_fixed_query_count(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """RATE-03: listing 1 or 20 rated recipes executes the exact same fixed query count (<= 2)."""
    user_one = uuid.uuid4()
    user_twenty = uuid.uuid4()
    base_time = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)

    _insert_raw_rated_recipe(
        db_engine,
        user_id=user_one,
        title="Solo Rated",
        created_at=base_time,
        stars=5,
        comment="Best",
    )
    for idx in range(20):
        _insert_raw_rated_recipe(
            db_engine,
            user_id=user_twenty,
            title=f"Rated {idx}",
            created_at=base_time + timedelta(seconds=idx),
            stars=(idx % 5) + 1,
            comment=f"Note {idx}",
        )

    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            with _capture_sql(db_engine) as q1:
                r1 = client.get("/api/recipes", headers=key.bearer_header(user_one))
            with _capture_sql(db_engine) as q20:
                r20 = client.get("/api/recipes", headers=key.bearer_header(user_twenty))

    assert r1.status_code == 200 and r1.json()["items"][0]["rating"]["stars"] == 5
    assert r20.status_code == 200 and len(r20.json()["items"]) == 20
    assert all(item["rating"] is not None for item in r20.json()["items"])
    assert len(q1) == len(q20)
    assert len(q1) <= 2


def test_get_and_list_recipe_concurrent_delete_after_read_preserves_rating_never_500(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """RATE-03: deleting a rated recipe after the SELECT never yields 500 or drops its rating."""
    key = _TestKey()
    user_id = uuid.uuid4()
    base_time = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
    r1 = _insert_raw_rated_recipe(
        db_engine,
        user_id=user_id,
        title="First Rated",
        created_at=base_time,
        stars=4,
        comment="Solid",
    )
    _insert_raw_rated_recipe(
        db_engine,
        user_id=user_id,
        title="Second Rated",
        created_at=base_time + timedelta(minutes=1),
        stars=5,
        comment="Great",
    )

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)

        fired_get = False

        def _delete_after_get(
            _conn: Any,
            _cursor: Any,
            statement: str,
            _parameters: Any,
            _context: Any,
            _executemany: Any,
        ) -> None:
            nonlocal fired_get
            stmt_lower = statement.lower()
            if (
                fired_get
                or not stmt_lower.lstrip().startswith("select")
                or "app.recipes" not in stmt_lower
            ):
                return
            fired_get = True
            other_engine = create_db_engine(database_url=test_database_url)
            try:
                with other_engine.begin() as conn:
                    conn.execute(text("DELETE FROM app.recipes WHERE id = :id"), {"id": r1})
            finally:
                other_engine.dispose()

        event.listen(db_engine, "after_cursor_execute", _delete_after_get)
        try:
            with TestClient(app, raise_server_exceptions=False) as client:
                get_resp = client.get(f"/api/recipes/{r1}", headers=key.bearer_header(user_id))
        finally:
            event.remove(db_engine, "after_cursor_execute", _delete_after_get)

        assert fired_get is True
        assert get_resp.status_code in (200, 404)
        if get_resp.status_code == 200:
            body = get_resp.json()
            assert body["rating"]["stars"] == 4
            assert body["rating"]["comment"] == "Solid"
            assert len(body["ingredients"]) == 2

        r3 = _insert_raw_rated_recipe(
            db_engine,
            user_id=user_id,
            title="Third Rated",
            created_at=base_time + timedelta(minutes=2),
            stars=3,
            comment="Okay",
        )
        fired_list = False

        def _delete_after_list(
            _conn: Any,
            _cursor: Any,
            statement: str,
            _parameters: Any,
            _context: Any,
            _executemany: Any,
        ) -> None:
            nonlocal fired_list
            stmt_lower = statement.lower()
            if (
                fired_list
                or not stmt_lower.lstrip().startswith("select")
                or "app.recipes" not in stmt_lower
                or "count(" in stmt_lower
            ):
                return
            fired_list = True
            other_engine = create_db_engine(database_url=test_database_url)
            try:
                with other_engine.begin() as conn:
                    conn.execute(text("DELETE FROM app.recipes WHERE id = :id"), {"id": r3})
            finally:
                other_engine.dispose()

        event.listen(db_engine, "after_cursor_execute", _delete_after_list)
        try:
            with TestClient(app, raise_server_exceptions=False) as client:
                list_resp = client.get("/api/recipes", headers=key.bearer_header(user_id))
        finally:
            event.remove(db_engine, "after_cursor_execute", _delete_after_list)

        assert fired_list is True
        assert list_resp.status_code == 200
        for item in list_resp.json()["items"]:
            assert item["rating"] is not None
            assert len(item["ingredients"]) == 2


def test_rating_endpoints_auth_and_db_unavailable(caplog: pytest.LogCaptureFixture) -> None:
    """GEN-03, GEN-04, GEN-08: rating endpoints require auth and return 503 when DB is down."""
    port = get_closed_local_port()
    password = "rating-down-db-password"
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
    recipe_id = uuid.uuid4()

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, bad_url))
        with caplog.at_level("DEBUG"), TestClient(app) as client:
            for resp in (
                client.put(f"/api/recipes/{recipe_id}/rating", json={"stars": 4}),
                client.delete(f"/api/recipes/{recipe_id}/rating"),
            ):
                _assert_error(resp, status_code=401, code="not_authenticated")

            responses = [
                client.put(
                    f"/api/recipes/{recipe_id}/rating",
                    headers=headers,
                    json={"stars": 4, "comment": "Nice"},
                ),
                client.delete(f"/api/recipes/{recipe_id}/rating", headers=headers),
            ]

    for resp in responses:
        body = _assert_error(resp, status_code=503, code="service_unavailable")
        assert body["message"] == SERVICE_UNAVAILABLE_MESSAGE
        assert body["fields"] == []
        for leaked in (password, "INSERT", "DELETE", "Traceback"):
            assert leaked not in resp.text
    assert password not in caplog.text
