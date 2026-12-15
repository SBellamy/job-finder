"""Summarize a Terraform plan for a public log and reject out-of-scope changes.

Reads `terraform show -json` on stdin. The JSON contains private values, so this
prints only resource addresses, actions and the names of changed attributes.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

# Keep in step with the deploy role in infra/bootstrap/github.tf. Anything else
# (IAM, tables, buckets, CloudFront, API settings) is a manual admin change.
RELEASE_ACTIONS = {
    "aws_apigatewayv2_integration": {"create", "update", "delete"},
    "aws_apigatewayv2_route": {"create", "update", "delete"},
    "aws_cloudwatch_log_group": {"update"},
    "aws_cloudwatch_metric_alarm": {"create", "update", "delete"},
    "aws_lambda_function": {"update"},
    "aws_s3_object": {"create", "update", "delete"},
    "aws_scheduler_schedule": {"create", "update", "delete"},
}


def has_unknown(marker: Any) -> bool:
    """Unchanged nested blocks carry empty or false markers such as [{}]."""
    if isinstance(marker, dict):
        return any(map(has_unknown, marker.values()))
    if isinstance(marker, list):
        return any(map(has_unknown, marker))
    return bool(marker)


def changed_attributes(change: dict[str, Any]) -> list[str]:
    before = change.get("before") or {}
    after = change.get("after") or {}
    unknown = change.get("after_unknown") or {}
    names = set(before) | set(after) | set(unknown)
    return sorted(name for name in names if has_unknown(unknown.get(name)) or before.get(name) != after.get(name))


def review(plan: dict[str, Any]) -> dict[str, Any]:
    lines: list[str] = []
    rejected: list[str] = []
    frontend_changed = False

    for resource in plan.get("resource_changes", []):
        change = resource["change"]
        actions = set(change["actions"]) - {"no-op", "read"}
        importing = bool(change.get("importing"))
        moved = "previous_address" in resource
        if resource.get("mode") != "managed" or not (actions or importing or moved):
            continue

        label = "/".join(change["actions"]) + (" (import)" if importing else "") + (" (move)" if moved else "")
        detail = f": {', '.join(changed_attributes(change))}" if actions == {"update"} else ""
        lines.append(f"{label} `{resource['address']}`{detail}")

        allowed = RELEASE_ACTIONS.get(resource["type"], set())
        if importing or moved or not actions <= allowed:
            rejected.append(resource["address"])
        if resource["type"] == "aws_s3_object" and actions:
            frontend_changed = True

    drift = sorted({item["address"] for item in plan.get("resource_drift", [])})
    return {"lines": lines, "rejected": rejected, "frontend_changed": frontend_changed, "drift": drift}


def main() -> int:
    result = review(json.load(sys.stdin))
    report = ["## Release plan", ""]
    report += [f"- {line}" for line in result["lines"]] or ["No resource changes."]
    if result["drift"]:
        report += ["", "Changed outside Terraform since the last apply:", ""]
        report += [f"- `{address}`" for address in result["drift"]]
    if result["rejected"]:
        report += ["", "**Blocked.** These need a manual apply by an administrator (see the runbook):", ""]
        report += [f"- `{address}`" for address in result["rejected"]]

    text = "\n".join(report) + "\n"
    print(text)
    for variable, content in (
        ("GITHUB_STEP_SUMMARY", text),
        ("GITHUB_OUTPUT", f"frontend_changed={str(result['frontend_changed']).lower()}\n"),
    ):
        if os.environ.get(variable):
            with open(os.environ[variable], "a", encoding="utf-8") as handle:
                handle.write(content)
    return 1 if result["rejected"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
