output "state_bucket_name" {
  description = "Bucket for Terraform state, private variables and saved plans."
  value       = aws_s3_bucket.state.bucket
}

output "role_arns" {
  description = "Roles assumed by the Deploy workflow."
  value       = { for name, role in aws_iam_role.github : name => role.arn }
}
