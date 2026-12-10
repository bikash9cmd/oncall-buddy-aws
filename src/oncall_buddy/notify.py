"""Format the incident message and send it to SNS (email) and, optionally, Slack."""

import json
import urllib.request

from oncall_buddy.evidence import Evidence
from oncall_buddy.summarize import Summary


def console_link(ev: Evidence) -> str:
    return (
        f"https://{ev.region}.console.aws.amazon.com/cloudwatch/home?region={ev.region}"
        f"#alarmsV2:alarm/{ev.alarm_name}"
    )


def format_text(ev: Evidence, s: Summary) -> str:
    lines = [
        f"[{s.severity}] {ev.alarm_name}",
        "",
        s.summary,
        "",
        f"Likely cause ({s.confidence} confidence): {s.likely_cause}",
        "",
        "Evidence:",
        *[f"  - {item}" for item in s.evidence],
        "",
        "Next steps:",
        *[f"  {i}. {step}" for i, step in enumerate(s.next_steps, start=1)],
        "",
        f"Alarm: {console_link(ev)}",
        f"Summary by {s.generated_by}. AI suggestions can be wrong; verify before acting.",
    ]
    return "\n".join(lines)


def send_sns(sns, topic_arn: str, ev: Evidence, s: Summary) -> None:
    subject = f"[{s.severity}] {ev.alarm_name}: {s.likely_cause}"[:100]  # SNS subject limit
    sns.publish(TopicArn=topic_arn, Subject=subject, Message=format_text(ev, s))


def send_slack(webhook_url: str, ev: Evidence, s: Summary) -> None:
    body = json.dumps({"text": format_text(ev, s)}).encode()
    request = urllib.request.Request(webhook_url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5):
        pass
