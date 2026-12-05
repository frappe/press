#!/bin/sh
# Entrypoint. systemd does not give the environment of the container to its
# services, so save the variables of compose.yaml and the image for
# actions-runner.service. Then start systemd as PID 1.
env | grep -E '^(RUNNER_|ACTIONS_|ImageOS=|TZ=|PIP_CACHE_DIR=)' >/etc/runner.env
exec /sbin/init
