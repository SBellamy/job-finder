variable "aws_region" {
  description = "Region of the application and the state bucket."
  type        = string
  default     = "us-west-2"
}

variable "name_prefix" {
  description = "Resource prefix used by the application stack."
  type        = string
  default     = "job-finder-dev"
}

variable "state_key" {
  description = "State object key used by infra/terraform."
  type        = string
  default     = "job-finder/dev/terraform.tfstate"
}

variable "tfvars_key" {
  description = "Object holding the private deployment variables."
  type        = string
  default     = "job-finder/dev/terraform.tfvars"
}

variable "dashboard_distribution_id" {
  description = "CloudFront distribution the release may invalidate."
  type        = string
}

variable "github_repository" {
  description = "Repository allowed to assume the deployment roles."
  type        = string
  default     = "SBellamy/job-finder"
}

variable "github_repository_id" {
  description = "Immutable repository ID, so a recreated repository with the same name is not trusted."
  type        = string
  default     = "1188232854"
}

variable "github_environments" {
  description = "GitHub environment required by each role. Both must be limited to main."
  type = object({
    plan   = string
    deploy = string
  })
  default = {
    plan   = "release-plan"
    deploy = "release"
  }
}
