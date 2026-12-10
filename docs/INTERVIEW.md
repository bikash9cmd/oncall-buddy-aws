# On-Call Buddy: interview notes

## 2-minute pitch

> "On-Call Buddy cuts the first ten minutes of an incident. When a CloudWatch alarm fires,
> EventBridge triggers a Lambda that does what an engineer does first: pulls the metric
> history, the recent error logs, and, most importantly, checks whether a new version was
> deployed just before the alarm.
>
> Those facts, with secrets redacted, go to a Bedrock model that must answer in a fixed
> JSON format: summary, likely cause, evidence, next steps, severity. The result goes out
> by email and optionally Slack.
>
> I designed it so the alert never depends on the AI: every data source is best-effort, a
> bad model response falls back to a rule-based summary, and failed events go to a
> dead-letter queue with its own alarm. Its permissions are read-only and limited to the
> projects it watches. It costs a fraction of a cent per incident and nothing when idle."

## Design decisions and trade-offs

| Decision | Why | Trade-off / at scale |
|---|---|---|
| EventBridge rule on alarm state change | Filter by name and state; full alarm config in the event; no polling | Alarms must follow the naming convention |
| Best-effort evidence + rule-based fallback | Alert must always arrive | Fallback is less helpful, but honest |
| JSON output, temperature 0, facts-only prompt | Predictable, parseable, fewer hallucinations | Model may still over-interpret; the message says "verify before acting" |
| Read-only IAM, scoped to watched prefixes | AI tool can't make anything worse | Can't auto-remediate (deliberately) |
| Deployed by Terraform, no canary | Internal tool, no API, small blast radius | If a bad version ships, the DLQ alarm and plain alarm emails still work |
| Nova Lite | Cheap, fast, good enough for structured summaries | A larger model would reason better about complex multi-service incidents |

## Likely questions

**Why not let the AI roll back automatically?**
Trust has to be earned. Today it recommends and a human decides. The next step would be
auto-rollback only for a narrow, well-tested case (a canary in progress plus new-version errors),
which Launchpad's deploy script already handles deterministically without AI.

**How do you stop it from hallucinating a cause?**
It only sees collected facts, the prompt forbids inventing, output is constrained to JSON,
temperature is 0, confidence is reported, and every message says to verify. The deploy-time
fact is computed in code, not by the model.

**What if 50 alarms fire at once?**
Each invokes the Lambda separately (concurrent, async). For alarm storms I'd add grouping:
buffer events for a minute in SQS and summarise them together, so the engineer gets one
"these 50 alarms are probably one incident" message.

**How do you handle sensitive data in logs?**
Regex redaction before the data leaves the evidence step, only 15 error lines max and 400
characters each, and Bedrock doesn't store or train on prompts.

**How do you know it's useful?**
I'd log `generated_by`, severity and likely cause per incident, and compare against the
postmortem's real root cause. That becomes an eval set, like Sahayak's golden questions.

## Which certifications this shows

- **Solutions Architect:** event-driven design, async retries, DLQ, least privilege.
- **AI Practitioner / ML Engineer:** structured output, prompt design, fallbacks, responsible AI.
- **Data Engineer:** pulling and shaping metrics and logs for analysis.
