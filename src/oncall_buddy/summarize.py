"""Turn evidence into a short incident summary with Amazon Bedrock.

The model gets only the collected facts and must reply in a fixed JSON shape.
If the model fails or returns something unusable, we fall back to a plain
rule-based summary: the AI makes the alert better, but the alert never
depends on the AI.
"""

import json
from dataclasses import dataclass

from oncall_buddy.evidence import Evidence

SYSTEM_PROMPT = """You are an experienced site reliability engineer helping the on-call engineer.
You receive facts about a CloudWatch alarm. Use ONLY these facts; never invent logs, numbers or causes.
Reply with a single JSON object and nothing else:
{"summary": "<one sentence: what is broken and since when>",
 "likely_cause": "<most likely cause based on the facts, or 'unknown'>",
 "evidence": ["<fact 1>", "<fact 2>", "<fact 3>"],
 "next_steps": ["<step 1>", "<step 2>", "<step 3>"],
 "severity": "SEV1|SEV2|SEV3",
 "confidence": "low|medium|high"}
If a deploy happened less than 30 minutes before the alarm, say so and list rollback as the first next step.
Severity guide: SEV1 = prod is down or most requests fail; SEV2 = prod degraded; SEV3 = dev/test or minor."""


@dataclass
class Summary:
    summary: str
    likely_cause: str
    evidence: list[str]
    next_steps: list[str]
    severity: str
    confidence: str
    generated_by: str  # "bedrock:<model>" or "fallback"


def facts_text(ev: Evidence) -> str:
    environment = "prod" if "-prod" in ev.alarm_name else "dev" if "-dev" in ev.alarm_name else "unknown"
    lines = [
        f"Alarm: {ev.alarm_name} (environment: {environment})",
        f"Fired at: {ev.alarm_time.strftime('%Y-%m-%d %H:%M UTC')}",
        f"Description: {ev.description}",
        f"Reason: {ev.reason}",
        f"Metric: {ev.namespace} {ev.metric_name} for function {ev.function_name or 'n/a'}",
    ]
    if ev.metric_values:
        lines.append("Metric per minute: " + ", ".join(f"{t}={v:g}" for t, v in ev.metric_values[-15:]))
    if ev.live_version:
        lines.append(
            f"Live version: {ev.live_version}, deployed {ev.live_version_deployed_at} "
            f"({ev.minutes_since_deploy} minutes before the alarm)"
        )
    if ev.canary_weights:
        lines.append(f"Canary in progress: {ev.canary_weights}")
    if ev.error_logs:
        lines.append("Recent error log lines:")
        lines += [f"  - {line}" for line in ev.error_logs[:10]]
    else:
        lines.append("Recent error log lines: none found")
    if ev.notes:
        lines.append("Missing data: " + "; ".join(ev.notes))
    return "\n".join(lines)


def fallback_summary(ev: Evidence) -> Summary:
    recent_deploy = ev.minutes_since_deploy is not None and 0 <= ev.minutes_since_deploy <= 30
    steps = ["Check the CloudWatch dashboard and the function's logs."]
    if recent_deploy:
        steps.insert(
            0, f"Version {ev.live_version} went live {ev.minutes_since_deploy} min ago: consider rollback."
        )
    return Summary(
        summary=f"{ev.alarm_name} is in ALARM: {ev.reason[:160]}",
        likely_cause="recent deploy" if recent_deploy else "unknown",
        evidence=(ev.error_logs[:3] or ["no error logs found"]),
        next_steps=steps,
        severity="SEV2" if "-prod" in ev.alarm_name else "SEV3",
        confidence="low",
        generated_by="fallback",
    )


def parse_model_json(text: str) -> dict:
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in model output")
    data = json.loads(text[start : end + 1])
    required = {"summary", "likely_cause", "evidence", "next_steps", "severity", "confidence"}
    missing = required - data.keys()
    if missing:
        raise ValueError(f"missing keys: {sorted(missing)}")
    if data["severity"] not in {"SEV1", "SEV2", "SEV3"}:
        data["severity"] = "SEV3"
    return data


def summarize(ev: Evidence, bedrock, model_id: str) -> Summary:
    try:
        response = bedrock.converse(
            modelId=model_id,
            system=[{"text": SYSTEM_PROMPT}],
            messages=[{"role": "user", "content": [{"text": facts_text(ev)}]}],
            inferenceConfig={"maxTokens": 500, "temperature": 0},
        )
        text = "".join(b.get("text", "") for b in response["output"]["message"]["content"])
        data = parse_model_json(text)
        # Severity policy lives in code, not in the model: a dev/test alarm can never
        # page as SEV1/SEV2. (Found in live testing: the model rated a dev alarm SEV2.)
        if "-prod" not in ev.alarm_name:
            data["severity"] = "SEV3"
        return Summary(
            summary=data["summary"],
            likely_cause=data["likely_cause"],
            evidence=[str(x) for x in data["evidence"]][:5],
            next_steps=[str(x) for x in data["next_steps"]][:5],
            severity=data["severity"],
            confidence=data["confidence"],
            generated_by=f"bedrock:{model_id}",
        )
    except Exception as exc:  # noqa: BLE001 - never lose the alert because of the model
        summary = fallback_summary(ev)
        summary.evidence.append(f"(AI summary unavailable: {type(exc).__name__})")
        return summary
