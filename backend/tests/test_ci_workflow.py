import re
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"

CI_JOBS = {"secrets", "backend", "frontend", "contracts", "app", "scale"}
PUBLISH_BUILD_JOBS = {"publish-amd64", "publish-arm64"}
PUBLISH_JOBS = {"publish-amd64", "publish-arm64", "publish"}
APPROVED_ACTIONS = {
    "actions/checkout",
    "actions/setup-node",
    "actions/upload-artifact",
    "astral-sh/setup-uv",
}
SEMVER_TAG_PATTERN = "v[0-9]+.[0-9]+.[0-9]+"
SEMVER_TAG_REGEX = r"^v[0-9]+\.[0-9]+\.[0-9]+$"
COMMIT_SHA_RE = re.compile(r"^[a-f0-9]{40}$")
SECRET_REF_RE = re.compile(r"secrets\.[A-Za-z0-9_]+")


def _load_workflow() -> dict[Any, Any]:
    data = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _needs_set(job: dict[str, Any]) -> set[str]:
    needs = job.get("needs")
    if needs is None:
        return set()
    if isinstance(needs, str):
        return {needs}
    assert isinstance(needs, list)
    return set(needs)


def _all_run_scripts(job: dict[str, Any]) -> str:
    parts = [str(step["run"]) for step in job.get("steps", []) if "run" in step]
    return "\n".join(parts)


def test_ci_workflow_triggers_for_main_semver_tags_and_prs() -> None:
    """PUB-01, PUB-02: workflow triggers on main, vX.Y.Z tags, and pull requests."""
    workflow = _load_workflow()
    # PyYAML parses unquoted `on` as boolean True under YAML 1.1 rules.
    triggers = workflow.get("on")
    if triggers is None:
        triggers = workflow.get(True)
    assert isinstance(triggers, dict)
    assert "pull_request" in triggers
    push = triggers["push"]
    assert "main" in push["branches"]
    assert push["tags"] == [SEMVER_TAG_PATTERN]


def test_ci_workflow_permissions_are_least_privilege() -> None:
    """PUB-03: least-privilege permissions on workflow, publish and release jobs."""
    workflow = _load_workflow()
    assert workflow["permissions"] == {"contents": "read"}

    jobs: dict[str, dict[str, Any]] = workflow["jobs"]
    for name in CI_JOBS | {"ci-passed"}:
        assert "permissions" not in jobs[name], f"{name} must inherit workflow permissions"

    for name in PUBLISH_BUILD_JOBS:
        assert jobs[name]["permissions"] == {"contents": "read", "packages": "write"}

    assert jobs["publish"]["permissions"] == {"packages": "write"}
    assert jobs["release"]["permissions"] == {"contents": "write"}

    for name, job in jobs.items():
        perms = job.get("permissions", {})
        if perms.get("packages") == "write":
            assert name in PUBLISH_JOBS, f"{name} must not have packages: write"
        if perms.get("contents") == "write":
            assert name == "release", f"{name} must not have contents: write"


def test_ci_workflow_needs_and_ci_passed_independence() -> None:
    """PUB-01, PUB-02, PUB-04: ci-passed excludes publish/release; publish needs all checks."""
    jobs: dict[str, dict[str, Any]] = _load_workflow()["jobs"]

    assert _needs_set(jobs["ci-passed"]) == CI_JOBS
    assert jobs["ci-passed"]["if"] == "always()"

    for name in PUBLISH_BUILD_JOBS:
        assert _needs_set(jobs[name]) == CI_JOBS | {"ci-passed"}

    assert _needs_set(jobs["publish"]) == CI_JOBS | {"ci-passed"} | PUBLISH_BUILD_JOBS
    assert _needs_set(jobs["release"]) == CI_JOBS | {"ci-passed", "publish"}


def test_ci_workflow_conditions_block_pull_requests_and_check_ref() -> None:
    """PUB-01, PUB-02, PUB-03, AC-PUB-01: PRs never publish or release; refs are checked."""
    jobs: dict[str, dict[str, Any]] = _load_workflow()["jobs"]

    for name in PUBLISH_JOBS:
        condition = str(jobs[name].get("if", ""))
        assert "github.event_name == 'push'" in condition
        assert "github.ref == 'refs/heads/main'" in condition
        assert "startsWith(github.ref, 'refs/tags/v')" in condition
        assert "always()" not in condition

    release_condition = str(jobs["release"].get("if", ""))
    assert "github.event_name == 'push'" in release_condition
    assert "startsWith(github.ref, 'refs/tags/v')" in release_condition
    assert "refs/heads/main" not in release_condition
    assert "always()" not in release_condition


def test_ci_workflow_publish_concurrency_prevents_overwrites() -> None:
    """PUB-01, PUB-02: publish uses a non-cancelling concurrency group."""
    workflow = _load_workflow()
    top_concurrency = workflow["concurrency"]
    assert "github.event_name == 'pull_request'" in str(top_concurrency["cancel-in-progress"])

    publish_concurrency = workflow["jobs"]["publish"]["concurrency"]
    assert isinstance(publish_concurrency, dict)
    assert isinstance(publish_concurrency["group"], str)
    assert publish_concurrency["group"].strip() != ""
    assert publish_concurrency["cancel-in-progress"] is False


def test_ci_workflow_uses_only_approved_pinned_actions_and_github_token() -> None:
    """PUB-03: only approved actions pinned by SHA, only GITHUB_TOKEN, no expressions in run."""
    raw_text = WORKFLOW_PATH.read_text(encoding="utf-8")
    workflow = _load_workflow()

    secrets_used = set(SECRET_REF_RE.findall(raw_text))
    assert secrets_used == {"secrets.GITHUB_TOKEN"}

    for job_name, job in workflow["jobs"].items():
        for step in job.get("steps", []):
            if "uses" in step:
                uses = str(step["uses"])
                assert "@" in uses, f"{job_name} action must be pinned: {uses}"
                action, ref = uses.split("@", 1)
                assert action in APPROVED_ACTIONS, f"{job_name} uses unapproved action: {action}"
                assert COMMIT_SHA_RE.fullmatch(ref), f"{job_name} action not pinned by SHA: {uses}"
            if "run" in step:
                run_text = str(step["run"])
                assert "${{" not in run_text, (
                    f"{job_name} step '{step.get('name')}' must pass expressions via env, not run"
                )


def test_ci_workflow_multiarch_build_labels_tags_and_release() -> None:
    """PUB-01, PUB-02: native amd64/arm64 builds, imagetools merge, labels, tags and release."""
    jobs: dict[str, dict[str, Any]] = _load_workflow()["jobs"]

    expected_builders = {
        "publish-amd64": ("ubuntu-latest", "linux/amd64"),
        "publish-arm64": ("ubuntu-24.04-arm", "linux/arm64"),
    }
    for name, (runner, platform) in expected_builders.items():
        job = jobs[name]
        assert job["runs-on"] == runner
        scripts = _all_run_scripts(job)
        assert "docker login" in scripts
        assert "--password-stdin" in scripts
        assert "${GITHUB_REPOSITORY,,}" in scripts
        assert "org.opencontainers.image.source" in scripts
        assert "org.opencontainers.image.revision" in scripts
        assert "push-by-digest=true" in scripts
        assert SEMVER_TAG_REGEX in scripts
        build_step = next(s for s in job["steps"] if s.get("id") == "build")
        assert build_step["env"]["PLATFORM"] == platform

    publish_scripts = _all_run_scripts(jobs["publish"])
    assert "docker login" in publish_scripts
    assert "--password-stdin" in publish_scripts
    assert "docker buildx imagetools create" in publish_scripts
    assert "org.opencontainers.image.source" in publish_scripts
    assert "org.opencontainers.image.revision" in publish_scripts
    assert "refs/heads/main" in publish_scripts
    assert 'tag_two="main"' in publish_scripts
    assert 'tag_two="latest"' in publish_scripts
    assert SEMVER_TAG_REGEX in publish_scripts

    release_scripts = _all_run_scripts(jobs["release"])
    assert "gh release create" in release_scripts
    assert "--generate-notes" in release_scripts
    assert "--verify-tag" in release_scripts
    assert SEMVER_TAG_REGEX in release_scripts
