# Self-hosted runners for the frappe org. Two images, one per compose service:
#   press: the workflows of frappe/press. MariaDB 10.11 client from Ubuntu.
#   pilot: the workflows of frappe/pilot and frappe/atlas. MariaDB 11.8.
# They are separate because a runner keeps the packages that its jobs install.
# After a pilot job installs MariaDB 11.8, the press jobs on that runner use
# its client against the mariadb:10.6 container, and they fail.
# The base image is Ubuntu 24.04 with a "runner" user, passwordless sudo and
# the Docker binaries, like GitHub's ubuntu-24.04 image.
FROM ghcr.io/actions/actions-runner:2.338.2 AS base

# The default Node of GitHub's ubuntu-24.04 image is 22. Workflows that call
# setup-node without a version use it. commitlint needs 22.12 or later.
ARG NODE_VERSION=22.23.5

USER root

# GitHub's runners use UTC. Without a time zone, Chromium reports
# "Etc/Unknown" and dayjs throws when the dashboard formats a date.
# "container" tells systemd that it runs in a container.
ENV TZ=Etc/UTC container=docker

# Tools that GitHub's ubuntu-24.04 image has and the workflows use, and the
# packages of the "Cache apt" steps in main.yaml, which self-hosted jobs skip.
# ponytail: list found by reading the workflows; add packages here when a job
# fails with "command not found" or a missing library.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        iptables build-essential pkg-config xz-utils cron tzdata \
        python-is-python3 gh \
        mariadb-client libmariadb-dev \
        redis-server libcups2-dev \
        systemd systemd-sysv dbus dbus-user-session libpam-systemd \
    && curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.xz" \
        | tar -xJ -C /usr/local --strip-components=1 \
    && npm install -g yarn \
    && npx -y playwright@1.54 install-deps chromium \
    && rm -rf /var/lib/apt/lists/*

# systemd runs as PID 1, like on GitHub's runners. Some workflows (pilot, atlas)
# start services with systemctl, and benches with systemctl --user. Linger
# starts the user manager of "runner" at boot. Jobs start redis-server
# themselves, and a container has no terminal for getty.
COPY docker.service actions-runner.service /etc/systemd/system/
RUN systemctl enable docker actions-runner \
    && systemctl disable redis-server \
    && systemctl mask getty.target \
    && mkdir -p /var/lib/systemd/linger \
    && touch /var/lib/systemd/linger/runner

# All runners on the VM share the pip and yarn caches in /cache, like the
# BuildKit cache mounts in press/docker/Dockerfile. pip is safe to share.
# Two yarn v1 installs that write one cache at the same time can corrupt it,
# so the Install step of Setup Bench holds a lock (main.yaml). Do not use
# yarn's own --mutex: the press postinstall runs yarn inside yarn, and the
# inner yarn then waits forever for the lock that its parent holds.
ENV PIP_CACHE_DIR=/cache/pip
RUN printf 'cache-folder "/cache/yarn"\n' > /home/runner/.yarnrc \
    && chown runner:runner /home/runner/.yarnrc

COPY boot.sh runner.sh cleanup.sh /usr/local/bin/

STOPSIGNAL SIGRTMIN+3
ENTRYPOINT ["/usr/local/bin/boot.sh"]

FROM base AS press

# The pilot and atlas workflows install MariaDB 11.8 from MariaDB's apt
# repository. Install it here, so that each job does not download it. Bench
# runs its own MariaDB server for each user, so the system service stays off.
FROM base AS pilot
ARG MARIADB_VERSION=11.8
RUN curl -fsSL https://r.mariadb.com/downloads/mariadb_repo_setup \
        | bash -s -- --mariadb-server-version="mariadb-${MARIADB_VERSION}" --skip-maxscale \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        mariadb-server mariadb-client libmariadb-dev \
    && systemctl disable mariadb \
    && rm -rf /var/lib/apt/lists/*
