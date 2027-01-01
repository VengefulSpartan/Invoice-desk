# Creates everything the app needs on AWS. Run it from your own computer:
#   terraform init && terraform apply
#
#   visitor -> API Gateway -> web Lambda -> SQS queue -> worker Lambda -> Gemini
#                                 |                          |
#                                 +------ S3 bucket ---------+      (the database is on Neon)
#
# Passwords and keys are not here on purpose: Terraform would save them in its state file.
# They are added by hand to Parameter Store, where only the two Lambdas can read them.

terraform {
  required_version = ">= 1.9"
  required_providers {
    aws     = { source = "hashicorp/aws", version = "~> 6.0" }
    archive = { source = "hashicorp/archive", version = "~> 2.0" }
  }
}

variable "region" {
  description = "Your account's region. Mumbai is ap-south-1."
  default     = "ap-south-1"
}

variable "github_repo" {
  description = <<-TEXT
    The only repository that may deploy, as owner@owner-id/name@repository-id. GitHub adds the two id numbers for
    repositories created since July 2026, so nobody can take over a deleted name. Find them at
    https://api.github.com/repos/OWNER/NAME ("owner.id" and "id").
  TEXT
  default     = "VengefulSpartan@133767798/Invoice-desk@1519446837"
}

variable "alert_email" {
  description = "Where AWS sends failure and cost warnings."
  type        = string
}

variable "monthly_budget_usd" {
  default = 5
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { project = "invoice-desk" }
  }
}

data "aws_caller_identity" "me" {}

locals {
  name    = "invoice-desk"
  account = data.aws_caller_identity.me.account_id
  secrets = "/invoice-desk" # holds /invoice-desk/DATABASE_URL and /invoice-desk/GEMINI_API_KEY
}

# ---- S3: uploaded bills ------------------------------------------------------------------------

resource "aws_s3_bucket" "uploads" {
  bucket        = "${local.name}-uploads-${local.account}"
  force_destroy = true # only demo files, so "terraform destroy" may delete them
}

resource "aws_s3_bucket_public_access_block" "uploads" {
  bucket                  = aws_s3_bucket.uploads.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Visitors' workspaces last one day, so their files are not needed after that.
resource "aws_s3_bucket_lifecycle_configuration" "uploads" {
  bucket = aws_s3_bucket.uploads.id
  rule {
    id     = "delete-old-uploads"
    status = "Enabled"
    filter {}
    expiration {
      days = 1
    }
  }
}

# ---- SQS: the waiting line ---------------------------------------------------------------------

resource "aws_sqs_queue" "jobs" {
  name                       = "${local.name}-jobs"
  visibility_timeout_seconds = 360 # AWS advises six times the worker's time limit
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.failed.arn
    maxReceiveCount     = 3 # must match READ_ATTEMPTS in backend/app/config.py
  })
}

# Jobs that failed three times are kept here, and an alarm sends an email.
resource "aws_sqs_queue" "failed" {
  name                      = "${local.name}-failed"
  message_retention_seconds = 1209600 # 14 days
}

# ---- Lambda: the code --------------------------------------------------------------------------

# A tiny stand-in, so the functions can be created before the first release. GitHub Actions replaces it.
data "archive_file" "placeholder" {
  type        = "zip"
  output_path = "${path.module}/.terraform/placeholder.zip"
  source {
    filename = "placeholder.py"
    content  = "def handler(event, context): return {'statusCode': 503, 'body': 'Not released yet'}"
  }
}

locals {
  functions = {
    web    = { memory = 1024, timeout = 29 } # API Gateway waits at most 30 seconds
    worker = { memory = 1024, timeout = 60 }
  }
}

resource "aws_cloudwatch_log_group" "app" {
  for_each          = local.functions
  name              = "/aws/lambda/${local.name}-${each.key}"
  retention_in_days = 14
}

resource "aws_lambda_function" "app" {
  for_each      = local.functions
  function_name = "${local.name}-${each.key}"
  role          = aws_iam_role.lambda[each.key].arn
  runtime       = "python3.13"
  handler       = "backend.app.lambdas.${each.key}"
  memory_size   = each.value.memory
  timeout       = each.value.timeout
  filename      = data.archive_file.placeholder.output_path
  publish       = true

  environment {
    variables = {
      UPLOADS_BUCKET = aws_s3_bucket.uploads.bucket
      QUEUE_URL      = aws_sqs_queue.jobs.url
      SECRETS_PATH   = local.secrets
      SECURE_COOKIE  = "true"
    }
  }
  logging_config {
    log_format = "JSON"
    log_group  = aws_cloudwatch_log_group.app[each.key].name
  }
  lifecycle {
    ignore_changes = [filename] # releases belong to GitHub Actions, not to Terraform
  }
}

# "live" points at the version visitors use. A release moves it forward, a rollback moves it back.
resource "aws_lambda_alias" "live" {
  for_each         = local.functions
  name             = "live"
  function_name    = aws_lambda_function.app[each.key].function_name
  function_version = aws_lambda_function.app[each.key].version
  lifecycle {
    ignore_changes = [function_version]
  }
}

resource "aws_lambda_event_source_mapping" "jobs" {
  event_source_arn = aws_sqs_queue.jobs.arn
  function_name    = aws_lambda_alias.live["worker"].arn
  batch_size       = 1
  scaling_config {
    maximum_concurrency = 2 # at most two bills are read at once, which also limits spending
  }
  depends_on = [aws_iam_role_policy.worker]
}

# ---- API Gateway: the public address -------------------------------------------------------------

resource "aws_apigatewayv2_api" "web" {
  name          = local.name
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "web" {
  api_id                 = aws_apigatewayv2_api.web.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_alias.live["web"].invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "all" {
  api_id    = aws_apigatewayv2_api.web.id
  route_key = "$default"
  target    = "integrations/${aws_apigatewayv2_integration.web.id}"
}

resource "aws_apigatewayv2_stage" "web" {
  api_id      = aws_apigatewayv2_api.web.id
  name        = "$default"
  auto_deploy = true
  default_route_settings { # extra requests are refused, so nobody can run up the bill
    throttling_rate_limit  = 20
    throttling_burst_limit = 40
  }
}

resource "aws_lambda_permission" "web" {
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.app["web"].function_name
  qualifier     = aws_lambda_alias.live["web"].name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.web.execution_arn}/*"
}

# ---- IAM: what each part may do ------------------------------------------------------------------

resource "aws_iam_role" "lambda" {
  for_each = local.functions
  name     = "${local.name}-${each.key}"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" } }]
  })
}

locals {
  # both functions: write their own logs and read the app's two secrets
  base_permissions = { for name, _ in local.functions : name => [
    { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = "${aws_cloudwatch_log_group.app[name].arn}:*" },
    { Effect = "Allow", Action = ["ssm:GetParametersByPath"], Resource = [for end in ["", "/*"] : "arn:aws:ssm:${var.region}:${local.account}:parameter${local.secrets}${end}"] },
  ] }
}

resource "aws_iam_role_policy" "web" {
  role = aws_iam_role.lambda["web"].id
  policy = jsonencode({ Version = "2012-10-17", Statement = concat(local.base_permissions["web"], [
    { Effect = "Allow", Action = ["s3:PutObject", "s3:GetObject"], Resource = "${aws_s3_bucket.uploads.arn}/uploads/*" },
    { Effect = "Allow", Action = ["sqs:SendMessage"], Resource = aws_sqs_queue.jobs.arn },
  ]) })
}

resource "aws_iam_role_policy" "worker" {
  role = aws_iam_role.lambda["worker"].id
  policy = jsonencode({ Version = "2012-10-17", Statement = concat(local.base_permissions["worker"], [
    { Effect = "Allow", Action = ["s3:GetObject"], Resource = "${aws_s3_bucket.uploads.arn}/uploads/*" },
    { Effect = "Allow", Action = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility", "sqs:GetQueueAttributes"], Resource = aws_sqs_queue.jobs.arn },
  ]) })
}

# Lets GitHub Actions sign in without a stored AWS password (OpenID Connect).
resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

resource "aws_iam_role" "deploy" {
  name = "${local.name}-deploy"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRoleWithWebIdentity"
      Principal = { Federated = aws_iam_openid_connect_provider.github.arn }
      Condition = { StringEquals = {
        "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
        # only the main branch of this one repository
        "token.actions.githubusercontent.com:sub" = "repo:${var.github_repo}:ref:refs/heads/main"
      } }
    }]
  })
}

resource "aws_iam_role_policy" "deploy" {
  role = aws_iam_role.deploy.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect = "Allow"
    Action = ["lambda:UpdateFunctionCode", "lambda:GetFunction", "lambda:GetFunctionConfiguration", "lambda:PublishVersion",
    "lambda:GetAlias", "lambda:UpdateAlias", "lambda:InvokeFunction"]
    Resource = flatten([for f in aws_lambda_function.app : [f.arn, "${f.arn}:*"]])
  }] })
}

# ---- CloudWatch: tell me when something breaks ------------------------------------------------------

resource "aws_sns_topic" "alerts" {
  name = "${local.name}-alerts"
}

resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

locals {
  alarms = {
    bill-failed = {
      about     = "A bill could not be read after three attempts."
      namespace = "AWS/SQS", metric = "ApproximateNumberOfMessagesVisible", statistic = "Maximum", above = 0
      target    = { QueueName = aws_sqs_queue.failed.name }
    }
    bills-waiting = {
      about     = "Bills have been waiting for over ten minutes."
      namespace = "AWS/SQS", metric = "ApproximateAgeOfOldestMessage", statistic = "Maximum", above = 600
      target    = { QueueName = aws_sqs_queue.jobs.name }
    }
    website-errors = {
      about     = "The website returned more than three server errors in five minutes."
      namespace = "AWS/ApiGateway", metric = "5xx", statistic = "Sum", above = 3
      target    = { ApiId = aws_apigatewayv2_api.web.id }
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "alerts" {
  for_each            = local.alarms
  alarm_name          = "${local.name}-${each.key}"
  alarm_description   = each.value.about
  namespace           = each.value.namespace
  metric_name         = each.value.metric
  dimensions          = each.value.target
  statistic           = each.value.statistic
  comparison_operator = "GreaterThanThreshold"
  threshold           = each.value.above
  period              = 300
  evaluation_periods  = 1
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_budgets_budget" "monthly" {
  name         = local.name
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

# ---- What to copy into GitHub ------------------------------------------------------------------------

output "APP_URL" {
  value = aws_apigatewayv2_api.web.api_endpoint
}

output "DEPLOY_ROLE" {
  value = aws_iam_role.deploy.arn
}
