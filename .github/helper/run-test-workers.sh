#!/bin/bash
# Runs the press server tests in parallel workers on one runner.
#
# Each worker needs its own site and database. The extra sites are copies of
# the template site, each with its own db_name, because Frappe also uses
# db_name as the prefix of its Redis keys. The databases are copied inside the
# "mariadb" container, so the client of the runner does not matter.
#
# The workers take chunks from one shared counter. A worker that gets a slow
# chunk takes fewer chunks, so all workers end at about the same time.
#
# Usage, from the bench directory: run-test-workers.sh <site> <workers> <log dir>
set -uo pipefail

site=$1
workers=$2
log_dir=$3
mkdir -p "$log_dir"

read -r db password < <(./env/bin/python -c 'import json, sys; c = json.load(open(sys.argv[1])); print(c["db_name"], c["db_password"])' "sites/$site/site_config.json")

clone_pids=()
for n in $(seq 2 "$workers"); do
	clone=${site}_$n
	rm -rf "sites/$clone"
	cp -a "sites/$site" "sites/$clone"
	./env/bin/python -c 'import json, sys; p = sys.argv[1]; c = json.load(open(p)); c["db_name"] = c["db_user"] = sys.argv[2]; json.dump(c, open(p, "w"), indent=1)' "sites/$clone/site_config.json" "${db}_$n"
	(
		docker exec -i mariadb mariadb --user=root --password=root <<-SQL &&
			DROP DATABASE IF EXISTS \`${db}_$n\`;
			CREATE DATABASE \`${db}_$n\`;
			CREATE USER IF NOT EXISTS '${db}_$n'@'%' IDENTIFIED BY '$password';
			GRANT ALL PRIVILEGES ON \`${db}_$n\`.* TO '${db}_$n'@'%';
		SQL
			docker exec mariadb sh -c "mariadb-dump --user=root --password=root --single-transaction $db | mariadb --user=root --password=root ${db}_$n"
	) &
	clone_pids+=("$!")
done
for pid in "${clone_pids[@]}"; do
	wait "$pid" || { echo "Could not copy the database of $site"; exit 1; }
done

# 8 chunks a worker. More chunks balance better, but each chunk walks the app
# for test files again.
chunks=$((workers * 8))
counter=$(realpath "$log_dir")/next-chunk
echo "$chunks" >"$counter"
worker=$(realpath "$(dirname "$0")/test_worker.py")

pids=()
for n in $(seq 1 "$workers"); do
	worker_site=$site
	[ "$n" -gt 1 ] && worker_site=${site}_$n
	# Each worker saves its own coverage data file, and the report combines them.
	# The prefix tells the workers apart in the live log of the job.
	(
		cd sites && PYTHONUNBUFFERED=1 COVERAGE_FILE=.coverage.worker-$n ../env/bin/python "$worker" \
			--app press --site "$worker_site" --queue "$counter" --chunks "$chunks" --coverage 2>&1 |
			sed -u "s/^/[worker $n] /" | tee "$log_dir/worker-$n.log"
	) &
	pids+=("$!")
done

status=0
for pid in "${pids[@]}"; do
	wait "$pid" || status=1
done

# The report needs the source and omit settings of frappe.coverage, which the
# coverage command does not know.
(cd sites && ../env/bin/python -c '
from frappe.coverage import CodeCoverage
coverage = CodeCoverage(True, "press").__enter__().coverage
coverage.stop()
coverage.combine()
coverage.xml_report(outfile="coverage.xml")
') || echo "::warning::Could not combine the coverage of the workers"

exit "$status"
