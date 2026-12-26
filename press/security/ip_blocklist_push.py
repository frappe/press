"""Make all servers load the last Network Blocklist now, not at the next run of their timer."""

import shlex
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from tempfile import TemporaryDirectory, TemporaryFile

import frappe

from press.security import ip_blocklist

UPDATE = "systemctl start ip-blocklist.service"  # Waits for the update, and fails with it
WORKERS = 80  # Most of the time is the SSH login, which takes 2 to 6 seconds
TIME_LIMIT = 300
# Ansible does not check host keys. This refuses a server whose key changed.
SSH = (
	"ssh",
	"-oBatchMode=yes",
	"-oConnectTimeout=10",
	"-oServerAliveInterval=10",
	"-oStrictHostKeyChecking=accept-new",
)

# The traffic to the sites enters here, so these are first
EDGE_SERVERS = ("Proxy Server", "NAT Server")
APP_SERVERS = ("Server", "Database Server")
OTHER_SERVERS = ("Log Server", "Monitor Server", "Analytics Server", "Registry Server", "Trace Server")


def push_after_commit():
	"""A running push sees the list only after the commit, so check for that push after it too."""
	frappe.db.after_commit.add(enqueue)


def enqueue():
	frappe.enqueue(
		"press.security.ip_blocklist_push.push",
		queue="default",
		timeout=1500,
		job_id="push_ip_blocklist",
		deduplicate=True,
	)


def push():
	"""A change during a push does not start a second job, so this one pushes again."""
	pushed = None
	while (networks := ip_blocklist.last("networks")) != pushed:
		BlocklistPush(ip_blocklist.last("name")).run()
		frappe.db.commit()  # nosemgrep: saves the result, and shows a list made during the push
		pushed = networks


@dataclass(frozen=True)
class Target:
	name: str
	bastion: str | None = None


class BlocklistPush:
	def __init__(self, blocklist: str):
		self.blocklist = blocklist
		self.targets = get_targets()
		self.deadline = time.monotonic() + TIME_LIMIT

	def run(self):
		ip_blocklist.get.clear_cache()  # Or servers get the old list for up to a minute
		with TemporaryDirectory() as self.sockets, ThreadPoolExecutor(WORKERS) as pool:
			try:
				list(pool.map(self.connect, self.bastions))
				errors = self.update_all(pool, self.targets)
				errors = self.update_all(pool, list(errors))
			finally:
				list(pool.map(self.disconnect, self.bastions))
		self.save(errors)

	@property
	def bastions(self) -> set[str]:
		return {target.bastion for target in self.targets if target.bastion}

	def update_all(self, pool: ThreadPoolExecutor, targets: list[Target]) -> dict[Target, str]:
		"""The targets that failed, with the reason."""
		errors = zip(targets, pool.map(self.update, targets), strict=True)
		return {target: error for target, error in errors if error}

	def update(self, target: Target) -> str | None:
		if time.monotonic() > self.deadline:
			return "No time left"
		return ssh(*self.jump(target), f"root@{target.name}", UPDATE)

	def jump(self, target: Target) -> list[str]:
		if not target.bastion:
			return []
		command = [*SSH, self.socket(target.bastion), "-W", "%h:%p", f"root@{target.bastion}"]
		return [f"-oProxyCommand={shlex.join(command)}"]

	def connect(self, bastion: str):
		"""All servers behind a bastion share one login. sshd refuses many logins at once."""
		# When a killed worker does not disconnect, the connection closes after a minute without use
		ssh(self.socket(bastion), "-oControlPersist=60", "-MNf", f"root@{bastion}")

	def disconnect(self, bastion: str):
		ssh(self.socket(bastion), "-O", "exit", f"root@{bastion}")

	def socket(self, bastion: str) -> str:
		return f"-oControlPath={self.sockets}/{bastion}"

	def save(self, errors: dict[Target, str]):
		failed = "\n".join(f"{target.name}: {error}" for target, error in errors.items())
		frappe.db.set_value(
			"Network Blocklist",
			self.blocklist,
			{"updated_servers": len(self.targets) - len(errors), "failed_servers": failed},
		)


def get_targets() -> list[Target]:
	edge = [Target(server.name) for doctype in EDGE_SERVERS for server in active(doctype)]
	others = [Target(server.name) for doctype in OTHER_SERVERS for server in active(doctype)]
	proxies = {proxy.cluster: proxy.name for proxy in active("Proxy Server", "cluster")}
	app = [
		Target(server.name, None if server.ip else proxies.get(server.cluster))
		for doctype in APP_SERVERS
		for server in active(doctype, "ip", "cluster")
	]
	app.sort(key=lambda target: bool(target.bastion))  # The internet reaches public IPs directly
	# A unified server is a Server and a Database Server with one name
	return list(dict.fromkeys([*edge, *others, *app]))


def active(doctype: str, *fields: str) -> list[frappe._dict]:
	return frappe.get_all(doctype, {"status": "Active"}, ["name", *fields])


def ssh(*arguments: str) -> str | None:
	"""Returns the error, if any. The output goes to a file, because `-f` keeps a pipe open."""
	with TemporaryFile("w+") as output:
		try:
			process = subprocess.run(
				[*SSH, *arguments],
				stdin=subprocess.DEVNULL,
				stdout=subprocess.DEVNULL,
				stderr=output,
				timeout=45,
			)
		except subprocess.TimeoutExpired:
			return "Timeout"
		if process.returncode == 0:
			return None
		output.seek(0)
		lines = output.read().strip().splitlines()
		return lines[-1] if lines else f"Exit code {process.returncode}"
