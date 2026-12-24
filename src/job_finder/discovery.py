from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter
from functools import partial
from html import unescape
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, quote_plus, urlparse
from urllib.request import Request, urlopen

from job_finder.ats.http import fetch_json
from job_finder.models import DiscoverySettings, SourceConfig


ATS_DISCOVERY_CONFIG: dict[str, dict[str, object]] = {
    "ashby": {
        "queries": ["site:jobs.ashbyhq.com {keyword}"],
        "allowed_hosts": {"jobs.ashbyhq.com"},
        "blocked_identifiers": {"remote"},
    },
    "greenhouse": {
        "queries": ["site:boards.greenhouse.io {keyword}", "site:job-boards.greenhouse.io {keyword}"],
        "allowed_hosts": {"boards.greenhouse.io", "www.boards.greenhouse.io", "job-boards.greenhouse.io"},
        "blocked_identifiers": {"embed"},
    },
    "lever": {
        "queries": ["site:jobs.lever.co {keyword}"],
        "allowed_hosts": {"jobs.lever.co"},
        "blocked_identifiers": set(),
    },
    "smartrecruiters": {
        "queries": ["site:jobs.smartrecruiters.com {keyword}"],
        "allowed_hosts": {"jobs.smartrecruiters.com"},
        "blocked_identifiers": {"oneclick-ui"},
    },
    "workable": {
        "queries": ["site:apply.workable.com {keyword}"],
        "allowed_hosts": {"apply.workable.com"},
        "blocked_identifiers": {"j", "jobs", "api"},
    },
}

DEFAULT_DISCOVERY_KEYWORDS = [
    "devops",
    "sre",
    "\"site reliability\"",
    "\"platform engineer\"",
    "\"cloud infrastructure\"",
    "\"systems engineer\"",
    "\"release engineer\"",
    "\"developer productivity\"",
    "\"production engineer\"",
    "devsecops",
    "mlops",
    "terraform",
    "aws",
    "observability",
    "ansible",
    "automation",
]

HN_API_BASE = "https://hn.algolia.com/api/v1"
HN_HIRING_THREADS = 3
HN_LINK_RE = re.compile(r'href="([^"]+)"')


def _fetch_text(url: str, timeout: float = 20.0) -> str:
    request = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0 Safari/537.36",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", "ignore")


def extract_source_from_url(source_type: str, url: str) -> SourceConfig | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    path_parts = [part for part in parsed.path.split("/") if part]
    config = ATS_DISCOVERY_CONFIG[source_type]
    allowed_hosts = config["allowed_hosts"]
    if host not in allowed_hosts:
        return None

    identifier: str | None = None
    careers_url: str | None = None
    if source_type == "greenhouse":
        if host in {"boards.greenhouse.io", "www.boards.greenhouse.io", "job-boards.greenhouse.io"}:
            if path_parts and path_parts[0] != "embed":
                identifier = path_parts[0]
            else:
                identifier = parse_qs(parsed.query).get("for", [None])[0]
        if identifier:
            careers_url = f"https://boards.greenhouse.io/{identifier}"
    elif source_type == "lever":
        if path_parts:
            identifier = path_parts[0]
            careers_url = f"https://jobs.lever.co/{identifier}"
    elif source_type == "ashby":
        if path_parts:
            identifier = path_parts[0]
            careers_url = f"https://jobs.ashbyhq.com/{identifier}"
    elif source_type == "smartrecruiters":
        if path_parts:
            identifier = path_parts[0]
            careers_url = f"https://jobs.smartrecruiters.com/{identifier}"
    elif source_type == "workable":
        if path_parts and path_parts[0] not in {"jobs"}:
            identifier = path_parts[0]
            careers_url = f"https://apply.workable.com/{identifier}"

    if not identifier:
        return None

    identifier = identifier.strip().strip("/")
    if not identifier:
        return None
    if identifier.lower() in config["blocked_identifiers"]:
        return None

    return SourceConfig(
        company=identifier,
        source_type=source_type,
        identifier=identifier,
        careers_url=careers_url,
        metadata={"discovered_from": url},
    )


def discover_urls_via_hn_hiring(threads: int = HN_HIRING_THREADS) -> list[str]:
    """Board links from the latest monthly Hacker News "Who is hiring?" threads.

    Employers post these themselves, so one request per thread lists boards for
    every ATS without a search engine. Only top-level comments are postings.
    """
    listing, _ = fetch_json(f"{HN_API_BASE}/search_by_date?tags=story,author_whoishiring&hitsPerPage={threads * 4}")
    thread_ids = [
        str(hit.get("objectID"))
        for hit in listing.get("hits") or []
        if "who is hiring" in str(hit.get("title") or "").lower() and str(hit.get("objectID")).isdigit()
    ][:threads]
    if not thread_ids:
        raise ValueError("No Hacker News hiring threads found")
    allowed_hosts = {host for config in ATS_DISCOVERY_CONFIG.values() for host in config["allowed_hosts"]}
    discovered: dict[str, None] = {}
    for thread_id in thread_ids:
        thread, _ = fetch_json(f"{HN_API_BASE}/items/{thread_id}")
        for comment in thread.get("children") or []:
            for href in HN_LINK_RE.findall(comment.get("text") or ""):
                url = unescape(href).strip().rstrip("/")
                try:
                    host = urlparse(url).netloc.lower()
                except ValueError:
                    # Anyone can post here; one malformed link must not hide
                    # every other board.
                    continue
                if host in allowed_hosts:
                    discovered.setdefault(url)
    return list(discovered)


def discover_urls_via_bing_rss(source_type: str, *, keywords: Iterable[str], pages_per_query: int) -> list[str]:
    queries = ATS_DISCOVERY_CONFIG[source_type]["queries"]
    allowed_hosts = ATS_DISCOVERY_CONFIG[source_type]["allowed_hosts"]
    discovered: list[str] = []
    seen: set[str] = set()
    for query_template in queries:
        for keyword in keywords:
            query = str(query_template).format(keyword=keyword)
            # Bing RSS does not expose stable deep paging in a way we can rely on here,
            # so one request per query is the predictable default.
            for _page_index in range(min(pages_per_query, 1)):
                url = f"https://www.bing.com/search?format=rss&q={quote_plus(query)}"
                body = _fetch_text(url)
                root = ET.fromstring(body)
                for item in root.findall("./channel/item/link"):
                    if not item.text:
                        continue
                    target = item.text.strip()
                    parsed = urlparse(target)
                    if parsed.netloc.lower() not in allowed_hosts:
                        continue
                    normalized = target.rstrip("/")
                    if normalized not in seen:
                        seen.add(normalized)
                        discovered.append(normalized)
    return discovered


def _searches(strategy: str, settings: DiscoverySettings, source_types: list[str]) -> list[Callable[[], list[str]]]:
    if strategy == "hn_hiring":
        return [discover_urls_via_hn_hiring]
    if strategy == "bing_rss":
        keywords = settings.keywords or list(DEFAULT_DISCOVERY_KEYWORDS)
        return [
            partial(discover_urls_via_bing_rss, source_type, keywords=keywords, pages_per_query=settings.pages_per_query)
            for source_type in source_types
        ]
    raise ValueError(f"Unsupported discovery strategy: {strategy}")


def discover_sources(settings: DiscoverySettings, report: list[dict[str, Any]] | None = None) -> list[SourceConfig]:
    """Find ATS boards with every configured strategy.

    One failing search never stops the others. ``report`` receives one entry
    per strategy (boards found, searches failed, last error), so a search that
    breaks or quietly finds nothing is visible instead of looking like success.
    """
    if not settings.enabled:
        return []
    source_types = [source_type for source_type in settings.source_types if source_type in ATS_DISCOVERY_CONFIG]
    found: dict[tuple[str, str], SourceConfig] = {}
    for strategy in dict.fromkeys(settings.strategies or [settings.strategy]):
        outcome: dict[str, Any] = {"name": strategy, "boards": 0, "failed": 0, "error": ""}
        boards: set[tuple[str, str]] = set()
        added: Counter[str] = Counter()
        try:
            searches = _searches(strategy, settings, source_types)
        except ValueError as exc:
            searches = []
            outcome.update(failed=1, error=str(exc))
        for search in searches:
            try:
                urls = search()
            except Exception as exc:
                outcome.update(failed=outcome["failed"] + 1, error=f"{type(exc).__name__}: {exc}"[:200])
                continue
            for url in urls:
                source = next((match for source_type in source_types if (match := extract_source_from_url(source_type, url))), None)
                if source is None:
                    continue
                key = (source.source_type, source.identifier.lower())
                boards.add(key)
                # The cap bounds noisy search engines. Hiring threads are a
                # short list in a fixed order, so capping them would hide the
                # same boards on every run.
                if key in found or (strategy != "hn_hiring" and added[source.source_type] >= settings.max_sources_per_ats):
                    continue
                found[key] = source
                added[source.source_type] += 1
        outcome["boards"] = len(boards)
        if report is not None:
            report.append(outcome)
    return sorted(found.values(), key=lambda item: (item.source_type, item.identifier.lower()))
