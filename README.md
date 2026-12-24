# Job Finder

[![CI](https://github.com/SBellamy/job-finder/actions/workflows/ci.yml/badge.svg)](https://github.com/SBellamy/job-finder/actions/workflows/ci.yml)

A personal job-search dashboard that finds remote US infrastructure roles directly from employers, explains the fit, and keeps track of what has been reviewed.

Built with Python, AWS Lambda, DynamoDB, S3, API Gateway, CloudFront, EventBridge and Terraform. The same collection and API logic also runs locally without AWS.

## Try the dashboard

Requires Python 3.12+. From the repository root:

```bash
PYTHONPATH=src python3 -m job_finder serve --demo
```

Open [localhost:3000](http://127.0.0.1:3000). Demo mode provides disposable illustrative companies and roles. Save jobs, change filters, read details and follow boards; closing the server discards the sample data. It does not require credentials or change existing local job files.

![Job Finder local demo](docs/dashboard.jpg)

## Collect real jobs

Start with direct employer boards rather than waiting for search discovery:

```bash
PYTHONPATH=src python3 -m job_finder seed-sources --sources config/sources.starter.json
PYTHONPATH=src python3 -m job_finder collect --sources config/sources.starter.json
PYTHONPATH=src python3 -m job_finder serve
```

The starter boards were checked against public ATS APIs on November 14, 2026. Hiring changes; the catalog records subsequent failures and source quality. Run `collect` again to refresh. Workable public flat location/telecommuting/publication fields are normalized alongside nested variants. Local collection and dashboard review should run sequentially because the JSON store is intended for one process at a time.

To expand coverage through search while retaining catalog sources:

```bash
PYTHONPATH=src python3 -m job_finder collect \
  --discovery-strategies '["hn_hiring","bing_rss"]' \
  --discovery-keywords '["devops","sre","platform engineer","cloudops","terraform","aws"]'
```

`hn_hiring` reads the monthly Hacker News hiring threads; `bing_rss` searches by keyword and often finds nothing. Only boards with a job that would reach your shortlist are added. Use `python3 -m job_finder discover` with `--strategies` to see what each search finds without saving anything.

Supported ATS providers: Ashby, Greenhouse, Lever, SmartRecruiters and Workable. The dashboard can follow an employer by pasting its board or job URL. A followed board is collected on a later run; following alone does not trigger a crawl.

## Daily review

- **Shortlist:** newly found, unreviewed matches from the past 24 hours, 3 days or 7 days; at most two per company.
- **Personal fit:** configure salary floor/target, role seniority and explicit remote-state restrictions privately. Unknown pay remains visible with a caveat; known-below-floor salaries are excluded from eligible recommendations.
- **Fit and caveats:** prioritize AWS, Terraform, Ansible, CI/CD, Linux, automation, observability and release engineering. Show contract, Kubernetes-heavy and location uncertainty separately.
- **Freshness:** default to employer postings seen within seven days, with older saved/applied history retained. Track missing/closed postings using guarded complete-board checks. Distinguish employer publication from discovery. Greenhouse edit timestamps are not presented as publication dates.
- **Review:** save, dismiss with a reason, mark applied and keep notes. Read full descriptions on demand.
- **Filters:** search across stored descriptions, ATS source, score, status, confirmed US evidence and jobs found since the previous visit. Filters apply before pagination and to CSV export.
- **Feedback:** “already seen” does not downrank similar DevOps roles. Company and role-fit feedback are treated separately.

The [search profile](docs/search-profile.md) documents the defaults and unknowns. Scores are fit signals, not percentages or hiring predictions. “US confirmed” means country evidence; state residency and authorization requirements still need review.

Build a digest from local data:

```bash
PYTHONPATH=src python3 -m job_finder digest --hours 24 --limit 10 --min-score 60
```

## AWS architecture

```mermaid
flowchart LR
    Scheduler[EventBridge] --> Collector[Collector Lambda]
    ATS[Employer ATS APIs] --> Collector
    Collector --> DB[(DynamoDB jobs / sources / runs)]
    Collector --> Raw[(S3 payloads)]
    Collector --> Monitoring[CloudWatch logs / metrics / alarms]
    User[Browser] --> Frontend[CloudFront + private S3]
    User --> SignIn[Cognito sign-in]
    User --> Gateway[API Gateway + token check]
    Gateway --> API[API Lambda]
    API --> DB
```

Collection normalizes and scores postings before upserting them. Review state survives later crawls. A persistent board catalog provides coverage when search discovery fails. Collector locking, structured logs, freshness metrics and alarms make failures visible.

See the [documentation index](docs/README.md), including [architecture and tradeoffs](docs/architecture.md) for data flow, operational behavior and limits.

The indexed feed is deployed behind a rollback flag; full-description search remains scan-based. The November 15 release reduced the observed median 100-job feed request from 9.90 s to 0.44 s in a three-request comparison; see [performance and migration evidence](docs/performance.md) for measurements and limits.

The deployed dashboard requires sign-in, and every API route that reads or changes data rejects requests without it. Accounts are created by the owner; there is no public sign-up. The local server and demo listen only on this computer and need no account. See the [read-path rollout](docs/feed-indexes.md) for backfill, verification and remaining limits.

## Deploy and verify

This deployment is released by the **Deploy** GitHub workflow: plan, approval, apply, smoke test. See the [runbook](docs/runbook.md) to release and [deployment setup](docs/deployment.md) for state and roles.

To try the stack in your own account with local state:

```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars
# Set region, allowed_origin, collection settings and an optional budget email.
printf 'terraform {\n  backend "local" {}\n}\n' > backend_override.tf
terraform init
terraform plan
terraform apply
```

Then [create your account](docs/deployment.md#sign-in); the dashboard shows nothing without one. Terraform outputs the dashboard URL, API base URL, collector Lambda name, jobs table and raw payload bucket. Set `allowed_origin` to the dashboard's CloudFront origin. Use `terraform output` to retrieve deployed values; do not commit local state or variables.

To follow a known board, sign in and paste its URL under **Employer sources**.

After deployment, run a collection to refresh existing records with the current normalization and scoring. Sign in and check collection health, the job list and the review actions. A local test run does not substitute for a Terraform drift check or a deployed smoke test.

## Development

```bash
python3 -m pip install -e ".[test]"
python3 -m unittest discover -s tests -v
node --check frontend/app.js
node --test tests/*.test.cjs
terraform -chdir=infra/terraform init -backend=false && terraform -chdir=infra/terraform test
```

CI runs Python regression tests, frontend checks and Terraform validation. Tests cover geography, role relevance, feedback, provider fields, shortlist freshness/deduplication, search pagination and preservation of review state.

```text
src/job_finder/      collection, normalization, scoring, API, CLI, local server
src/job_finder/ats/  provider adapters
frontend/           dependency-free dashboard
infra/terraform/    AWS infrastructure
config/             example and verified starter boards
tests/             behavioral regression tests
docs/              search profile and architecture decisions
```

## Roadmap and operations

The [roadmap](docs/roadmap.md) prioritizes access control, availability reconciliation, search quality, reproducible releases and measured performance. The [runbook](docs/runbook.md) covers deployment checks, rollback and collection failures.

## Current scope

The dashboard and CLI generate a shortlist; email delivery is not implemented. Non-ATS career pages are not collected. Missing/closed reconciliation currently covers complete Ashby and Greenhouse boards; other providers use recency filtering. Source coverage is incomplete. See [availability rules and limits](docs/availability.md). [The roadmap](docs/roadmap.md) tracks the remaining product work.
