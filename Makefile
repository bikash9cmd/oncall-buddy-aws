REGION ?= ap-southeast-2
export AWS_REGION := $(REGION)
LAUNCHPAD ?= ../launchpad-cicd-aws
STATE_BUCKET ?= $(shell cd $(LAUNCHPAD)/bootstrap && terraform output -raw state_bucket 2>/dev/null)

.PHONY: install test init apply demo logs destroy

install:
	python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt

test:
	.venv/bin/pytest -q

init:
	cd infra && terraform init -reconfigure \
	  -backend-config="bucket=$(STATE_BUCKET)" \
	  -backend-config="key=oncall-buddy/terraform.tfstate" \
	  -backend-config="region=$(REGION)"

apply: init
	cd infra && terraform apply -var notify_email=$(EMAIL)

demo:             ## force launchpad-dev-errors into ALARM
	scripts/fire_test_alarm.sh $(ALARM)

logs:
	aws logs tail /aws/lambda/oncall-buddy --follow

destroy: init
	cd infra && terraform destroy
