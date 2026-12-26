"""Verify demo sign-in and bootstrap work across multiple bff and api replicas.

Standard library only so it can run directly on CI or by hand.
Never prints cookies, session tokens, or access tokens.
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

DEMO_EMAIL = "demo@example.com"
SESSION_COOKIE_NAME = "session"
DEMO_LOG_MARKER = '"POST /bff/auth/demo HTTP/'
BOOTSTRAP_LOG_MARKER = '"GET /bff/bootstrap HTTP/'
LOG_POLL_TIMEOUT_SECONDS = 2.0
LOG_POLL_INTERVAL_SECONDS = 0.2


class ScaleCheckError(RuntimeError):
    """Raised when any scale verification assertion fails."""


@dataclass(frozen=True)
class RequestCounts:
    demo: int
    bootstrap: int

    @property
    def total(self) -> int:
        return self.demo + self.bootstrap


def _compose_base_cmd(compose_file: str | None) -> list[str]:
    cmd = ["docker", "compose"]
    if compose_file:
        cmd.extend(["-f", compose_file])
    return cmd


def _run_command(cmd: list[str], *, timeout: float) -> str:
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ScaleCheckError(f"Command not found: {cmd[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ScaleCheckError(f"Command timed out after {timeout}s: {' '.join(cmd)}") from exc

    if result.returncode != 0:
        stderr = result.stderr.strip() or "<no stderr>"
        raise ScaleCheckError(
            f"Command failed (exit {result.returncode}): {' '.join(cmd)}: {stderr}"
        )
    return result.stdout + result.stderr


def list_running_containers(
    service: str,
    *,
    compose_file: str | None,
    timeout: float,
) -> list[str]:
    cmd = [*_compose_base_cmd(compose_file), "ps", "--status", "running", "-q", service]
    output = _run_command(cmd, timeout=timeout)
    return [line.strip() for line in output.splitlines() if line.strip()]


def count_bff_request_logs(log_text: str) -> RequestCounts:
    demo_count = 0
    bootstrap_count = 0
    for line in log_text.splitlines():
        if DEMO_LOG_MARKER in line:
            demo_count += 1
        elif BOOTSTRAP_LOG_MARKER in line:
            bootstrap_count += 1
    return RequestCounts(demo=demo_count, bootstrap=bootstrap_count)


def read_bff_log_counts(
    container_ids: list[str],
    *,
    timeout: float,
) -> dict[str, RequestCounts]:
    counts: dict[str, RequestCounts] = {}
    for cid in container_ids:
        output = _run_command(["docker", "logs", cid], timeout=timeout)
        counts[cid] = count_bff_request_logs(output)
    return counts


def compute_deltas(
    before: dict[str, RequestCounts],
    after: dict[str, RequestCounts],
) -> dict[str, RequestCounts]:
    deltas: dict[str, RequestCounts] = {}
    for cid, end in after.items():
        start = before.get(cid, RequestCounts(demo=0, bootstrap=0))
        deltas[cid] = RequestCounts(
            demo=end.demo - start.demo,
            bootstrap=end.bootstrap - start.bootstrap,
        )
    return deltas


def _request_json(
    opener: urllib.request.OpenerDirector,
    *,
    method: str,
    url: str,
    timeout: float,
) -> tuple[int, Any]:
    data = b"" if method == "POST" else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Accept": "application/json"},
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = int(resp.status)
            raw_body = resp.read()
    except urllib.error.HTTPError as exc:
        body_text = exc.read().decode("utf-8", errors="replace")[:300]
        raise ScaleCheckError(f"{method} {url} returned HTTP {exc.code}: {body_text}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ScaleCheckError(f"{method} {url} failed: {exc}") from exc

    try:
        parsed = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ScaleCheckError(f"{method} {url} returned invalid JSON: {exc}") from exc
    return status, parsed


def _assert_demo_user(user: Any, *, context: str, expected_id: str | None = None) -> str:
    if not isinstance(user, dict):
        raise ScaleCheckError(f"{context}: expected user object, got {type(user).__name__}")
    user_id = user.get("id")
    email = user.get("email")
    if not isinstance(user_id, str) or not user_id.strip():
        raise ScaleCheckError(f"{context}: user.id is missing or empty")
    if email != DEMO_EMAIL:
        raise ScaleCheckError(f"{context}: expected email {DEMO_EMAIL!r}, got {email!r}")
    if expected_id is not None and user_id != expected_id:
        raise ScaleCheckError(
            f"{context}: user.id mismatch (expected {expected_id}, got {user_id})"
        )
    return user_id


def run_http_checks(
    base_url: str,
    *,
    requests_count: int,
    timeout: float,
) -> str:
    normalized_base = base_url.rstrip("/")
    cookie_jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(cookie_jar),
    )

    demo_url = f"{normalized_base}/bff/auth/demo"
    status, payload = _request_json(opener, method="POST", url=demo_url, timeout=timeout)
    if status != 200:
        raise ScaleCheckError(f"POST {demo_url} returned HTTP {status}, expected 200")
    demo_user_id = _assert_demo_user(payload, context="POST /bff/auth/demo")

    has_session_cookie = any(cookie.name == SESSION_COOKIE_NAME for cookie in cookie_jar)
    if not has_session_cookie:
        raise ScaleCheckError(f"POST {demo_url} did not store a {SESSION_COOKIE_NAME!r} cookie")

    bootstrap_url = f"{normalized_base}/bff/bootstrap"
    for index in range(1, requests_count + 1):
        status, payload = _request_json(opener, method="GET", url=bootstrap_url, timeout=timeout)
        if status != 200:
            raise ScaleCheckError(
                f"GET {bootstrap_url} (#{index}) returned HTTP {status}, expected 200"
            )
        if not isinstance(payload, dict):
            raise ScaleCheckError(
                f"GET {bootstrap_url} (#{index}): expected JSON object, "
                f"got {type(payload).__name__}"
            )
        _assert_demo_user(
            payload.get("user"),
            context=f"GET /bff/bootstrap (#{index})",
            expected_id=demo_user_id,
        )

    return demo_user_id


def poll_log_deltas(
    container_ids: list[str],
    before: dict[str, RequestCounts],
    *,
    expected_bootstrap_requests: int,
    timeout: float,
) -> dict[str, RequestCounts]:
    deadline = time.monotonic() + LOG_POLL_TIMEOUT_SECONDS
    deltas = {cid: RequestCounts(demo=0, bootstrap=0) for cid in container_ids}
    while True:
        after = read_bff_log_counts(container_ids, timeout=timeout)
        deltas = compute_deltas(before, after)
        total_bootstrap = sum(entry.bootstrap for entry in deltas.values())
        if total_bootstrap >= expected_bootstrap_requests:
            return deltas
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return deltas
        time.sleep(min(LOG_POLL_INTERVAL_SECONDS, remaining))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify demo sign-in and bootstrap across scaled bff and api replicas."
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("SCALE_BASE_URL", "http://127.0.0.1:8080"),
        help="App base URL (default: SCALE_BASE_URL or http://127.0.0.1:8080).",
    )
    parser.add_argument(
        "--requests",
        type=int,
        default=20,
        help="Number of GET /bff/bootstrap requests to send (default: 20).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Timeout in seconds for each HTTP request and Docker command (default: 10.0).",
    )
    parser.add_argument(
        "--expected-bff",
        type=int,
        default=2,
        help="Minimum running bff replicas that must handle requests (default: 2).",
    )
    parser.add_argument(
        "--expected-api",
        type=int,
        default=2,
        help="Minimum running api replicas required (default: 2).",
    )
    parser.add_argument(
        "--compose-file",
        default=None,
        help="Optional docker compose file path passed via -f.",
    )
    args = parser.parse_args(argv)
    if args.requests < 1:
        parser.error("--requests must be >= 1")
    if args.timeout <= 0:
        parser.error("--timeout must be > 0")
    if args.expected_bff < 1:
        parser.error("--expected-bff must be >= 1")
    if args.expected_api < 1:
        parser.error("--expected-api must be >= 1")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        bff_ids = list_running_containers(
            "bff",
            compose_file=args.compose_file,
            timeout=args.timeout,
        )
        api_ids = list_running_containers(
            "api",
            compose_file=args.compose_file,
            timeout=args.timeout,
        )
        if len(bff_ids) < args.expected_bff:
            raise ScaleCheckError(
                f"Expected at least {args.expected_bff} running bff containers, "
                f"found {len(bff_ids)}."
            )
        if len(api_ids) < args.expected_api:
            raise ScaleCheckError(
                f"Expected at least {args.expected_api} running api containers, "
                f"found {len(api_ids)}."
            )

        before = read_bff_log_counts(bff_ids, timeout=args.timeout)
        run_http_checks(
            args.base_url,
            requests_count=args.requests,
            timeout=args.timeout,
        )
        deltas = poll_log_deltas(
            bff_ids,
            before,
            expected_bootstrap_requests=args.requests,
            timeout=args.timeout,
        )

        total_bootstrap = sum(entry.bootstrap for entry in deltas.values())
        if total_bootstrap < args.requests:
            raise ScaleCheckError(
                f"Expected at least {args.requests} new bootstrap log entries across bff "
                f"containers, found {total_bootstrap}."
            )

        active_bff = [cid for cid in bff_ids if deltas[cid].total >= 1]
        if len(active_bff) < args.expected_bff:
            details = ", ".join(
                f"{cid[:12]}={deltas[cid].demo} demo/{deltas[cid].bootstrap} bootstrap"
                for cid in bff_ids
            )
            raise ScaleCheckError(
                f"Expected at least {args.expected_bff} bff containers to handle requests, "
                f"but only {len(active_bff)} did ({details})."
            )

        print(f"Base URL: {args.base_url}")
        print(f"Running replicas: bff={len(bff_ids)}, api={len(api_ids)}")
        print(f"Demo sign-in: OK ({DEMO_EMAIL})")
        print(f"Bootstrap requests: {args.requests}/{args.requests} returned 200 with demo user")
        for cid in bff_ids:
            entry = deltas[cid]
            print(
                f"  bff {cid[:12]}: handled {entry.total} requests "
                f"({entry.demo} demo, {entry.bootstrap} bootstrap)"
            )
        return 0
    except ScaleCheckError as exc:
        print(f"Scale check failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
