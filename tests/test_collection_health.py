"""Collection health: a run only counts as fresh when it actually refreshed data."""
from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import boto3
from moto import mock_aws

from job_finder.api import get_freshness
from job_finder.collector import collect_sources
from job_finder.lambda_handlers import _emit_crawl_metrics
from job_finder.models import CrawlRunRecord, SourceConfig, classify_run_health
from job_finder.storage import DynamoJobRepository, LocalJsonRepository, LocalPayloadStore

ROOT = Path(__file__).resolve().parents[1]


def repository(directory: str) -> LocalJsonRepository:
    return LocalJsonRepository(f"{directory}/jobs.json", f"{directory}/runs.json", f"{directory}/sources.json")


def board(identifier: str) -> SourceConfig:
    return SourceConfig(company=identifier.title(), source_type="greenhouse", identifier=identifier)


def raw_job(identifier: str, number: int = 1) -> dict[str, object]:
    return {"source_job_id": f"{identifier}-{number}", "title": "Senior DevOps Engineer", "location_text": "Remote, United States",
            "description_text": "Own AWS infrastructure with Terraform.", "apply_url": f"https://boards.greenhouse.io/{identifier}/jobs/{number}"}


def fetcher(failing: set[str] = frozenset(), empty: set[str] = frozenset()):
    def fetch(source: SourceConfig):
        if source.identifier in failing:
            raise RuntimeError("HTTP Error 503: Service Unavailable")
        return {"_raw_body": "{}"}, [] if source.identifier in empty else [raw_job(source.identifier)]
    return fetch


def collect(repo: LocalJsonRepository, directory: str, identifiers: list[str], **outcomes) -> CrawlRunRecord:
    with patch("job_finder.collector.fetch_jobs", side_effect=fetcher(**outcomes)):
        return collect_sources([board(identifier) for identifier in identifiers], repo, LocalPayloadStore(f"{directory}/raw"))


def iso(hours_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours_ago)).replace(microsecond=0).isoformat()


def finished_run(run_id: str, hours_ago: float, **fields) -> CrawlRunRecord:
    run = CrawlRunRecord(run_id=run_id, started_at=iso(hours_ago + 0.1), finished_at=iso(hours_ago), **fields)
    run.health = classify_run_health(run)
    return run


class RunHealthClassificationTests(unittest.TestCase):
    def test_health_reflects_what_the_run_refreshed(self) -> None:
        cases = {
            "healthy": dict(run_status="completed", sources_succeeded=4, jobs_found=12),
            "partial": dict(run_status="completed_with_errors", sources_succeeded=3, sources_failed=1, jobs_found=9),
            "degraded": dict(run_status="completed_with_errors", sources_succeeded=1, sources_failed=3, jobs_found=4),
            "empty": dict(run_status="completed", sources_succeeded=4, sources_empty=4, jobs_found=0),
            "failed": dict(run_status="failed", sources_failed=4),
        }
        for expected, fields in cases.items():
            with self.subTest(expected):
                self.assertEqual(classify_run_health(CrawlRunRecord(run_id="r", started_at=iso(1), **fields)), expected)

    def test_exactly_half_failing_is_still_partial(self) -> None:
        run = CrawlRunRecord(run_id="r", started_at=iso(1), run_status="completed_with_errors",
                             sources_succeeded=2, sources_failed=2, jobs_found=5)
        self.assertEqual(classify_run_health(run), "partial")

    def test_running_and_skipped_runs_have_no_health(self) -> None:
        for status in ("running", "skipped"):
            self.assertEqual(classify_run_health(CrawlRunRecord(run_id="r", started_at=iso(1), run_status=status)), "")

    def test_legacy_records_keep_their_previous_freshness_meaning(self) -> None:
        base = {"run_id": "old", "started_at": iso(2), "finished_at": iso(1)}
        self.assertTrue(CrawlRunRecord.from_item({**base, "run_status": "completed"}).is_successful)
        self.assertTrue(CrawlRunRecord.from_item({**base, "run_status": "completed_with_errors"}).is_successful)
        self.assertFalse(CrawlRunRecord.from_item({**base, "run_status": "failed"}).is_successful)
        self.assertFalse(CrawlRunRecord.from_item({**base, "run_status": "skipped"}).is_successful)
        self.assertFalse(CrawlRunRecord.from_item({"run_id": "r", "started_at": iso(1), "run_status": "running"}).is_successful)


class CollectorRunHealthTests(unittest.TestCase):
    def test_mostly_failed_run_is_degraded_and_does_not_refresh_freshness(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            run = collect(repo, directory, ["a", "b", "c", "d"], failing={"b", "c", "d"})

            self.assertEqual(run.run_status, "completed_with_errors")
            self.assertEqual(run.health, "degraded")
            self.assertEqual((run.sources_selected, run.sources_succeeded, run.sources_failed), (4, 1, 3))
            self.assertEqual(run.pages_checked, 4)
            freshness = get_freshness(repo, {})
            self.assertFalse(freshness["ok"])
            self.assertIsNone(freshness["latest_run"])
            self.assertEqual(freshness["latest_attempt"]["run_id"], run.run_id)
            self.assertEqual(freshness["latest_attempt"]["health"], "degraded")

    def test_run_with_a_minority_of_failures_is_partial_and_fresh(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            run = collect(repo, directory, ["a", "b", "c", "d"], failing={"d"})

            self.assertEqual(run.health, "partial")
            self.assertTrue(get_freshness(repo, {})["ok"])

    def test_every_board_answering_empty_is_not_a_fresh_crawl(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            run = collect(repo, directory, ["a", "b"], empty={"a", "b"})

            self.assertEqual(run.run_status, "completed")
            self.assertEqual(run.health, "empty")
            self.assertEqual(run.sources_empty, 2)
            self.assertFalse(get_freshness(repo, {})["ok"])

    def test_one_empty_board_among_productive_ones_is_healthy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            run = collect(repo, directory, ["a", "b", "c"], empty={"c"})

            self.assertEqual(run.health, "healthy")
            self.assertEqual((run.sources_succeeded, run.sources_empty), (3, 1))
            self.assertTrue(get_freshness(repo, {})["ok"])

    def test_all_failed_run_is_failed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            run = collect(repo, directory, ["a", "b"], failing={"a", "b"})

            self.assertEqual((run.run_status, run.health), ("failed", "failed"))
            self.assertIsNone(repo.latest_crawl_run())
            self.assertEqual(repo.latest_crawl_run(successful_only=False).run_id, run.run_id)

    def test_skipped_run_is_not_reported_as_an_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            self.assertTrue(repo.acquire_collector_lock(lock_id="other", expires_at_epoch=int(datetime.now(UTC).timestamp()) + 600))
            run = collect(repo, directory, ["a"])

            self.assertEqual((run.run_status, run.health), ("skipped", ""))
            self.assertIsNone(repo.latest_crawl_run(successful_only=False))

    def test_deadline_deferral_is_counted_but_not_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            clock = [1000.0]

            def fetch(source: SourceConfig):
                clock[0] += 800
                return {"_raw_body": "{}"}, [raw_job(source.identifier)]

            with patch("job_finder.collector.time.monotonic", side_effect=lambda: clock[0]), \
                    patch("job_finder.collector.fetch_jobs", side_effect=fetch):
                run = collect_sources([board("a"), board("b"), board("c")], repo, LocalPayloadStore(f"{directory}/raw"),
                                      deadline=clock[0] + 900)

            self.assertEqual((run.sources_succeeded, run.sources_deferred, run.sources_failed), (1, 2, 0))
            self.assertEqual(run.health, "healthy")


class FreshnessReportTests(unittest.TestCase):
    def test_newer_failed_attempt_is_reported_alongside_older_successful_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            repo.record_crawl_run(finished_run("run-good", 10, run_status="completed", sources_succeeded=5, jobs_found=20))
            repo.record_crawl_run(finished_run("run-bad", 1, run_status="completed_with_errors",
                                               sources_succeeded=1, sources_failed=4, jobs_found=2))

            freshness = get_freshness(repo, {"max_age_hours": "24"})
            self.assertTrue(freshness["ok"])
            self.assertEqual(freshness["latest_run"]["run_id"], "run-good")
            self.assertEqual(freshness["latest_attempt"]["run_id"], "run-bad")
            self.assertEqual(freshness["latest_attempt"]["health"], "degraded")

    def test_back_to_back_runs_finishing_in_the_same_second_report_the_newer_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            good = finished_run("run-good", 0, run_status="completed", sources_succeeded=2, jobs_found=3)
            bad = finished_run("run-bad", 0, run_status="completed_with_errors", sources_succeeded=1, sources_failed=3, jobs_found=1)
            bad.started_at = good.finished_at
            bad.finished_at = good.finished_at
            repo.record_crawl_run(good)
            repo.record_crawl_run(bad)

            self.assertEqual(repo.latest_crawl_run(successful_only=False).run_id, "run-bad")
            self.assertEqual(repo.latest_crawl_run().run_id, "run-good")

    def test_source_summary_tracks_last_successful_fetch_per_board(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            collect(repo, directory, ["fresh", "failing"])
            collect(repo, directory, ["failing"], failing={"failing"})
            for identifier, days in (("overdue", 6), ("blocked", 9)):
                repo.upsert_source(board(identifier))
                repo.record_source_result(board(identifier), was_success=True, jobs_found=1)
            items = repo._read_json(repo.sources_path)
            for item in items:
                if item["identifier"] in {"overdue", "blocked"}:
                    item["last_success_at"] = iso(24 * (6 if item["identifier"] == "overdue" else 9))
                if item["identifier"] == "blocked":
                    item["metadata"]["blocked"] = True
            repo._write_json(repo.sources_path, items)

            sources = get_freshness(repo, {"max_age_hours": "24"})["sources"]
            self.assertEqual(sources, {"tracked": 3, "fresh": 2, "overdue": 1, "failing": 1, "overdue_days": 5})


class CrawlMetricTests(unittest.TestCase):
    def emitted(self, run: CrawlRunRecord) -> dict[str, float]:
        calls: list[dict[str, object]] = []
        fake_boto3 = types.SimpleNamespace(client=lambda _name: types.SimpleNamespace(put_metric_data=lambda **kwargs: calls.append(kwargs)))
        with patch.dict(sys.modules, {"boto3": fake_boto3}):
            _emit_crawl_metrics(run)
        return {metric["MetricName"]: metric["Value"] for metric in calls[0]["MetricData"]}  # type: ignore[index]

    def test_only_successful_runs_feed_the_freshness_alarm(self) -> None:
        partial = finished_run("p", 0, run_status="completed_with_errors", sources_succeeded=3, sources_failed=1, jobs_found=5)
        degraded = finished_run("d", 0, run_status="completed_with_errors", sources_succeeded=1, sources_failed=3, jobs_found=5)
        empty = finished_run("e", 0, run_status="completed", sources_succeeded=3, jobs_found=0)
        self.assertEqual(self.emitted(partial)["SuccessfulCrawls"], 1)
        self.assertEqual(self.emitted(partial)["SourcesFailed"], 1)
        for run in (degraded, empty):
            self.assertNotIn("SuccessfulCrawls", self.emitted(run))

    def test_alarm_watches_the_metric_the_collector_emits(self) -> None:
        main_tf = (ROOT / "infra/terraform/main.tf").read_text()
        alarm = main_tf.split('resource "aws_cloudwatch_metric_alarm" "collector_freshness"', 1)[1].split("\n}\n", 1)[0]
        self.assertIn('metric_name         = "SuccessfulCrawls"', alarm)
        self.assertIn('treat_missing_data  = "breaching"', alarm)


@mock_aws
class DynamoRunLookupTests(unittest.TestCase):
    def test_dynamo_latest_run_honours_health_and_skips_the_lock_item(self) -> None:
        with patch.dict(os.environ, {"AWS_DEFAULT_REGION": "us-east-1"}):
            resource = boto3.resource("dynamodb", region_name="us-east-1")
            resource.create_table(TableName="runs", KeySchema=[{"AttributeName": "run_id", "KeyType": "HASH"}],
                                  AttributeDefinitions=[{"AttributeName": "run_id", "AttributeType": "S"}], BillingMode="PAY_PER_REQUEST")
            repo = DynamoJobRepository("jobs", "runs", "sources")
            repo.record_crawl_run(finished_run("run-good", 5, run_status="completed", sources_succeeded=2, jobs_found=3))
            repo.record_crawl_run(finished_run("run-empty", 1, run_status="completed", sources_succeeded=2, jobs_found=0))
            self.assertTrue(repo.acquire_collector_lock(lock_id="x", expires_at_epoch=int(datetime.now(UTC).timestamp()) + 60))

            self.assertEqual(repo.latest_crawl_run().run_id, "run-good")
            self.assertEqual(repo.latest_crawl_run(successful_only=False).run_id, "run-empty")


if __name__ == "__main__":
    unittest.main()
