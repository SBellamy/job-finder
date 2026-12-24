# Runs against mocked providers: no AWS credentials, nothing is created.
mock_provider "aws" {
  mock_resource "aws_lambda_function" {
    defaults = {
      arn        = "arn:aws:lambda:us-west-2:123456789012:function:example"
      invoke_arn = "arn:aws:apigateway:us-west-2:lambda:path/2015-03-31/functions/example/invocations"
    }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/example" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:us-west-2:123456789012:log-group:example" }
  }
  mock_resource "aws_apigatewayv2_api" {
    defaults = {
      id            = "abc123defg"
      api_endpoint  = "https://abc123defg.execute-api.us-west-2.amazonaws.com"
      execution_arn = "arn:aws:execute-api:us-west-2:123456789012:abc123defg"
    }
  }
  mock_resource "aws_apigatewayv2_authorizer" {
    defaults = { id = "auth01" }
  }
  mock_resource "aws_cloudfront_distribution" {
    defaults = {
      arn         = "arn:aws:cloudfront::123456789012:distribution/EXAMPLE"
      domain_name = "example.cloudfront.net"
    }
  }
  mock_resource "aws_cognito_user_pool" {
    defaults = { id = "us-west-2_example" }
  }
  mock_resource "aws_cognito_user_pool_client" {
    defaults = { id = "client01" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{}" }
  }
}

variables {
  aws_region     = "us-west-2"
  allowed_origin = "https://example.cloudfront.net"
}

run "access" {
  assert {
    condition = alltrue([
      for route in [
        aws_apigatewayv2_route.health_freshness,
        aws_apigatewayv2_route.jobs,
        aws_apigatewayv2_route.job_detail,
        aws_apigatewayv2_route.jobs_export,
        aws_apigatewayv2_route.digest,
        aws_apigatewayv2_route.sources,
        aws_apigatewayv2_route.sources_create,
        aws_apigatewayv2_route.source_update,
        aws_apigatewayv2_route.job_update,
      ] : route.authorization_type == "JWT" && route.authorizer_id == "auth01" && contains(route.authorization_scopes, "openid")
    ])
    error_message = "Every route that reads or changes data must require sign-in."
  }

  assert {
    condition = (
      one(aws_apigatewayv2_authorizer.sign_in.jwt_configuration).issuer == "https://cognito-idp.us-west-2.amazonaws.com/us-west-2_example" &&
      one(aws_apigatewayv2_authorizer.sign_in.jwt_configuration).audience == toset(["client01"])
    )
    error_message = "The API must accept tokens only from this pool and client."
  }

  assert {
    condition = (
      one(aws_cognito_user_pool.dashboard.admin_create_user_config).allow_admin_create_user_only &&
      aws_cognito_user_pool.dashboard.mfa_configuration == "ON"
    )
    error_message = "Accounts must be created by an administrator and use an authenticator app."
  }

  assert {
    condition = (
      aws_cognito_user_pool_client.dashboard.allowed_oauth_flows == toset(["code"]) &&
      aws_cognito_user_pool_client.dashboard.explicit_auth_flows == toset(["ALLOW_REFRESH_TOKEN_AUTH"]) &&
      aws_cognito_user_pool_client.dashboard.callback_urls == toset(["https://example.cloudfront.net/"])
    )
    error_message = "Sign-in must use the code flow and return only to the dashboard."
  }

  assert {
    condition = (
      one(aws_apigatewayv2_stage.default.default_route_settings).throttling_rate_limit == 10 &&
      one(aws_apigatewayv2_stage.default.default_route_settings).throttling_burst_limit == 20
    )
    error_message = "The API must have request limits."
  }

  assert {
    condition = jsondecode(aws_s3_object.dashboard_config.content).auth == {
      url      = "https://job-finder-dev-abc123defg.auth.us-west-2.amazoncognito.com"
      clientId = "client01"
      scope    = "openid"
    }
    error_message = "The dashboard needs the sign-in address and client ID."
  }
}
