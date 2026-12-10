# Learn On-Call Buddy step by step

---

## Milestone 1: Events, not polling (10 min)

Open `tests/fixtures/alarm_event.json`. When an alarm changes state, CloudWatch sends this
event to **EventBridge**. The rule in `infra/main.tf` matches:
`source = aws.cloudwatch`, `detail-type = CloudWatch Alarm State Change`,
`alarmName` starts with `launchpad-` or `sahayak-`, and new state = `ALARM`.

**Why EventBridge instead of SNS → Lambda?** The rule filters by alarm name and state in
one place, gives us the full alarm configuration (metric, dimensions) in the event, and
picks up new alarms automatically as long as they follow the naming convention.

**Check yourself:** Why filter on `ALARM` only? *(OK transitions don't need a summary; they'd double the cost and noise.)*

---

## Milestone 2: Collecting evidence (20 min)

Read `src/oncall_buddy/evidence.py`:

| Step | API | Answers |
|---|---|---|
| `parse_event` | event JSON | Which alarm, which metric, which function? |
| `add_metric_history` | `cloudwatch:GetMetricData` | Spike or slow climb? |
| `add_error_logs` | `logs:FilterLogEvents` | What does the error say? |
| `add_deploy_history` | `lambda:GetAlias`, `GetFunctionConfiguration` | Did something change just before? |

`collect()` runs each step in a `try`. A failure becomes a note ("could not collect deploy
history: AccessDenied") and the rest continues.

**Check yourself:** Why is "minutes since deploy" the most valuable fact?
*(Most incidents are caused by changes. If version 7 went live 6 minutes ago, rollback is the first move.)*

---

## Milestone 3: Redaction (5 min)

`redact.py` removes AWS keys, `password=`/`token=` values, emails, card numbers and bearer
tokens. It runs inside `add_error_logs`, so un-redacted lines never leave that function.

**Check yourself:** Why redact before the LLM and not just before Slack?
*(Logs going to any third-party system should be minimised. Bedrock doesn't store prompts, but Slack does, and the habit matters.)*

---

## Milestone 4: Asking the model safely (15 min)

Read `summarize.py`:
- `facts_text()` turns evidence into plain lines; this is the only thing the model sees.
- The system prompt demands a JSON object with fixed keys and says "never invent".
- `parse_model_json()` validates keys and normalises severity.
- Any exception → `fallback_summary()`: rule-based, flags a recent deploy, still useful.

```bash
make install test
```

**Check yourself:** The model returns prose instead of JSON. What does the engineer receive?
*(The fallback summary, plus a note that the AI summary was unavailable. Nothing is lost.)*

---

## Milestone 5: Infrastructure and reliability (15 min)

In `infra/main.tf` look for:
- `archive_file`: Terraform zips `src/`; the code has no dependencies beyond boto3, which Lambda already includes.
- IAM policy: every statement is read-only or scoped to our own topic/queue/parameter.
- `aws_lambda_function_event_invoke_config`: 2 retries, then the SQS DLQ.
- The DLQ alarm is named `oncall-buddy-*`, which is outside the watched prefixes, so the tool never processes its own failure.

---

## Milestone 6: Demo (10 min)

```bash
make apply EMAIL=you@example.com    # click the SNS confirmation email
make demo                            # set-alarm-state launchpad-dev-errors ALARM
make logs
```

Or for a real incident: call Launchpad dev's `/chaos` endpoint a few times.

**Check yourself:** How would you test this end to end without breaking a real service?
*(`set-alarm-state`: CloudWatch emits a genuine state-change event; the alarm resets on its next evaluation.)*
