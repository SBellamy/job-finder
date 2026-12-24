"""Check a deployed release without printing its URLs or any response body.

Read-only and signed out: it checks that private routes refuse anonymous requests,
so it cannot see whether stored data loads. Expects API_BASE_URL and DASHBOARD_URL; run from the repository root.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PRIVATE_ROUTES = (
    ("GET", "/health/freshness"),
    ("GET", "/jobs?limit=1"),
    ("GET", "/jobs/export?limit=1"),
    ("GET", "/jobs/smoke-test"),
    ("GET", "/digest?limit=1"),
    ("GET", "/sources"),
    ("POST", "/sources"),
    ("PATCH", "/jobs/smoke-test"),
    ("PATCH", "/sources/smoke-test"),
)
ASSETS = ("index.html", "styles.css", "app.js", "auth.js", "theme.js")


def fetch(url: str, method: str = "GET", headers: dict[str, str] | None = None) -> tuple[int, bytes, dict[str, str]]:
    request = urllib.request.Request(url, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=35) as response:
            return response.status, response.read(), {k.lower(): v for k, v in response.headers.items()}
    except urllib.error.HTTPError as error:
        return error.code, b"", {}
    except OSError as error:
        # The message can name the host, so report only the type.
        print(f"  {type(error).__name__}")
        return 0, b"", {}


def run_checks(api: str, dashboard: str, frontend: Path) -> list[str]:
    failures: list[str] = []

    def check(name: str, passed: bool) -> None:
        print(f"{'ok  ' if passed else 'FAIL'} {name}")
        if not passed:
            failures.append(name)

    status, _, _ = fetch(api + "/health")
    check("GET /health returns 200", status == 200)
    for method, path in PRIVATE_ROUTES:
        status, _, _ = fetch(api + path, method=method)
        check(f"{method} {path} is refused without sign-in", status == 401)

    _, _, headers = fetch(
        api + "/sources",
        method="OPTIONS",
        headers={"Origin": dashboard, "Access-Control-Request-Method": "POST",
                 "Access-Control-Request-Headers": "authorization,content-type"},
    )
    check("CORS allows POST /sources from the dashboard", headers.get("access-control-allow-origin") in (dashboard, "*"))
    check("CORS allows the sign-in header", "authorization" in headers.get("access-control-allow-headers", "").lower())

    for asset in ASSETS:
        status, body, _ = fetch(f"{dashboard}/{asset}")
        check(f"dashboard serves this release's {asset}", status == 200 and body == (frontend / asset).read_bytes())

    status, body, _ = fetch(f"{dashboard}/config.json")
    config = json.loads(body) if status == 200 else {}
    check("dashboard points at the deployed API", config.get("apiBaseUrl", "").rstrip("/") == api)
    check("dashboard asks for sign-in", bool((config.get("auth") or {}).get("clientId")))
    return failures


def main() -> int:
    api = os.environ["API_BASE_URL"].rstrip("/")
    dashboard = os.environ["DASHBOARD_URL"].rstrip("/")
    for attempt in range(1, 4):
        failures = run_checks(api, dashboard, Path("frontend"))
        if not failures:
            return 0
        if attempt < 3:
            print(f"retrying after attempt {attempt}")
            time.sleep(15)
    print(f"{len(failures)} check(s) failed")
    return 1


if __name__ == "__main__":
    sys.exit(main())
