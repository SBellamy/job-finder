from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from job_finder.lambda_handlers import api_handler

spec = importlib.util.spec_from_file_location("smoke_test", ROOT / ".github" / "scripts" / "smoke_test.py")
smoke_test = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke_test)

PRIVATE_REQUESTS = [(method, path.split("?")[0]) for method, path in smoke_test.PRIVATE_ROUTES]


def request(method: str, path: str, claims: dict | None = None) -> dict:
    context: dict = {"http": {"method": method}}
    if claims is not None:
        context["authorizer"] = {"jwt": {"claims": claims}}
    return {"rawPath": path, "requestContext": context, "body": "{}"}


class LambdaAccessTests(unittest.TestCase):
    def test_private_routes_refuse_requests_without_verified_claims(self):
        for method, path in PRIVATE_REQUESTS:
            for claims in (None, {}, {"sub": ""}):
                with self.subTest(method=method, path=path, claims=claims), patch(
                    "job_finder.lambda_handlers._repository", side_effect=AssertionError("storage should not be reached")
                ):
                    response = api_handler(request(method, path, claims), None)
                    self.assertEqual(response["statusCode"], 401)
                    self.assertEqual(json.loads(response["body"]), {"error": "Sign in required"})

    def test_a_token_the_gateway_did_not_verify_is_not_trusted(self):
        event = request("GET", "/jobs")
        event["headers"] = {"authorization": "Bearer anything"}
        self.assertEqual(api_handler(event, None)["statusCode"], 401)

    def test_verified_claims_reach_the_application(self):
        with patch("job_finder.lambda_handlers._repository"), patch(
            "job_finder.lambda_handlers.list_sources", return_value={"items": [], "count": 0}
        ):
            response = api_handler(request("GET", "/sources", {"sub": "owner"}), None)
        self.assertEqual(response["statusCode"], 200)


class SmokeTestTests(unittest.TestCase):
    API, DASHBOARD = "https://api.example.com", "https://dashboard.example.com"

    def run_checks(self, *, anonymous_status: int, auth: dict | None, cors_headers: str = "authorization,content-type") -> list[str]:
        with tempfile.TemporaryDirectory() as directory:
            frontend = Path(directory)
            for asset in smoke_test.ASSETS:
                (frontend / asset).write_bytes(asset.encode())

            def fetch(url, method="GET", headers=None):
                if method == "OPTIONS":
                    return 204, b"", {"access-control-allow-origin": self.DASHBOARD, "access-control-allow-headers": cors_headers}
                if url == f"{self.API}/health":
                    return 200, b"{}", {}
                if url.startswith(self.API):
                    return anonymous_status, b"", {}
                name = url.rsplit("/", 1)[-1]
                if name == "config.json":
                    return 200, json.dumps({"apiBaseUrl": self.API, "auth": auth}).encode(), {}
                return 200, name.encode(), {}

            with patch.object(smoke_test, "fetch", fetch), contextlib.redirect_stdout(io.StringIO()):
                return smoke_test.run_checks(self.API, self.DASHBOARD, frontend)

    def test_a_closed_api_passes(self):
        self.assertEqual(self.run_checks(anonymous_status=401, auth={"clientId": "abc"}), [])

    def test_an_open_api_fails_every_private_route(self):
        failures = self.run_checks(anonymous_status=200, auth={"clientId": "abc"})
        self.assertEqual(len(failures), len(smoke_test.PRIVATE_ROUTES))

    def test_missing_sign_in_settings_fail(self):
        self.assertEqual(
            self.run_checks(anonymous_status=401, auth=None, cors_headers="content-type"),
            ["CORS allows the sign-in header", "dashboard asks for sign-in"],
        )


if __name__ == "__main__":
    unittest.main()
