from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from job_finder.api import get_digest, list_sources
from job_finder.collector import collect_sources
from job_finder.discovery import discover_sources
from job_finder.models import DiscoverySettings, SourceConfig
from job_finder.storage import LocalJsonRepository, LocalPayloadStore


def _load_sources(path: str) -> list[SourceConfig]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return [SourceConfig.from_dict(item) for item in payload]


def _seed_sources(repository: LocalJsonRepository, path: str, *, priority: int) -> dict[str, int]:
    inserted = 0
    updated = 0
    for source in _load_sources(path):
        source.metadata = {
            **source.metadata,
            "seeded": True,
            "status": "manual",
            "priority": int(source.metadata.get("priority") or priority),
        }
        result = repository.upsert_source(source)
        if result == "inserted":
            inserted += 1
        else:
            updated += 1
    return {"inserted": inserted, "updated": updated}


def main() -> int:
    parser = argparse.ArgumentParser(description="Job finder local workflow")
    subparsers = parser.add_subparsers(dest="command", required=True)

    collect_parser = subparsers.add_parser("collect", help="Collect jobs from ATS sources")
    collect_parser.add_argument("--sources", default=None, help="Optional manual source override file")
    collect_parser.add_argument("--jobs", default="data/jobs.json")
    collect_parser.add_argument("--runs", default="data/crawl_runs.json")
    collect_parser.add_argument("--source-catalog", default=None, help="Optional local source catalog file")
    collect_parser.add_argument("--raw", default="data/raw_payloads")
    collect_parser.add_argument("--discovery-pages", type=int, default=1)
    collect_parser.add_argument("--discovery-max-sources", type=int, default=40)
    collect_parser.add_argument("--discovery-max-run", type=int, default=60)
    collect_parser.add_argument("--discovery-strategies", default=None, help="Optional JSON array of discovery strategies")
    collect_parser.add_argument(
        "--discovery-keywords",
        default=None,
        help="Optional JSON array of discovery keywords",
    )

    discover_parser = subparsers.add_parser("discover", help="Discover ATS boards automatically")
    discover_parser.add_argument("--pages", type=int, default=1)
    discover_parser.add_argument("--max-sources", type=int, default=40)
    discover_parser.add_argument("--max-run", type=int, default=60)
    discover_parser.add_argument("--strategies", default=None, help="Optional JSON array of discovery strategies")
    discover_parser.add_argument("--keywords", default=None, help="Optional JSON array of discovery keywords")

    list_parser = subparsers.add_parser("list", help="List locally stored jobs")
    list_parser.add_argument("--jobs", default="data/jobs.json")
    list_parser.add_argument("--limit", type=int, default=20)
    list_parser.add_argument("--min-score", type=int, default=None)

    digest_parser = subparsers.add_parser("digest", help="Build a local digest of top matches")
    digest_parser.add_argument("--jobs", default="data/jobs.json")
    digest_parser.add_argument("--limit", type=int, default=20)
    digest_parser.add_argument("--min-score", type=int, default=40)
    digest_parser.add_argument("--hours", type=int, default=24, help="Newly found window, up to 168 hours")
    digest_parser.add_argument("--include-unconfirmed-us", action="store_true")

    sources_parser = subparsers.add_parser("sources", help="Inspect local source catalog quality")
    sources_parser.add_argument("--jobs", default="data/jobs.json")
    sources_parser.add_argument("--sources-path", default=None)
    sources_parser.add_argument("--limit", type=int, default=50)
    sources_parser.add_argument("--statuses", default="active,candidate")

    seed_parser = subparsers.add_parser("seed-sources", help="Seed known-good ATS boards into the local source catalog")
    seed_parser.add_argument("--sources", required=True, help="Source JSON file to import")
    seed_parser.add_argument("--jobs", default="data/jobs.json")
    seed_parser.add_argument("--source-catalog", default=None, help="Optional local source catalog file")
    seed_parser.add_argument("--priority", type=int, default=75, help="Default priority for seeded sources")

    serve_parser = subparsers.add_parser("serve", help="Run the local dashboard and API without AWS")
    serve_parser.add_argument("--jobs", default="data/jobs.json")
    serve_parser.add_argument("--runs", default="data/crawl_runs.json")
    serve_parser.add_argument("--source-catalog", default=None)
    serve_parser.add_argument("--port", type=int, default=3000)
    serve_parser.add_argument("--frontend", default=str(Path(__file__).resolve().parents[2] / "frontend"))
    serve_parser.add_argument("--demo", action="store_true", help="Use disposable illustrative jobs; leave local data untouched")

    args = parser.parse_args()
    if args.command == "serve":
        from job_finder.server import serve_dashboard
        serve_dashboard(jobs_path=args.jobs, runs_path=args.runs, sources_path=args.source_catalog, port=args.port, frontend=args.frontend, demo=args.demo)
        return 0
    if args.command == "collect":
        keywords = json.loads(args.discovery_keywords) if args.discovery_keywords else []
        strategies = json.loads(args.discovery_strategies) if args.discovery_strategies else []
        discovery_settings = DiscoverySettings(
            strategies=strategies,
            pages_per_query=args.discovery_pages,
            max_sources_per_ats=args.discovery_max_sources,
            max_sources_per_run=args.discovery_max_run,
            keywords=keywords,
        )
        sources = _load_sources(args.sources) if args.sources else []
        repository = LocalJsonRepository(jobs_path=args.jobs, runs_path=args.runs, sources_path=args.source_catalog)
        payload_store = LocalPayloadStore(base_path=args.raw)
        from job_finder.config import load_search_profile
        run = collect_sources(sources, repository, payload_store, discovery_settings=discovery_settings, search_profile=load_search_profile())
        print(json.dumps(run.to_item(), indent=2))
        return 0
    if args.command == "discover":
        keywords = json.loads(args.keywords) if args.keywords else []
        strategies = json.loads(args.strategies) if args.strategies else []
        discovery_settings = DiscoverySettings(
            strategies=strategies,
            pages_per_query=args.pages,
            max_sources_per_ats=args.max_sources,
            max_sources_per_run=args.max_run,
            keywords=keywords,
        )
        report: list[dict] = []
        print(json.dumps([source.to_dict() for source in discover_sources(discovery_settings, report)], indent=2))
        print(json.dumps({"searches": report}), file=sys.stderr)
        return 0
    if args.command == "digest":
        repository = LocalJsonRepository(jobs_path=args.jobs)
        print(json.dumps(get_digest(repository, {"limit": str(args.limit), "min_score": str(args.min_score), "hours": str(args.hours), "confirmed_us_only": str(not args.include_unconfirmed_us).lower()}), indent=2))
        return 0
    if args.command == "sources":
        repository = LocalJsonRepository(jobs_path=args.jobs, sources_path=args.sources_path)
        print(json.dumps(list_sources(repository, {"limit": str(args.limit), "statuses": args.statuses}), indent=2))
        return 0
    if args.command == "seed-sources":
        repository = LocalJsonRepository(jobs_path=args.jobs, sources_path=args.source_catalog)
        print(json.dumps(_seed_sources(repository, args.sources, priority=args.priority), indent=2))
        return 0

    repository = LocalJsonRepository(jobs_path=args.jobs)
    jobs = repository.list_jobs(limit=args.limit, min_score=args.min_score)
    print(json.dumps([job.to_item() for job in jobs], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
