"""Stop the agent workers now, instead of after the jobs they run.

Runs on the server with the Python of the agent. The killed jobs get the status Failure,
so Press does not wait for them. `agent update` starts the workers again.
"""

from __future__ import annotations  # The agent can run on Python 3.8

import contextlib
import subprocess
import time

from agent.job import Job, connection  # type: ignore[import-not-found]
from agent.utils import get_supervisor_processes_status  # type: ignore[import-not-found]
from rq import Worker
from rq.exceptions import InvalidJobOperation, NoSuchJobError


def stop_workers() -> list[subprocess.Popen]:
	"""Ask all workers to stop at once. A worker that has a job takes no new job, and waits."""
	status = get_supervisor_processes_status()
	return [
		subprocess.Popen(["sudo", "supervisorctl", "stop", f"agent:{group}-{number}"])
		for group in ("worker", "worker_backup")
		for number in status.get(group, {})
	]


def kill_running_jobs():
	for worker in Worker.all(connection=connection()):
		job_id = worker.get_current_job_id()
		if not job_id:
			continue
		# The job can end by itself before the kill
		with contextlib.suppress(InvalidJobOperation, NoSuchJobError):
			Job(job_id).stop()
			print(f"Killed job {job_id}")


if __name__ == "__main__":
	stopping = stop_workers()
	time.sleep(2)  # A job that a worker took just before the stop must show as running
	kill_running_jobs()
	for process in stopping:
		process.wait()
