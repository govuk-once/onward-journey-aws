locals {
  stack_name = "shared-infrastructure"
}

terraform {
  required_version = "1.13.5"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.69.1"
    }

    external = {
      source  = "hashicorp/external"
      version = "~> 2.0"
    }
  }

  backend "s3" {
    # We do not have a workspace_key_prefix because the VPC uses the 'default' workspace.
    # Specify a dedicated static key for the shared network state.
    # (Bucket and region can still be passed in via your .config file during init)
    key = "shared.tfstate"
  }
}

provider "aws" {
  region = "eu-west-2"

  default_tags {
    tags = {
      Product           = "ai-govuk"
      Service           = "onward-journey"
      Component         = "networking"
      Environment       = "shared"
      Owner             = "onward-journey-team"
      Source            = "onward-journey-aws"
      PipelineStackName = local.stack_name
    }
  }
}
