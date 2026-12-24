# Two roles keep write access behind the release approval:
#   plan   - release-plan environment; reads the stack, state and private variables
#   deploy - release environment, after approval; applies app changes
# Trusting the main branch alone is not enough: comment-triggered workflows such
# as claude.yml also run on main with an OIDC token.
# IAM, data stores, buckets and CloudFront settings stay a manual admin change.

data "aws_apigatewayv2_apis" "app" {
  name          = "${var.name_prefix}-http"
  protocol_type = "HTTP"
}

locals {
  oidc_host = "token.actions.githubusercontent.com"

  state_arn = "${aws_s3_bucket.state.arn}/${var.state_key}"
  plans_arn = "${aws_s3_bucket.state.arn}/plans/*"

  app_bucket_arns = [
    for suffix in ["dashboard", "raw-payloads"] :
    "arn:aws:s3:::${var.name_prefix}-${local.account_id}-${var.aws_region}-${suffix}"
  ]
  dashboard_objects_arn = "${local.app_bucket_arns[0]}/*"

  regional         = "${var.aws_region}:${local.account_id}"
  api_arn          = "arn:aws:apigateway:${var.aws_region}::/apis/${one(data.aws_apigatewayv2_apis.app.ids)}"
  distribution_arn = "arn:aws:cloudfront::${local.account_id}:distribution/${var.dashboard_distribution_id}"
  function_arns    = [for name in ["api", "collector"] : "arn:aws:lambda:${local.regional}:function:${var.name_prefix}-${name}"]
  table_arns       = [for name in ["jobs", "crawl-runs", "sources"] : "arn:aws:dynamodb:${local.regional}:table/${var.name_prefix}-${name}"]
  alarm_arn        = "arn:aws:cloudwatch:${local.regional}:alarm:${var.name_prefix}-*"
  schedule_arn     = "arn:aws:scheduler:${local.regional}:schedule/default/${var.name_prefix}-*"
  log_group_arns = [
    for group in ["/aws/lambda/${var.name_prefix}-*", "/aws/apigateway/${var.name_prefix}-*"] :
    "arn:aws:logs:${local.regional}:log-group:${group}"
  ]
  service_role_arns = {
    for name in ["lambda", "scheduler"] : name => "arn:aws:iam::${local.account_id}:role/${var.name_prefix}-${name}-role"
  }

  # Claims each role requires in addition to the audience and repository ID.
  role_claims = {
    for role, environment in var.github_environments : role => {
      sub         = "repo:${var.github_repository}:environment:${environment}"
      ref         = "refs/heads/main"
      environment = environment
    }
  }
}

resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://${local.oidc_host}"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "github_trust" {
  for_each = local.role_claims

  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }

    dynamic "condition" {
      for_each = merge(
        { aud = "sts.amazonaws.com", repository_id = var.github_repository_id },
        each.value,
      )
      content {
        test     = "StringEquals"
        variable = "${local.oidc_host}:${condition.key}"
        values   = [condition.value]
      }
    }
  }
}

resource "aws_iam_role" "github" {
  for_each = local.role_claims

  name                 = "${var.name_prefix}-github-${each.key}"
  description          = "GitHub Actions ${each.key} role for ${var.github_repository}"
  assume_role_policy   = data.aws_iam_policy_document.github_trust[each.key].json
  max_session_duration = 3600
}

# Everything `terraform plan` reads, taken from a traced plan of this stack.
data "aws_iam_policy_document" "read" {
  statement {
    sid       = "ListStateBucket"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.state.arn]
  }

  statement {
    sid       = "ReadState"
    actions   = ["s3:GetObject"]
    resources = [local.state_arn]
  }

  statement {
    sid       = "LockState"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${local.state_arn}.tflock"]
  }

  statement {
    sid = "ReadAppBuckets"
    actions = [
      "s3:GetAccelerateConfiguration",
      "s3:GetBucketAcl",
      "s3:GetBucketCORS",
      "s3:GetBucketLogging",
      "s3:GetBucketObjectLockConfiguration",
      "s3:GetBucketOwnershipControls",
      "s3:GetBucketPolicy",
      "s3:GetBucketPublicAccessBlock",
      "s3:GetBucketRequestPayment",
      "s3:GetBucketTagging",
      "s3:GetBucketVersioning",
      "s3:GetBucketWebsite",
      "s3:GetEncryptionConfiguration",
      "s3:GetLifecycleConfiguration",
      "s3:GetReplicationConfiguration",
      "s3:ListBucket",
    ]
    resources = local.app_bucket_arns
  }

  statement {
    sid       = "ReadDashboardObjects"
    actions   = ["s3:GetObject", "s3:GetObjectTagging"]
    resources = [local.dashboard_objects_arn]
  }

  statement {
    sid = "ReadFunctions"
    actions = [
      "lambda:GetFunction",
      "lambda:GetFunctionCodeSigningConfig",
      "lambda:GetFunctionConfiguration",
      "lambda:GetPolicy",
      "lambda:ListVersionsByFunction",
    ]
    resources = local.function_arns
  }

  # Table settings only: no item reads, so stored jobs and notes stay private.
  statement {
    sid = "DescribeTables"
    actions = [
      "dynamodb:DescribeContinuousBackups",
      "dynamodb:DescribeTable",
      "dynamodb:DescribeTimeToLive",
      "dynamodb:ListTagsOfResource",
    ]
    resources = local.table_arns
  }

  statement {
    sid       = "ReadApi"
    actions   = ["apigateway:GET"]
    resources = [local.api_arn, "${local.api_arn}/*"]
  }

  statement {
    sid = "ReadServiceRoles"
    actions = [
      "iam:GetRole",
      "iam:GetRolePolicy",
      "iam:ListAttachedRolePolicies",
      "iam:ListRolePolicies",
    ]
    resources = values(local.service_role_arns)
  }

  statement {
    sid       = "ReadDistribution"
    actions   = ["cloudfront:GetDistribution", "cloudfront:ListTagsForResource"]
    resources = [local.distribution_arn]
  }

  statement {
    sid       = "ReadOriginAccessControl"
    actions   = ["cloudfront:GetOriginAccessControl"]
    resources = ["arn:aws:cloudfront::${local.account_id}:origin-access-control/*"]
  }

  statement {
    sid       = "ReadBudget"
    actions   = ["budgets:ListTagsForResource", "budgets:ViewBudget"]
    resources = ["arn:aws:budgets::${local.account_id}:budget/${var.name_prefix}-monthly-budget"]
  }

  statement {
    sid       = "ReadSchedules"
    actions   = ["scheduler:GetSchedule"]
    resources = [local.schedule_arn]
  }

  statement {
    sid       = "ReadAlarmTags"
    actions   = ["cloudwatch:ListTagsForResource"]
    resources = [local.alarm_arn]
  }

  statement {
    sid       = "ReadLogGroupTags"
    actions   = ["logs:ListTagsForResource"]
    resources = local.log_group_arns
  }

  # Sign-in settings only: these calls cannot list or read accounts.
  statement {
    sid = "ReadSignIn"
    actions = [
      "cognito-idp:DescribeUserPool",
      "cognito-idp:DescribeUserPoolClient",
      "cognito-idp:GetUserPoolMfaConfig",
    ]
    resources = ["arn:aws:cognito-idp:${local.regional}:userpool/*"]
  }

  # These list/describe calls do not support narrower resources.
  statement {
    sid = "DescribeAccountWide"
    actions = [
      "cloudfront:GetCachePolicy",
      "cloudfront:ListCachePolicies",
      "cloudwatch:DescribeAlarms",
      "cognito-idp:DescribeUserPoolDomain",
      "logs:DescribeLogGroups",
    ]
    resources = ["*"]
  }
}

data "aws_iam_policy_document" "plan" {
  statement {
    sid       = "ReadPrivateVariables"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.state.arn}/${var.tfvars_key}"]
  }

  statement {
    sid       = "SavePlan"
    actions   = ["s3:PutObject"]
    resources = [local.plans_arn]
  }
}

data "aws_iam_policy_document" "deploy" {
  statement {
    sid       = "WriteState"
    actions   = ["s3:PutObject"]
    resources = [local.state_arn]
  }

  statement {
    sid       = "ReadPlanAndSaveLog"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = [local.plans_arn]
  }

  statement {
    sid       = "PublishDashboard"
    actions   = ["s3:PutObject", "s3:DeleteObject"]
    resources = [local.dashboard_objects_arn]
  }

  statement {
    sid       = "InvalidateDashboard"
    actions   = ["cloudfront:CreateInvalidation", "cloudfront:GetInvalidation"]
    resources = [local.distribution_arn]
  }

  statement {
    sid = "UpdateFunctions"
    actions = [
      "lambda:TagResource",
      "lambda:UntagResource",
      "lambda:UpdateFunctionCode",
      "lambda:UpdateFunctionConfiguration",
    ]
    resources = local.function_arns
  }

  # Hand existing roles to their own service only; the roles cannot be edited.
  dynamic "statement" {
    for_each = local.service_role_arns
    content {
      sid       = "Pass${title(statement.key)}Role"
      actions   = ["iam:PassRole"]
      resources = [statement.value]

      condition {
        test     = "StringEquals"
        variable = "iam:PassedToService"
        values   = ["${statement.key}.amazonaws.com"]
      }
    }
  }

  statement {
    sid     = "UpdateRoutes"
    actions = ["apigateway:POST", "apigateway:PATCH", "apigateway:DELETE"]
    resources = flatten([
      for kind in ["routes", "integrations"] : ["${local.api_arn}/${kind}", "${local.api_arn}/${kind}/*"]
    ])
  }

  statement {
    sid       = "UpdateSchedules"
    actions   = ["scheduler:CreateSchedule", "scheduler:DeleteSchedule", "scheduler:UpdateSchedule"]
    resources = [local.schedule_arn]
  }

  statement {
    sid = "UpdateAlarms"
    actions = [
      "cloudwatch:DeleteAlarms",
      "cloudwatch:PutMetricAlarm",
      "cloudwatch:TagResource",
      "cloudwatch:UntagResource",
    ]
    resources = [local.alarm_arn]
  }

  statement {
    sid       = "UpdateLogRetention"
    actions   = ["logs:PutRetentionPolicy"]
    resources = local.log_group_arns
  }
}

resource "aws_iam_role_policy" "read" {
  for_each = local.role_claims

  name   = "read-stack"
  role   = aws_iam_role.github[each.key].id
  policy = data.aws_iam_policy_document.read.json
}

resource "aws_iam_role_policy" "plan" {
  name   = "save-plan"
  role   = aws_iam_role.github["plan"].id
  policy = data.aws_iam_policy_document.plan.json
}

resource "aws_iam_role_policy" "deploy" {
  name   = "apply-release"
  role   = aws_iam_role.github["deploy"].id
  policy = data.aws_iam_policy_document.deploy.json
}
