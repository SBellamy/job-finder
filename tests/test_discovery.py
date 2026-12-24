"""Finding new boards: hiring threads, the fit check and the search report."""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from job_finder import collector
from job_finder.api import create_source, get_freshness
from job_finder.collector import collect_sources, resolve_sources
from job_finder.discovery import discover_sources, discover_urls_via_hn_hiring
from job_finder.models import CrawlRunRecord, DiscoverySettings, SourceConfig, stable_source_id
from job_finder.profile import SearchProfile
from job_finder.storage import DynamoJobRepository, LocalJsonRepository, LocalPayloadStore

HN = "job_finder.discovery.discover_urls_via_hn_hiring"
BING = "job_finder.discovery.discover_urls_via_bing_rss"
SETTINGS = DiscoverySettings(max_sources_per_run=60)


def link(url: str) -> str:
    return f'Hiring! <a href="{url.replace("/", "&#x2F;")}" rel="nofollow">apply</a>'


def board(identifier: str, source_type: str = "ashby") -> SourceConfig:
    return SourceConfig(company=identifier, source_type=source_type, identifier=identifier)


def raw_job(**changes: object) -> dict[str, object]:
    return {"source_job_id": "1", "title": "Senior DevOps Engineer", "location_text": "Remote, United States",
            "description_text": "Own AWS cloud infrastructure with Terraform and Ansible. Build CI/CD deployment pipelines.",
            "apply_url": "https://jobs.ashbyhq.com/acme/1", **changes}


def fetched(*jobs: dict[str, object]) -> tuple[dict[str, object], list[dict[str, object]]]:
    return {"_raw_body": "{}"}, list(jobs)


class HiringThreadTests(unittest.TestCase):
    def threads(self, comments: list[object]):
        titles = ["Ask HN: Who wants to be hired? (December 2026)", "Ask HN: Who is hiring? (December 2026)",
                  "Ask HN: Who is hiring? (November 2026)", "Ask HN: Who is hiring? (October 2026)",
                  "Ask HN: Who is hiring? (September 2026)"]
        self.requested: list[str] = []

        def fetch(url: str):
            self.requested.append(url)
            if "search_by_date" in url:
                return {"hits": [{"objectID": str(100 + index), "title": title} for index, title in enumerate(titles)]}, ""
            return {"children": comments if url.endswith("/101") else []}, ""

        return patch("job_finder.discovery.fetch_json", side_effect=fetch)

    def test_reads_board_links_from_the_latest_three_hiring_threads(self) -> None:
        comments = [{"text": link("https://jobs.ashbyhq.com/acme/123?utm_source=hn")},
                    {"text": link("https://jobs.lever.co/widgets") + link("https://example.com/careers")},
                    {"text": link("https://jobs.lever.co/widgets/")}]
        with self.threads(comments):
            urls = discover_urls_via_hn_hiring()
        self.assertEqual(urls, ["https://jobs.ashbyhq.com/acme/123?utm_source=hn", "https://jobs.lever.co/widgets"])
        self.assertEqual([url.rsplit("/", 1)[-1] for url in self.requested[1:]], ["101", "102", "103"])

    def test_malformed_and_deleted_comments_do_not_hide_other_boards(self) -> None:
        comments = [{"text": None}, {}, {"text": link("https://[broken/acme")}, {"text": link("https://jobs.lever.co/widgets")}]
        with self.threads(comments):
            self.assertEqual(discover_urls_via_hn_hiring(), ["https://jobs.lever.co/widgets"])

    def test_no_hiring_thread_is_an_error_not_an_empty_result(self) -> None:
        with patch("job_finder.discovery.fetch_json", return_value=({"hits": []}, "")), self.assertRaises(ValueError):
            discover_urls_via_hn_hiring()


class SearchReportTests(unittest.TestCase):
    def test_report_separates_failed_searches_from_ones_that_found_nothing(self) -> None:
        report: list[dict] = []
        settings = DiscoverySettings(strategies=["duckduckgo", "hn_hiring", "bing_rss"], source_types=["ashby", "lever"])
        with patch(HN, side_effect=TimeoutError("timed out")), patch(BING, side_effect=[["https://jobs.ashbyhq.com/acme"], []]):
            sources = discover_sources(settings, report)
        self.assertEqual([source.identifier for source in sources], ["acme"])
        self.assertEqual(report, [
            {"name": "duckduckgo", "boards": 0, "failed": 1, "error": "Unsupported discovery strategy: duckduckgo"},
            {"name": "hn_hiring", "boards": 0, "failed": 1, "error": "TimeoutError: timed out"},
            {"name": "bing_rss", "boards": 1, "failed": 0, "error": ""},
        ])

    def test_per_site_limit_applies_to_search_engines_but_not_hiring_threads(self) -> None:
        settings = DiscoverySettings(strategies=["hn_hiring", "bing_rss"], source_types=["ashby"], max_sources_per_ats=2)
        with patch(HN, return_value=[f"https://jobs.ashbyhq.com/hn{index}" for index in range(5)]), \
             patch(BING, return_value=[f"https://jobs.ashbyhq.com/bing{index}" for index in range(5)]):
            names = [source.identifier for source in discover_sources(settings)]
        self.assertEqual(names, ["bing0", "bing1", "hn0", "hn1", "hn2", "hn3", "hn4"])

    def test_boards_on_sites_that_are_not_configured_are_ignored(self) -> None:
        with patch(HN, return_value=["https://jobs.lever.co/widgets", "https://jobs.ashbyhq.com/acme"]):
            sources = discover_sources(DiscoverySettings(strategies=["hn_hiring"], source_types=["ashby"]))
        self.assertEqual([source.identifier for source in sources], ["acme"])


class FitCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = directory.name
        self.repo = LocalJsonRepository(f"{self.path}/jobs.json", f"{self.path}/runs.json", f"{self.path}/sources.json")
        self.fetches: list[str] = []
        self.boards: dict[str, object] = {}

    def fetch(self, source: SourceConfig):
        self.fetches.append(source.identifier)
        result = self.boards[source.identifier]
        if isinstance(result, Exception):
            raise result
        return fetched(*result)

    def resolve(self, *found: SourceConfig, **options: object) -> tuple[list[str], dict]:
        run = CrawlRunRecord(run_id="r", started_at="2026-12-24T00:00:00+00:00")
        self.fetches.clear()
        with patch("job_finder.collector.discover_sources", return_value=list(found)), \
             patch("job_finder.collector.fetch_jobs", side_effect=self.fetch):
            chosen = resolve_sources([], SETTINGS, self.repo, run=run, **options)
        return [source.identifier for source in chosen], run.discovery

    def status(self, identifier: str) -> str:
        return self.repo.get_source_record(f"ashby::{identifier}").status

    def age(self, identifier: str, **ago: int) -> None:
        rows = self.repo._read_json(self.repo.sources_path)
        next(row for row in rows if row["identifier"] == identifier)["last_checked_at"] = (datetime.now(UTC) - timedelta(**ago)).isoformat()
        self.repo._write_json(self.repo.sources_path, rows)

    def test_only_a_board_with_a_fitting_job_joins_and_is_collected(self) -> None:
        self.boards = {"good": [raw_job(title="Office Manager", description_text="Run the office."), raw_job()],
                       "bad": [raw_job(title="Office Manager", description_text="Run the office.")]}
        chosen, report = self.resolve(board("good"), board("bad"))
        self.assertEqual(chosen, ["good"])
        self.assertEqual(report, {"searches": [], "checked": 2, "added": ["ashby::good"], "unreachable": 0, "waiting": 0})
        self.assertEqual((self.status("good"), self.status("bad")), ("candidate", "no_fit"))

    def test_location_and_personal_limits_count_like_the_shortlist(self) -> None:
        profile = SearchProfile.from_dict({"salary_floor_usd": 200000})
        cases = {"abroad": raw_job(location_text="Remote, Germany"), "onsite": raw_job(location_text="Austin, TX"),
                 "unconfirmed": raw_job(location_text="Remote"),
                 "lowpay": raw_job(description_text=f"{raw_job()['description_text']} Salary range: $90,000 - $110,000 per year.")}
        self.boards = {name: [job] for name, job in cases.items()}
        chosen, report = self.resolve(*(board(name) for name in cases), search_profile=profile)
        self.assertEqual((chosen, report["added"], report["checked"]), ([], [], 4))
        self.boards = {"lowpay2": [cases["lowpay"]]}
        self.assertEqual(self.resolve(board("lowpay2"))[0], ["lowpay2"])

    def test_job_ruled_out_by_personal_limits_never_fits_whatever_its_score(self) -> None:
        self.boards = {"acme": [raw_job()]}
        job = collector.build_job_record(board("acme"), raw_job(), None)
        self.assertGreaterEqual(job.score, 40)
        job.metadata["fit"] = {"hard_rejected": True}
        with patch("job_finder.collector.build_job_record", return_value=job):
            self.assertEqual(self.resolve(board("acme"))[1]["added"], [])

    def test_unfit_board_is_remembered_and_checked_again_after_a_month(self) -> None:
        self.boards = {"later": []}
        self.resolve(board("later"))
        self.boards = {"later": [raw_job()]}
        self.age("later", days=29)
        self.assertEqual(self.resolve(board("later")), ([], {"searches": [], "checked": 0, "added": [], "unreachable": 0, "waiting": 0}))
        self.assertEqual(self.fetches, [])
        self.age("later", days=31)
        self.assertEqual(self.resolve(board("later"))[0], ["later"])
        self.assertEqual(self.status("later"), "candidate")

    def test_unreachable_board_is_retried_the_next_day_unless_it_is_gone(self) -> None:
        self.boards = {"slow": TimeoutError("timed out"), "gone": RuntimeError("HTTP Error 404: Not Found")}
        self.assertEqual(self.resolve(board("slow"), board("gone"))[1]["unreachable"], 2)
        for name in ("slow", "gone"):
            self.age(name, hours=25)
        self.resolve(board("slow"), board("gone"))
        self.assertEqual(self.fetches, ["slow"])

    def test_checks_are_limited_per_run_and_new_boards_go_before_retries(self) -> None:
        self.boards = {f"b{index:02d}": [] for index in range(25)}
        self.boards["a-retry"] = TimeoutError("timed out")
        self.resolve(board("a-retry"))
        self.age("a-retry", days=2)
        found = [board(name) for name in sorted(self.boards)]
        _chosen, report = self.resolve(*found)
        self.assertEqual((len(self.fetches), report["checked"], report["waiting"]), (20, 20, 6))
        self.assertNotIn("a-retry", self.fetches)
        self.resolve(*found)
        self.assertEqual(self.fetches, ["b20", "b21", "b22", "b23", "b24", "a-retry"])

    def test_checks_stop_when_their_time_or_the_run_time_is_used_up(self) -> None:
        self.boards = {"one": [raw_job()], "two": [raw_job()]}
        clock = [1000.0]

        def slow_fetch(source: SourceConfig):
            clock[0] += collector.FIT_CHECK_SECONDS + 1
            return self.fetch(source)

        with patch("job_finder.collector.time.monotonic", side_effect=lambda: clock[0]):
            _chosen, report = self.resolve(board("one"), deadline=1000.0 + collector.DEADLINE_MARGIN_SECONDS)
            self.assertEqual((report["checked"], report["waiting"]), (0, 1))
            with patch("job_finder.collector._has_fitting_job", side_effect=lambda source, *_: bool(slow_fetch(source))):
                _chosen, report = self.resolve(board("one"), board("two"))
        self.assertEqual((report["checked"], report["waiting"], report["added"]), (1, 1, ["ashby::one"]))

    def test_known_boards_skip_the_check_and_blocked_ones_stay_out(self) -> None:
        self.repo.upsert_source(board("known"))
        self.boards = {"blocked": []}
        self.resolve(board("blocked"))
        self.repo.update_source_control("ashby::blocked", blocked=True)
        self.age("blocked", days=60)
        chosen, report = self.resolve(board("known"), board("blocked"))
        self.assertEqual((chosen, report["checked"], self.fetches), (["known"], 0, []))

    def test_following_an_unfit_board_by_url_collects_it(self) -> None:
        self.boards = {"acme": []}
        self.resolve(board("acme"))
        self.assertEqual(self.status("acme"), "no_fit")
        create_source(self.repo, {"url": "https://jobs.ashbyhq.com/acme"})
        self.assertEqual(self.status("acme"), "manual")
        self.assertEqual(self.resolve()[0], ["acme"])

    def test_run_stores_the_report_and_a_failed_search_keeps_collection_healthy(self) -> None:
        self.repo.upsert_source(board("known"))
        self.boards = {"known": [raw_job()]}
        settings = DiscoverySettings(strategies=["hn_hiring"])
        with patch(HN, side_effect=TimeoutError("timed out")), patch("job_finder.collector.fetch_jobs", side_effect=self.fetch):
            run = collect_sources([], self.repo, LocalPayloadStore(f"{self.path}/raw"), discovery_settings=settings)
        self.assertEqual((run.health, run.errors_count), ("healthy", 0))
        stored = get_freshness(self.repo, {})["latest_attempt"]["discovery"]
        self.assertEqual(stored["searches"], [{"name": "hn_hiring", "boards": 0, "failed": 1, "error": "TimeoutError: timed out"}])

    def test_runs_without_a_search_and_older_runs_have_no_report(self) -> None:
        self.boards = {"known": [raw_job()]}
        with patch("job_finder.collector.fetch_jobs", side_effect=self.fetch):
            run = collect_sources([board("known")], self.repo, LocalPayloadStore(f"{self.path}/raw"))
        self.assertEqual(run.discovery, {})
        self.assertEqual(CrawlRunRecord.from_item({"run_id": "old", "started_at": "2026-11-01T00:00:00+00:00"}).discovery, {})


class DynamoFitCheckTests(unittest.TestCase):
    class Table:
        def __init__(self) -> None:
            self.items: dict[str, dict] = {}

        def get_item(self, *, Key: dict, **_options: object) -> dict:
            item = self.items.get(Key["source_id"])
            return {"Item": dict(item)} if item else {}

        def put_item(self, *, Item: dict) -> None:
            self.items[Item["source_id"]] = Item

    def test_dynamo_records_the_same_outcomes(self) -> None:
        repo = object.__new__(DynamoJobRepository)
        repo.sources_table = self.Table()
        key = stable_source_id("ashby", "acme")
        repo.record_fit_check(board("acme"), fits=False, error_message="TimeoutError: timed out")
        record = repo.get_source_record(key)
        self.assertEqual((record.status, record.metadata["last_error_message"]), ("no_fit", "TimeoutError: timed out"))
        self.assertIsNotNone(record.last_checked_at)
        repo.record_fit_check(board("acme"), fits=True)
        record = repo.get_source_record(key)
        self.assertEqual((record.status, record.last_checked_at, record.metadata), ("candidate", None, {}))
        repo.record_fit_check(board("acme"), fits=False)
        self.assertEqual(repo.get_source_record(key).status, "candidate")


if __name__ == "__main__":
    unittest.main()
