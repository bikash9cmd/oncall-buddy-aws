variable "region" {
  type    = string
  default = "ap-southeast-2"
}

variable "watched_prefixes" {
  description = "Alarm and function name prefixes to watch."
  type        = list(string)
  default     = ["launchpad", "sahayak"]
}

variable "model_id" {
  type    = string
  default = "apac.amazon.nova-lite-v1:0"
}

variable "notify_email" {
  description = "Email for incident summaries. Empty = no subscription."
  type        = string
  default     = ""
}

variable "slack_webhook_param" {
  description = "SSM SecureString parameter holding a Slack webhook URL. Optional; create it by hand."
  type        = string
  default     = "/oncall-buddy/slack-webhook"
}
