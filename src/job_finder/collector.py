from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from dataclasses import replace
from typing import Any
from uuid import uuid4

from job_finder.ats import fetch_jobs
from job_finder.discovery import discover_sources
from job_finder.models import CrawlRunRecord, DiscoverySettings, classify_run_health, JobRecord, SourceCatalogRecord, SourceConfig, stable_job_id, stable_source_id, utc_now_iso
from job_finder.normalize import canonicalize_url, classify_us_location, classify_workplace, description_fingerprint, is_us_location, strip_html
from job_finder.scoring import SHORTLIST_MIN_SCORE, FeedbackProfile, build_feedback_profile, score_job
from job_finder.profile import SearchProfile
from job_finder.read_model import sort_timestamp
from job_finder.storage import PERMANENT_SOURCE_ERROR_RE, JobRepository, RawPayloadStore


logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# Stop starting new boards this long before the Lambda deadline so the run
# record, source results and lock release always happen. A worst-case fetch is
# three 20-second attempts plus backoff, and a large board's writes add more.
DEADLINE_MARGIN_SECONDS = 120
DEFAULT_LOCK_SECONDS = 900
# Boards not successfully fetched within this window are about to fall out of
# the default seven-day availability view.
OVERDUE_SOURCE_DAYS = 5
# A run only covers ``max_sources_per_run`` boards, so a newly found board is
# fetched once and joins the catalog only if it has a job that fits. Both limits
# keep these checks from using up collection time; the rest wait for later runs.
MAX_FIT_CHECKS_PER_RUN = 20
FIT_CHECK_SECONDS = 90
# Boards without a fitting job are looked at again when a search still lists
# them after this long. A board that could not be reached is retried sooner.
FIT_RECHECK_DAYS = 30
FIT_ERROR_RETRY_HOURS = 24


def _log_event(event: str, **payload: Any) -> None:
    logger.info(json.dumps({"event": event, **payload}, sort_keys=True, default=str))


def build_job_record(
    source: SourceConfig,
    raw_job: dict[str, object],
    raw_payload_key: str | None,
    feedback_profile: FeedbackProfile | None = None,
    search_profile: SearchProfile | None = None,
) -> JobRecord:
    source_job_id = str(raw_job.get("source_job_id")) if raw_job.get("source_job_id") is not None else None
    fallback_url = source.careers_url or f"https://{source.source_type}.local/{source.identifier}/{source_job_id or 'job'}"
    apply_url = canonicalize_url(str(raw_job.get("apply_url") or fallback_url))
    location_text = str(raw_job.get("location_text") or "")
    workplace_type = str(raw_job.get("remote_type") or "").lower()
    description_text = strip_html(str(raw_job.get("description_text") or ""))
    remote_type = classify_workplace(str(raw_job.get("title") or ""), location_text, description_text,
                                     declared=workplace_type, remote_hint=bool(raw_job.get("remote_hint")))
    is_remote = remote_type == "remote"
    us_location_confidence = classify_us_location(location_text, remote_type)
    is_us_based = is_us_location(location_text, remote_type)
    now = utc_now_iso()
    job = JobRecord(
        job_id=stable_job_id(source.source_type, source_job_id, apply_url),
        source_job_id=source_job_id,
        canonical_url=apply_url,
        apply_url=apply_url,
        source_type=source.source_type,
        source_name=f"{source.company}:{source.identifier}",
        company=str(raw_job.get("company") or source.company),
        title=str(raw_job.get("title") or ""),
        location_text=location_text,
        remote_type=remote_type,
        posted_date=str(raw_job.get("posted_date")) if raw_job.get("posted_date") else None,
        first_seen_at=now,
        last_seen_at=now,
        description_text=description_text,
        score=0,
        score_reasons=[],
        is_eligible=False,
        is_remote=is_remote,
        is_us_based=is_us_based,
        us_location_confidence=us_location_confidence,
        hash_fingerprint=description_fingerprint(str(raw_job.get("title") or ""), str(raw_job.get("company") or source.company), description_text),
        raw_payload_s3_key=raw_payload_key,
        metadata={**dict(raw_job.get("metadata") or {}), "quality_version": "2026-11-15"},
        availability={"state": "open", "checked_at": now},
    )
    job.score, job.score_reasons, job.is_eligible = score_job(job, source, feedback_profile=feedback_profile, search_profile=search_profile)
    return job


def _dedupe_sources(sources: list[SourceConfig]) -> list[SourceConfig]:
    deduped: list[SourceConfig] = []
    seen: set[tuple[str, str]] = set()
    for source in sources:
        key = (source.source_type, source.identifier.lower())
        if key in seen:
            continue
        seen.add(key)
        deduped.append(source)
    return deduped


def _source_priority(source: SourceConfig) -> int:
    try:
        return int(source.metadata.get("priority") or 0)
    except (TypeError, ValueError):
        return 0


def _is_blocked_source(source: SourceConfig) -> bool:
    return bool(source.metadata.get("blocked"))


def _apply_source_controls(sources: list[SourceConfig]) -> list[SourceConfig]:
    available_sources = [source for source in sources if source.enabled and not _is_blocked_source(source)]
    return sorted(available_sources, key=_source_priority, reverse=True)


def _has_fitting_job(source: SourceConfig, feedback_profile: FeedbackProfile | None, search_profile: SearchProfile | None) -> bool:
    """Whether any open job would pass the shortlist's location, score and personal rules."""
    _payload, raw_jobs = fetch_jobs(source)
    for raw_job in raw_jobs:
        job = build_job_record(source, raw_job, None, feedback_profile=feedback_profile, search_profile=search_profile)
        if (job.is_eligible and job.us_location_confidence == "confirmed" and job.score >= SHORTLIST_MIN_SCORE
                and not (job.metadata.get("fit") or {}).get("hard_rejected")):
            return True
    return False


def _fit_check_due(record: SourceCatalogRecord) -> bool:
    error = record.metadata.get("last_error_message")
    retry_soon = error and not PERMANENT_SOURCE_ERROR_RE.search(error)
    wait_seconds = FIT_ERROR_RETRY_HOURS * 3600 if retry_soon else FIT_RECHECK_DAYS * 86400
    return sort_timestamp(record.last_checked_at) <= datetime.now(UTC).timestamp() - wait_seconds


def _add_discovered_sources(
    settings: DiscoverySettings,
    repository: JobRepository,
    *,
    feedback_profile: FeedbackProfile | None,
    search_profile: SearchProfile | None,
    deadline: float | None,
) -> dict[str, Any]:
    """Search for boards, add the new ones that fit, and report what happened."""
    searches: list[dict[str, Any]] = []
    try:
        found = discover_sources(settings, searches)
    except Exception as exc:
        found = []
        searches.append({"name": "discovery", "boards": 0, "failed": 1, "error": str(exc)[:200]})
        _log_event("collector_discovery_failed", error=str(exc))
        logger.exception("Source discovery failed; continuing with existing source catalog")
    pending: list[tuple[float, SourceConfig]] = []
    for source in found:
        record = repository.get_source_record(stable_source_id(source.source_type, source.identifier))
        if record is None:
            pending.append((0.0, source))
        elif record.status != "no_fit":
            repository.upsert_source(source)
        elif record.enabled and not record.metadata.get("blocked") and _fit_check_due(record):
            pending.append((sort_timestamp(record.last_checked_at), source))
    # Never-checked boards first, so repeated failures cannot hold them back.
    pending.sort(key=lambda item: item[0])
    stop_at = time.monotonic() + FIT_CHECK_SECONDS
    if deadline is not None:
        stop_at = min(stop_at, deadline - DEADLINE_MARGIN_SECONDS)
    checked = 0
    unreachable = 0
    added: list[str] = []
    for _last_checked, source in pending[:MAX_FIT_CHECKS_PER_RUN]:
        if time.monotonic() >= stop_at:
            break
        checked += 1
        try:
            fits, error = _has_fitting_job(source, feedback_profile, search_profile), None
        except Exception as exc:
            fits, error = False, f"{type(exc).__name__}: {exc}"
            unreachable += 1
        repository.record_fit_check(source, fits=fits, error_message=error)
        if fits:
            added.append(stable_source_id(source.source_type, source.identifier))
    report = {"searches": searches, "checked": checked, "added": added, "unreachable": unreachable,
              "waiting": len(pending) - checked}
    _log_event("collector_discovery_completed", **report)
    return report


def resolve_sources(
    explicit_sources: list[SourceConfig],
    discovery_settings: DiscoverySettings,
    repository: JobRepository,
    *,
    feedback_profile: FeedbackProfile | None = None,
    search_profile: SearchProfile | None = None,
    deadline: float | None = None,
    run: CrawlRunRecord | None = None,
) -> list[SourceConfig]:
    """Choose this run's boards; a search's outcome is stored on ``run``."""
    budget = discovery_settings.max_sources_per_run
    if explicit_sources:
        controlled = []
        for source in explicit_sources:
            record = repository.get_source_record(stable_source_id(source.source_type, source.identifier))
            if record:
                metadata = {**source.metadata, "blocked": bool(source.metadata.get("blocked")) or bool(record.metadata.get("blocked")),
                            "priority": record.metadata.get("priority", source.metadata.get("priority", 0))}
                source = replace(source, enabled=source.enabled and record.enabled, metadata=metadata)
            controlled.append(source)
        return _apply_source_controls(controlled)[:budget]
    if discovery_settings.enabled:
        report = _add_discovered_sources(discovery_settings, repository, feedback_profile=feedback_profile,
                                         search_profile=search_profile, deadline=deadline)
        if run is not None:
            run.discovery = report
    # Catalog quality is useful for display, but repeatedly slicing that order
    # starves boards outside the first page. Allocate explicit exploration and
    # recheck lanes, then rotate previously checked boards oldest-first.
    catalog = repository.list_source_records(enabled_only=True, statuses=(), limit=None)
    available = [record for record in catalog if not record.metadata.get("blocked")]
    normal = [record for record in available if record.status in {"manual", "active", "candidate"}]
    def checked(record):
        return sort_timestamp(record.last_checked_at)
    protected = sorted((record for record in normal if record.status == "manual" or _source_priority(record.to_source_config()) > 0),
                       key=lambda record: (-_source_priority(record.to_source_config()), checked(record), record.source_id))[:max(1, budget // 3)]
    untested = sorted((record for record in normal if not record.last_checked_at), key=lambda record: (record.first_seen_at, record.source_id))
    due = sorted((record for record in normal if record.last_checked_at), key=lambda record: (checked(record), -record.last_high_score_jobs, record.source_id))
    threshold = datetime.now(UTC).timestamp() - discovery_settings.low_value_retry_hours * 3600
    rechecks = sorted((record for record in available if record.status == "low_value" and checked(record) <= threshold), key=lambda record: (checked(record), record.source_id))[:discovery_settings.max_low_value_rechecks_per_run]
    selected = _dedupe_sources([record.to_source_config() for record in [*protected, *untested[:max(1, budget // 5)], *rechecks, *due, *untested]])
    selected = selected[:budget]
    identifiers = {stable_source_id(source.source_type, source.identifier) for source in selected}
    overdue_before = datetime.now(UTC).timestamp() - OVERDUE_SOURCE_DAYS * 86400
    overdue = [record for record in available if record.status in {"manual", "active"}
               and sort_timestamp(record.last_success_at) < overdue_before]
    _log_event("collector_source_selection", catalog_count=len(catalog), selected_count=len(selected),
               overdue_count=len(overdue), overdue_selected=sum(record.source_id in identifiers for record in overdue),
               protected_count=sum(record.source_id in identifiers for record in protected),
               untested_count=sum(record.source_id in identifiers for record in untested),
               low_value_rechecks=sum(record.source_id in identifiers for record in rechecks))
    return selected


def collect_sources(
    sources: list[SourceConfig],
    repository: JobRepository,
    payload_store: RawPayloadStore,
    *,
    discovery_settings: DiscoverySettings | None = None,
    search_profile: SearchProfile | None = None,
    deadline: float | None = None,
) -> CrawlRunRecord:
    """Collect boards; ``deadline`` is a ``time.monotonic()`` value for the hard stop."""
    settings = discovery_settings or DiscoverySettings()
    started_monotonic = time.monotonic()
    started_at = utc_now_iso()
    run = CrawlRunRecord(
        run_id=f"run-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}-{uuid4().hex[:8]}",
        started_at=started_at,
        source="discovery" if not sources else "manual",
        run_status="running",
    )
    # The lock must outlive the function, or a run killed at its timeout would
    # let the next one overlap it.
    lock_seconds = DEFAULT_LOCK_SECONDS if deadline is None else max(DEFAULT_LOCK_SECONDS, int(deadline - started_monotonic) + 120)
    lock_expires_at_epoch = int(datetime.now(UTC).timestamp()) + lock_seconds
    if not repository.acquire_collector_lock(lock_id=run.run_id, expires_at_epoch=lock_expires_at_epoch):
        run.run_status = "skipped"
        run.finished_at = utc_now_iso()
        run.errors.append("Skipped because another collector run is already active")
        run.health = classify_run_health(run)
        repository.record_crawl_run(run)
        _log_event("collector_run_skipped", run_id=run.run_id, reason="active_lock")
        return run

    try:
        # Record the attempt up front: a run that dies without reaching
        # ``finally`` still leaves a visible "running" record.
        repository.record_crawl_run(run)
        feedback_jobs = repository.list_feedback_jobs(limit=1000)
        feedback_profile = build_feedback_profile(feedback_jobs)
        active_sources = resolve_sources(sources, settings, repository, feedback_profile=feedback_profile,
                                         search_profile=search_profile, deadline=deadline, run=run)
        _log_event(
            "collector_run_started",
            run_id=run.run_id,
            source_count=len(active_sources),
            feedback_job_count=len(feedback_jobs),
            run_source=run.source,
        )
        run.sources_selected = sum(1 for source in active_sources if source.enabled)
        if not active_sources:
            run.errors_count += 1
            run.errors.append("No ATS sources available for collection")
        for index, source in enumerate(active_sources):
            if not source.enabled:
                continue
            if deadline is not None and time.monotonic() >= deadline - DEADLINE_MARGIN_SECONDS:
                # Unvisited boards keep their old last_checked_at, so rotation
                # selects them first next run. This is not a source error.
                run.sources_deferred = sum(1 for item in active_sources[index:] if item.enabled)
                _log_event("collector_run_deadline", run_id=run.run_id,
                           deferred_sources=run.sources_deferred,
                           seconds_remaining=round(deadline - time.monotonic(), 1))
                if run.pages_checked == 0:
                    # Nothing was refreshed, so the run must not count as a
                    # completed crawl in freshness checks or metrics.
                    run.errors_count += 1
                    run.errors.append("Run deadline reached before any board was checked")
                break
            run.pages_checked += 1
            source_started = time.monotonic()
            source_id = f"{source.source_type}:{source.identifier}"
            _log_event("collector_source_started", run_id=run.run_id, source_id=source_id, company=source.company)
            try:
                observed_at = utc_now_iso()
                payload, raw_jobs = fetch_jobs(source)
                raw_key = payload_store.store(run.run_id, f"{source.company}-{source.identifier}", payload.get("_raw_body", ""))
                run.jobs_found += len(raw_jobs)
                built_jobs = [build_job_record(source, raw_job, raw_key, feedback_profile=feedback_profile, search_profile=search_profile) for raw_job in raw_jobs]
                eligible_jobs = sum(1 for job in built_jobs if job.is_eligible)
                high_score_jobs = sum(1 for job in built_jobs if job.is_eligible and job.score >= 60)
                total_score = sum(job.score for job in built_jobs)
                top_score = max((job.score for job in built_jobs), default=0)
                source_inserted = 0
                source_updated = 0
                for job in built_jobs:
                    result = repository.upsert_job(job)
                    if result == "inserted":
                        run.jobs_inserted += 1
                        source_inserted += 1
                    else:
                        run.jobs_updated += 1
                        source_updated += 1
                availability_counts = {"missing": 0, "closed": 0, "conflicts": 0}
                if payload.get("_snapshot_complete") is True:
                    availability_counts = repository.reconcile_source_jobs(
                        source, {job.job_id for job in built_jobs}, observed_at=observed_at, check_id=run.run_id,
                    )
                repository.record_source_result(
                    source,
                    was_success=True,
                    jobs_found=len(built_jobs),
                    eligible_jobs=eligible_jobs,
                    high_score_jobs=high_score_jobs,
                    total_score=total_score,
                    top_score=top_score,
                    disable_after_errors=settings.source_error_threshold,
                )
                run.sources_succeeded += 1
                if not built_jobs:
                    run.sources_empty += 1
                _log_event(
                    "collector_source_completed",
                    run_id=run.run_id,
                    source_id=source_id,
                    company=source.company,
                    jobs_found=len(built_jobs),
                    jobs_inserted=source_inserted,
                    jobs_updated=source_updated,
                    eligible_jobs=eligible_jobs,
                    high_score_jobs=high_score_jobs,
                    top_score=top_score,
                    snapshot_complete=payload.get("_snapshot_complete") is True,
                    availability=availability_counts,
                    duration_seconds=round(time.monotonic() - source_started, 3),
                )
            except Exception as exc:  # pragma: no cover - kept broad to protect scheduled runs
                run.errors_count += 1
                run.sources_failed += 1
                error_message = f"{source.company} ({source.source_type}:{source.identifier}): {exc}"
                repository.record_source_result(
                    source,
                    was_success=False,
                    error_message=error_message,
                    disable_after_errors=settings.source_error_threshold,
                )
                run.errors.append(error_message)
                _log_event(
                    "collector_source_failed",
                    run_id=run.run_id,
                    source_id=source_id,
                    company=source.company,
                    error=str(exc),
                    duration_seconds=round(time.monotonic() - source_started, 3),
                )
                logger.exception("Run %s failed for %s (%s:%s)", run.run_id, source.company, source.source_type, source.identifier)
        run.run_status = ("failed" if run.sources_succeeded == 0 else "completed_with_errors") if run.errors_count else "completed"
    except Exception as exc:  # pragma: no cover - protects scheduled runs before source loop starts
        run.run_status = "failed"
        run.errors_count += 1
        run.errors.append(f"Collector failed: {exc}")
        _log_event("collector_run_failed", run_id=run.run_id, error=str(exc))
        logger.exception("Run %s failed before completion", run.run_id)
    finally:
        run.finished_at = utc_now_iso()
        run.health = classify_run_health(run)
        repository.record_crawl_run(run)
        repository.release_collector_lock(lock_id=run.run_id)
        _log_event(
            "collector_run_completed",
            run_id=run.run_id,
            run_status=run.run_status,
            health=run.health,
            pages_checked=run.pages_checked,
            sources_selected=run.sources_selected,
            sources_succeeded=run.sources_succeeded,
            sources_failed=run.sources_failed,
            sources_deferred=run.sources_deferred,
            sources_empty=run.sources_empty,
            jobs_found=run.jobs_found,
            jobs_inserted=run.jobs_inserted,
            jobs_updated=run.jobs_updated,
            errors_count=run.errors_count,
            duration_seconds=round(time.monotonic() - started_monotonic, 3),
        )
    return run
