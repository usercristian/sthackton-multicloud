terraform {
  required_version = ">= 1.12.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }

  backend "s3" {
    # State totalmente independente de aws-data (key esperada: aws-eks/terraform.tfstate)
  }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = local.finops_tags
  }
}
