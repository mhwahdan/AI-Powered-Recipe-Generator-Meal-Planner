import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm
from psycopg import errors, sql
from sqlalchemy import Engine, event, text
from sqlalchemy.engine import URL

from app.api.main import create_app
from app.api.settings import ApiSettings
from app.db.base import APP_SCHEMA
from app.db.session import create_db_engine
from app.db.settings import DatabaseSettings
from app.setup.main import run_setup
from app.setup.settings import SetupSettings
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE
from tests.helpers import fake_jwks_server, get_closed_local_port, valid_claims


class _TestKey:
    def __init__(self, kid: str = "rec-storage-key") -> None:
        self.kid = kid
        self.private_key = ec.generate_private_key(ec.SECP256R1())

    def public_jwk(self) -> dict[str, Any]:
        raw = json.loads(ECAlgorithm.to_jwk(self.private_key.public_key()))
        assert isinstance(raw, dict)
        return {**raw, "kid": self.kid, "alg": "ES256", "use": "sig", "key_ops": ["verify"]}

    def bearer_header(self, user_id: uuid.UUID, email: str = "chef@example.com") -> dict[str, str]:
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


def _sample_recipe_payload(
    *,
    title: str = "Tomato Pasta",
    instructions: str = "Boil pasta.\nAdd sauce.",
    ingredients: list[dict[str, Any]] | None = None,
    dietary_tags: list[str] | None = None,
    servings: int = 2,
    total_minutes: int | None = 25,
) -> dict[str, Any]:
    return {
        "title": title,
        "instructions": instructions,
        "ingredients": ingredients
        if ingredients is not None
        else [
            {"name": "zucchini", "quantity": "1 medium"},
            {"name": "apple", "quantity": None},
            {"name": "mango", "quantity": ""},
        ],
        "dietary_tags": dietary_tags if dietary_tags is not None else ["vegan", "gluten_free"],
        "servings": servings,
        "total_minutes": total_minutes,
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


def test_save_and_get_recipe_round_trips_fields_and_ingredient_order(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-REC-07, REC-11, REC-13, REC-14, REC-15: save and read match, preserving order."""
    key = _TestKey()
    user_id = uuid.uuid4()
    payload = _sample_recipe_payload(
        title="  Rainbow Salad  ",
        instructions="  Chop veggies.\nToss gently.  ",
        ingredients=[
            {"name": "  zucchini  ", "quantity": "  1 sliced  "},
            {"name": "apple", "quantity": None},
            {"name": "mango", "quantity": ""},
            {"name": "pear", "quantity": "   "},
        ],
        dietary_tags=["vegan", "gluten_free", "vegan", "dairy_free", "gluten_free"],
        servings=4,
        total_minutes=None,
    )

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        headers = key.bearer_header(user_id)
        with TestClient(app) as client:
            created = client.post("/api/recipes", headers=headers, json=payload)
            assert created.status_code == 201
            saved = created.json()

            recipe_id = uuid.UUID(saved["id"])
            assert saved["title"] == "Rainbow Salad"
            assert saved["instructions"] == "Chop veggies.\nToss gently."
            assert saved["ingredients"] == [
                {"name": "zucchini", "quantity": "1 sliced"},
                {"name": "apple", "quantity": None},
                {"name": "mango", "quantity": ""},
                {"name": "pear", "quantity": ""},
            ]
            assert saved["dietary_tags"] == ["vegan", "gluten_free", "dairy_free"]
            assert saved["servings"] == 4
            assert saved["total_minutes"] is None
            assert saved["rating"] is None

            created_at = datetime.fromisoformat(saved["created_at"])
            assert created_at.tzinfo is not None
            assert created_at.utcoffset() == timedelta(0)

            fetched = client.get(f"/api/recipes/{recipe_id}", headers=headers)
            assert fetched.status_code == 200
            assert fetched.json() == saved

            duplicate = client.post("/api/recipes", headers=headers, json=payload)
            assert duplicate.status_code == 201
            assert duplicate.json()["id"] != saved["id"]


def test_save_recipe_ignores_unknown_fields_and_keeps_special_text_verbatim(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-REC-07, REC-11, GEN-02: unknown fields never set owner/id/rating; text stays raw."""
    key = _TestKey()
    owner_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    fake_id = str(uuid.uuid4())
    xss = "<script>alert(1)</script>"
    sqli = "'; drop table app.recipes; --"

    payload = _sample_recipe_payload(
        title=f"{xss} {sqli}",
        instructions=f"Step 1: {xss}\nStep 2: {sqli}",
        ingredients=[
            {"name": xss, "quantity": sqli},
        ],
        total_minutes=15,
    )
    payload.update(
        {
            "user_id": str(other_user_id),
            "id": fake_id,
            "created_at": "2000-01-01T00:00:00Z",
            "rating": {"stars": 5, "comment": "spoofed", "updated_at": "2000-01-01T00:00:00Z"},
            "extra_unknown": "ignored",
        }
    )

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            created = client.post(
                "/api/recipes",
                headers=key.bearer_header(owner_id),
                json=payload,
            )
            assert created.status_code == 201
            saved = created.json()

            assert saved["id"] != fake_id
            assert saved["created_at"][:4] != "2000"
            assert saved["rating"] is None
            assert saved["title"] == f"{xss} {sqli}"
            assert saved["instructions"] == f"Step 1: {xss}\nStep 2: {sqli}"
            assert saved["ingredients"] == [{"name": xss, "quantity": sqli}]

            # Confirm ownership belongs to the token's user, not payload user_id.
            owner_get = client.get(
                f"/api/recipes/{saved['id']}",
                headers=key.bearer_header(owner_id),
            )
            assert owner_get.status_code == 200
            other_get = client.get(
                f"/api/recipes/{saved['id']}",
                headers=key.bearer_header(other_user_id),
            )
            assert other_get.status_code == 404


def test_save_recipe_rolls_back_in_one_transaction_on_ingredient_error(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-REC-07, REC-11: recipe and ingredients are written in one atomic transaction."""
    key = _TestKey()
    user_id = uuid.uuid4()

    with db_engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE OR REPLACE FUNCTION app.fail_ingredient_probe()
                RETURNS trigger AS $$
                BEGIN
                    RAISE EXCEPTION 'forced ingredient failure';
                END;
                $$ LANGUAGE plpgsql;
                CREATE TRIGGER trg_fail_ingredient_probe
                BEFORE INSERT ON app.recipe_ingredients
                FOR EACH ROW EXECUTE FUNCTION app.fail_ingredient_probe();
                """
            )
        )

    try:
        with fake_jwks_server([key.public_jwk()]) as jwks:
            app = create_app(
                settings=_make_settings(jwks.url, test_database_url),
                db_engine=db_engine,
            )
            with TestClient(app, raise_server_exceptions=False) as client:
                response = client.post(
                    "/api/recipes",
                    headers=key.bearer_header(user_id),
                    json=_sample_recipe_payload(),
                )
        assert response.status_code == 500

        with db_engine.connect() as connection:
            recipe_count = connection.execute(text("SELECT COUNT(*) FROM app.recipes")).scalar_one()
            ing_count = connection.execute(
                text("SELECT COUNT(*) FROM app.recipe_ingredients")
            ).scalar_one()
        assert recipe_count == 0
        assert ing_count == 0
    finally:
        with db_engine.begin() as connection:
            connection.execute(
                text("DROP TRIGGER IF EXISTS trg_fail_ingredient_probe ON app.recipe_ingredients")
            )
            connection.execute(text("DROP FUNCTION IF EXISTS app.fail_ingredient_probe()"))


def _insert_raw_recipe(
    engine: Engine,
    *,
    recipe_id: uuid.UUID | None = None,
    user_id: uuid.UUID,
    title: str,
    created_at: datetime,
    ingredient_count: int = 3,
) -> uuid.UUID:
    rid = uuid.uuid4() if recipe_id is None else recipe_id
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO app.recipes
                    (id, user_id, title, instructions, dietary_tags,
                     servings, total_minutes, created_at)
                VALUES
                    (:id, :user_id, :title, 'Cook.', ARRAY['vegan']::text[], 2, 20, :created_at)
                """
            ),
            {"id": rid, "user_id": user_id, "title": title, "created_at": created_at},
        )
        for pos in range(1, ingredient_count + 1):
            connection.execute(
                text(
                    """
                    INSERT INTO app.recipe_ingredients (recipe_id, position, name, quantity)
                    VALUES (:recipe_id, :pos, :name, :qty)
                    """
                ),
                {"recipe_id": rid, "pos": pos, "name": f"ing-{pos}", "qty": f"{pos} cup"},
            )
    return rid


def test_list_recipes_pagination_newest_first_and_past_end(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-REC-08, REC-12, GEN-05: 25 recipes -> page 2 has 5 oldest, page 3 empty, total 25."""
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    base_time = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)

    created_ids: list[uuid.UUID] = []
    for idx in range(25):
        rid = _insert_raw_recipe(
            db_engine,
            user_id=user_a,
            title=f"Recipe {idx:02d}",
            created_at=base_time + timedelta(minutes=idx),
        )
        created_ids.append(rid)

    # User B's recipes must not leak into user A's items or total.
    _insert_raw_recipe(
        db_engine,
        user_id=user_b,
        title="Other User Recipe",
        created_at=base_time + timedelta(hours=1),
    )

    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        headers = key.bearer_header(user_a)
        with TestClient(app) as client:
            page1 = client.get("/api/recipes", headers=headers)
            assert page1.status_code == 200
            p1_body = page1.json()
            assert p1_body["page"] == 1
            assert p1_body["page_size"] == 20
            assert p1_body["total"] == 25
            assert [item["id"] for item in p1_body["items"]] == [
                str(rid) for rid in reversed(created_ids[5:])
            ]

            page2 = client.get("/api/recipes?page=2&page_size=20", headers=headers)
            assert page2.status_code == 200
            p2_body = page2.json()
            assert p2_body["page"] == 2
            assert p2_body["page_size"] == 20
            assert p2_body["total"] == 25
            assert [item["id"] for item in p2_body["items"]] == [
                str(rid) for rid in reversed(created_ids[:5])
            ]

            page3 = client.get("/api/recipes?page=3&page_size=20", headers=headers)
            assert page3.status_code == 200
            p3_body = page3.json()
            assert p3_body == {"items": [], "page": 3, "page_size": 20, "total": 25}


def test_list_recipes_stable_order_for_equal_created_at(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-REC-08, REC-12: recipes with identical created_at paginate stably by id."""
    user_id = uuid.uuid4()
    same_time = datetime(2026, 6, 1, 8, 30, tzinfo=UTC)
    ids = [
        _insert_raw_recipe(
            db_engine,
            user_id=user_id,
            title=f"Tie {i}",
            created_at=same_time,
        )
        for i in range(6)
    ]
    expected_order = [str(rid) for rid in sorted(ids)]

    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        headers = key.bearer_header(user_id)
        with TestClient(app) as client:
            seen: list[str] = []
            for page in (1, 2, 3):
                resp = client.get(f"/api/recipes?page={page}&page_size=2", headers=headers)
                assert resp.status_code == 200
                body = resp.json()
                assert body["total"] == 6
                seen.extend(item["id"] for item in body["items"])

    assert seen == expected_order


def test_list_recipes_uses_fixed_query_count(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-REC-08, REC-12: query count is identical for 1 recipe and for 20 recipes."""
    user_one = uuid.uuid4()
    user_twenty = uuid.uuid4()
    base_time = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)

    _insert_raw_recipe(
        db_engine,
        user_id=user_one,
        title="Solo",
        created_at=base_time,
        ingredient_count=3,
    )
    for idx in range(20):
        _insert_raw_recipe(
            db_engine,
            user_id=user_twenty,
            title=f"Many {idx}",
            created_at=base_time + timedelta(seconds=idx),
            ingredient_count=3,
        )

    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            with _capture_sql(db_engine) as queries_for_1:
                r1 = client.get("/api/recipes", headers=key.bearer_header(user_one))
            with _capture_sql(db_engine) as queries_for_20:
                r20 = client.get("/api/recipes", headers=key.bearer_header(user_twenty))

    assert r1.status_code == 200 and len(r1.json()["items"]) == 1
    assert r20.status_code == 200 and len(r20.json()["items"]) == 20
    assert len(queries_for_1) == len(queries_for_20)
    assert len(queries_for_1) <= 2


def test_list_recipes_handles_max_page_and_validates_query_params(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-REC-08, REC-12, GEN-05: max page succeeds; invalid page/page_size return 422."""
    user_id = uuid.uuid4()
    _insert_raw_recipe(
        db_engine,
        user_id=user_id,
        title="Only One",
        created_at=datetime.now(UTC),
    )

    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        headers = key.bearer_header(user_id)
        with TestClient(app) as client:
            far = client.get("/api/recipes?page=10000&page_size=100", headers=headers)
            assert far.status_code == 200
            assert far.json() == {"items": [], "page": 10000, "page_size": 100, "total": 1}

            bad_cases = [
                ("page=0", "page"),
                ("page=-1", "page"),
                ("page=10001", "page"),
                ("page=abc", "page"),
                ("page_size=0", "page_size"),
                ("page_size=101", "page_size"),
                ("page_size=abc", "page_size"),
            ]
            for query, expected_field in bad_cases:
                resp = client.get(f"/api/recipes?{query}", headers=headers)
                body = _assert_error(resp, status_code=422, code="validation_error")
                assert expected_field in {entry["field"] for entry in body["fields"]}


def test_other_users_recipe_gives_identical_404_and_is_hidden_from_list(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-REC-09, REC-13, GEN-02: another user's recipe returns the exact same 404 as missing."""
    key = _TestKey()
    owner_id = uuid.uuid4()
    other_id = uuid.uuid4()
    missing_id = uuid.uuid4()

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            created = client.post(
                "/api/recipes",
                headers=key.bearer_header(owner_id),
                json=_sample_recipe_payload(),
            )
            assert created.status_code == 201
            recipe_id = created.json()["id"]

            other_headers = key.bearer_header(other_id)
            get_other = client.get(f"/api/recipes/{recipe_id}", headers=other_headers)
            get_missing = client.get(f"/api/recipes/{missing_id}", headers=other_headers)
            _assert_error(get_other, status_code=404, code="not_found")
            assert get_other.status_code == get_missing.status_code
            assert get_other.json() == get_missing.json()

            del_other = client.delete(f"/api/recipes/{recipe_id}", headers=other_headers)
            del_missing = client.delete(f"/api/recipes/{missing_id}", headers=other_headers)
            _assert_error(del_other, status_code=404, code="not_found")
            assert del_other.status_code == del_missing.status_code
            assert del_other.json() == del_missing.json()

            other_list = client.get("/api/recipes", headers=other_headers)
            assert other_list.status_code == 200
            assert other_list.json() == {"items": [], "page": 1, "page_size": 20, "total": 0}

            owner_get = client.get(
                f"/api/recipes/{recipe_id}",
                headers=key.bearer_header(owner_id),
            )
            assert owner_get.status_code == 200


def test_get_and_delete_reject_invalid_recipe_uuid(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """REC-13, GEN-04: malformed UUID path parameters return 422 validation_error."""
    key = _TestKey()
    headers = key.bearer_header(uuid.uuid4())
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            for resp in (
                client.get("/api/recipes/not-a-uuid", headers=headers),
                client.delete("/api/recipes/not-a-uuid", headers=headers),
            ):
                body = _assert_error(resp, status_code=422, code="validation_error")
                assert "recipe_id" in {entry["field"] for entry in body["fields"]}


def test_delete_recipe_cascades_ingredients_in_single_statement(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-REC-10, REC-13: delete uses one statement filtering both IDs and cascades rows."""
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
            recipe_id = created.json()["id"]

            with _capture_sql(db_engine) as statements:
                deleted = client.delete(f"/api/recipes/{recipe_id}", headers=headers)

            assert deleted.status_code == 204
            assert deleted.content == b""
            delete_stmts = [s for s in statements if s.lstrip().upper().startswith("DELETE")]
            assert len(delete_stmts) == 1
            assert "user_id" in delete_stmts[0]
            assert "recipes.id" in delete_stmts[0]

            after = client.get(f"/api/recipes/{recipe_id}", headers=headers)
            _assert_error(after, status_code=404, code="not_found")

    with db_engine.connect() as connection:
        r_count = connection.execute(
            text("SELECT COUNT(*) FROM app.recipes WHERE id = :id"),
            {"id": uuid.UUID(recipe_id)},
        ).scalar_one()
        i_count = connection.execute(
            text("SELECT COUNT(*) FROM app.recipe_ingredients WHERE recipe_id = :id"),
            {"id": uuid.UUID(recipe_id)},
        ).scalar_one()
    assert r_count == 0
    assert i_count == 0


def test_concurrent_deletes_return_one_204_and_one_404(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-REC-10, REC-13: two simultaneous deletes give one 204 and one 404, never 500."""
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
            recipe_id = created.json()["id"]

            barrier = threading.Barrier(2)

            def _do_delete() -> int:
                with TestClient(app) as thread_client:
                    barrier.wait(timeout=5.0)
                    return thread_client.delete(
                        f"/api/recipes/{recipe_id}", headers=headers
                    ).status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                statuses = sorted(pool.map(lambda _: _do_delete(), range(2)))

    assert statuses == [204, 404]


@pytest.mark.parametrize(
    ("overrides", "expected_field"),
    [
        ({"title": "   "}, "title"),
        ({"title": "a" * 201}, "title"),
        ({"title": "bad\x00title"}, "title"),
        ({"instructions": "   "}, "instructions"),
        ({"instructions": "a" * 10001}, "instructions"),
        ({"instructions": "bad\x00step"}, "instructions"),
        ({"ingredients": []}, "ingredients"),
        (
            {"ingredients": [{"name": f"i{n}", "quantity": None} for n in range(51)]},
            "ingredients",
        ),
        ({"ingredients": [{"name": "   ", "quantity": "1"}]}, "ingredients.0.name"),
        ({"ingredients": [{"name": "a" * 101, "quantity": "1"}]}, "ingredients.0.name"),
        ({"ingredients": [{"name": "salt\x00", "quantity": "1"}]}, "ingredients.0.name"),
        ({"ingredients": [{"name": "salt", "quantity": "a" * 61}]}, "ingredients.0.quantity"),
        ({"ingredients": [{"name": "salt", "quantity": "1\x00g"}]}, "ingredients.0.quantity"),
        ({"dietary_tags": ["not_a_diet"]}, "dietary_tags.0"),
        ({"servings": 0}, "servings"),
        ({"servings": 13}, "servings"),
        ({"servings": True}, "servings"),
        ({"total_minutes": 0}, "total_minutes"),
        ({"total_minutes": 10081}, "total_minutes"),
        ({"total_minutes": True}, "total_minutes"),
    ],
)
def test_save_recipe_validation_errors(
    db_engine: Engine,
    test_database_url: URL,
    overrides: dict[str, Any],
    expected_field: str,
) -> None:
    """AC-REC-11, REC-14: invalid fields, blank text, and null chars return 422."""
    key = _TestKey()
    payload = _sample_recipe_payload()
    payload.update(overrides)

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            resp = client.post(
                "/api/recipes",
                headers=key.bearer_header(uuid.uuid4()),
                json=payload,
            )

    body = _assert_error(resp, status_code=422, code="validation_error")
    assert expected_field in {entry["field"] for entry in body["fields"]}


def test_save_recipe_trims_before_length_check(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-REC-11, REC-14: surrounding spaces are trimmed before checking max lengths."""
    key = _TestKey()
    payload = _sample_recipe_payload(
        title="  " + ("a" * 200) + "  ",
        ingredients=[{"name": "  " + ("b" * 100) + "  ", "quantity": "  " + ("c" * 60) + "  "}],
    )

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            ok = client.post(
                "/api/recipes",
                headers=key.bearer_header(uuid.uuid4()),
                json=payload,
            )

    assert ok.status_code == 201
    saved = ok.json()
    assert saved["title"] == "a" * 200
    assert saved["ingredients"] == [{"name": "b" * 100, "quantity": "c" * 60}]


@pytest.mark.parametrize(
    ("raw_json", "expected_field"),
    [
        (
            b'{"title":"\\ud800","instructions":"Cook.","ingredients":[{"name":"salt","quantity":null}],"dietary_tags":[],"servings":2,"total_minutes":10}',
            "title",
        ),
        (
            b'{"title":"Soup","instructions":"\\udfff","ingredients":[{"name":"salt","quantity":null}],"dietary_tags":[],"servings":2,"total_minutes":10}',
            "instructions",
        ),
        (
            b'{"title":"Soup","instructions":"Cook.","ingredients":[{"name":"\\ud800","quantity":null}],"dietary_tags":[],"servings":2,"total_minutes":10}',
            "ingredients.0.name",
        ),
        (
            b'{"title":"Soup","instructions":"Cook.","ingredients":[{"name":"salt","quantity":"\\udfff"}],"dietary_tags":[],"servings":2,"total_minutes":10}',
            "ingredients.0.quantity",
        ),
    ],
)
def test_save_recipe_rejects_lone_surrogates(
    db_engine: Engine,
    test_database_url: URL,
    raw_json: bytes,
    expected_field: str,
) -> None:
    """AC-REC-11, REC-14: lone surrogates return 422 valid UTF-8 JSON, never 500."""
    key = _TestKey()
    headers = {**key.bearer_header(uuid.uuid4()), "Content-Type": "application/json"}
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            resp = client.post("/api/recipes", headers=headers, content=raw_json)

    parsed = json.loads(resp.content.decode("utf-8"))
    assert resp.status_code == 422
    assert parsed["code"] == "validation_error"
    assert expected_field in {entry["field"] for entry in parsed["fields"]}


def test_app_db_user_has_least_privilege_and_can_use_recipe_endpoints(
    test_database_url: URL,
    tmp_path: Path,
) -> None:
    """SET-02, AC-REC-07..10: app DB user owns recipe tables, isolates auth, and runs API CRUD."""
    maintenance_url = test_database_url.set(database="postgres")
    db_name = f"meal_planner_rec_perm_{uuid.uuid4().hex[:8]}_test"
    app_password = f"app-perm-{uuid.uuid4().hex[:8]}"
    auth_password = f"auth-perm-{uuid.uuid4().hex[:8]}"
    key_file = tmp_path / "signing.env"

    admin_dsn = maintenance_url.set(drivername="postgresql").render_as_string(hide_password=False)
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))

    try:
        target_url = maintenance_url.set(database=db_name)
        run_setup(
            SetupSettings(
                host=target_url.host or "127.0.0.1",
                port=target_url.port or 5432,
                database=db_name,
                admin_user=target_url.username or "postgres",
                admin_password=target_url.password or "",
                app_db_password=app_password,
                auth_db_password=auth_password,
                auth_key_file=key_file,
            )
        )

        target_admin_dsn = target_url.set(drivername="postgresql").render_as_string(
            hide_password=False
        )
        with psycopg.connect(target_admin_dsn, autocommit=True) as conn:
            owners: dict[str, str] = dict(
                conn.execute(
                    """
                    SELECT c.relname, r.rolname
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    JOIN pg_roles r ON r.oid = c.relowner
                    WHERE n.nspname = %s AND c.relname IN ('recipes', 'recipe_ingredients')
                    """,
                    (APP_SCHEMA,),
                ).fetchall()
            )
            assert owners == {"recipes": "app", "recipe_ingredients": "app"}

            flags = conn.execute(
                """
                SELECT rolsuper, rolcreatedb, rolcreaterole
                FROM pg_roles WHERE rolname = 'app'
                """
            ).fetchone()
            assert flags == (False, False, False)

        with psycopg.connect(
            host=target_url.host or "127.0.0.1",
            port=target_url.port or 5432,
            dbname=db_name,
            user="auth_service",
            password=auth_password,
            autocommit=True,
        ) as auth_conn:
            for tbl in ("app.recipes", "app.recipe_ingredients"):
                with pytest.raises(errors.InsufficientPrivilege):
                    auth_conn.execute(f"SELECT * FROM {tbl}")

        app_url = target_url.set(username="app", password=app_password)
        app_engine = create_db_engine(database_url=app_url)
        try:
            key = _TestKey()
            headers = key.bearer_header(uuid.uuid4())
            with fake_jwks_server([key.public_jwk()]) as jwks:
                app = create_app(settings=_make_settings(jwks.url, app_url), db_engine=app_engine)
                with TestClient(app) as client:
                    saved = client.post(
                        "/api/recipes", headers=headers, json=_sample_recipe_payload()
                    )
                    assert saved.status_code == 201
                    recipe_id = saved.json()["id"]

                    listed = client.get("/api/recipes", headers=headers)
                    assert listed.status_code == 200
                    assert listed.json()["total"] == 1

                    fetched = client.get(f"/api/recipes/{recipe_id}", headers=headers)
                    assert fetched.status_code == 200

                    deleted = client.delete(f"/api/recipes/{recipe_id}", headers=headers)
                    assert deleted.status_code == 204
        finally:
            app_engine.dispose()
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db_name))
            )
            for role in ("app", "auth_service"):
                conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


def test_recipe_endpoints_return_503_when_database_is_unavailable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GEN-04, GEN-08: recipe DB endpoints return 503 service_unavailable when DB is down."""
    port = get_closed_local_port()
    password = "recipe-down-db-password"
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
            responses = [
                client.get("/api/recipes", headers=headers),
                client.post("/api/recipes", headers=headers, json=_sample_recipe_payload()),
                client.get(f"/api/recipes/{recipe_id}", headers=headers),
                client.delete(f"/api/recipes/{recipe_id}", headers=headers),
            ]

    for resp in responses:
        body = _assert_error(resp, status_code=503, code="service_unavailable")
        assert body["message"] == SERVICE_UNAVAILABLE_MESSAGE
        assert body["fields"] == []
        for leaked in (password, "SELECT", "DELETE", "Traceback"):
            assert leaked not in resp.text
    assert password not in caplog.text


def test_get_recipe_concurrent_delete_after_read_never_500(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """REC-13: deleting a recipe after the first SELECT never yields 500."""
    key = _TestKey()
    user_id = uuid.uuid4()
    recipe_id = _insert_raw_recipe(
        db_engine,
        user_id=user_id,
        title="Race Recipe",
        created_at=datetime.now(UTC),
        ingredient_count=3,
    )
    fired = False

    def _delete_after_first_select(
        _conn: Any,
        _cursor: Any,
        statement: str,
        _parameters: Any,
        _context: Any,
        _executemany: Any,
    ) -> None:
        nonlocal fired
        stmt_lower = statement.lower()
        if fired or not stmt_lower.lstrip().startswith("select") or "app.recipes" not in stmt_lower:
            return
        fired = True
        other_engine = create_db_engine(database_url=test_database_url)
        try:
            with other_engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM app.recipes WHERE id = :id"),
                    {"id": recipe_id},
                )
        finally:
            other_engine.dispose()

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        event.listen(db_engine, "after_cursor_execute", _delete_after_first_select)
        try:
            with TestClient(app, raise_server_exceptions=False) as client:
                resp = client.get(
                    f"/api/recipes/{recipe_id}",
                    headers=key.bearer_header(user_id),
                )
        finally:
            event.remove(db_engine, "after_cursor_execute", _delete_after_first_select)

    assert fired is True
    assert resp.status_code in (200, 404)
    if resp.status_code == 200:
        body = resp.json()
        assert body["id"] == str(recipe_id)
        assert body["ingredients"] == [
            {"name": "ing-1", "quantity": "1 cup"},
            {"name": "ing-2", "quantity": "2 cup"},
            {"name": "ing-3", "quantity": "3 cup"},
        ]


def test_list_recipes_concurrent_delete_after_read_never_500(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """REC-12: deleting a recipe after the page SELECT never yields 500."""
    key = _TestKey()
    user_id = uuid.uuid4()
    base_time = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
    r1 = _insert_raw_recipe(
        db_engine,
        user_id=user_id,
        title="First",
        created_at=base_time,
        ingredient_count=3,
    )
    _insert_raw_recipe(
        db_engine,
        user_id=user_id,
        title="Second",
        created_at=base_time + timedelta(minutes=1),
        ingredient_count=3,
    )
    fired = False

    def _delete_after_page_select(
        _conn: Any,
        _cursor: Any,
        statement: str,
        _parameters: Any,
        _context: Any,
        _executemany: Any,
    ) -> None:
        nonlocal fired
        stmt_lower = statement.lower()
        if (
            fired
            or not stmt_lower.lstrip().startswith("select")
            or "app.recipes" not in stmt_lower
            or "count(" in stmt_lower
        ):
            return
        fired = True
        other_engine = create_db_engine(database_url=test_database_url)
        try:
            with other_engine.begin() as conn:
                conn.execute(text("DELETE FROM app.recipes WHERE id = :id"), {"id": r1})
        finally:
            other_engine.dispose()

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        event.listen(db_engine, "after_cursor_execute", _delete_after_page_select)
        try:
            with TestClient(app, raise_server_exceptions=False) as client:
                resp = client.get("/api/recipes", headers=key.bearer_header(user_id))
        finally:
            event.remove(db_engine, "after_cursor_execute", _delete_after_page_select)

    assert fired is True
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert 1 <= len(items) <= 2
    for item in items:
        assert item["ingredients"] == [
            {"name": "ing-1", "quantity": "1 cup"},
            {"name": "ing-2", "quantity": "2 cup"},
            {"name": "ing-3", "quantity": "3 cup"},
        ]


def test_list_recipes_page_size_counts_recipes_not_joined_ingredient_rows(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """REC-12, GEN-05: LIMIT/OFFSET count recipes even when each recipe has 5 ingredients."""
    user_id = uuid.uuid4()
    base_time = datetime(2026, 8, 1, 9, 0, tzinfo=UTC)
    created_ids = [
        _insert_raw_recipe(
            db_engine,
            user_id=user_id,
            title=f"Multi-Ing {idx}",
            created_at=base_time + timedelta(minutes=idx),
            ingredient_count=5,
        )
        for idx in range(5)
    ]
    expected_ids = [str(rid) for rid in reversed(created_ids)]
    expected_ingredients = [{"name": f"ing-{i}", "quantity": f"{i} cup"} for i in range(1, 6)]

    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        headers = key.bearer_header(user_id)
        seen_ids: list[str] = []
        with TestClient(app) as client:
            for page, expected_len in ((1, 2), (2, 2), (3, 1)):
                resp = client.get(f"/api/recipes?page={page}&page_size=2", headers=headers)
                assert resp.status_code == 200
                body = resp.json()
                assert body["total"] == 5
                assert body["page"] == page
                assert body["page_size"] == 2
                assert len(body["items"]) == expected_len
                for item in body["items"]:
                    seen_ids.append(item["id"])
                    assert item["ingredients"] == expected_ingredients

    assert seen_ids == expected_ids


def test_save_and_read_recipe_round_trips_inspired_by_and_defaults_empty(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """MCP-10: saving with inspired_by round-trips on GET/list; omitting it defaults to []."""
    key = _TestKey()
    user_id = uuid.uuid4()
    inspired = [
        {
            "source_id": "52772",
            "title": "Test Chicken Casserole",
            "url": "https://www.themealdb.com/meal/52772",
        },
        {
            "source_id": "52773",
            "title": "Mixed Case Valid Link",
            "url": "HTTPS://WWW.THEMEALDB.COM/meal/52773",
        },
        {
            "source_id": "52774",
            "title": "Third Dish",
            "url": "https://www.themealdb.com/meal/52774",
        },
    ]
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        headers = key.bearer_header(user_id)
        with TestClient(app) as client:
            without = client.post("/api/recipes", headers=headers, json=_sample_recipe_payload())
            assert without.status_code == 201
            assert without.json()["inspired_by"] == []

            with_links_payload = {**_sample_recipe_payload(), "inspired_by": inspired}
            with_links = client.post("/api/recipes", headers=headers, json=with_links_payload)
            assert with_links.status_code == 201
            saved = with_links.json()
            assert saved["inspired_by"] == inspired

            fetched = client.get(f"/api/recipes/{saved['id']}", headers=headers)
            assert fetched.status_code == 200
            assert fetched.json()["inspired_by"] == inspired

            listed = client.get("/api/recipes", headers=headers)
            assert listed.status_code == 200
            by_id = {item["id"]: item for item in listed.json()["items"]}
            assert by_id[saved["id"]]["inspired_by"] == inspired
            assert by_id[without.json()["id"]]["inspired_by"] == []


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://www.themealdb.com.evil.example/meal/52772",
        "https://www.themealdb.com@evil.example/meal/52772",
        "https://user@www.themealdb.com/meal/52772",
        "https://user:pass@www.themealdb.com/meal/52772",
        "https://@www.themealdb.com/meal/52772",
        "https://www.themealdb.com:443/meal/52772",
        "https://www.themealdb.com:8443/meal/52772",
        "https://www.themealdb.com:/meal/52772",
        "http://www.themealdb.com/meal/52772",
        "HTTP://www.themealdb.com/meal/52772",
        "https://themealdb.com/meal/52772",
        "https://sub.www.themealdb.com/meal/52772",
        "//www.themealdb.com/meal/52772",
        "javascript:alert(1)",
        "JavaScript:alert(1)",
        " https://www.themealdb.com/meal/52772",
        "https://www.themealdb.com/meal/52772 ",
        "https://www.themealdb.com/meal/52 772",
        "https://www.themealdb.com/meal/52772\n",
        "\thttps://www.themealdb.com/meal/52772",
        "https://www.themealdb.com/meal/52772\x00",
        "https://www.themealdb.com/meal/52772\x1b",
        "https://www.themealdb.com\\@evil.example/meal/52772",
        "https://WWW.THEMEALDB.COM.evil.example/meal/52772",
    ],
)
def test_save_recipe_rejects_disallowed_inspiration_urls(
    db_engine: Engine,
    test_database_url: URL,
    bad_url: str,
) -> None:
    """AC-MCP-05, MCP-10: only clean https://www.themealdb.com/ links are accepted."""
    key = _TestKey()
    payload = {
        **_sample_recipe_payload(),
        "inspired_by": [
            {
                "source_id": "52772",
                "title": "Trick Dish",
                "url": bad_url,
            }
        ],
    }
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            resp = client.post(
                "/api/recipes",
                headers=key.bearer_header(uuid.uuid4()),
                json=payload,
            )

    body = _assert_error(resp, status_code=422, code="validation_error")
    assert "inspired_by.0.url" in {entry["field"] for entry in body["fields"]}


@pytest.mark.parametrize(
    ("inspired_by", "expected_field"),
    [
        (
            [
                {
                    "source_id": str(i),
                    "title": f"Dish {i}",
                    "url": f"https://www.themealdb.com/meal/{i}",
                }
                for i in range(4)
            ],
            "inspired_by",
        ),
        (
            [
                {
                    "source_id": "   ",
                    "title": "Dish",
                    "url": "https://www.themealdb.com/meal/1",
                }
            ],
            "inspired_by.0.source_id",
        ),
        (
            [
                {
                    "source_id": "1" * 51,
                    "title": "Dish",
                    "url": "https://www.themealdb.com/meal/1",
                }
            ],
            "inspired_by.0.source_id",
        ),
        (
            [
                {
                    "source_id": "1",
                    "title": "  ",
                    "url": "https://www.themealdb.com/meal/1",
                }
            ],
            "inspired_by.0.title",
        ),
        (
            [
                {
                    "source_id": "1",
                    "title": "t" * 201,
                    "url": "https://www.themealdb.com/meal/1",
                }
            ],
            "inspired_by.0.title",
        ),
        (
            [
                {
                    "source_id": "1\x00",
                    "title": "Dish",
                    "url": "https://www.themealdb.com/meal/1",
                }
            ],
            "inspired_by.0.source_id",
        ),
        (
            [
                {
                    "source_id": "1",
                    "title": "bad\x00title",
                    "url": "https://www.themealdb.com/meal/1",
                }
            ],
            "inspired_by.0.title",
        ),
    ],
)
def test_save_recipe_rejects_invalid_inspiration_items(
    db_engine: Engine,
    test_database_url: URL,
    inspired_by: list[dict[str, Any]],
    expected_field: str,
) -> None:
    """MCP-10: inspired_by enforces max 3 items and valid source_id/title fields."""
    key = _TestKey()
    payload = {**_sample_recipe_payload(), "inspired_by": inspired_by}
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            resp = client.post(
                "/api/recipes",
                headers=key.bearer_header(uuid.uuid4()),
                json=payload,
            )

    body = _assert_error(resp, status_code=422, code="validation_error")
    assert expected_field in {entry["field"] for entry in body["fields"]}
