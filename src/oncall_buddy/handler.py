"""Lambda entry point: EventBridge "CloudWatch Alarm State Change" -> AI incident summary.

Flow: collect evidence -> summarize with Bedrock (or fallback) -> SNS email (+ Slack).
"""

import json
import logging
import os

import boto3

from oncall_buddy.evidence import collect
from oncall_buddy.notify import send_slack, send_sns
from oncall_buddy.summarize import summarize

logger = logging.getLogger()
logger.setLevel(logging.INFO)

MODEL_ID = os.getenv("MODEL_ID", "apac.amazon.nova-lite-v1:0")
TOPIC_ARN = os.getenv("TOPIC_ARN", "")
SLACK_PARAM = os.getenv("SLACK_WEBHOOK_PARAM", "")  # SSM SecureString name; empty = no Slack


def get_slack_url(ssm) -> str:
    if not SLACK_PARAM:
        return ""
    try:
        return ssm.get_parameter(Name=SLACK_PARAM, WithDecryption=True)["Parameter"]["Value"]
    except Exception:  # noqa: BLE001
        logger.warning("Slack webhook parameter not readable; skipping Slack")
        return ""


def process(event: dict, clients: dict) -> dict:
    evidence = collect(event, clients["cloudwatch"], clients["logs"], clients["lambda"])
    summary = summarize(evidence, clients["bedrock"], MODEL_ID)

    send_sns(clients["sns"], TOPIC_ARN, evidence, summary)
    slack_url = get_slack_url(clients["ssm"])
    if slack_url:
        send_slack(slack_url, evidence, summary)

    result = {
        "alarm": evidence.alarm_name,
        "severity": summary.severity,
        "likely_cause": summary.likely_cause,
        "generated_by": summary.generated_by,
        "minutes_since_deploy": evidence.minutes_since_deploy,
        "error_lines": len(evidence.error_logs),
        "notes": evidence.notes,
    }
    logger.info(json.dumps({"event": "incident_summary", **result}))
    return result


def handler(event, context):
    if event.get("detail", {}).get("state", {}).get("value") != "ALARM":
        return {"skipped": "not an ALARM transition"}
    clients = {
        name: boto3.client(service)
        for name, service in [
            ("cloudwatch", "cloudwatch"),
            ("logs", "logs"),
            ("lambda", "lambda"),
            ("bedrock", "bedrock-runtime"),
            ("sns", "sns"),
            ("ssm", "ssm"),
        ]
    }
    return process(event, clients)
