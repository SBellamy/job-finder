import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "check_review.py"
spec = importlib.util.spec_from_file_location("check_review", SCRIPT)
check_review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_review)

STARTED_AT = "2026-12-24T19:34:00Z"


def helpers(finished, unfinished=0):
    messages = []
    for index in range(finished + unfinished):
        messages.append(
            {"type": "system", "subtype": "task_started", "task_id": f"t{index}", "subagent_type": "general-purpose"}
        )
        if index < finished:
            messages.append(
                {"type": "system", "subtype": "task_notification", "task_id": f"t{index}", "status": "completed"}
            )
    return [*messages, {"type": "result", "subtype": "success", "is_error": False}]


def comment(login="claude[bot]", created_at="2026-12-24T19:38:00Z"):
    return {"user": {"login": login}, "created_at": created_at}


class CheckReviewTests(unittest.TestCase):
    def run_check(self, messages, comments):
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "log.json"
            if messages is not None:
                log.write_text(json.dumps(messages), encoding="utf-8")
            env = {"EXECUTION_FILE": str(log), "REPOSITORY": "o/r", "PR_NUMBER": "1", "STARTED_AT": STARTED_AT}
            with (
                patch.dict(os.environ, env),
                patch.object(check_review, "fetch_comments", return_value=comments),
                contextlib.redirect_stdout(output),
            ):
                return check_review.main(), output.getvalue()

    def test_finished_and_posted_review_passes(self):
        code, output = self.run_check(helpers(7), [comment()])
        self.assertEqual(code, 0, output)
        self.assertNotIn("::error", output)

    def test_abandoned_helpers_fail_even_with_a_comment(self):
        code, output = self.run_check(helpers(4, unfinished=2), [comment()])
        self.assertEqual(code, 1)
        self.assertIn("2 helper(s) unfinished", output)

    def test_comment_without_a_real_review_fails(self):
        code, output = self.run_check(helpers(1), [comment()])
        self.assertEqual(code, 1)
        self.assertIn("Only 1 review helper(s) finished", output)

    def test_only_a_new_comment_from_claude_counts(self):
        for comments in ([], [comment(created_at="2026-12-24T19:33:59Z")], [comment(login="SBellamy")]):
            with self.subTest(comments=comments):
                code, output = self.run_check(helpers(7), comments)
                self.assertEqual(code, 1)
                self.assertIn("posted no review", output)

    def test_failed_helper_is_not_a_finished_one_but_can_be_replaced(self):
        for total, expected in ((4, 1), (5, 0)):
            with self.subTest(total=total):
                messages = helpers(total)
                messages[-2]["status"] = "failed"
                code, output = self.run_check(messages, [comment()])
                self.assertEqual(code, expected, output)
                self.assertIn("unfinished: 0", output)

    def test_skipped_action_fails_and_says_why(self):
        code, output = self.run_check(None, [])
        self.assertEqual(code, 1)
        self.assertIn("did not run", output)


if __name__ == "__main__":
    unittest.main()
