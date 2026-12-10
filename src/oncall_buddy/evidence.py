"""Collect the facts an on-call engineer would look at first.

Given an alarm event, gather:
  1. what fired: alarm name, reason, metric, function
  2. the metric's recent values (is it a spike or a slow climb?)
  3. recent error log lines from the function
  4. recent deploys: did a new Lambda version go live shortly before the alarm?

"What changed?" is the most useful question in an incident, so (4) matters most.
Every step is best-effort: if one call fails, we note it and continue. An alert
with partial evidence is better than no alert.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from oncall_buddy.redact import redact

ERROR_PATTERN = '?ERROR ?Error ?Exception ?Traceback ?"Task timed out"'


@dataclass
class Evidence:
    alarm_name: str
    reason: str
    description: str
    alarm_time: datetime
    region: str
    namespace: str = ""
    metric_name: str = ""
    function_name: str = ""
    metric_values: list[tuple[str, float]] = field(default_factory=list)
    error_logs: list[str] = field(default_factory=list)
    live_version: str = ""
    live_version_deployed_at: str = ""
    minutes_since_deploy: float | None = None
    canary_weights: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)  # what we could NOT collect, and why


def parse_event(event: dict) -> Evidence:
    detail = event["detail"]
    alarm_time = datetime.fromisoformat(event["time"].replace("Z", "+00:00"))
    evidence = Evidence(
        alarm_name=detail["alarmName"],
        reason=detail["state"].get("reason", ""),
        description=detail.get("configuration", {}).get("description", "") or "",
        alarm_time=alarm_time,
        region=event.get("region", ""),
    )
    metrics = detail.get("configuration", {}).get("metrics", [])
    if metrics and "metricStat" in metrics[0]:
        metric = metrics[0]["metricStat"]["metric"]
        evidence.namespace = metric.get("namespace", "")
        evidence.metric_name = metric.get("name", "")
        evidence.function_name = metric.get("dimensions", {}).get("FunctionName", "")
    if not evidence.function_name:
        # API Gateway alarms have no FunctionName dimension; Launchpad's module
        # names the function in the alarm description: "... (function launchpad-dev, ...)".
        match = re.search(r"function ([A-Za-z0-9_-]+)", evidence.description)
        evidence.function_name = match.group(1) if match else ""
    return evidence


def add_metric_history(evidence: Evidence, event: dict, cloudwatch, minutes: int = 30) -> None:
    metrics = event["detail"].get("configuration", {}).get("metrics", [])
    if not metrics or "metricStat" not in metrics[0]:
        evidence.notes.append("alarm has no single metric; skipped metric history")
        return
    stat = metrics[0]["metricStat"]
    metric = stat["metric"]
    response = cloudwatch.get_metric_data(
        MetricDataQueries=[
            {
                "Id": "m1",
                "MetricStat": {
                    "Metric": {
                        "Namespace": metric["namespace"],
                        "MetricName": metric["name"],
                        "Dimensions": [{"Name": k, "Value": v} for k, v in metric["dimensions"].items()],
                    },
                    "Period": 60,
                    "Stat": stat.get("stat", "Sum"),
                },
            }
        ],
        StartTime=evidence.alarm_time - timedelta(minutes=minutes),
        EndTime=evidence.alarm_time + timedelta(minutes=1),
        ScanBy="TimestampAscending",
    )
    result = response["MetricDataResults"][0]
    evidence.metric_values = [
        (ts.strftime("%H:%M"), value) for ts, value in zip(result["Timestamps"], result["Values"])
    ]


def add_error_logs(evidence: Evidence, logs, minutes: int = 15, limit: int = 15) -> None:
    if not evidence.function_name:
        evidence.notes.append("no Lambda function in alarm; skipped logs")
        return
    start = evidence.alarm_time - timedelta(minutes=minutes)
    response = logs.filter_log_events(
        logGroupName=f"/aws/lambda/{evidence.function_name}",
        startTime=int(start.timestamp() * 1000),
        endTime=int((evidence.alarm_time + timedelta(minutes=1)).timestamp() * 1000),
        filterPattern=ERROR_PATTERN,
        limit=limit,
    )
    lines = [e["message"].strip() for e in response.get("events", [])]
    # Redact BEFORE anything leaves this function: logs can contain secrets or personal data.
    evidence.error_logs = [redact(line)[:400] for line in lines]


def add_deploy_history(evidence: Evidence, lambda_client, alias: str = "live") -> None:
    if not evidence.function_name:
        return
    alias_info = lambda_client.get_alias(FunctionName=evidence.function_name, Name=alias)
    evidence.live_version = alias_info["FunctionVersion"]
    evidence.canary_weights = alias_info.get("RoutingConfig", {}).get("AdditionalVersionWeights", {})
    config = lambda_client.get_function_configuration(
        FunctionName=evidence.function_name, Qualifier=evidence.live_version
    )
    # LastModified looks like "2026-12-10T10:05:00.000+0000"
    deployed = datetime.strptime(config["LastModified"], "%Y-%m-%dT%H:%M:%S.%f%z")
    evidence.live_version_deployed_at = deployed.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    evidence.minutes_since_deploy = round((evidence.alarm_time - deployed).total_seconds() / 60, 1)


def collect(event: dict, cloudwatch, logs, lambda_client) -> Evidence:
    evidence = parse_event(event)
    for name, step in (
        ("metric history", lambda: add_metric_history(evidence, event, cloudwatch)),
        ("error logs", lambda: add_error_logs(evidence, logs)),
        ("deploy history", lambda: add_deploy_history(evidence, lambda_client)),
    ):
        try:
            step()
        except Exception as exc:  # noqa: BLE001 - best effort by design
            evidence.notes.append(f"could not collect {name}: {type(exc).__name__}")
    return evidence
