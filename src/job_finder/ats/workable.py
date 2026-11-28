from __future__ import annotations

from typing import Any

from job_finder.ats.http import fetch_json
from job_finder.models import SourceConfig
from job_finder.ats.snapshots import board_jobs


def fetch_workable_jobs(source: SourceConfig) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    url = f"https://www.workable.com/api/accounts/{source.identifier}?details=true"
    payload, raw_body = fetch_json(url)
    jobs = board_jobs(payload)
    normalized_jobs: list[dict[str, Any]] = []
    for job in jobs:
        location = job.get("location") if isinstance(job.get("location"), dict) else {}
        # The public accounts endpoint uses flat fields; SPI-style nested fields
        # are accepted too. A display city is not a residency restriction.
        parts = [job.get("city") or location.get("city"), job.get("state") or location.get("region"), job.get("country") or location.get("country")]
        for extra in job.get("locations") or []:
            if isinstance(extra, dict):
                parts.extend([extra.get("city"), extra.get("region") or extra.get("state"), extra.get("country") or extra.get("country_name")])
        location_text = "; ".join(dict.fromkeys(str(part) for part in parts if part))
        declared = str(job.get("workplace_type") or location.get("workplace_type") or "").lower().replace("on_site", "onsite")
        remote_hint = bool(job.get("telecommuting") or location.get("telecommuting") or job.get("remote"))
        normalized_jobs.append(
            {
                "source_job_id": job.get("shortcode") or job.get("id"),
                "title": job.get("title") or "",
                "location_text": location_text,
                "description_text": job.get("description") or "",
                "posted_date": job.get("published_on") or job.get("published"),
                "apply_url": job.get("url") or "",
                "remote_hint": remote_hint,
                "remote_type": declared,
                "metadata": {
                    "employment_type": job.get("employment_type"),
                    "department": (job.get("department") or {}).get("title") if isinstance(job.get("department"), dict) else job.get("department"),
                    "experience_level": job.get("experience"),
                    "compensation": job.get("salary"),
                },
            }
        )
    payload["_snapshot_complete"] = False
    payload["_raw_body"] = raw_body
    return payload, normalized_jobs

