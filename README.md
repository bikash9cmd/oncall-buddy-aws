# On-Call Buddy: AI incident summaries for CloudWatch alarms

When a CloudWatch alarm fires, an engineer opens five tabs: the alarm, the metric,
the logs, the deploy history and the runbook. **On-Call Buddy does that first pass
automatically.** It collects the evidence, asks **Amazon Bedrock** for a short
summary with the likely cause and next steps, and sends it by email (SNS) and,
optionally, to Slack. All of this happens within about a minute of the alarm.

It watches the alarms of [Launchpad](https://github.com/bikash9cmd/launchpad-cicd-aws)
and [Sahayak](https://github.com/bikash9cmd/sahayak-rag-llmops).

## Architecture

```mermaid
flowchart LR
  alarm[CloudWatch alarm -> ALARM] --> eb[EventBridge rule: launchpad-*, sahayak-*]
  eb --> fn[Lambda: On-Call Buddy]
  fn -->|metric history| cw[CloudWatch GetMetricData]
  fn -->|error lines, redacted| logs[CloudWatch Logs]
  fn -->|what changed?| lam[Lambda alias + version time]
  fn -->|facts only| br[Bedrock Nova Lite]
  fn --> sns[SNS email] & slack[Slack webhook, optional]
  fn -. fails twice .-> dlq[SQS dead-letter queue] --> dlqalarm[DLQ alarm -> email]
```

## Example message

Real Nova Lite output for a `/chaos` test on Launchpad dev (abridged):

```
[SEV3] launchpad-dev-errors

Lambda function launchpad-dev in the dev environment is returning errors since 10:14 UTC.

Likely cause (medium confidence): simulated failure due to chaos testing

Evidence:
  - The metric value was 5.0 at 10:14 UTC, which is above the threshold of 1.0.
  - Recent error log lines indicate a 'simulated failure' from a chaos endpoint.
  - The live version of the Lambda function was deployed 6.0 minutes before the alarm.

Next steps:
  1. Confirm that the error is due to chaos testing by checking the logs.
  2. If confirmed, ensure that the chaos testing is complete and revert any changes made for the test.
  3. Monitor the Lambda function to ensure it returns to normal operation.

Alarm: https://ap-southeast-2.console.aws.amazon.com/cloudwatch/home?...#alarmsV2:alarm/launchpad-dev-errors
Summary by bedrock:apac.amazon.nova-lite-v1:0. AI suggestions can be wrong; verify before acting.
```

## Design principles

- **Facts in, summary out.** The model sees only collected evidence and must reply in a fixed JSON shape at temperature 0. It cannot browse, run commands or change anything.
- **"What changed?" first.** It looks up when the live Lambda version was deployed and whether a canary is in progress. A deploy minutes before an alarm is the most common cause.
- **The alert never depends on the AI.** Each evidence source is best-effort, and if Bedrock fails or returns bad JSON a rule-based fallback summary is sent instead. The plain CloudWatch alarm emails still exist too.
- **Redact before sending.** Access keys, passwords and tokens, emails and card numbers are removed from log lines before they reach the model or Slack.
- **Least privilege, read-only.** It can read logs and deploy info only for `launchpad-*` and `sahayak-*`, call one model, and publish to its own topic.
- **No lost events.** Two retries, then a dead-letter queue with its own alarm. That alarm is not watched by the tool itself, so a failure can't create a loop.

## Run it

```bash
make install test                       # 14 offline tests, fake AWS clients
make apply EMAIL=you@example.com        # needs Launchpad's bootstrap; confirm the SNS email
make demo                               # forces launchpad-dev-errors to ALARM
make logs
```

Slack (optional): store a webhook URL as an SSM SecureString at `/oncall-buddy/slack-webhook`.

### GitHub Actions deployment

The deploy workflow requires the repository variables `AWS_ROLE_ARN` and
`TF_STATE_BUCKET`. The IAM role must trust GitHub Actions OIDC for this
repository's `main` branch (`repo:bikash9cmd/oncall-buddy-aws:ref:refs/heads/main`)
and allow `sts:AssumeRoleWithWebIdentity`. `ALARM_EMAIL` is optional.

## Cost

One Lambda run (~2–4 s) and ~800 input tokens per alarm: a fraction of a cent.
Idle cost is $0.
