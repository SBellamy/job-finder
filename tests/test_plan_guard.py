import contextlib
import importlib.util
import io
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "plan_guard.py"
spec = importlib.util.spec_from_file_location("plan_guard", SCRIPT)
plan_guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plan_guard)


def change(kind, actions, before=None, after=None, mode="managed", **extra):
    return {
        "address": f"{kind}.example",
        "type": kind,
        "mode": mode,
        "change": {"actions": actions, "before": before, "after": after, **extra},
    }


class PlanGuardTests(unittest.TestCase):
    def test_application_release_is_allowed(self):
        result = plan_guard.review(
            {
                "resource_changes": [
                    change("aws_lambda_function", ["update"], {"source_code_hash": "a"}, {"source_code_hash": "b"}),
                    change("aws_s3_object", ["update"], {"etag": "a"}, {"etag": "b"}),
                    change("aws_dynamodb_table", ["no-op"]),
                    change("aws_iam_policy_document", ["read"], mode="data"),
                ]
            }
        )
        self.assertEqual(result["rejected"], [])
        self.assertTrue(result["frontend_changed"])
        self.assertEqual(len(result["lines"]), 2)

    def test_code_only_release_does_not_invalidate_the_dashboard(self):
        result = plan_guard.review({"resource_changes": [change("aws_lambda_function", ["update"], {}, {})]})
        self.assertFalse(result["frontend_changed"])

    def test_out_of_scope_changes_are_rejected(self):
        cases = [
            change("aws_iam_role_policy", ["update"], {}, {}),
            change("aws_dynamodb_table", ["update"], {}, {}),
            change("aws_dynamodb_table", ["delete", "create"], {}, {}),
            change("aws_lambda_function", ["delete", "create"], {}, {}),
            change("aws_lambda_function", ["create"], None, {}),
            change("aws_s3_bucket", ["delete"], {}, None),
            change("aws_cloudfront_distribution", ["update"], {}, {}),
            change("aws_lambda_function", ["no-op"], {}, {}, importing={"id": "x"}),
            {**change("aws_lambda_function", ["no-op"], {}, {}), "previous_address": "aws_lambda_function.old"},
        ]
        for case in cases:
            with self.subTest(type=case["type"], actions=case["change"]["actions"]):
                self.assertEqual(plan_guard.review({"resource_changes": [case]})["rejected"], [case["address"]])

    def test_output_names_attributes_but_never_values(self):
        plan = {
            "resource_changes": [
                change(
                    "aws_lambda_function",
                    ["update"],
                    {"environment": [{"variables": {"P": "old-secret"}}], "timeout": 30},
                    {"environment": [{"variables": {"P": "new-secret"}}], "timeout": 30},
                    after_unknown={"last_modified": True, "tracing_config": [{}], "architectures": [False]},
                )
            ],
            "resource_drift": [change("aws_s3_bucket", ["update"], {"tags": "drift-secret"}, {"tags": ""})],
            "variables": {"search_profile": {"value": "variable-secret"}},
        }
        output = io.StringIO()
        with (
            patch("sys.stdin", io.StringIO(json.dumps(plan))),
            patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": "", "GITHUB_OUTPUT": ""}),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(plan_guard.main(), 0)
        self.assertIn(": environment, last_modified\n", output.getvalue())
        self.assertNotIn("timeout", output.getvalue())
        self.assertNotIn("secret", output.getvalue())


if __name__ == "__main__":
    unittest.main()
