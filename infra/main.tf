# On-Call Buddy: CloudWatch alarm -> EventBridge -> Lambda (evidence + Bedrock) -> SNS / Slack.
#
# Unlike Launchpad and Sahayak this is an internal ops tool with no API, so it
# is deployed directly by Terraform (archive_file packages the code; a code
# change changes the hash and Terraform updates the function). No canary: if
# it breaks, the plain CloudWatch alarm emails still go out (see README).

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.7"
    }
  }
  backend "s3" {
    use_lockfile = true
    encrypt      = true
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Project   = "oncall-buddy"
      ManagedBy = "terraform"
      Repo      = "bikash9cmd/oncall-buddy-aws"
    }
  }
}

data "aws_caller_identity" "current" {}

locals {
  name       = "oncall-buddy"
  account_id = data.aws_caller_identity.current.account_id
  # Alarms whose names start with these prefixes are watched.
  alarm_prefixes = [for p in var.watched_prefixes : { prefix = "${p}-" }]
}

# ---------- Notifications ----------

resource "aws_sns_topic" "incidents" {
  name = "${local.name}-incidents"
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.notify_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.incidents.arn
  protocol  = "email"
  endpoint  = var.notify_email
}

# ---------- Lambda ----------

data "archive_file" "code" {
  type        = "zip"
  source_dir  = "${path.module}/../src"
  output_path = "${path.module}/../dist/oncall_buddy.zip"
  excludes    = ["**/__pycache__/**"]
}

data "aws_iam_policy_document" "assume_lambda" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda" {
  name               = "${local.name}-lambda"
  assume_role_policy = data.aws_iam_policy_document.assume_lambda.json
}

resource "aws_iam_role_policy_attachment" "logs" {
  role       = aws_iam_role.lambda.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# Read-only access to exactly the things an engineer would look at, for the
# watched projects only, plus Bedrock and publish to our own topic.
data "aws_iam_policy_document" "permissions" {
  statement {
    sid       = "ReadAlarmsAndMetrics"
    actions   = ["cloudwatch:GetMetricData", "cloudwatch:DescribeAlarms"]
    resources = ["*"] # these actions don't support resource-level permissions
  }
  statement {
    sid     = "ReadWatchedLogs"
    actions = ["logs:FilterLogEvents"]
    resources = [for p in var.watched_prefixes :
    "arn:aws:logs:${var.region}:${local.account_id}:log-group:/aws/lambda/${p}-*:*"]
  }
  statement {
    sid     = "ReadWatchedDeploys"
    actions = ["lambda:GetAlias", "lambda:GetFunctionConfiguration"]
    resources = flatten([for p in var.watched_prefixes : [
      "arn:aws:lambda:${var.region}:${local.account_id}:function:${p}-*",
      "arn:aws:lambda:${var.region}:${local.account_id}:function:${p}-*:*",
    ]])
  }
  statement {
    sid     = "InvokeSummaryModel"
    actions = ["bedrock:InvokeModel"]
    resources = [
      "arn:aws:bedrock:${var.region}:${local.account_id}:inference-profile/${var.model_id}",
      "arn:aws:bedrock:*::foundation-model/${replace(var.model_id, "/^[a-z]+\\./", "")}",
    ]
  }
  statement {
    sid       = "PublishIncidents"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.incidents.arn]
  }
  statement {
    sid       = "ReadSlackWebhook"
    actions   = ["ssm:GetParameter"]
    resources = ["arn:aws:ssm:${var.region}:${local.account_id}:parameter${var.slack_webhook_param}"]
  }
  statement {
    sid       = "DeadLetter"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.dlq.arn]
  }
}

resource "aws_iam_role_policy" "permissions" {
  name   = "${local.name}-permissions"
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.permissions.json
}

resource "aws_cloudwatch_log_group" "lambda" {
  name              = "/aws/lambda/${local.name}"
  retention_in_days = 14
}

resource "aws_lambda_function" "this" {
  function_name    = local.name
  role             = aws_iam_role.lambda.arn
  runtime          = "python3.12"
  architectures    = ["arm64"]
  handler          = "oncall_buddy.handler.handler"
  filename         = data.archive_file.code.output_path
  source_code_hash = data.archive_file.code.output_base64sha256
  memory_size      = 256
  timeout          = 60

  environment {
    variables = {
      MODEL_ID            = var.model_id
      TOPIC_ARN           = aws_sns_topic.incidents.arn
      SLACK_WEBHOOK_PARAM = var.slack_webhook_param
    }
  }

  depends_on = [aws_cloudwatch_log_group.lambda, aws_iam_role_policy_attachment.logs]
}

# ---------- Reliability: retries + dead-letter queue ----------

# EventBridge invokes Lambda asynchronously. If our function fails twice, the
# event lands here instead of disappearing, and the DLQ alarm below tells us.
resource "aws_sqs_queue" "dlq" {
  name                      = "${local.name}-dlq"
  message_retention_seconds = 1209600 # 14 days
}

resource "aws_lambda_function_event_invoke_config" "this" {
  function_name                = aws_lambda_function.this.function_name
  maximum_retry_attempts       = 2
  maximum_event_age_in_seconds = 900
  destination_config {
    on_failure {
      destination = aws_sqs_queue.dlq.arn
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "dlq" {
  # Named oncall-buddy-*, which is NOT in watched_prefixes, so the tool never
  # tries to summarise its own failure (no loops). Plain SNS email instead.
  alarm_name          = "${local.name}-failed-events"
  alarm_description   = "On-Call Buddy could not process an alarm event. Check the DLQ."
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.dlq.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.incidents.arn]
}

# ---------- EventBridge: alarm goes to ALARM -> invoke ----------

resource "aws_cloudwatch_event_rule" "alarm_to_buddy" {
  name        = "${local.name}-alarms"
  description = "CloudWatch alarms of watched projects entering ALARM."
  event_pattern = jsonencode({
    source        = ["aws.cloudwatch"]
    "detail-type" = ["CloudWatch Alarm State Change"]
    detail = {
      alarmName = local.alarm_prefixes
      state     = { value = ["ALARM"] }
    }
  })
}

resource "aws_cloudwatch_event_target" "lambda" {
  rule = aws_cloudwatch_event_rule.alarm_to_buddy.name
  arn  = aws_lambda_function.this.arn
}

resource "aws_lambda_permission" "events" {
  statement_id  = "AllowEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.this.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.alarm_to_buddy.arn
}
