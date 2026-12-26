import re
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PATH = REPO_ROOT / "compose.yaml"
COMPOSE_TEST_PATH = REPO_ROOT / "compose.test.yaml"
ENV_EXAMPLE_PATH = REPO_ROOT / ".env.example"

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


def test_compose_services_have_no_ports_or_container_names() -> None:
    compose = _load_compose(COMPOSE_PATH)
    services = compose["services"]
    for name in ("db", "setup", "auth", "redis", "api", "bff"):
        assert name in services
        assert "ports" not in services[name], f"{name} must not publish ports (SET-12)"
        assert "container_name" not in services[name], (
            f"{name} must not set container_name (SET-12)"
        )


def test_compose_networks_match_set_16() -> None:
    compose = _load_compose(COMPOSE_PATH)
    assert set(compose["networks"].keys()) == {"web", "data"}
    expected = {
        "db": {"data"},
        "setup": {"data"},
        "auth": {"web", "data"},
        "redis": {"web"},
        "api": {"web", "data"},
        "bff": {"web"},
    }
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

    api_deps = services["api"]["depends_on"]
    assert api_deps["db"]["condition"] == "service_healthy"
    assert api_deps["setup"]["condition"] == "service_completed_successfully"

    bff_deps = services["bff"]["depends_on"]
    assert bff_deps["auth"]["condition"] == "service_healthy"
    assert bff_deps["api"]["condition"] == "service_healthy"
    assert bff_deps["redis"]["condition"] == "service_healthy"


def test_compose_secrets_and_env_isolation() -> None:
    compose = _load_compose(COMPOSE_PATH)
    services = compose["services"]

    gemini_services = [
        name for name, cfg in services.items() if "GEMINI_API_KEY" in cfg.get("environment", {})
    ]
    assert gemini_services == ["api"]

    bff_env = services["bff"]["environment"]
    forbidden_bff_vars = {
        "POSTGRES_PASSWORD",
        "APP_DB_PASSWORD",
        "AUTH_DB_PASSWORD",
        "DATABASE_URL",
        "AUTH_KEY_FILE",
        "GEMINI_API_KEY",
        "GOTRUE_JWT_KEYS",
        "GOTRUE_JWT_SECRET",
    }
    assert forbidden_bff_vars.isdisjoint(bff_env.keys())
    bff_volumes = services["bff"].get("volumes", [])
    assert not any("auth_key" in str(v) for v in bff_volumes)


def test_env_example_documents_all_compose_variables() -> None:
    referenced = _extract_env_refs(COMPOSE_PATH) | _extract_env_refs(COMPOSE_TEST_PATH)
    documented = _extract_env_example_keys(ENV_EXAMPLE_PATH)
    missing = referenced - documented
    assert not missing, f"Variables missing from .env.example: {sorted(missing)}"
