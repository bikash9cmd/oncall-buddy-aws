"""Offline tests with fake AWS clients."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from oncall_buddy import handler as handler_module
from oncall_buddy.evidence import collect, parse_event
from oncall_buddy.notify import format_text
from oncall_buddy.redact import redact
from oncall_buddy.summarize import facts_text, fallback_summary, parse_model_json, summarize

EVENT = json.loads((Path(__file__).parent / "fixtures" / "alarm_event.json").read_text())
ALARM_TIME = datetime(2026, 12, 10, 10, 15, 30, tzinfo=timezone.utc)


class FakeCloudWatch:
    def get_metric_data(self, **kwargs):
        times = [ALARM_TIME - timedelta(minutes=m) for m in (3, 2, 1)]
        return {"MetricDataResults": [{"Timestamps": times, "Values": [0.0, 2.0, 5.0]}]}


class FakeLogs:
    def __init__(self):
        self.kwargs = None

    def filter_log_events(self, **kwargs):
        self.kwargs = kwargs
        return {
            "events": [
                {"message": "[ERROR] RuntimeError: Chaos endpoint called: simulated failure"},
                {"message": "Traceback ... password=hunter2 user bob@example.com"},
            ]
        }


class FakeLambda:
    def get_alias(self, **kwargs):
        return {"FunctionVersion": "7", "RoutingConfig": {}}

    def get_function_configuration(self, **kwargs):
        deployed = ALARM_TIME - timedelta(minutes=6)
        return {"LastModified": deployed.strftime("%Y-%m-%dT%H:%M:%S.000+0000")}


class BrokenLambda:
    def get_alias(self, **kwargs):
        raise RuntimeError("AccessDenied")


class FakeBedrock:
    def __init__(self, text):
        self.text, self.kwargs = text, None

    def converse(self, **kwargs):
        self.kwargs = kwargs
        return {"output": {"message": {"content": [{"text": self.text}]}}}


class FakeSNS:
    def __init__(self):
        self.published = []

    def publish(self, **kwargs):
        self.published.append(kwargs)


GOOD_JSON = json.dumps(
    {
        "summary": "launchpad-dev returns errors since 10:14.",
        "likely_cause": "version 7 deployed 6 minutes earlier",
        "evidence": ["5 errors at 10:14", "RuntimeError in logs"],
        "next_steps": ["Roll back to version 6", "Check the diff"],
        "severity": "SEV3",
        "confidence": "medium",
    }
)


def test_parse_event_reads_alarm_metric_and_function():
    ev = parse_event(EVENT)
    assert ev.alarm_name == "launchpad-dev-errors"
    assert ev.function_name == "launchpad-dev"
    assert ev.metric_name == "Errors"
    assert ev.alarm_time == ALARM_TIME


def test_function_name_from_description_for_api_alarms():
    event = json.loads(json.dumps(EVENT))
    event["detail"]["configuration"]["description"] = (
        "API launchpad-dev is returning HTTP 5xx errors (function launchpad-dev, alias live)."
    )
    event["detail"]["configuration"]["metrics"][0]["metricStat"]["metric"] = {
        "namespace": "AWS/ApiGateway",
        "name": "5xx",
        "dimensions": {"ApiId": "abc123"},
    }
    assert parse_event(event).function_name == "launchpad-dev"


def test_collect_gathers_metrics_logs_and_deploy():
    logs = FakeLogs()
    ev = collect(EVENT, FakeCloudWatch(), logs, FakeLambda())
    assert ev.metric_values[-1] == ("10:14", 5.0)
    assert logs.kwargs["logGroupName"] == "/aws/lambda/launchpad-dev"
    assert ev.live_version == "7"
    assert ev.minutes_since_deploy == 6.0
    assert ev.notes == []


def test_collect_logs_are_redacted():
    ev = collect(EVENT, FakeCloudWatch(), FakeLogs(), FakeLambda())
    joined = " ".join(ev.error_logs)
    assert "hunter2" not in joined and "bob@example.com" not in joined


def test_collect_continues_when_one_source_fails():
    ev = collect(EVENT, FakeCloudWatch(), FakeLogs(), BrokenLambda())
    assert ev.error_logs  # logs still collected
    assert any("deploy history" in note for note in ev.notes)


def test_redact_patterns():
    text = "key AKIAABCDEFGHIJKLMNOP token=abc123 mail a.b@c.com card 4111 1111 1111 1111"
    out = redact(text)
    for secret in ("AKIAABCDEFGHIJKLMNOP", "abc123", "a.b@c.com", "4111 1111"):
        assert secret not in out


def test_facts_mention_recent_deploy():
    ev = collect(EVENT, FakeCloudWatch(), FakeLogs(), FakeLambda())
    facts = facts_text(ev)
    assert "Live version: 7" in facts and "6.0 minutes before the alarm" in facts
    assert "environment: dev" in facts


def test_summarize_uses_model_json():
    ev = collect(EVENT, FakeCloudWatch(), FakeLogs(), FakeLambda())
    bedrock = FakeBedrock("Here you go:\n" + GOOD_JSON)
    s = summarize(ev, bedrock, "model-x")
    assert s.generated_by == "bedrock:model-x"
    assert s.next_steps[0].startswith("Roll back")
    assert bedrock.kwargs["inferenceConfig"]["temperature"] == 0


@pytest.mark.parametrize("bad", ["not json at all", '{"summary": "only one key"}'])
def test_summarize_falls_back_on_bad_model_output(bad):
    ev = collect(EVENT, FakeCloudWatch(), FakeLogs(), FakeLambda())
    s = summarize(ev, FakeBedrock(bad), "model-x")
    assert s.generated_by == "fallback"
    assert "rollback" in s.next_steps[0]  # deploy 6 min ago is still flagged


def test_dev_alarm_is_always_sev3_even_if_model_says_sev1():
    ev = collect(EVENT, FakeCloudWatch(), FakeLogs(), FakeLambda())
    sev1 = json.loads(GOOD_JSON) | {"severity": "SEV1"}
    assert summarize(ev, FakeBedrock(json.dumps(sev1)), "m").severity == "SEV3"


def test_parse_model_json_normalises_unknown_severity():
    data = json.loads(GOOD_JSON) | {"severity": "CRITICAL"}
    assert parse_model_json(json.dumps(data))["severity"] == "SEV3"


def test_fallback_severity_by_environment():
    ev = parse_event(EVENT)
    assert fallback_summary(ev).severity == "SEV3"
    ev.alarm_name = "launchpad-prod-errors"
    assert fallback_summary(ev).severity == "SEV2"


def test_message_has_severity_steps_and_console_link():
    ev = collect(EVENT, FakeCloudWatch(), FakeLogs(), FakeLambda())
    text = format_text(ev, summarize(ev, FakeBedrock(GOOD_JSON), "m"))
    assert text.startswith("[SEV3] launchpad-dev-errors")
    assert "1. Roll back to version 6" in text
    assert "alarmsV2:alarm/launchpad-dev-errors" in text


def test_process_publishes_to_sns(monkeypatch):
    monkeypatch.setattr(handler_module, "TOPIC_ARN", "arn:aws:sns:x:1:t")
    monkeypatch.setattr(handler_module, "SLACK_PARAM", "")
    sns = FakeSNS()
    clients = {
        "cloudwatch": FakeCloudWatch(),
        "logs": FakeLogs(),
        "lambda": FakeLambda(),
        "bedrock": FakeBedrock(GOOD_JSON),
        "sns": sns,
        "ssm": None,
    }
    result = handler_module.process(EVENT, clients)
    assert result["severity"] == "SEV3"
    assert sns.published[0]["Subject"].startswith("[SEV3] launchpad-dev-errors")
    assert len(sns.published[0]["Subject"]) <= 100


def test_handler_ignores_ok_transitions():
    ok_event = json.loads(json.dumps(EVENT))
    ok_event["detail"]["state"]["value"] = "OK"
    assert handler_module.handler(ok_event, None) == {"skipped": "not an ALARM transition"}
