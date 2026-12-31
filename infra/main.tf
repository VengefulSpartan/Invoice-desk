# Creates everything the app needs on AWS. Run it once from your own computer:
#   terraform init && terraform apply
# API keys are not here on purpose: Terraform would save them in its state file.
# The GitHub workflow passes them to the container instead.

terraform {
  required_version = ">= 1.9"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

variable "region" {
  description = "Mumbai is the closest region to visitors in India."
  default     = "ap-south-1"
}

variable "github_repo" {
  description = "owner/name of the only repository that may deploy."
  type        = string
}

variable "alert_email" {
  description = "Where AWS sends the cost warning."
  type        = string
}

variable "monthly_budget_usd" {
  default = 15
}

provider "aws" {
  region = var.region
}

data "aws_caller_identity" "me" {}

# The container that runs the app. "nano" has 512 MB of memory and costs $7 a month (December 2026).
resource "aws_lightsail_container_service" "app" {
  name  = "invoice-desk"
  power = "nano"
  scale = 1
}

# Lets GitHub Actions sign in without a stored AWS password (OpenID Connect).
resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

resource "aws_iam_role" "deploy" {
  name = "invoice-desk-deploy"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRoleWithWebIdentity"
      Principal = { Federated = aws_iam_openid_connect_provider.github.arn }
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          # only the main branch of this one repository
          "token.actions.githubusercontent.com:sub" = "repo:${var.github_repo}:ref:refs/heads/main"
        }
      }
    }]
  })
}

resource "aws_iam_role_policy" "deploy" {
  role = aws_iam_role.deploy.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["lightsail:CreateContainerServiceDeployment", "lightsail:GetContainerServices"]
      Resource = "arn:aws:lightsail:${var.region}:${data.aws_caller_identity.me.account_id}:ContainerService/*"
    }]
  })
}

# An email when the month is heading over budget.
resource "aws_budgets_budget" "monthly" {
  name         = "invoice-desk"
  budget_type  = "COST"
  limit_amount = var.monthly_budget_usd
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.alert_email]
  }
}

output "url" {
  value = aws_lightsail_container_service.app.url
}

output "deploy_role" {
  value = aws_iam_role.deploy.arn
}
