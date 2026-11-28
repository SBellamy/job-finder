# Search profile

The default ranking is tuned for one personal search. This is a product brief, not a general measure of job quality or a prediction of hiring success.

## Target

- US remote infrastructure, SRE, platform, DevOps/DevSecOps, cloud operations and Linux/systems work.
- Adjacent production engineering, developer productivity, internal tooling, build/release and operational AI/data infrastructure roles when responsibilities overlap. Titles are discovery hints, not an allowlist.
- Hands-on ownership of infrastructure, delivery workflows and production reliability.
- AWS, Terraform, Ansible, CI/CD, Linux, automation and observability.
- Release/build engineering and RPM packaging are relevant adjacent roles.
- Prefer smaller to midsize SaaS companies when source metadata establishes that fit.
- Deprioritize Kubernetes-heavy specialization; an incidental Kubernetes requirement is a small tradeoff, not an exclusion.
- Prefer direct employer/ATS postings and avoid repeatedly reviewing copies of the same role.

Ranking also recognizes ownership of infrastructure operations, delivery workflows, production reliability and developer tooling. Action/object phrases in a description contribute bounded bonuses; a technology list alone does not establish those responsibilities. Generic software titles can qualify, and operational AI/data platforms can escape a blanket specialization cap when multiple duties establish infrastructure ownership. Model-training research roles and billing/payment product-development roles with little infrastructure evidence remain lower priority. This is a deterministic approximation, so recommendations still need review.

A GTM/business-systems title combined with Salesforce/ERP platform specialization is treated as off-target even when cloud keywords are present. An infrastructure title that merely mentions integrations with those tools retains its normal ranking.

## Daily workflow

1. Check collection health and a small shortlist of newly found roles.
2. See why each role fits, plus caveats such as contract work or unconfirmed US eligibility.
3. Read the full description, then save, dismiss with a reason, or mark applied.
4. Return to jobs found since the previous visit.
5. Follow useful employer boards so coverage survives unreliable search indexing.

## Unknowns and interpretation

Personal salary, seniority and remote-state preferences are supplied privately; no personal thresholds are committed. Copy `config/search-profile.example.json` to the ignored `config/search-profile.local.json` for local collection, or set the sensitive Terraform `search_profile` variable for AWS. `JOB_SEARCH_PROFILE_JSON` takes precedence over the local file. An empty profile preserves the baseline behavior.

A known annual USD salary ceiling below the configured floor is excluded from eligible recommendations, including when the score filter is lowered. A range overlapping the floor stays eligible; a preferred salary target only affects ranking. Missing pay, hourly rates and other currencies are left uncertain rather than guessed into annual USD. Equity and bonuses do not inflate base-salary ranges. Salary bounds and seniority are included in summaries and export.

Preferred seniority applies to the role's title/experience evidence, not mentions of senior coworkers in a description. Personal bonuses cannot rescue an otherwise off-target role. Explicit positive residency restrictions are compared with configured remote states; a displayed office city alone is not a residency rule, and an incomplete state list cannot establish ineligibility. State-restricted remote work still needs residency confirmation. On-site and hybrid roles remain outside the remote target. Work authorization rules remain unset unless provided.

Profile changes must be followed by collection or a guarded rescore of existing records. Rescoring must preserve first/last-seen timestamps, notes, review/application history and availability; it is not a new employer observation. The deployment's personal profile is not included in the public frontend configuration.

The dashboard and shortlist default to confirmed US country evidence. Clearing “US confirmed” includes generic remote roles that need further verification. Raw eligibility remains a geography/workplace classification; a low ranking can still indicate poor role fit.

A shortlist window refers to **first discovery**, not necessarily first publication. Known postings older than 30 days are omitted from the shortlist. Unknown publication dates are labeled, not fabricated. Identical company/title/location combinations are grouped conservatively within the shortlist and suppressed when a copy has been reviewed; distinct teams with identical titles and locations can be grouped as a limitation.

The defaults reflect the original project brief recovered from the owner's March 2026 planning conversation, the existing ranking rules, and subsequent clarification that AWS infrastructure also serves as portfolio evidence. Personal résumé files and conversation transcripts are not part of this repository.
