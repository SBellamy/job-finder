# Architecture and tradeoffs

## Deployment

```mermaid
flowchart LR
    Schedule[EventBridge Scheduler] --> Collector[Collector Lambda]
    Boards[Public employer ATS APIs] --> Collector
    Collector --> Sources[(DynamoDB sources)]
    Sources --> Collector
    Collector --> Jobs[(DynamoDB jobs)]
    Collector --> Runs[(DynamoDB crawl runs)]
    Collector --> Raw[(S3 raw payloads)]
    Collector --> Metrics[CloudWatch logs and metrics]
    Browser[Dashboard] --> CDN[CloudFront and private S3]
    Browser --> SignIn[Cognito sign-in]
    Browser --> Gateway[API Gateway]
    SignIn -. signing keys .-> Gateway
    Gateway --> API[API Lambda]
    API --> Jobs
    API --> Sources
    API --> Runs
```

Terraform packages the Python source and uploads the static frontend assets plus a generated API configuration. The CLI uses local JSON repositories; the local HTTP server shares the same API application functions as Lambda. Demo mode uses a temporary directory and illustrative fixtures.

## Data and review state

Provider-specific adapters produce a common record before normalization and ranking. Job identity uses the ATS provider and provider job ID, with a canonical URL fallback. Upserts preserve first discovery time, review status, notes and review metadata. Last-seen time reflects a successful fetch, not a user action.

The source catalog persists board identity, health, manual priority and blocking. Scheduled selection reserves space for manual/boosted sources, exploration and low-value rechecks, then rotates previously checked boards oldest-first. Discovery cannot monopolize the run budget. Source quality display order is separate from collection scheduling; explicit runs also honor stored block/disable controls. Company size and tags survive catalog round-trips. Board search supplements known boards; seeded/manual boards are prioritized. Source quality counts strong eligible matches rather than treating all high keyword scores as useful results.

Board search (`collector_discovery.strategies`) runs at the start of each scheduled collection:

- `hn_hiring` reads board links from the last three monthly Hacker News "Who is hiring?" threads through the public Algolia API: four requests, no keywords and no per-site cap. `bing_rss` runs one keyword query per ATS host and keeps up to `max_sources_per_ats` boards per site.
- A newly found board is fetched once and joins the catalog only if at least one open job would reach the shortlist: remote, confirmed US, at or above the default shortlist score, and not rejected by the personal search profile. Other boards are stored as `no_fit`, which is never scheduled. They are checked again after 30 days if a search still lists them, or after a day when the board could not be reached (404/410 waits the full 30 days).
- Each run checks at most 20 new boards and starts no new check after 90 seconds; the rest wait for the next run. Boards already in the catalog skip the check, and following a `no_fit` board by URL collects it as usual.

Feedback distinguishes intent: a duplicate, location mismatch or timing dismissal does not teach a dislike of that title. A company-fit dismissal affects the company, while off-target role feedback affects title tokens. The AWS feedback projection includes the dismiss reason, matching local behavior.

## Access

- One Cognito user pool holds the dashboard's accounts. Only an administrator can create them, and each needs a password and an authenticator app.
- The dashboard signs in on Cognito's hosted page using the authorization code flow with PKCE. It holds no client secret. Tokens stay in `sessionStorage`, so closing the tab ends the session on that device.
- API Gateway validates the access token (signature, issuer, client, expiry, scope) before invoking Lambda. Only `GET /health` and CORS preflight are open. The API Lambda also refuses any other request without verified claims, so a route added without the authorizer stays closed.
- Access tokens last 15 minutes and renew for up to a day. API Gateway checks them offline, so an access token already issued works until it expires, even after sign-out.
- Every account sees the same data. Separate users would need per-user review state first.
- Requests are limited to 10 per second with bursts of 20 (`api_rate_limit`, `api_burst_limit`). The limit is shared by all callers and AWS applies it on a best-effort basis: it bounds cost, but a flood can still slow the owner down. Per-visitor limits would need a different API type or a WAF in front.

## Ranking and presentation

Keyword matching uses word boundaries so `laws` does not count as AWS and `Business` does not count as US. Overlapping title phrases contribute one title bonus. Obvious off-target titles and generic roles without infrastructure intent cannot cross the default score threshold merely by listing cloud tools.

The shortlist uses a bounded first-seen window, country confirmation by default, duplicate suppression, reviewed-history suppression and a per-company cap. Empty results include bounded diagnostics explaining whether discovery, geography, fit or availability removed the candidates; the requested window is never silently broadened. Private salary/seniority/state settings are applied during scoring, with uncertain compensation retained for review. Search, source, first-seen and US-confirmation filters run before pagination and use the same behavior for export. AWS requests project full descriptions only when text search needs them.

## Reliability

- Conditional collector locking prevents overlapping Lambda collection runs; locks expire after the function's own deadline, so a timed-out run cannot overlap the next one.
- Each run is recorded as `running` before collection starts. The collector stops starting new boards two minutes before the Lambda deadline; unvisited boards keep their last-checked time and are selected first next run. A run that reaches this limit before checking any board is recorded as `failed`.
- Known boards can still collect when board search fails. Each run stores a `discovery` report: boards found, failed searches and the last error per strategy, plus how many new boards were checked, added, unreachable and left waiting. The dashboard shows it under collection health and turns it red when no search found any board. A failed search does not change the run's `health`.
- Followed/seeded boards stay scheduled through transient fetch failures; only an ATS 404/410 marks them dead. Discovered boards still age out after repeated failures. Rediscovery or following by URL never replaces a stored company name with the board slug, which keeps job `source_name` partitions stable for availability checks.
- Structured run/source logs and metrics support troubleshooting.
- Each finished run records boards selected, succeeded, failed, deferred (not reached before the deadline) and empty (answered with zero postings), plus a `health` value: `healthy` (no failures), `partial` (some failures, at least half of attempted boards succeeded), `degraded` (more than half failed), `empty` (boards answered but no postings came back at all, usually a provider or parser break) or `failed` (no board succeeded). Skipped and running records have no health. Runs recorded before these counts existed keep their old meaning: completed runs count as healthy or partial.
- Freshness counts only `healthy` and `partial` runs. `GET /health/freshness` reports the latest such run, the latest finished attempt of any health and a per-board summary (followed/active boards fetched within the window, overdue past five days, currently failing). The `SuccessfulCrawls` metric is emitted only for those runs and drives the 24-hour freshness alarm, so an all-failed, mostly failed or empty crawl cannot keep it green. `SourcesSucceeded`, `SourcesFailed` and `JobsFound` are emitted for every run.
- Retry/backoff handles transient ATS failures.
- Browser requests ignore obsolete responses; one failing insight panel does not blank the others.

## Deliberate limits

- The deployed ranked/newest/status reads use compact global secondary indexes, enabled after a guarded backfill and parity verification on November 15, 2026. See [measured performance](performance.md). Full-description search still scans the base table; deep offset pages replay prior index pages. See [the indexed feed rollout](feed-indexes.md).
- The shortlist considers at most 1,000 recent candidates and 1,000 reviewed records per request. It is a personal-scale feed.
- Missing/closed reconciliation uses validated complete Ashby/Greenhouse snapshots, with repeated checks separated by 12 hours before closure. Other providers rely on last-seen filtering. Review history is retained. See [availability and concurrency rules](availability.md).
- Search indexing is incomplete. The starter catalog is a small verified starting point, not comprehensive market coverage.
- The deployed API is for one owner. CORS is not access control; the token check is.
- Terraform manages the resources, but a clean local test run does not establish that the deployed environment has no drift. Check a real plan and perform a deployed smoke test when releasing.
- Budget alarms notify; they do not stop spending.
