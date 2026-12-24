# Release and incident runbook

## Release

Releases run from GitHub. [Deployment setup](deployment.md) explains the roles, private storage and state recovery.

1. Merge the reviewed change to `main`, then start the **Deploy** workflow from `main`. It runs CI, plans, and posts a summary of resource addresses and actions.
2. Read the full plan privately before approving. It contains private values, so do not paste it into GitHub. The run summary shows the path:

   ```bash
   export STATE_BUCKET="job-finder-tfstate-$(aws sts get-caller-identity --query Account --output text)-us-west-2"
   aws s3 cp "s3://$STATE_BUCKET/plans/<run>-<attempt>/plan.txt" -
   ```

3. Stop on changes that do not belong to the release. Otherwise approve the `release` environment. The workflow applies that exact plan, clears the CloudFront cache if dashboard files changed, checks both Lambdas run the new package, and smoke-tests the API, CORS and dashboard. The smoke test is signed out: it proves private routes refuse anonymous requests, not that stored data loads. It refuses a plan made stale by another apply; run it again.
4. If collection changed, trigger one bounded run with an explicit source list and discovery disabled. Check its payload and CloudWatch results; the Lambda invocation status alone does not establish collector success.
5. Sign in to the dashboard. Check that jobs load, and check review persistence without altering an existing decision.

Current resources use the `job-finder` name even if the product branding changes. Do not rename data stores as part of a branding release.

### Changes applied by hand

The workflow blocks changes to IAM, tables, buckets, CloudFront and other resources outside the deploy role. Apply those as an administrator, from a clean copy of `main`. The checkout that held the old local state has a [placeholder](deployment.md#one-time-setup) that makes `terraform init` stop there.

1. Make the clean copy, from the repository root. Keep using the same terminal.

   ```bash
   umask 077
   eval "$(aws configure export-credentials --format env)"
   export STATE_BUCKET="job-finder-tfstate-$(aws sts get-caller-identity --query Account --output text)-us-west-2"
   private="$(mktemp -d)"
   git fetch origin
   git worktree add --detach "$private/main" origin/main
   cd "$private/main"
   terraform -chdir=infra/terraform init -backend-config="bucket=$STATE_BUCKET"
   ```

2. Plan, and read the result. Stop on unexpected destroys or data-store replacement.

   ```bash
   aws s3 cp "s3://$STATE_BUCKET/job-finder/dev/terraform.tfvars" "$private/"
   terraform -chdir=infra/terraform plan -var-file="$private/terraform.tfvars" -out="$private/tfplan"
   ```

3. Apply that plan.

   ```bash
   terraform -chdir=infra/terraform apply "$private/tfplan"
   ```

4. Remove the copy, which holds private values.

   ```bash
   cd -
   git worktree remove "$private/main"
   rm -r "$private"
   ```

## Rollback

Revert the release commit on `main` through a pull request and run Deploy again. This rebuilds the earlier code with the current variables. Do not overwrite or delete job, source or application data, and do not use `terraform destroy` for rollback.

If a run fails during or after apply, read `apply.txt` beside its plan first. State records whatever was applied, so a new run continues from there.

The stack does not use Lambda aliases with immutable release artifacts, so rollback requires a redeploy. Versioned artifacts and aliases belong to R3; do not claim instant rollback until they exist.

## Profile changes

Keep personal settings in the private `terraform.tfvars` in the state bucket, not README or frontend config. Download it, edit it, upload it again (earlier versions are kept) and run a release, then refresh or rescore recent stored candidates with conditional writes. A rescore must not change review fields, availability or observation timestamps. Verify known-below-floor exclusions before pagination/export, unknown-pay retention, preferred seniority and explicit residency restrictions. Check the currently deployed profile identifier against the refreshed records without logging its values.

## Stale or empty feed

- Read the shortlist diagnostics before changing thresholds: no discoveries, no remote/US matches, fit rejection and later deduplication/publication exclusions are different outcomes. Diagnostics are a capped sample and do not invent older picks.
- Read the dashboard's Collection health panel (`GET /health/freshness`, which needs sign-in). `latest_run` is the latest healthy or partial run; `latest_attempt` is the latest finished run of any health. A newer `degraded` attempt means most boards failed (read its `errors`); `empty` means boards answered with no postings at all, which usually points to a provider response or parser change rather than an empty market. `sources` counts followed/active boards fetched within the window, overdue past five days and currently failing; each source's `last_success_at` on `GET /sources` has the detail.
- Check `collector_source_selection` logs for `overdue_count`: active/manual boards without a successful fetch in five days. Their open jobs are about to leave the seven-day view, so a rising count means the schedule or run budget is too small for the catalog. `collector_run_deadline` events show runs that stopped early to finish cleanly. A `running` crawl record older than the lock window marks a run that died without finishing.
- Compare scheduler activity with the collector log group, error metrics and source catalog. Confirm the scheduler points to the intended function.
- Run a bounded explicit-source collection to distinguish discovery failures from ATS/provider failures.
- If no new boards appear, read the board search line under collection health, or `discovery` in the latest run record. It separates a search that failed from one that found nothing and from boards that were checked but had no fitting job.
- Inspect country-confirmation, minimum score, review status and time-window filters before interpreting an empty shortlist as missing data. The default availability view requires an employer observation within seven days and excludes missing/closed postings. Saved/applied history bypasses that selection. See [availability rules](availability.md).
- Check pagination/export/API latency and Lambda logs for timeouts. The default feed uses compact indexes; full-description search still scans. Inspect `jobs_index_read` query-page/read-capacity logs and check the deployed read flag. See [performance evidence](performance.md).

## Privacy and access

The deployed API requires sign-in for everything except `GET /health`. A `401` in the access log is a refused request; a `429` is the shared rate limit. [Deployment setup](deployment.md#sign-in) covers accounts, a lost authenticator and suspected misuse. All accounts share the same notes and source controls, so do not add other people. Keep the résumé PDF, conversation transcripts, credentials, state files and local variables out of Git. The public demo uses illustrative data.

## After an incident

Record symptoms, user impact, detection, root cause, recovery and one verified preventive change. Include timestamps and measured evidence; omit raw credentials, private notes and full job payloads from public incident reports.
