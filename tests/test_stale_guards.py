"""Regressions for issues that made open jobs look stale or let wrong jobs through."""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from job_finder.api import create_source, get_freshness
from job_finder.collector import DEADLINE_MARGIN_SECONDS, build_job_record, collect_sources, resolve_sources
from job_finder.models import DiscoverySettings, SourceConfig
from job_finder.normalize import classify_us_location
from job_finder.storage import LocalJsonRepository, LocalPayloadStore

TRANSIENT = "Acme Corp (greenhouse:acme): <urlopen error timed out>"
GONE = "Acme Corp (greenhouse:acme): HTTP Error 404: Not Found"


def repository(directory: str) -> LocalJsonRepository:
    return LocalJsonRepository(f"{directory}/jobs.json", f"{directory}/runs.json", f"{directory}/sources.json")


def seeded(company: str = "Acme Corp", identifier: str = "acme") -> SourceConfig:
    return SourceConfig(company=company, source_type="greenhouse", identifier=identifier,
                        metadata={"seeded": True, "status": "manual", "priority": 75})


def discovered(identifier: str = "acme") -> SourceConfig:
    return SourceConfig(company=identifier, source_type="greenhouse", identifier=identifier,
                        careers_url=f"https://boards.greenhouse.io/{identifier}",
                        metadata={"discovered_from": f"https://boards.greenhouse.io/{identifier}"})


def raw_job(job_id: str = "1", location: str = "Remote, United States") -> dict[str, object]:
    return {"source_job_id": job_id, "title": "Senior DevOps Engineer", "location_text": location,
            "description_text": "Own AWS cloud infrastructure with Terraform and Ansible. Build CI/CD deployment pipelines.",
            "apply_url": f"https://boards.greenhouse.io/acme/jobs/{job_id}"}


class FollowedSourceFailureTests(unittest.TestCase):
    def test_followed_board_survives_transient_failures_and_stays_scheduled(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            repo.upsert_source(seeded())
            for _ in range(3):
                repo.record_source_result(seeded(), was_success=False, error_message=TRANSIENT, disable_after_errors=2)
            record = repo.get_source_record("greenhouse::acme")
            self.assertEqual(record.status, "manual")
            self.assertEqual(record.error_count, 3)
            selected = resolve_sources([], DiscoverySettings(enabled=False), repo)
            self.assertIn("acme", [source.identifier for source in selected])

    def test_followed_board_is_dead_when_the_ats_says_it_is_gone(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            repo.upsert_source(seeded())
            repo.record_source_result(seeded(), was_success=False, error_message=GONE)
            self.assertEqual(repo.get_source_record("greenhouse::acme").status, "dead")

    def test_discovered_board_still_ages_out_after_repeated_failures(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            repo.upsert_source(discovered())
            repo.record_source_result(discovered(), was_success=False, error_message=TRANSIENT, disable_after_errors=2)
            self.assertEqual(repo.get_source_record("greenhouse::acme").status, "candidate")
            repo.record_source_result(discovered(), was_success=False, error_message=TRANSIENT, disable_after_errors=2)
            self.assertEqual(repo.get_source_record("greenhouse::acme").status, "dead")

    def test_board_name_containing_not_found_is_not_treated_as_gone(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            source = SourceConfig(company="Not Found Labs", source_type="lever", identifier="notfound")
            repo.upsert_source(source)
            repo.record_source_result(source, was_success=False, error_message="Not Found Labs (lever:notfound): HTTP Error 503: Service Unavailable")
            self.assertEqual(repo.get_source_record("lever::notfound").status, "candidate")

    def test_rediscovered_dead_followed_board_returns_as_manual(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            repo.upsert_source(seeded())
            repo.record_source_result(seeded(), was_success=False, error_message=GONE)
            repo.upsert_source(discovered())
            self.assertEqual(repo.get_source_record("greenhouse::acme").status, "manual")


class CatalogCompanyNameTests(unittest.TestCase):
    def test_rediscovery_keeps_the_seeded_company_name(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            repo.upsert_source(seeded())
            repo.upsert_source(discovered())
            self.assertEqual(repo.get_source_record("greenhouse::acme").company, "Acme Corp")

    def test_a_real_name_replaces_a_discovered_slug(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            repo.upsert_source(discovered())
            repo.upsert_source(seeded())
            self.assertEqual(repo.get_source_record("greenhouse::acme").company, "Acme Corp")

    def test_following_a_board_url_keeps_the_existing_name(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            repo.upsert_source(seeded())
            result = create_source(repo, {"url": "https://boards.greenhouse.io/acme/jobs/123"})
            self.assertEqual(result["item"]["company"], "Acme Corp")

    def test_scheduled_collection_keeps_job_source_identity_after_rediscovery(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            repo.upsert_source(seeded())
            with patch("job_finder.collector.discover_sources", return_value=[discovered()]), \
                    patch("job_finder.collector.fetch_jobs", return_value=({"_raw_body": "{}"}, [raw_job()])):
                collect_sources([], repo, LocalPayloadStore(f"{directory}/raw"), discovery_settings=DiscoverySettings(max_sources_per_run=5))
            job = repo.list_jobs(eligible_only=False)[0]
            self.assertEqual(job.source_name, "Acme Corp:acme")
            self.assertEqual(job.company, "Acme Corp")


class RemoteScopeGeographyTests(unittest.TestCase):
    def test_remote_in_an_unlisted_place_is_not_assumed_us(self) -> None:
        for location in ("Remote - London", "Remote - Toronto", "Remote, Lagos"):
            self.assertEqual(classify_us_location(location, "remote"), "unknown", location)

    def test_remote_in_another_named_country_is_non_us(self) -> None:
        for location in ("Remote - Ireland", "Remote, Argentina", "Remote - Portugal", "Remote - Israel"):
            self.assertEqual(classify_us_location(location, "remote"), "non_us", location)

    def test_generic_remote_scopes_remain_assumed(self) -> None:
        for location in ("Remote", "Remote -", "Remote - Anywhere", "Remote, Worldwide", "Remote - North America"):
            self.assertEqual(classify_us_location(location, "remote"), "assumed", location)

    def test_us_scopes_remain_confirmed(self) -> None:
        for location in ("Remote - United States", "Remote, Seattle, WA", "Remote - US; Remote - Ireland"):
            self.assertEqual(classify_us_location(location, "remote"), "confirmed", location)

    def test_foreign_remote_role_is_not_eligible(self) -> None:
        source = SourceConfig(company="Acme", source_type="greenhouse", identifier="acme")
        job = build_job_record(source, raw_job(location="Remote - Ireland"), None)
        self.assertFalse(job.is_eligible)
        self.assertLess(job.score, 30)


class CollectorDeadlineTests(unittest.TestCase):
    def test_run_stops_before_the_deadline_and_finishes_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            sources = [SourceConfig(company=f"Co{index}", source_type="greenhouse", identifier=f"co{index}") for index in range(3)]
            clock = [1000.0]
            deadline = clock[0] + 900

            def fetch(source: SourceConfig):
                clock[0] += 800  # The first board consumes most of the budget.
                return {"_raw_body": "{}"}, [raw_job(source.identifier)]

            with patch("job_finder.collector.time.monotonic", side_effect=lambda: clock[0]), \
                    patch("job_finder.collector.fetch_jobs", side_effect=fetch):
                run = collect_sources(sources, repo, LocalPayloadStore(f"{directory}/raw"), deadline=deadline)

            self.assertEqual(run.pages_checked, 1)
            self.assertEqual(run.run_status, "completed")
            self.assertIsNone(repo.get_source_record("greenhouse::co1"))
            runs = json.loads(Path(f"{directory}/runs.json").read_text())
            self.assertEqual([item["run_status"] for item in runs], ["completed"])
            self.assertTrue(repo.acquire_collector_lock(lock_id="next", expires_at_epoch=int(time.time()) + 60))
            self.assertGreater(DEADLINE_MARGIN_SECONDS, 60)

    def test_run_that_checks_no_boards_fails_and_does_not_refresh_freshness(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            deadline = time.monotonic() + DEADLINE_MARGIN_SECONDS - 1
            with patch("job_finder.collector.fetch_jobs") as fetch:
                run = collect_sources([seeded()], repo, LocalPayloadStore(f"{directory}/raw"), deadline=deadline)

            fetch.assert_not_called()
            self.assertEqual(run.pages_checked, 0)
            self.assertEqual(run.run_status, "failed")
            self.assertEqual(run.errors_count, 1)
            self.assertIsNone(repo.latest_crawl_run())
            self.assertFalse(get_freshness(repo, {})["ok"])
            self.assertTrue(repo.acquire_collector_lock(lock_id="next", expires_at_epoch=int(time.time()) + 60))

    def test_run_is_recorded_as_running_and_lock_outlives_the_function(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = repository(directory)
            observed: dict[str, object] = {}

            def fetch(_source: SourceConfig):
                observed["runs"] = json.loads(Path(f"{directory}/runs.json").read_text())
                observed["lock"] = json.loads(Path(f"{directory}/collector_lock.json").read_text())
                return {"_raw_body": "{}"}, [raw_job()]

            with patch("job_finder.collector.fetch_jobs", side_effect=fetch):
                collect_sources([seeded()], repo, LocalPayloadStore(f"{directory}/raw"), deadline=time.monotonic() + 900)

            self.assertEqual([item["run_status"] for item in observed["runs"]], ["running"])
            self.assertGreater(observed["lock"]["expires_at_epoch"] - time.time(), 900)
            self.assertEqual(len(json.loads(Path(f"{directory}/runs.json").read_text())), 1)

    def test_lambda_handler_passes_its_remaining_time(self) -> None:
        from job_finder import lambda_handlers

        captured: dict[str, object] = {}

        def fake_collect(*_args, **kwargs):
            captured.update(kwargs)
            from job_finder.models import CrawlRunRecord
            return CrawlRunRecord(run_id="run-test", started_at="2026-12-14T00:00:00+00:00", finished_at="2026-12-14T00:01:00+00:00")

        context = SimpleNamespace(get_remaining_time_in_millis=lambda: 600_000)
        with patch.object(lambda_handlers, "_repository_and_payload_store", return_value=(object(), object())), \
                patch.object(lambda_handlers, "collect_sources", side_effect=fake_collect), \
                patch.object(lambda_handlers, "_emit_crawl_metrics"):
            lambda_handlers.collector_handler({"sources": []}, context)

        remaining = captured["deadline"] - time.monotonic()
        self.assertTrue(590 < remaining <= 600, remaining)


if __name__ == "__main__":
    unittest.main()
