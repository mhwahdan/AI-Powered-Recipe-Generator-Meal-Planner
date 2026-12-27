"""Verify the real worker container completes a meal plan job (AC-PLAN-11).

Standard library only. Reads DEMO_ACCESS_TOKEN from the environment and never prints it.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any, NoReturn

DEFAULT_BASE_URL = "http://127.0.0.1:8080"
REQUEST_TIMEOUT_SECONDS = 10.0
WAIT_TIMEOUT_SECONDS = 60.0
POLL_INTERVAL_SECONDS = 1.0


def fail(message: str) -> NoReturn:
    print(f"Meal plan worker check failed: {message}", file=sys.stderr)
    sys.exit(1)


def _request_json(
    method: str,
    url: str,
    *,
    token: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
            status = int(resp.status)
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        raw = exc.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        fail(f"{method} {url} failed: {exc}")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        fail(f"{method} {url} returned invalid JSON (HTTP {status}): {exc}")
    if not isinstance(parsed, dict):
        fail(f"{method} {url} returned {type(parsed).__name__} (HTTP {status})")
    return status, parsed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    base_url = parser.parse_args().base_url.rstrip("/")

    token = os.environ.get("DEMO_ACCESS_TOKEN", "").strip()
    if not token:
        fail("DEMO_ACCESS_TOKEN environment variable is missing or empty")

    deadline = time.monotonic() + WAIT_TIMEOUT_SECONDS

    # Wait for any active job left behind by Schemathesis, then start our own.
    job: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        active_status, active_body = _request_json(
            "GET", f"{base_url}/api/jobs/active", token=token
        )
        if active_status != 200:
            fail(f"GET /api/jobs/active returned HTTP {active_status}")
        if active_body.get("job") is not None:
            time.sleep(POLL_INTERVAL_SECONDS)
            continue

        start_status, start_body = _request_json(
            "POST",
            f"{base_url}/api/meal-plans/generate",
            token=token,
            payload={"ingredients": ["tomato", "lentils"], "dietary_preferences": ["vegan"]},
        )
        if start_status == 409 and start_body.get("code") == "job_in_progress":
            time.sleep(POLL_INTERVAL_SECONDS)
            continue
        if start_status != 202:
            fail(f"POST /api/meal-plans/generate returned HTTP {start_status}")
        job = start_body
        break

    if job is None:
        fail("timed out waiting for previous job to clear before starting a new meal plan")

    job_id = job.get("id")
    if not isinstance(job_id, str) or not job_id:
        fail("POST /api/meal-plans/generate did not return a valid job id")

    while time.monotonic() < deadline:
        status_code, body = _request_json("GET", f"{base_url}/api/jobs/{job_id}", token=token)
        if status_code != 200:
            fail(f"GET /api/jobs/{job_id} returned HTTP {status_code}")
        job_status = body.get("status")
        if job_status == "succeeded":
            if not body.get("meal_plan_id"):
                fail(f"job {job_id} succeeded without meal_plan_id")
            if body.get("error") is not None:
                fail(f"job {job_id} succeeded with unexpected error field")
            print(f"Meal plan job {job_id} succeeded with meal_plan_id={body['meal_plan_id']}")
            return
        if job_status == "failed":
            err = body.get("error") or {}
            code = err.get("code", "unknown") if isinstance(err, dict) else "unknown"
            fail(f"job {job_id} failed with code={code}")
        time.sleep(POLL_INTERVAL_SECONDS)

    fail(f"job {job_id} did not finish within {WAIT_TIMEOUT_SECONDS:.0f}s")


if __name__ == "__main__":
    main()
