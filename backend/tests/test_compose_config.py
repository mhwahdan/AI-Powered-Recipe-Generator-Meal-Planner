import re
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PATH = REPO_ROOT / "compose.yaml"
COMPOSE_TEST_PATH = REPO_ROOT / "compose.test.yaml"
COMPOSE_IMAGES_PATH = REPO_ROOT / "compose.images.yaml"
ENV_EXAMPLE_PATH = REPO_ROOT / ".env.example"

IMAGE_PREFIX = "ghcr.io/mhwahdan/ai-powered-recipe-generator-meal-planner"

ENV_REF_RE = re.compile(r"\$\{([A-Z0-9_]+)(?::-[^}]*)?\}")
ENV_DEF_RE = re.compile(r"^(?:#\s*)?([A-Z0-9_]+)=")


def _load_compose(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _extract_env_refs(path: Path) -> set[str]:
    return set(ENV_REF_RE.findall(path.read_text(encoding="utf-8")))


def _extract_env_example_keys(path: Path) -> set[str]:
    keys: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        match = ENV_DEF_RE.match(line.strip())
        if match:
            keys.add(match.group(1))
    return keys


def test_compose_only_frontend_publishes_port_and_no_container_names() -> None:
    compose = _load_compose(COMPOSE_PATH)
    services = compose["services"]
    expected_services = {
        "database",
        "setup",
        "auth-service",
        "redis",
        "recipe-search",
        "core-api",
        "meal-plan-worker",
        "web-backend",
        "frontend",
    }
    assert set(services.keys()) == expected_services

    for name, cfg in services.items():
        assert "container_name" not in cfg, f"{name} must not set container_name (SET-12)"
        if name == "frontend":
            assert cfg["ports"] == ["${APP_PORT:-8080}:80"]
        else:
            assert "ports" not in cfg, f"{name} must not publish ports (SET-01, SET-12)"


def test_compose_networks_match_set_16() -> None:
    compose = _load_compose(COMPOSE_PATH)
    assert set(compose["networks"].keys()) == {"web", "data"}
    expected = {
        "database": {"data"},
        "setup": {"data"},
        "auth-service": {"web", "data"},
        "redis": {"web"},
        "recipe-search": {"web"},
        "core-api": {"web", "data"},
        "meal-plan-worker": {"web", "data"},
        "web-backend": {"web"},
        "frontend": {"web"},
    }
    assert set(compose["services"].keys()) == set(expected.keys())
    for name, expected_nets in expected.items():
        actual_nets = set(compose["services"][name]["networks"])
        assert actual_nets == expected_nets, f"{name} networks mismatch: {actual_nets}"


def test_compose_start_order_and_redis_persistence_match_set_03() -> None:
    compose = _load_compose(COMPOSE_PATH)
    services = compose["services"]

    assert set(compose["volumes"].keys()) == {"db_data", "auth_key", "redis_data"}
    assert "--appendonly" in services["redis"]["command"]
    assert "yes" in services["redis"]["command"]
    assert "redis_data:/data" in services["redis"]["volumes"]

    api_deps = services["core-api"]["depends_on"]
    assert api_deps["database"]["condition"] == "service_healthy"
    assert api_deps["setup"]["condition"] == "service_completed_successfully"
    # api must start and serve non-queue endpoints even when Redis is down (PLAN-03).
    assert "redis" not in api_deps

    worker = services["meal-plan-worker"]
    assert worker["build"] == {"context": "./backend"}
    assert worker["command"] == ["python", "-m", "app.worker"]
    assert worker["stop_grace_period"] == "10s"
    assert "user" not in worker
    worker_deps = worker["depends_on"]
    assert worker_deps["database"]["condition"] == "service_healthy"
    assert worker_deps["setup"]["condition"] == "service_completed_successfully"
    assert worker_deps["redis"]["condition"] == "service_healthy"

    bff_deps = services["web-backend"]["depends_on"]
    assert bff_deps["auth-service"]["condition"] == "service_healthy"
    assert bff_deps["core-api"]["condition"] == "service_healthy"
    assert bff_deps["redis"]["condition"] == "service_healthy"

    frontend_deps = services["frontend"]["depends_on"]
    assert frontend_deps["web-backend"]["condition"] == "service_healthy"
    frontend_hc = " ".join(services["frontend"]["healthcheck"]["test"])
    assert "127.0.0.1" in frontend_hc


def test_compose_health_checks_run_every_minute_after_a_fast_start() -> None:
    """SET-03: frequent checks only while starting, so the logs stay readable afterwards."""
    services = _load_compose(COMPOSE_PATH)["services"]
    checks = {name: cfg["healthcheck"] for name, cfg in services.items() if "healthcheck" in cfg}
    assert set(checks) == {
        "database",
        "auth-service",
        "redis",
        "recipe-search",
        "core-api",
        "web-backend",
        "frontend",
    }
    for name, check in checks.items():
        assert check["interval"] == "1m", name
        assert check["start_interval"] == "2s", name
        assert check["start_period"] == "1m", name
        assert check["retries"] == 3, name


def test_compose_secrets_and_env_isolation() -> None:
    compose = _load_compose(COMPOSE_PATH)
    services = compose["services"]

    gemini_services = [
        name for name, cfg in services.items() if "GEMINI_API_KEY" in cfg.get("environment", {})
    ]
    assert gemini_services == ["core-api", "meal-plan-worker"]

    gemini_model_services = [
        name for name, cfg in services.items() if "GEMINI_MODEL" in cfg.get("environment", {})
    ]
    assert gemini_model_services == ["core-api", "meal-plan-worker"]

    daily_limit_services = [
        name
        for name, cfg in services.items()
        if "DAILY_GENERATION_LIMIT" in cfg.get("environment", {})
    ]
    assert daily_limit_services == ["core-api"]

    demo_daily_limit_services = [
        name
        for name, cfg in services.items()
        if "DEMO_DAILY_GENERATION_LIMIT" in cfg.get("environment", {})
    ]
    assert demo_daily_limit_services == ["core-api"]

    assert services["core-api"]["environment"]["REDIS_URL"] == "redis://redis:6379/0"
    assert (
        services["core-api"]["environment"]["RECIPE_TOOLS_URL"] == "http://recipe-search:8000/mcp"
    )
    recipe_tools_url_services = [
        name for name, cfg in services.items() if "RECIPE_TOOLS_URL" in cfg.get("environment", {})
    ]
    assert recipe_tools_url_services == ["core-api"]
    assert services["meal-plan-worker"]["environment"]["REDIS_URL"] == "redis://redis:6379/0"
    assert services["meal-plan-worker"]["environment"]["DB_USER"] == "app"

    forbidden_worker_vars = {
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "AUTH_DB_PASSWORD",
        "AUTH_KEY_FILE",
        "GOTRUE_JWT_KEYS",
        "GOTRUE_JWT_SECRET",
        "DEMO_PASSWORD",
    }
    assert forbidden_worker_vars.isdisjoint(services["meal-plan-worker"]["environment"].keys())
    worker_volumes = services["meal-plan-worker"].get("volumes", [])
    assert not any("auth_key" in str(v) for v in worker_volumes)

    bff_env = services["web-backend"]["environment"]
    forbidden_bff_vars = {
        "POSTGRES_PASSWORD",
        "APP_DB_PASSWORD",
        "AUTH_DB_PASSWORD",
        "DATABASE_URL",
        "AUTH_KEY_FILE",
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
        "GOTRUE_JWT_KEYS",
        "GOTRUE_JWT_SECRET",
    }
    assert forbidden_bff_vars.isdisjoint(bff_env.keys())
    bff_volumes = services["web-backend"].get("volumes", [])
    assert not any("auth_key" in str(v) for v in bff_volumes)

    assert "environment" not in services["frontend"]
    frontend_volumes = services["frontend"].get("volumes", [])
    assert not any("auth_key" in str(v) for v in frontend_volumes)


def test_compose_recipe_tools_is_isolated_and_optional() -> None:
    """MCP-01, MCP-05: only the TheMealDB key, a health check, and nobody waits for it."""
    services = _load_compose(COMPOSE_PATH)["services"]
    recipe_tools = services["recipe-search"]
    assert recipe_tools["build"] == {"context": "./backend"}
    assert recipe_tools["environment"] == {"MEALDB_API_KEY": "${MEALDB_API_KEY:-1}"}
    assert "app.recipe_tools.main:create_app" in recipe_tools["command"]
    assert "/health" in " ".join(recipe_tools["healthcheck"]["test"])
    assert not {"user", "volumes", "depends_on", "ports"} & recipe_tools.keys()
    for name, cfg in services.items():
        # Recipes must work without the search (MCP-06), so no container waits for it.
        assert "recipe-search" not in cfg.get("depends_on", {}), name
        if name != "recipe-search":
            assert "MEALDB_API_KEY" not in cfg.get("environment", {}), name


def test_env_example_documents_all_compose_variables() -> None:
    referenced = (
        _extract_env_refs(COMPOSE_PATH)
        | _extract_env_refs(COMPOSE_TEST_PATH)
        | _extract_env_refs(COMPOSE_IMAGES_PATH)
    )
    documented = _extract_env_example_keys(ENV_EXAMPLE_PATH)
    missing = referenced - documented
    assert not missing, f"Variables missing from .env.example: {sorted(missing)}"


def test_compose_images_override_covers_all_built_services_only() -> None:
    """PUB-05: compose.images.yaml overrides image only for every built service."""
    base = _load_compose(COMPOSE_PATH)
    override = _load_compose(COMPOSE_IMAGES_PATH)

    assert set(override.keys()) == {"services"}

    built_services = {name for name, cfg in base["services"].items() if "build" in cfg}
    assert built_services == {
        "setup",
        "recipe-search",
        "core-api",
        "meal-plan-worker",
        "web-backend",
        "frontend",
    }
    assert set(override["services"].keys()) == built_services

    for name, cfg in override["services"].items():
        assert set(cfg.keys()) == {"image"}, f"{name} must override only image (PUB-05)"
        image: str = cfg["image"]
        context = base["services"][name]["build"]["context"]
        if context == "./backend":
            expected_image = f"{IMAGE_PREFIX}/backend:${{IMAGE_TAG:-latest}}"
        elif context == "./frontend":
            expected_image = f"{IMAGE_PREFIX}/frontend:${{IMAGE_TAG:-latest}}"
        else:
            raise AssertionError(f"Unexpected build context for {name}: {context}")
        assert image == expected_image
        image_name = image.split(":", 1)[0]
        assert image_name == image_name.lower()


def test_compose_images_merged_config_preserves_compose_invariants() -> None:
    """PUB-05: merging compose.images.yaml changes only image and defaults tag to latest."""
    base = _load_compose(COMPOSE_PATH)
    override = _load_compose(COMPOSE_IMAGES_PATH)

    merged_services: dict[str, dict[str, Any]] = {}
    for name, base_cfg in base["services"].items():
        merged_cfg = dict(base_cfg)
        if name in override["services"]:
            merged_cfg.update(override["services"][name])
        merged_services[name] = merged_cfg

    for name, cfg in merged_services.items():
        assert "image" in cfg, f"{name} must have an image after merging (PUB-05)"
        non_image_merged = {k: v for k, v in cfg.items() if k != "image"}
        non_image_base = {k: v for k, v in base["services"][name].items() if k != "image"}
        assert non_image_merged == non_image_base

    for name in override["services"]:
        raw_image: str = merged_services[name]["image"]
        default_resolved = ENV_REF_RE.sub(
            lambda m: "latest" if m.group(1) == "IMAGE_TAG" else m.group(0), raw_image
        )
        version_resolved = ENV_REF_RE.sub(
            lambda m: "v1.0.0" if m.group(1) == "IMAGE_TAG" else m.group(0), raw_image
        )
        assert default_resolved.endswith(":latest")
        assert version_resolved.endswith(":v1.0.0")
