import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.deploy_candidate.utils import get_build_server_with_least_active_builds
from press.press.doctype.press_job.jobs.trigger_build_server_cleanup import TriggerBuildServerCleanupJob
from press.press.doctype.server.test_server import create_test_server


def open_cleanup_job(server: str, status: str = "Running"):
	frappe.get_doc(
		{
			"doctype": "Press Job",
			"job_type": "Trigger Build Server Cleanup",
			"server_type": "Server",
			"server": server,
			"status": status,
		}
	).db_insert()


class TestBuildServerSelection(FrappeTestCase):
	def setUp(self):
		frappe.db.set_value("Server", {"use_for_build": 1}, "use_for_build", 0)
		self.first = create_test_server(platform="x86_64", use_for_build=True).name
		self.second = create_test_server(platform="x86_64", use_for_build=True).name

	def tearDown(self):
		frappe.db.rollback()

	def test_new_build_skips_server_with_open_cleanup_job(self):
		# Servers come back newest first, so without the filter the picker returns self.second
		open_cleanup_job(self.second)
		open_cleanup_job(self.first, status="Success")

		self.assertEqual(get_build_server_with_least_active_builds("x86_64"), self.first)

	def test_new_build_uses_cleanup_server_when_every_server_is_in_cleanup(self):
		open_cleanup_job(self.first)
		open_cleanup_job(self.second)

		self.assertIn(get_build_server_with_least_active_builds("x86_64"), (self.first, self.second))


class TestCleanupAlertReaction(FrappeTestCase):
	def setUp(self):
		self.x86 = create_test_server(platform="x86_64", use_for_build=True)
		self.other_x86 = create_test_server(platform="x86_64", use_for_build=True)
		self.arm = create_test_server(platform="arm64", use_for_build=True)

	def tearDown(self):
		frappe.db.rollback()

	def test_cleanup_alert_reacts_when_no_build_server_is_in_cleanup(self):
		self.assertTrue(TriggerBuildServerCleanupJob.should_react_to_alert(self.x86, {}))

	def test_cleanup_alert_skips_while_another_server_of_same_platform_is_in_cleanup(self):
		open_cleanup_job(self.other_x86.name)

		self.assertFalse(TriggerBuildServerCleanupJob.should_react_to_alert(self.x86, {}))

	def test_cleanup_alert_reacts_while_a_server_of_another_platform_is_in_cleanup(self):
		open_cleanup_job(self.arm.name)

		self.assertTrue(TriggerBuildServerCleanupJob.should_react_to_alert(self.x86, {}))

	def test_cleanup_alert_reacts_when_the_other_cleanup_has_finished(self):
		open_cleanup_job(self.other_x86.name, status="Success")

		self.assertTrue(TriggerBuildServerCleanupJob.should_react_to_alert(self.x86, {}))
