#!/bin/bash
# Job-started hook. GitHub-hosted runners give each job a new VM; this removes
# what the previous job on this runner left, so the workflows can assume the same.

# Processes from earlier jobs, for example the redis-server that "bench start"
# starts. One that survives keeps its port, and the next job uses it. Keep this
# script and its parents: they are the runner and the job that runs this hook.
keep=" "
pid=$$
while [ "$pid" -gt 1 ]; do
	keep+="$pid "
	pid=$(ps -o ppid= -p "$pid" | tr -d ' ')
done
for pid in $(pgrep -u runner); do
	case "$keep" in *" $pid "*) ;; *) kill -9 "$pid" 2>/dev/null ;; esac
done

# Services that earlier jobs started with sudo systemctl, for example
# redis-server. Keep the services of the runner and of systemd.
systemctl list-units --type=service --state=running --no-legend --plain |
	awk '{print $1}' |
	grep -vE '^(actions-runner|docker|dbus|systemd-.+|user@.+|user-runtime-dir@.+)\.service$' |
	xargs -r sudo systemctl stop

# The loop above also killed the user manager of "runner". Remove the user
# units of earlier jobs, for example the bench services of pilot, so that the
# new manager does not start them again.
rm -rf ~/.config/systemd/user
sudo systemctl restart "user@$(id -u).service"

docker rm -f $(docker ps -aq) >/dev/null 2>&1 || true
docker network prune -f >/dev/null
# Lazy, because the processes killed above can still hold files in the mount.
sudo umount --lazy /home/runner/frappe-bench 2>/dev/null || true
# ~/pilot: the Pilot install and benches of the atlas tests.
sudo rm -rf /home/runner/frappe-bench /home/runner/pilot /data

# Benches that Setup Bench saved for runs that ended more than a day ago.
# A rerun of a failed job after that time must also rerun Setup Bench.
sudo find /cache/runs -mindepth 1 -maxdepth 1 -mmin +1440 -exec rm -rf {} +
