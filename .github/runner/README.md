# Self-hosted runners for frappe CI

These files set up GitHub Actions runners for the `frappe` organization on a VM that you own. The runners are in the runner group `baremetal`. Only the repositories in this group can use the runners: `frappe/press`, `frappe/pilot` and `frappe/atlas`.

## How it works

Each runner is a Docker container. The container also runs its own Docker daemon. Jobs on one VM therefore do not share port 3306, the `mariadb` container name, or `/home/runner/frappe-bench`.

The VM runs two kinds of runners, each from its own image and compose service. A job picks one by its label:

| Service | Label | Image target | Repositories | MariaDB |
| --- | --- | --- | --- | --- |
| `runner` | `press` | `press` | `frappe/press` | 10.11 client from Ubuntu |
| `pilot` | `pilot` | `pilot` | `frappe/pilot`, `frappe/atlas` | 11.8 from MariaDB's apt repository |

The runners are separate because a runner keeps the packages that its jobs install. The pilot and atlas jobs install MariaDB 11.8. After that, the press jobs on the same runner use the MariaDB 11.8 client against the `mariadb:10.6` container, and they fail. Every runner also has the `self-hosted` label, so a workflow must use `press` or `pilot` in `runs-on`, not `self-hosted`.

systemd is PID 1 in each container, like on GitHub's runners. systemd starts dockerd (`docker.service`) and the runner (`actions-runner.service`). Jobs can start services with `sudo systemctl` and benches with `systemctl --user`. The pilot and atlas workflows do this.

The image is `ghcr.io/actions/actions-runner` (Ubuntu 24.04), plus the tools that the jobs need and that GitHub's `ubuntu-24.04` image has. The `Dockerfile` lists these tools.

GitHub-hosted runners give each job a new VM. Here, a container runs many jobs. Before each job, `cleanup.sh` stops the processes, the services and the user units, and removes the containers, `~/frappe-bench` and `/data` that the previous job left. `cleanup.sh` does not remove the packages that a job installs or the files that a job changes outside these directories, for example `/etc/nginx`. The next job on the runner sees them.

Press jobs on self-hosted runners do not use GitHub's cache. Jobs of other repositories can still use it. All runners on the VM share the pip and yarn caches in `/opt/runner-cache/pip` and `/opt/runner-cache/yarn`. The Install step of Setup Bench holds a file lock (`flock /cache/yarn/.lock`), so two installs do not write the yarn cache at the same time. Do not use yarn's own `--mutex`: the press postinstall runs yarn inside yarn, and the inner yarn waits forever for its parent's lock. Setup Bench copies the bench and the MariaDB data to `/opt/runner-cache/runs/<run id>` on the VM. The Client and Server jobs copy the MariaDB data from there. They mount the bench with overlayfs (`.github/helper/mount-bench.sh`), so the saved bench stays read-only and each job writes its changes to an `overlay.*` directory next to it. `cleanup.sh` removes runs older than one day. Each run uses some GB of disk. This works only while all runners are on one VM. All repositories in the runner group share `/opt/runner-cache`, so a job of one repository can read the saved runs of the others.

The organization variable `SELF_HOSTED_RUNNERS` selects the runners. It applies to each job whose `runs-on` uses the expression in `.github/workflows/main.yaml`, with the label of the repository. The variable is shared with the same repositories as the runner group:

- When the value is `true`, the jobs use the self-hosted runners. Pull requests from forks still use GitHub-hosted runners, so code from a fork never runs on your VM.
- When the value is different, or the variable does not exist, all jobs use GitHub-hosted runners.

GitHub does not move a job to a GitHub-hosted runner when no self-hosted runner is online. The job waits for up to 24 hours. If the VM stops, set `SELF_HOSTED_RUNNERS` to `false` in the organization settings: Settings → Secrets and variables → Actions → Variables. Then run the waiting workflows again. A repository variable with the same name overrides the organization variable, so do not add one to a repository.

| File | Purpose |
| --- | --- |
| `Dockerfile` | The runner image |
| `boot.sh` | The entrypoint: saves the environment for the runner, then starts systemd |
| `docker.service` | Starts the dockerd of the container |
| `actions-runner.service` | Starts `runner.sh` after dockerd |
| `runner.sh` | Registers the runner on the first start, then runs it |
| `cleanup.sh` | The job-started hook |
| `compose.yaml` | Starts N runners on one VM |
| `prune.sh` | Weekly cron job: stops the runners, removes unused Docker data and saved runs, then starts the runners. Clears the pip and yarn caches on the first Sunday of each month |
| `rolling.sh` | Runs on your computer: replaces the runners with containers of a new image, one idle runner at a time |

## Requirements

- An x86_64 VM with Ubuntu. The first VM has Ubuntu 26.04. The VM needs outbound internet access only.
- Memory and CPU for each runner. One press CI run uses 4 runners at the same time. A VM with 16 host threads and 60 GB of memory runs 6 runners in total. The `pilot` runners are part of this total.
- Owner access to the `frappe` organization, to create the runner group and get a registration token. The GitHub CLI needs the `admin:org` scope: `gh auth refresh -s admin:org`.

> **CAUTION:** Use a VM that runs nothing else. The containers are privileged, so a job has root access to the VM. A job that runs `sudo sysctl` changes the kernel of the VM, for all runners. The pilot integration test does this.

Before you use the runners, go to Settings → Actions → General on each repository in the runner group. Make sure that workflows from fork pull requests need approval.

## Install

Do these steps as root on the VM, unless the step says "on your computer".

1. On your computer, create the runner group and the variable. Do this one time for the organization, not for each VM. Public repositories can use the group only with `allows_public_repositories`:

   ```sh
   repos="press pilot atlas"
   ids=$(for r in $repos; do printf -- '-F selected_repository_ids[]=%s ' "$(gh api repos/frappe/$r -q .id)"; done)
   gh api -X POST orgs/frappe/actions/runner-groups -f name=baremetal \
     -f visibility=selected -F allows_public_repositories=true $ids
   gh variable set SELF_HOSTED_RUNNERS --org frappe --body true \
     --visibility selected --repos "${repos// /,}"
   ```

2. Install Docker:

   ```sh
   apt-get update
   apt-get install -y docker.io docker-compose-v2 docker-buildx
   ```

3. On your computer, copy this directory to `/opt/runner` on the VM:

   ```sh
   scp -r .github/runner root@<vm>:/opt/runner
   ```

4. Get a registration token. In the organization settings, go to Actions → Runners → New runner → New self-hosted runner, and copy the value after `--token`. Or, on your computer, use the GitHub CLI:

   ```sh
   gh api -X POST orgs/frappe/actions/runners/registration-token -q .token
   ```

5. Write the `.env` file. Use a different `RUNNER_PREFIX` on each VM, for example `vm101` and `vm102`:

   ```sh
   cd /opt/runner
   (umask 077; printf 'RUNNER_PREFIX=vm101\nRUNNER_TOKEN=<token>\n' > .env)
   ```

6. Build the image and start the runners:

   ```sh
   docker compose up -d --build --scale runner=4 --scale pilot=2
   ```

7. After one minute, make sure that the runners are online. Each runner name is `<RUNNER_PREFIX>-<container id>`:

   ```sh
   docker compose ps
   for c in $(docker compose ps -q); do docker exec $c journalctl -u actions-runner | grep -c 'Listening for Jobs'; done
   ```

   On GitHub, the runners show in Settings → Actions → Runners.

8. Install the weekly prune. Each image rebuild leaves an old image, build cache and the volumes of the replaced containers, and the shared caches grow. The prune waits up to 30 minutes for running jobs, then stops the runners for about one minute. Cron runs it on Sunday morning. On the first Sunday of each month, it also clears the pip and yarn caches:

   ```sh
   install -m 755 /opt/runner/prune.sh /etc/cron.weekly/runner-prune
   ```

The token expires after one hour. A runner uses the token only when it registers. The containers restart after a reboot and do not register again.

## Move the runners from frappe/press to the organization

Do this one time on a VM whose runners are registered to `frappe/press`. `rolling.sh` cannot do it, because it looks for runners in the organization only.

1. Do step 1 of Install, but give `--body false`. Then new jobs use GitHub-hosted runners.
2. On your computer, remove the repository variable of press, so that the organization variable applies:

   ```sh
   gh variable delete SELF_HOSTED_RUNNERS --repo frappe/press
   ```

3. Wait until no runner has a job. Settings → Actions → Runners on `frappe/press` shows the busy runners.
4. Copy this directory to `/opt/runner` on the VM. Then remove the old runners on the VM:

   ```sh
   cd /opt/runner
   docker compose down -v
   ```

5. Get an organization token and write the `.env` file (steps 4 and 5 of Install). Then start the runners (step 6 of Install).
6. On your computer, remove the old runners from `frappe/press`:

   ```sh
   gh api repos/frappe/press/actions/runners -q '.runners[].id' |
     while read -r id; do gh api -X DELETE "repos/frappe/press/actions/runners/$id"; done
   ```

7. Make sure that the runners are online in the organization settings, in Actions → Runners. Then use the self-hosted runners again:

   ```sh
   gh variable set SELF_HOSTED_RUNNERS --org frappe --body true \
     --visibility selected --repos press,pilot,atlas
   ```

## Split the runners into press and pilot

Do this one time on a VM whose runners have no `press` label. Until then, the press jobs that use the `press` label wait.

1. Copy this directory to `/opt/runner` on the VM, and build the images (steps 1 and 2 of Update the image).
2. On your computer, get a token and start the `pilot` runners. Keep the current `runner` containers:

   ```sh
   token=$(gh api -X POST orgs/frappe/actions/runners/registration-token -q .token)
   printf 'RUNNER_PREFIX=vm101\nRUNNER_TOKEN=%s\n' "$token" |
     ssh root@<vm> 'umask 077; cat > /opt/runner/.env; cd /opt/runner && docker compose up -d --no-recreate --scale runner=6 --scale pilot=2'
   ```

3. Replace the old `runner` containers. The new ones register with the `press` label. Give the scale that you want to keep:

   ```sh
   .github/runner/rolling.sh root@<vm> vm101 '--scale runner=4 --scale pilot=2'
   ```

4. In `frappe/pilot` and `frappe/atlas`, change `'self-hosted'` in `runs-on` to `'pilot'`. Until then, their jobs can run on the `press` runners and install MariaDB 11.8 there.
5. Merge the press change that uses the `press` label in `runs-on`.

## Add a repository

1. On your computer, add the repository to the runner group and to the variable:

   ```sh
   repo=$(gh api repos/frappe/<repo> -q .id)
   group=$(gh api orgs/frappe/actions/runner-groups -q '.runner_groups[] | select(.name=="baremetal") | .id')
   gh api -X PUT "orgs/frappe/actions/runner-groups/$group/repositories/$repo"
   gh api -X PUT "orgs/frappe/actions/variables/SELF_HOSTED_RUNNERS/repositories/$repo"
   ```

2. In the repository, make sure that workflows from fork pull requests need approval.
3. In the workflows of the repository, change `runs-on` to the expression in `.github/workflows/main.yaml`. Replace `press` with the label of the runners that the repository uses, for example `pilot`. Keep the GitHub-hosted label after `||`. If the jobs need tools that the images do not have, add a service and an image target for them.
4. Add the repository to the list at the top of this file.

Do not change these jobs, because they must stay on GitHub-hosted runners:

- Jobs that need a different image, for example `macos-14` or `ubuntu-22.04`. The runner image is Ubuntu 24.04.
- Jobs of `pull_request_target` workflows. They run for pull requests from forks.

## Update the image

Do this when you change the `Dockerfile` or the scripts. Running jobs continue during the update.

1. Copy the changed files to `/opt/runner` on the VM.
2. Build the new image on the VM:

   ```sh
   cd /opt/runner
   docker compose build
   ```

3. On your computer, replace the runners. Give the SSH destination of the VM and its `RUNNER_PREFIX`. The script keeps the number of runners of each service that run on the VM now:

   ```sh
   .github/runner/rolling.sh root@<vm> vm101
   ```

   To change the number of runners of each service, give the `--scale` options as the third argument:

   ```sh
   .github/runner/rolling.sh root@<vm> vm101 '--scale runner=4 --scale pilot=2'
   ```

   If you reach the VM through a jump host, put the jump host in `~/.ssh/config`, because the script gives `ssh` only the destination:

   ```
   Host runner-vm101
       HostName <vm>
       User root
       ProxyJump root@<jump host>
   ```

   Then use `runner-vm101` as the SSH destination.

   For each container that uses an old image, the script waits until the runner is idle. Then it deletes the runner on GitHub, writes a new token to `.env`, and starts a new container in its place. When a job is long, the script waits for it.

## Remove offline runners from GitHub

GitHub shows a removed runner as offline for 14 days. To remove the offline runners of a VM, set `P` to the `RUNNER_PREFIX` of the VM. On your computer:

```sh
P=vm101
gh api orgs/frappe/actions/runners --paginate \
  -q ".runners[] | select(.status==\"offline\" and (.name|startswith(\"$P-\"))) | .id" |
  while read -r id; do gh api -X DELETE "orgs/frappe/actions/runners/$id"; done
```

## Change the number of runners

To add runners, put a new token in `.env`. Then start more containers, and keep the current ones:

```sh
docker compose up -d --no-recreate --scale runner=6 --scale pilot=2
```

Give the scale of each service. Without a scale, compose runs 1 runner of a service.

To remove runners, set a lower number. Then remove the offline runners from GitHub (see Remove offline runners from GitHub).

## Remove the runners

```sh
cd /opt/runner
docker compose down -v
```

Then remove the offline runners from GitHub (see Remove offline runners from GitHub).

## Troubleshooting

- **A job fails with "command not found" or a missing library.** GitHub's image has the tool, and this image does not. Add the package to the `apt-get install` line in the `Dockerfile`. Then update the image. `cron`, `tzdata` and `python-is-python3` were added for this reason.
- **The runners are offline.** Look at `docker compose ps`. The log of each runner is in the journal of its container:

  ```sh
  docker compose exec --index 1 runner journalctl -u actions-runner
  ```

  For a `pilot` runner, use `pilot` in place of `runner`.

- **Docker fails inside a job.** The log of the inner Docker daemon is in the container:

  ```sh
  docker compose exec --index 1 runner journalctl -u docker
  ```

- **Setup Bench fails with `ERROR 2026 (HY000): TLS/SSL error: SSL is required, but the server does not support it`.** A pilot or atlas job ran on a `press` runner and installed MariaDB 11.8. Make sure that the workflows of pilot and atlas use the `pilot` label. Then, when the runner is idle, remove its container with `docker rm -f -v <name>`, put a new token in `.env`, and start a new container (see Change the number of runners). Then remove the offline runner from GitHub.
- **Registration fails.** The token expired. Get a new token, put it in `.env`, and start the runners again.
- **rolling.sh stops with an SSH error.** The connection to the VM dropped. Run the script again. It continues with the runners that still use the old image.
- **rolling.sh does not replace a runner.** GitHub does not delete a runner while it runs a job. The API returns HTTP 422 ("is currently running a job and cannot be deleted"). The script tries again on each pass and replaces the runner when it is idle. Do not remove the container by hand, because that stops the job.
- **Every job on a runner fails in "Set up runner" with `Device or resource busy`.** An earlier job left a mount at `~/frappe-bench`, and `cleanup.sh` cannot remove a mount point. The Client and Server jobs mount the bench with `.github/helper/mount-bench.sh`. They unmount it in their last step, and `cleanup.sh` unmounts it before the next job. A runner on an image older than that `cleanup.sh` keeps the mount. To find the runners with a mount:

  ```sh
  cd /opt/runner && for c in $(docker compose ps -q); do echo "$(docker inspect -f '{{.Name}}' $c) $(docker exec $c grep -c ' /home/runner/frappe-bench overlay' /proc/mounts)"; done
  ```

  To remove the mounts, run this on the VM. Running jobs continue:

  ```sh
  cd /opt/runner && for c in $(docker compose ps -q); do docker exec "$c" sh -c 'umount --lazy /home/runner/frappe-bench 2>/dev/null; true'; done
  ```

  Then update the image, so that `cleanup.sh` unmounts the bench.
