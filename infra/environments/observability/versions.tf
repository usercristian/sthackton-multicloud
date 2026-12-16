terraform {
  required_version = ">= 1.12.0"

  required_providers {
    datadog = {
      source  = "DataDog/datadog"
      version = "~> 3.0"
    }
  }

  backend "s3" {
    # State isolado da camada de observabilidade (key esperada: observability/terraform.tfstate),
    # desacoplado de aws-eks, aws-data, oci-k8s e oci-data para preservar os monitores durante destroy-finops.
    # bucket, key, region e encrypt são injetados dinamicamente via -backend-config.
  }
}

provider "datadog" {
  # Credenciais DD_API_KEY e DD_APP_KEY são lidas exclusivamente via variáveis de ambiente.
  api_url = var.datadog_api_url
}
