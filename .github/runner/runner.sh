#!/bin/bash
# actions-runner.service runs this as root, after docker.service. Registers the
# runner the first time, then runs it as the "runner" user.
set -euo pipefail

mkdir -p /cache/runs /cache/pip /cache/yarn
chown runner:runner /cache /cache/runs /cache/pip /cache/yarn

cd /home/runner
if [ ! -f .runner ]; then
	runuser -u runner -- ./config.sh --unattended --replace \
		--url "$RUNNER_URL" --token "$RUNNER_TOKEN" \
		--runnergroup "$RUNNER_GROUP" --labels "$RUNNER_LABELS" \
		--name "$RUNNER_PREFIX-$(hostname)"
	echo "ACTIONS_RUNNER_HOOK_JOB_STARTED=/usr/local/bin/cleanup.sh" >>.env
fi

exec runuser -u runner -- ./run.sh
