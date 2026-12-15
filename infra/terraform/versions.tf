terraform {
  # 1.11 is the first release with stable S3-native state locking.
  required_version = ">= 1.11.0"

  # The bucket name contains the AWS account ID, so it is supplied at init:
  #   terraform init -backend-config="bucket=$STATE_BUCKET"
  backend "s3" {
    key          = "job-finder/dev/terraform.tfstate"
    region       = "us-west-2"
    encrypt      = true
    use_lockfile = true
  }

  required_providers {
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.5"
    }
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
}

