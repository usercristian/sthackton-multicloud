terraform {
  required_version = ">= 1.12.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }

  backend "s3" {
    # bucket, key, region e encrypt são injetados dinamicamente via -backend-config
  }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = local.finops_tags
  }
}
