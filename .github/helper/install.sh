#!/bin/bash

set -e

cd ~ || exit

pip install frappe-bench
bench init --skip-assets --python "$(which python)" ~/frappe-bench --frappe-path https://github.com/balamurali27/frappe --frappe-branch fc-ci

# Frappe starts its own client when it creates a site.
# The loose prefix lets each client skip the other's option.
mysql_config_dir=$(mktemp -d)
trap 'rm -rf "$mysql_config_dir"' EXIT
printf '[client]\nloose-skip-ssl\nloose-ssl-mode=DISABLED\n' >"$mysql_config_dir/my.cnf"
export MYSQL_HOME="$mysql_config_dir" MARIADB_HOME="$mysql_config_dir"

# The local CI database has no TLS. MariaDB and MySQL use different flags.
if [[ "$(mysql --version)" == *MariaDB* ]]; then
	mysql_ssl_option=--skip-ssl
else
	mysql_ssl_option=--ssl-mode=DISABLED
fi

mysql "$mysql_ssl_option" --host 127.0.0.1 --port 3306 -u root -proot -e "SET GLOBAL character_set_server = 'utf8mb4'"
mysql "$mysql_ssl_option" --host 127.0.0.1 --port 3306 -u root -proot -e "SET GLOBAL collation_server = 'utf8mb4_unicode_ci'"

cd ~/frappe-bench || exit

sed -i 's/watch:/# watch:/g' Procfile
sed -i 's/schedule:/# schedule:/g' Procfile
sed -i 's/socketio:/# socketio:/g' Procfile
sed -i 's/redis_socketio:/# redis_socketio:/g' Procfile

bench get-app press "${GITHUB_WORKSPACE}"

bench setup requirements --dev

export CI=Yes
bench new-site --mariadb-user-host-login-scope='%' --db-root-password root --admin-password admin test_site
bench --site test_site install-app press
bench set-config -g server_script_enabled 1
bench set-config -g http_port 8000
