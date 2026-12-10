#!/usr/bin/env bash
# Demo without breaking anything: force an existing alarm into ALARM.
# CloudWatch emits a real "Alarm State Change" event, EventBridge invokes
# On-Call Buddy, and the incident summary arrives by email within a minute.
# The alarm returns to its real state at the next evaluation.
#
# Usage: scripts/fire_test_alarm.sh [alarm_name]
set -euo pipefail
ALARM="${1:-launchpad-dev-errors}"
aws cloudwatch set-alarm-state --alarm-name "$ALARM" --state-value ALARM \
  --state-reason "Manual test from oncall-buddy-aws/scripts/fire_test_alarm.sh"
echo "Set $ALARM to ALARM. Watch: aws logs tail /aws/lambda/oncall-buddy --follow"
