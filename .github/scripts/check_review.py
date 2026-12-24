"""Fail when a Claude pull request review did not finish or posted nothing.

The review action can report success after abandoning its own review
(anthropics/claude-code-action#1646). Expects EXECUTION_FILE, REPOSITORY,
PR_NUMBER, STARTED_AT and a GH_TOKEN that can read the pull request. The log is
public, so this prints only counts.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

REVIEWER = "claude[bot]"
# The code-review plugin prepares with three helpers before its reviewers start,
# so fewer than four finished helpers means nothing reviewed the change.
MIN_FINISHED_HELPERS = 4


def helper_counts(messages: list[dict[str, Any]]) -> tuple[int, int]:
    """Return how many helper agents completed, and how many never reported back."""
    started: set[str] = set()
    ended: dict[str, str] = {}
    for message in messages:
        if message.get("type") != "system":
            continue
        if message.get("subtype") == "task_started" and message.get("subagent_type"):
            started.add(message["task_id"])
        elif message.get("subtype") == "task_notification":
            ended[message["task_id"]] = message.get("status", "")
    return sum(ended.get(task) == "completed" for task in started), len(started - ended.keys())


def posted_since(comments: list[dict[str, Any]], started_at: str) -> int:
    # GitHub timestamps share one UTC format, so they sort as text.
    return sum(
        (comment.get("user") or {}).get("login") == REVIEWER and comment["created_at"] >= started_at
        for comment in comments
    )


def problems(messages: list[dict[str, Any]], posted: int) -> list[str]:
    finished, unfinished = helper_counts(messages)
    print(f"Review helpers finished: {finished}; unfinished: {unfinished}; comments posted: {posted}")
    found = []
    if unfinished:
        found.append(f"The review ended with {unfinished} helper(s) unfinished.")
    if finished < MIN_FINISHED_HELPERS:
        found.append(f"Only {finished} review helper(s) finished; a full review needs at least {MIN_FINISHED_HELPERS}.")
    if not posted:
        found.append("Claude posted no review on this pull request during this run.")
    return found


def fetch_comments(repository: str, number: str, started_at: str) -> list[dict[str, Any]]:
    comments: list[dict[str, Any]] = []
    for kind in ("issues", "pulls"):
        # One page is enough: `since` leaves only comments from this run.
        path = f"repos/{repository}/{kind}/{number}/comments?per_page=100&since={started_at}"
        page = subprocess.run(["gh", "api", path], check=True, stdout=subprocess.PIPE, text=True, timeout=60)
        comments.extend(json.loads(page.stdout))
    return comments


def main() -> int:
    log = os.environ.get("EXECUTION_FILE", "")
    if not log or not Path(log).is_file():
        found = [
            "Claude did not run, so this pull request was not reviewed. "
            "That is expected when it changes the review workflow: the action skips it until the change is merged."
        ]
    else:
        messages = json.loads(Path(log).read_text(encoding="utf-8"))
        started_at = os.environ["STARTED_AT"]
        comments = fetch_comments(os.environ["REPOSITORY"], os.environ["PR_NUMBER"], started_at)
        found = problems(messages, posted_since(comments, started_at))
    for problem in found:
        print(f"::error title=Not reviewed::{problem}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
