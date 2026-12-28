"""Verify demo sign-in and bootstrap work across multiple bff and api replicas.

Standard library only. Never prints cookies or tokens.
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any, NoReturn

DEFAULT_BASE_URL = "http://127.0.0.1:8080"
DEMO_EMAIL = "demo@example.com"
MIN_REPLICAS = 2
BOOTSTRAP_REQUESTS = 20
TIMEOUT_SECONDS = 10
CLOCK_SKEW_SECONDS = 5
REQUEST_LOG_MARKERS = ('"POST /bff/auth/demo HTTP/', '"GET /bff/bootstrap HTTP/')


def fail(message: str) -> NoReturn:
    print(f"Scale check failed: {message}", file=sys.stderr)
    sys.exit(1)


def run(cmd: list[str]) -> str:
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        fail(f"{' '.join(cmd)} failed: {exc}")
    if result.returncode != 0:
        detail = result.stderr.strip() or f"exit {result.returncode}"
        fail(f"{' '.join(cmd)} failed: {detail}")
    return result.stdout + result.stderr


def request_json(opener: urllib.request.OpenerDirector, method: str, url: str) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=b"" if method == "POST" else None,
        method=method,
        headers={"Accept": "application/json"},
    )
    try:
        with opener.open(req, timeout=TIMEOUT_SECONDS) as resp:
            status = int(resp.status)
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        fail(f"{method} {url} returned HTTP {exc.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        fail(f"{method} {url} failed: {exc}")
    if status != 200:
        fail(f"{method} {url} returned HTTP {status}, expected 200")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        fail(f"{method} {url} returned invalid JSON: {exc}")
    if not isinstance(data, dict):
        fail(f"{method} {url} returned {type(data).__name__}, expected object")
    return data


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    base_url = parser.parse_args().base_url.rstrip("/")

    # 1. Find running bff and api containers.
    bff_out = run(["docker", "compose", "ps", "--status", "running", "-q", "web-backend"])
    api_out = run(["docker", "compose", "ps", "--status", "running", "-q", "core-api"])
    bff_ids = [line.strip() for line in bff_out.splitlines() if line.strip()]
    api_ids = [line.strip() for line in api_out.splitlines() if line.strip()]
    if len(bff_ids) < MIN_REPLICAS or len(api_ids) < MIN_REPLICAS:
        fail(
            f"expected at least {MIN_REPLICAS} running bff and api replicas, "
            f"found bff={len(bff_ids)}, api={len(api_ids)}"
        )
    print(f"Running replicas: {len(bff_ids)} bff, {len(api_ids)} api")

    # 2. Sign in as the demo account and keep the session cookie.
    since = str(int(time.time()) - CLOCK_SKEW_SECONDS)
    cookies = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(cookies),
    )
    demo = request_json(opener, "POST", f"{base_url}/bff/auth/demo")
    demo_id = demo.get("id")
    if not isinstance(demo_id, str) or not demo_id or demo.get("email") != DEMO_EMAIL:
        fail("demo sign-in did not return the demo user")
    if not any(cookie.name == "session" for cookie in cookies):
        fail("demo sign-in did not set the session cookie")
    print(f"Demo sign-in: 200 ({DEMO_EMAIL})")

    # 3. Request /bff/bootstrap 20 times and confirm each returns the demo user.
    for i in range(1, BOOTSTRAP_REQUESTS + 1):
        user = request_json(opener, "GET", f"{base_url}/bff/bootstrap").get("user")
        if (
            not isinstance(user, dict)
            or user.get("id") != demo_id
            or user.get("email") != DEMO_EMAIL
        ):
            fail(f"bootstrap request {i} did not return the demo user")
    print(f"Bootstrap: {BOOTSTRAP_REQUESTS}/{BOOTSTRAP_REQUESTS} returned 200 ({DEMO_EMAIL})")

    # 4. Require that each bff container handled at least one request since the check started.
    idle: list[str] = []
    for cid in bff_ids:
        logs = run(["docker", "logs", "--since", since, cid])
        handled = sum(
            1 for line in logs.splitlines() if any(m in line for m in REQUEST_LOG_MARKERS)
        )
        print(f"bff {cid[:12]}: handled {handled} requests")
        if handled < 1:
            idle.append(cid[:12])
    if idle:
        fail(f"bff replicas handled 0 requests: {', '.join(idle)}")


if __name__ == "__main__":
    main()
