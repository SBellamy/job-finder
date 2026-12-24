# Sign-in for the dashboard. Accounts are created by an administrator; there is
# no public sign-up. See docs/deployment.md for the first account.

locals {
  dashboard_url = "https://${aws_cloudfront_distribution.dashboard.domain_name}"
  # Domain prefixes are unique per region. The API ID is unique and, unlike the
  # account ID, is already visible to anyone who can open the dashboard.
  sign_in_domain_prefix = "${local.name_prefix}-${aws_apigatewayv2_api.http.id}"
  sign_in_url           = "https://${local.sign_in_domain_prefix}.auth.${var.aws_region}.amazoncognito.com"
  sign_in_scopes        = ["openid"]
}

resource "aws_cognito_user_pool" "dashboard" {
  name                     = "${local.name_prefix}-dashboard"
  user_pool_tier           = "LITE"
  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]
  mfa_configuration        = "ON"

  software_token_mfa_configuration {
    enabled = true
  }

  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  password_policy {
    minimum_length                   = 14
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = false
    temporary_password_validity_days = 3
  }

  account_recovery_setting {
    recovery_mechanism {
      name     = "verified_email"
      priority = 1
    }
  }

  tags = local.common_tags
}

resource "aws_cognito_user_pool_domain" "dashboard" {
  domain       = local.sign_in_domain_prefix
  user_pool_id = aws_cognito_user_pool.dashboard.id
}

# A browser cannot keep a client secret, so the dashboard uses the authorization
# code flow with PKCE. Password sign-in through the Cognito API stays disabled.
resource "aws_cognito_user_pool_client" "dashboard" {
  name         = "${local.name_prefix}-dashboard"
  user_pool_id = aws_cognito_user_pool.dashboard.id

  generate_secret                      = false
  supported_identity_providers         = ["COGNITO"]
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = local.sign_in_scopes
  explicit_auth_flows                  = ["ALLOW_REFRESH_TOKEN_AUTH"]
  callback_urls                        = ["${local.dashboard_url}/"]
  logout_urls                          = ["${local.dashboard_url}/"]

  prevent_user_existence_errors = "ENABLED"
  enable_token_revocation       = true

  # API Gateway checks tokens offline, so an access token works until it expires
  # even after sign-out. Keep it short; the dashboard renews it quietly.
  access_token_validity  = 15
  id_token_validity      = 15
  refresh_token_validity = 1

  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }
}

resource "aws_apigatewayv2_authorizer" "sign_in" {
  api_id           = aws_apigatewayv2_api.http.id
  name             = "${local.name_prefix}-sign-in"
  authorizer_type  = "JWT"
  identity_sources = ["$request.header.Authorization"]

  jwt_configuration {
    audience = [aws_cognito_user_pool_client.dashboard.id]
    issuer   = "https://cognito-idp.${var.aws_region}.amazonaws.com/${aws_cognito_user_pool.dashboard.id}"
  }
}
