import json
import uuid
from collections.abc import Sequence
from typing import Any
from unittest.mock import patch

import psycopg
import pytest
import sqlalchemy.orm
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm
from pydantic import ValidationError
from sqlalchemy.engine import URL

import app.db.session as db_session_module
from app.ai.interface import (
    AiInvalidResponseError,
    AiTimeoutError,
    AiUnavailableError,
    GeneratedMealPlan,
    MealRecipeRequest,
)
from app.api.main import create_app
from app.api.settings import ApiSettings
from app.db.settings import DatabaseSettings
from app.shared.recipe_search import SourceRecipe
from app.shared.schemas import (
    GenerateMealPlanRequest,
    GenerateRecipesRequest,
    Ingredient,
    RecipeContent,
)
from tests.helpers import fake_jwks_server, valid_claims


class _TestKey:
    def __init__(self, kid: str = "rec-key-1") -> None:
        self.kid = kid
        self.private_key = ec.generate_private_key(ec.SECP256R1())

    def public_jwk(self) -> dict[str, Any]:
        raw = json.loads(ECAlgorithm.to_jwk(self.private_key.public_key()))
        assert isinstance(raw, dict)
        return {**raw, "kid": self.kid, "alg": "ES256", "use": "sig", "key_ops": ["verify"]}

    def bearer_header(self) -> dict[str, str]:
        import jwt

        token = jwt.encode(
            valid_claims(sub=str(uuid.uuid4()), email="chef@example.com"),
            self.private_key,
            algorithm="ES256",
            headers={"kid": self.kid},
        )
        return {"Authorization": f"Bearer {token}"}


def _make_settings(auth_url: str, *, gemini_api_key: str = "") -> ApiSettings:
    db_url = URL.create(
        drivername="postgresql+psycopg",
        username="app",
        password="unused-in-generate-tests",
        host="127.0.0.1",
        port=55432,
        database="meal_planner_test",
    )
    return ApiSettings(
        database=DatabaseSettings(url=db_url),
        gemini_api_key=gemini_api_key,
        auth_url=auth_url,
    )


def _assert_error(response: Any, *, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code
    body = response.json()
    assert isinstance(body, dict)
    assert set(body.keys()) == {"code", "message", "fields"}
    assert body["code"] == code
    assert isinstance(body["message"], str) and body["message"].strip() != ""
    assert isinstance(body["fields"], list)
    return body


def test_generate_recipes_sample_mode_returns_valid_recipes() -> None:
    """AC-REC-01, REC-01, REC-10: sample mode returns 1..3 contract-valid recipes."""
    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url))
        with TestClient(app) as client:
            response = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(),
                json={"ingredients": ["tomato", "cheese", "bread"]},
            )

    assert response.status_code == 200
    body = response.json()
    assert set(body.keys()) == {"recipes", "inspired_by"}
    assert body["inspired_by"] == []
    recipes = body["recipes"]
    assert 1 <= len(recipes) <= 3
    for item in recipes:
        validated = RecipeContent.model_validate(item)
        assert validated.servings == 2
        assert validated.dietary_tags == []


@pytest.mark.parametrize(
    ("payload", "expected_field"),
    [
        ({}, "ingredients"),
        ({"ingredients": [], "dietary_preferences": []}, "ingredients"),
        ({"ingredients": ["   "], "dietary_preferences": []}, "ingredients.0"),
        ({"ingredients": [f"ing{i}" for i in range(31)]}, "ingredients"),
        ({"ingredients": ["a" * 61]}, "ingredients.0"),
        ({"ingredients": ["bad\x00name"]}, "ingredients.0"),
        ({"dietary_preferences": ["unknown_diet"]}, "dietary_preferences.0"),
        ({"ingredients": ["tomato"], "servings": 0}, "servings"),
        ({"ingredients": ["tomato"], "servings": 13}, "servings"),
        ({"ingredients": ["tomato"], "servings": True}, "servings"),
        ({"ingredients": ["tomato"], "count": 0}, "count"),
        ({"ingredients": ["tomato"], "count": 4}, "count"),
        ({"ingredients": ["tomato"], "count": True}, "count"),
    ],
)
def test_generate_recipes_validation_errors(payload: dict[str, Any], expected_field: str) -> None:
    """AC-REC-02, REC-01, REC-14: invalid inputs return 422 naming the offending field."""
    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url))
        with TestClient(app) as client:
            response = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(),
                json=payload,
            )

    body = _assert_error(response, status_code=422, code="validation_error")
    fields = {entry["field"] for entry in body["fields"]}
    assert expected_field in fields


def test_generate_recipes_trims_before_length_check_and_deduplicates_preferences() -> None:
    """REC-14: text is trimmed before length check and repeated preferences are removed."""
    key = _TestKey()
    padded_60 = "   " + ("t" * 60) + "   "
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url))
        with TestClient(app) as client:
            response = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(),
                json={
                    "ingredients": [padded_60],
                    "dietary_preferences": ["vegan", "gluten_free", "vegan"],
                },
            )

    assert response.status_code == 200
    recipes = response.json()["recipes"]
    assert 1 <= len(recipes) <= 3
    for recipe in recipes:
        assert recipe["dietary_tags"] == ["vegan", "gluten_free"]


def test_generate_recipes_requires_authentication() -> None:
    """GEN-03, AC-API-04: missing bearer token returns 401 not_authenticated."""
    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url))
        with TestClient(app) as client:
            response = client.post(
                "/api/recipes/generate",
                json={"ingredients": ["tomato"]},
            )

    _assert_error(response, status_code=401, code="not_authenticated")


@pytest.mark.parametrize(
    ("exc", "expected_status", "expected_code"),
    [
        (AiInvalidResponseError("bad"), 502, "ai_invalid_response"),
        (AiUnavailableError("down"), 503, "ai_unavailable"),
        (AiTimeoutError("slow"), 504, "ai_timeout"),
    ],
)
def test_generate_recipes_maps_ai_errors_without_leaking_details(
    exc: Exception,
    expected_status: int,
    expected_code: str,
) -> None:
    """AC-REC-05, AC-REC-06, REC-08: AI errors map cleanly to the Error contract."""

    class _FailingGenerator:
        async def generate_recipes(
            self,
            request: GenerateRecipesRequest | MealRecipeRequest,
            inspiration: Sequence[SourceRecipe] = (),
        ) -> list[RecipeContent]:
            _ = (request, inspiration)
            raise exc

        async def generate_meal_plan(self, request: GenerateMealPlanRequest) -> GeneratedMealPlan:
            _ = request
            raise exc

    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url),
            recipe_generator_factory=lambda _s: _FailingGenerator(),
        )
        with TestClient(app) as client:
            response = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(),
                json={"ingredients": ["tomato"]},
            )

    body = _assert_error(response, status_code=expected_status, code=expected_code)
    assert body["fields"] == []
    assert "bad" not in body["message"]
    assert "down" not in body["message"]
    assert "slow" not in body["message"]


def test_generate_recipes_opens_no_database_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """REC-01, GEN-07: endpoint and its dependencies open no database session."""

    def _forbid(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Database session or connection must not be opened.")

    monkeypatch.setattr(db_session_module, "create_db_engine", _forbid)
    monkeypatch.setattr(db_session_module, "create_session_factory", _forbid)
    monkeypatch.setattr(db_session_module, "session_scope", _forbid)
    monkeypatch.setattr(sqlalchemy.orm.Session, "__init__", _forbid)
    monkeypatch.setattr(psycopg, "connect", _forbid)

    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url))
        with TestClient(app) as client:
            response = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(),
                json={"ingredients": ["tomato", "cheese"]},
            )

    assert response.status_code == 200
    assert 1 <= len(response.json()["recipes"]) <= 3


def test_gemini_client_is_created_on_request_not_at_startup() -> None:
    """GEN-12, REC-06: client is created when generation starts, not on app startup."""
    key = _TestKey()
    created_count = 0

    class _FakeAio:
        class interactions:
            @staticmethod
            async def create(**_kwargs: Any) -> Any:
                class _Resp:
                    status = "completed"
                    output_text = json.dumps(
                        {
                            "recipes": [
                                RecipeContent(
                                    title="Quick Pasta",
                                    instructions="Boil and serve.",
                                    ingredients=[Ingredient(name="pasta", quantity="200 g")],
                                    dietary_tags=[],
                                    servings=2,
                                    total_minutes=15,
                                ).model_dump(mode="json")
                            ]
                        }
                    )
                    usage = None

                return _Resp()

        async def aclose(self) -> None:
            return None

    class _FakeClient:
        def __init__(self, **_kwargs: Any) -> None:
            nonlocal created_count
            created_count += 1
            self.aio = _FakeAio()

        def close(self) -> None:
            return None

    with (
        fake_jwks_server([key.public_jwk()]) as jwks,
        patch("google.genai.Client", side_effect=_FakeClient),
    ):
        app = create_app(settings=_make_settings(jwks.url, gemini_api_key="FAKE-KEY-STARTUP"))
        assert created_count == 0
        with TestClient(app) as client:
            assert created_count == 0
            response = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(),
                json={"ingredients": ["pasta"]},
            )
            assert response.status_code == 200
            assert created_count == 1


def test_two_app_instances_share_nothing_for_generation() -> None:
    """GEN-12: two core API copies share no in-memory state when generating recipes."""
    key = _TestKey()
    calls: list[str] = []

    def _make_gen(label: str) -> Any:
        class _LabeledGenerator:
            async def generate_recipes(
                self,
                request: GenerateRecipesRequest,
                inspiration: Sequence[SourceRecipe] = (),
            ) -> list[RecipeContent]:
                _ = (request, inspiration)
                calls.append(label)
                return [
                    RecipeContent(
                        title=f"From {label}",
                        instructions="Cook.",
                        ingredients=[Ingredient(name="tomato", quantity="1")],
                        dietary_tags=[],
                        servings=2,
                        total_minutes=10,
                    )
                ]

        return _LabeledGenerator()

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app_a = create_app(
            settings=_make_settings(jwks.url),
            recipe_generator_factory=lambda _s: _make_gen("A"),
        )
        app_b = create_app(
            settings=_make_settings(jwks.url),
            recipe_generator_factory=lambda _s: _make_gen("B"),
        )
        with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
            resp_a = client_a.post(
                "/api/recipes/generate",
                headers=key.bearer_header(),
                json={"ingredients": ["tomato"]},
            )
            resp_b = client_b.post(
                "/api/recipes/generate",
                headers=key.bearer_header(),
                json={"ingredients": ["tomato"]},
            )

    assert resp_a.status_code == 200
    assert resp_b.status_code == 200
    assert resp_a.json()["recipes"][0]["title"] == "From A"
    assert resp_b.json()["recipes"][0]["title"] == "From B"
    assert calls == ["A", "B"]


@pytest.mark.parametrize(
    ("raw_quantity", "expected"),
    [
        (None, None),
        ("", ""),
        ("   ", ""),
        ("  " + "a" * 60 + "  ", "a" * 60),
    ],
)
def test_ingredient_quantity_accepts_null_empty_spaces_and_60_chars(
    raw_quantity: str | None,
    expected: str | None,
) -> None:
    """REC-14: Ingredient.quantity allows null, trims spaces, and allows up to 60 chars."""
    ingredient = Ingredient.model_validate({"name": "salt", "quantity": raw_quantity})
    assert ingredient.quantity == expected


@pytest.mark.parametrize("bad_quantity", ["a" * 61, "a\x00b"])
def test_ingredient_quantity_rejects_too_long_and_null_character(bad_quantity: str) -> None:
    """REC-14: Ingredient.quantity rejects >60 chars and null characters."""
    with pytest.raises(ValidationError):
        Ingredient.model_validate({"name": "salt", "quantity": bad_quantity})


def test_recipe_content_accepts_null_quantity_and_null_total_minutes() -> None:
    """REC-03: RecipeContent accepts null ingredient quantity and null total_minutes."""
    recipe = RecipeContent.model_validate(
        {
            "title": "Simple Salt Water",
            "instructions": "Stir salt into water.",
            "ingredients": [{"name": "salt", "quantity": None}],
            "dietary_tags": [],
            "servings": 2,
            "total_minutes": None,
        }
    )
    assert recipe.ingredients[0].quantity is None
    assert recipe.total_minutes is None


def test_generate_recipes_endpoint_returns_null_quantity() -> None:
    """REC-01, REC-03: POST /api/recipes/generate succeeds when an ingredient quantity is null."""

    class _NullQuantityGenerator:
        async def generate_recipes(
            self,
            request: GenerateRecipesRequest | MealRecipeRequest,
            inspiration: Sequence[SourceRecipe] = (),
        ) -> list[RecipeContent]:
            _ = (request, inspiration)
            return [
                RecipeContent.model_validate(
                    {
                        "title": "Tomato Salad",
                        "instructions": "Slice tomatoes and sprinkle with salt.",
                        "ingredients": [
                            {"name": "tomato", "quantity": "2 medium"},
                            {"name": "salt", "quantity": None},
                        ],
                        "dietary_tags": [],
                        "servings": 2,
                        "total_minutes": None,
                    }
                )
            ]

        async def generate_meal_plan(self, request: GenerateMealPlanRequest) -> GeneratedMealPlan:
            _ = request
            raise NotImplementedError

    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url),
            recipe_generator_factory=lambda _s: _NullQuantityGenerator(),
        )
        with TestClient(app) as client:
            response = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(),
                json={"ingredients": ["tomato"]},
            )

    assert response.status_code == 200
    recipe = response.json()["recipes"][0]
    assert recipe["ingredients"][1] == {"name": "salt", "quantity": None}
    assert recipe["total_minutes"] is None


@pytest.mark.parametrize(
    "raw_json", [b'{"ingredients": ["\\ud800"]}', b'{"ingredients": ["\\udfff"]}']
)
def test_generate_recipes_rejects_lone_surrogate_with_valid_json_422(raw_json: bytes) -> None:
    """REC-14: lone surrogates return 422 validation_error as valid UTF-8 JSON."""
    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url))
        with TestClient(app) as client:
            response = client.post(
                "/api/recipes/generate",
                headers={**key.bearer_header(), "Content-Type": "application/json"},
                content=raw_json,
            )

    decoded = response.content.decode("utf-8")
    parsed = json.loads(decoded)
    assert response.status_code == 422
    assert parsed["code"] == "validation_error"
    assert any(entry["field"] == "ingredients.0" for entry in parsed["fields"])


@pytest.mark.parametrize("bad_text", ["\ud800", "\udfff", "tomato\ud83d"])
def test_all_recipe_text_fields_reject_lone_surrogates(bad_text: str) -> None:
    """REC-14: every text field in shared recipe shapes rejects lone surrogates."""
    with pytest.raises(ValidationError):
        GenerateRecipesRequest.model_validate({"ingredients": [bad_text]})
    with pytest.raises(ValidationError):
        Ingredient.model_validate({"name": bad_text, "quantity": "1"})
    with pytest.raises(ValidationError):
        Ingredient.model_validate({"name": "tomato", "quantity": bad_text})
    with pytest.raises(ValidationError):
        RecipeContent.model_validate(
            {
                "title": bad_text,
                "instructions": "Cook.",
                "ingredients": [{"name": "tomato", "quantity": "1"}],
                "dietary_tags": [],
                "servings": 2,
                "total_minutes": 10,
            }
        )
    with pytest.raises(ValidationError):
        RecipeContent.model_validate(
            {
                "title": "Soup",
                "instructions": bad_text,
                "ingredients": [{"name": "tomato", "quantity": "1"}],
                "dietary_tags": [],
                "servings": 2,
                "total_minutes": 10,
            }
        )


@pytest.mark.parametrize("text", ["🍅", "é", "crème brûlée", "طماطم وجبن وخبز"])
def test_valid_unicode_text_is_allowed(text: str) -> None:
    """REC-14: emojis, accented letters, and Arabic text stay allowed."""
    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url))
        with TestClient(app) as client:
            response = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(),
                json={"ingredients": [text]},
            )

    assert response.status_code == 200
    recipe = RecipeContent.model_validate(
        {
            "title": text,
            "instructions": text,
            "ingredients": [{"name": text, "quantity": text}],
            "dietary_tags": [],
            "servings": 2,
            "total_minutes": 10,
        }
    )
    assert recipe.title == text


@pytest.mark.parametrize(
    ("payload", "expected_field", "expected_message"),
    [
        ({"ingredients": ["  "]}, "ingredients.0", "Must have at least 1 character."),
        ({"ingredients": ["a" * 61]}, "ingredients.0", "Must have at most 60 characters."),
        (
            {"ingredients": [f"i{n}" for n in range(31)]},
            "ingredients",
            "Must have at most 30 items.",
        ),
    ],
)
def test_generate_recipes_length_messages_distinguish_characters_and_items(
    payload: dict[str, Any],
    expected_field: str,
    expected_message: str,
) -> None:
    """GEN-04, REC-14: text length errors say character(s); list errors say item(s)."""
    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url))
        with TestClient(app) as client:
            response = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(),
                json=payload,
            )

    body = _assert_error(response, status_code=422, code="validation_error")
    by_field = {entry["field"]: entry["message"] for entry in body["fields"]}
    assert by_field[expected_field] == expected_message


@pytest.mark.parametrize(
    ("recipe_payload", "expected_field", "expected_message"),
    [
        (
            {
                "title": "  ",
                "instructions": "Cook.",
                "ingredients": [{"name": "salt", "quantity": None}],
                "dietary_tags": [],
                "servings": 2,
                "total_minutes": None,
            },
            "title",
            "Must have at least 1 character.",
        ),
        (
            {
                "title": "Soup",
                "instructions": "  ",
                "ingredients": [{"name": "salt", "quantity": None}],
                "dietary_tags": [],
                "servings": 2,
                "total_minutes": None,
            },
            "instructions",
            "Must have at least 1 character.",
        ),
        (
            {
                "title": "Soup",
                "instructions": "Cook.",
                "ingredients": [{"name": "  ", "quantity": None}],
                "dietary_tags": [],
                "servings": 2,
                "total_minutes": None,
            },
            "ingredients.0.name",
            "Must have at least 1 character.",
        ),
        (
            {
                "title": "a" * 201,
                "instructions": "Cook.",
                "ingredients": [{"name": "salt", "quantity": None}],
                "dietary_tags": [],
                "servings": 2,
                "total_minutes": None,
            },
            "title",
            "Must have at most 200 characters.",
        ),
        (
            {
                "title": "Soup",
                "instructions": "a" * 10001,
                "ingredients": [{"name": "salt", "quantity": None}],
                "dietary_tags": [],
                "servings": 2,
                "total_minutes": None,
            },
            "instructions",
            "Must have at most 10000 characters.",
        ),
        (
            {
                "title": "Soup",
                "instructions": "Cook.",
                "ingredients": [{"name": "a" * 101, "quantity": None}],
                "dietary_tags": [],
                "servings": 2,
                "total_minutes": None,
            },
            "ingredients.0.name",
            "Must have at most 100 characters.",
        ),
        (
            {
                "title": "Soup",
                "instructions": "Cook.",
                "ingredients": [{"name": "salt", "quantity": "a" * 61}],
                "dietary_tags": [],
                "servings": 2,
                "total_minutes": None,
            },
            "ingredients.0.quantity",
            "Must have at most 60 characters.",
        ),
        (
            {
                "title": "Soup",
                "instructions": "Cook.",
                "ingredients": [],
                "dietary_tags": [],
                "servings": 2,
                "total_minutes": None,
            },
            "ingredients",
            "Must have at least 1 item.",
        ),
        (
            {
                "title": "Soup",
                "instructions": "Cook.",
                "ingredients": [{"name": f"i{n}", "quantity": None} for n in range(51)],
                "dietary_tags": [],
                "servings": 2,
                "total_minutes": None,
            },
            "ingredients",
            "Must have at most 50 items.",
        ),
    ],
)
def test_recipe_content_length_messages_distinguish_characters_and_items(
    recipe_payload: dict[str, Any],
    expected_field: str,
    expected_message: str,
) -> None:
    """GEN-04, REC-14: RecipeContent text errors say character(s); list errors say item(s)."""
    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url))

        @app.post("/api/__test-recipe-content")
        def check_content(content: RecipeContent) -> dict[str, str]:
            return {"title": content.title}

        with TestClient(app) as client:
            response = client.post(
                "/api/__test-recipe-content",
                headers=key.bearer_header(),
                json=recipe_payload,
            )

    body = _assert_error(response, status_code=422, code="validation_error")
    by_field = {entry["field"]: entry["message"] for entry in body["fields"]}
    assert by_field[expected_field] == expected_message
