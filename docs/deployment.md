# Deployment setup and state recovery

How the GitHub release path is built, how to set it up once, and how to recover its state. For day-to-day releases use the [runbook](runbook.md).

## Design

| Piece | Where | Notes |
| --- | --- | --- |
| State bucket, GitHub OIDC provider, two roles | `infra/bootstrap` | Applied by hand by an administrator; the GitHub roles cannot change it |
| Application | `infra/terraform` | State in S3 with versioning, encryption and native locking |
| Release | `.github/workflows/deploy.yml` | Started by hand from `main` |

- **Plan role** (`release-plan` environment, no approval): reads the stack, state and private variables, and saves plans. It cannot read stored jobs or notes.
- **Deploy role** (`release` environment, approval required): updates Lambda code and settings, dashboard files, API routes, schedules, alarms and log retention. IAM, tables, buckets, CloudFront, sign-in and API settings, and deletions of those, are blocked by the plan check and by IAM; an administrator applies them by hand.
- Both roles require this repository's immutable ID, the `main` branch and their own environment. Fork pull requests get no OIDC token or secrets. Comment-triggered workflows run on `main` but outside these environments, so they cannot use the roles.
- The repository and its logs are public. Private values stay in `terraform.tfvars` in the state bucket, never in GitHub. Full plans and Terraform output go to `plans/<run>-<attempt>/` in the same bucket and expire after 14 days; the log shows only addresses, actions and attribute names.

## One-time setup

Run as an AWS administrator, from a checkout that contains `infra/bootstrap`, while nobody else is applying. `LIVE` is the checkout that holds the current local state.

```bash
umask 077
eval "$(aws configure export-credentials --format env)"
export STATE_BUCKET="job-finder-tfstate-$(aws sts get-caller-identity --query Account --output text)-us-west-2"
export LIVE=~/repos/job-finder/infra/terraform
export BACKUP=~/job-finder-state-backup-$(date +%Y%m%d)
```

**1. Back up.** Keep this directory until several releases have succeeded.

```bash
mkdir "$BACKUP"
cp -p "$LIVE"/terraform.tfstate "$LIVE"/terraform.tfstate.backup "$LIVE"/terraform.tfvars "$BACKUP"/
terraform -chdir="$LIVE" state list > "$BACKUP/resources.txt"
(cd "$BACKUP" && sha256sum * > SHA256SUMS)
```

**2. Create the bucket and roles.** The bucket is created first because the bootstrap stack stores its own state there. Expect one import and no destroys.

```bash
aws s3api create-bucket --bucket "$STATE_BUCKET" --region us-west-2 \
  --create-bucket-configuration LocationConstraint=us-west-2
distribution="$(aws cloudfront list-distributions --output text \
  --query "DistributionList.Items[?starts_with(Origins.Items[0].DomainName, 'job-finder-dev-')].Id")"
terraform -chdir=infra/bootstrap init -backend-config="bucket=$STATE_BUCKET"
terraform -chdir=infra/bootstrap apply -var "dashboard_distribution_id=$distribution"
```

**3. Copy the variables and state.** Upload the state file as it is. `terraform init -migrate-state` copies the resources but gives the state a new lineage, and Terraform would then treat the backup as a different state.

```bash
aws s3 cp "$BACKUP/terraform.tfvars" "s3://$STATE_BUCKET/job-finder/dev/terraform.tfvars"
aws s3 cp "$BACKUP/terraform.tfstate" "s3://$STATE_BUCKET/job-finder/dev/terraform.tfstate"
terraform -chdir=infra/terraform init -backend-config="bucket=$STATE_BUCKET"
```

**4. Verify.** The resource lists, serial and lineage must match the backup. The plan should show only the two Lambda `source_code_hash` updates (the package now has fixed file modes) and the new output. Stop on anything else.

```bash
terraform -chdir=infra/terraform state list | diff - "$BACKUP/resources.txt"
terraform -chdir=infra/terraform state pull | grep -E '^  "(serial|lineage)"'
grep -E '^  "(serial|lineage)"' "$BACKUP/terraform.tfstate"
terraform -chdir=infra/terraform plan -var-file="$BACKUP/terraform.tfvars"
```

**5. Retire the local state.** An old checkout with no state would plan to create everything again. This placeholder makes Terraform stop instead. From then on, run Terraform from a [clean copy](runbook.md#changes-applied-by-hand).

```bash
rm "$LIVE"/terraform.tfstate.backup "$LIVE"/terraform.tfvars
echo "State moved to S3; see docs/deployment.md" > "$LIVE/terraform.tfstate"
```

**6. Configure GitHub.** Create both environments before the first run: GitHub creates a missing environment without any protection.

```bash
repo=SBellamy/job-finder
reviewer="$(gh api user --jq .id)"
branches='"deployment_branch_policy":{"protected_branches":false,"custom_branch_policies":true}'
gh api -X PUT "repos/$repo/environments/release-plan" --input - <<< "{$branches}"
gh api -X PUT "repos/$repo/environments/release" --input - \
  <<< "{$branches,\"can_admins_bypass\":false,\"reviewers\":[{\"type\":\"User\",\"id\":$reviewer}]}"
for name in release-plan release; do
  gh api -X POST "repos/$repo/environments/$name/deployment-branch-policies" -f name=main -f type=branch
done
aws sts get-caller-identity --query Account --output text | gh secret set AWS_ACCOUNT_ID --repo "$repo"
```

Also require pull requests and the `validate` check on `main`. Code on `main` runs with the plan role before anyone approves it, so `main` must not accept direct pushes from automation.

**7. Merge and release.** Merge the pull request that adds the S3 backend, then run the Deploy workflow. The first plan should match step 4.

**Backing out.** Until the first apply after step 3, the S3 state is only a copy: put the backup files back in `LIVE` and leave the pull request unmerged. After an apply the backup is stale; use the recovery steps below instead.

## Sign-in

### First rollout

Done on December 24, 2026; a rebuild would need these steps again. The release workflow cannot create the sign-in resources, so an administrator applies them by hand. Run every step from the [clean copy](runbook.md#changes-applied-by-hand) made in the runbook's step 1. Set `distribution` as in the one-time setup, and check that `allowed_origin` in the private variables is the dashboard URL.

1. Apply `infra/bootstrap` first. It lets the release roles read sign-in settings; without it, later plans fail.

   ```bash
   terraform -chdir=infra/bootstrap init -backend-config="bucket=$STATE_BUCKET"
   terraform -chdir=infra/bootstrap apply -var "dashboard_distribution_id=$distribution"
   ```

2. Apply `infra/terraform` using the runbook's steps 2 and 3. Expect new Cognito resources and an authorizer, updates to the API, its stage, nine routes, the Lambdas and the dashboard files, and no destroys. From here the dashboard is closed until step 3.
3. Create your account, below.
4. Check that anonymous requests are refused, then sign in and check that jobs load.

   ```bash
   export API_BASE_URL="$(terraform -chdir=infra/terraform output -raw api_base_url)"
   export DASHBOARD_URL="$(terraform -chdir=infra/terraform output -raw dashboard_url)"
   python3 .github/scripts/smoke_test.py
   ```

Reverting this change would make the API public again.

### Accounts

Run these from the [clean copy](runbook.md#changes-applied-by-hand) made in the runbook's step 1.

```bash
pool="$(terraform -chdir=infra/terraform output -raw user_pool_id)"
email=you@example.com
aws cognito-idp admin-create-user --user-pool-id "$pool" --username "$email" \
  --user-attributes Name=email,Value="$email" Name=email_verified,Value=true
```

Cognito emails a temporary password that lasts three days. The first sign-in asks for a new password and an authenticator app.

- **Lost authenticator.** Run `aws cognito-idp admin-delete-user --user-pool-id "$pool" --username "$email"`, then create the account again. Jobs and notes are not tied to the account.
- **Suspected misuse.** Run `aws cognito-idp admin-user-global-sign-out` with the same arguments, then reset the password. An access token already issued can work for up to 15 more minutes.

## State recovery

Restoring an earlier state version was rehearsed on December 14, 2026, during the migration.

Run these from the [clean copy](runbook.md#changes-applied-by-hand) made in the runbook's step 1. Keep `-chdir`: without it, `state push` succeeds but writes a local file and leaves the S3 state broken. Start every recovery by confirming that no Deploy run or local apply is active, and finish it with a plan that shows no unexpected changes.

- **Stuck lock.** `terraform -chdir=infra/terraform force-unlock <lock-id>`, using the ID from the error message.
- **State not saved after an apply.** The workflow stores `errored.tfstate` beside the run's plan. Download it to the root of the copy and run `terraform -chdir=infra/terraform state push - < errored.tfstate`.
- **Damaged state.** Every write is a new object version. Find the last good one and copy it back over the current object:

  ```bash
  key=job-finder/dev/terraform.tfstate
  aws s3api list-object-versions --bucket "$STATE_BUCKET" --prefix "$key" \
    --query 'Versions[?Key==`'"$key"'`].[LastModified,VersionId,Size]' --output text
  aws s3api copy-object --bucket "$STATE_BUCKET" --key "$key" \
    --copy-source "$STATE_BUCKET/$key?versionId=<version-id>"
  ```

- **Lost bucket.** Recreate it as in step 2, importing the existing OIDC provider and roles, then initialize `infra/terraform` and push the newest copy you have with `terraform -chdir=infra/terraform state push - < <copy>`. Take one after larger changes with `terraform -chdir=infra/terraform state pull`, and store it privately.
