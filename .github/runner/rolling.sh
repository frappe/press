#!/bin/bash
# Replace the runners on one VM with containers of the newest image, one idle
# runner at a time, so that running jobs finish. Run it on your computer after
# `docker compose build` on the VM. gh needs admin access to the frappe org
# (`gh auth refresh -s admin:org`).
#
# Usage: rolling.sh <ssh destination> <RUNNER_PREFIX> [compose --scale options]
# The scale defaults to the number of containers of each service on the VM,
# for example "--scale runner=4 --scale pilot=2".
set -euo pipefail

host=$1 prefix=$2
api=orgs/frappe/actions/runners

# Without a keepalive, a call on a dropped connection waits forever. With it,
# the call fails after about two minutes, and you run the script again.
vm() { ssh -o ServerAliveInterval=30 -o ServerAliveCountMax=4 "$host" "$@"; }

# Give every service a scale. Without one, compose scales a service to 1.
scale=${3:-$(vm 'cd /opt/runner && for s in $(docker compose config --services); do
	echo "--scale $s=$(docker compose ps -q $s | wc -l)"
done' | tr '\n' ' ')}

while true; do
	# The image of the service "s" is runner-s.
	old=$(vm 'cd /opt/runner && for c in $(docker compose ps -q); do
		s=$(docker inspect -f "{{index .Config.Labels \"com.docker.compose.service\"}}" $c)
		[ "$(docker inspect -f "{{.Image}}" $c)" = "$(docker image inspect -f "{{.Id}}" runner-$s)" ] ||
			docker inspect -f "{{slice .Id 0 12}} {{.Name}}" $c
	done')
	[ -n "$old" ] || break

	runners=$(gh api "$api" --paginate -q '.runners[] | "\(.name) \(.id)"')
	token=$(gh api -X POST "$api/registration-token" -q .token)
	while read -r cid cname; do
		rid=$(awk -v n="$prefix-$cid" '$1 == n { print $2 }' <<<"$runners")
		# Delete the runner first. GitHub refuses (HTTP 422) while the runner
		# has a job, and after the delete the runner takes no new job.
		if [ -n "$rid" ] && ! gh api -X DELETE "$api/$rid" >/dev/null 2>&1; then
			continue
		fi
		printf 'RUNNER_PREFIX=%s\nRUNNER_TOKEN=%s\n' "$prefix" "$token" |
			vm "umask 077; cat > /opt/runner/.env; cd /opt/runner &&
				docker rm -f -v ${cname#/} >/dev/null &&
				docker compose up -d --no-recreate $scale >/dev/null 2>&1"
		echo "$(date -u +%T) replaced ${cname#/}"
	done <<<"$old"
	sleep 20
done

echo "$(date -u +%T) all runners use the newest image"
