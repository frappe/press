"""Runs chunks of an app's tests from a shared queue, in one process on one site.

`bench run-parallel-tests` runs one chunk per process. This worker starts
Frappe and coverage once, then runs chunk after chunk until the queue is empty.
It uses Frappe's ParallelTestRunner, but not its print_result, which calls
sys.exit and sets a 60 second alarm. Run it from `sites/` with the bench Python.

From frappe/suite#1410. It ends with os._exit, because tests can leave
non-daemon threads behind, and they keep the process alive.
"""

import argparse
import fcntl
import os
import sys
import time
import traceback


def take_chunk(queue_path):
	"""The next chunk number from the shared counter, or None when no chunks are left."""
	with open(queue_path, "r+") as queue:
		fcntl.flock(queue, fcntl.LOCK_EX)
		chunk = int(queue.read())
		if chunk < 1:
			return None
		queue.seek(0)
		queue.truncate()
		queue.write(str(chunk - 1))
		return chunk


def run_chunk(runner, chunk, chunks):
	"""Runs one chunk like `run-parallel-tests` does, but does not exit. Returns True if it passed."""
	print(f"Chunk {chunk}/{chunks}: start", flush=True)
	start = time.monotonic()
	try:
		runner.build_number = chunk
		runner.setup_test_file_list()
		runner.run_tests()
		runner.test_result.printErrors()
		print(runner.test_result)
		return not (runner.test_result.failures or runner.test_result.errors)
	except Exception:
		traceback.print_exc()
		return False
	finally:
		print(f"Chunk {chunk}/{chunks}: end in {time.monotonic() - start:.0f}s", flush=True)


def main(options):
	# Not CodeCoverage's __exit__: it writes an XML report for each worker.
	# run-test-workers.sh writes one report from the data of all workers.
	coverage = None
	if options.coverage:
		from frappe.coverage import CodeCoverage

		coverage = CodeCoverage(True, options.app).__enter__().coverage

	from frappe.parallel_test_runner import ParallelTestRunner

	runner = ParallelTestRunner(options.app, site=options.site, total_builds=options.chunks)
	runner.setup_test_site()
	passed = True
	while (chunk := take_chunk(options.queue)) is not None:
		passed = run_chunk(runner, chunk, options.chunks) and passed

	if coverage:
		coverage.stop()
		coverage.save()
	return 0 if passed else 1


if __name__ == "__main__":
	parser = argparse.ArgumentParser()
	parser.add_argument("--app", required=True)
	parser.add_argument("--site", required=True)
	parser.add_argument("--queue", required=True)
	parser.add_argument("--chunks", type=int, required=True)
	parser.add_argument("--coverage", action="store_true")
	code = main(parser.parse_args())
	sys.stdout.flush()
	sys.stderr.flush()
	os._exit(code)
