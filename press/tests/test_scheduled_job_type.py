# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.overrides import PressScheduledJobType

POLL_PENDING_JOBS = "press.press.doctype.agent_job.agent_job.poll_pending_jobs"


class TestPressScheduledJobType(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def get_job_type(self, method):
		return frappe.get_doc({"doctype": "Scheduled Job Type", "method": method, "frequency": "All"})

	def test_scheduled_job_type_uses_press_controller(self):
		self.assertIsInstance(self.get_job_type(POLL_PENDING_JOBS), PressScheduledJobType)

	@patch.object(PressScheduledJobType, "is_job_in_queue", return_value=False)
	@patch("press.overrides.enqueue")
	def test_poll_pending_jobs_goes_to_front_of_queue(self, enqueue, _):
		self.assertTrue(self.get_job_type(POLL_PENDING_JOBS).enqueue(force=True))

		self.assertTrue(enqueue.call_args.kwargs["at_front"])

	@patch.object(PressScheduledJobType, "is_job_in_queue", return_value=True)
	@patch("press.overrides.enqueue")
	def test_poll_pending_jobs_is_not_enqueued_twice(self, enqueue, _):
		self.assertFalse(self.get_job_type(POLL_PENDING_JOBS).enqueue(force=True))

		enqueue.assert_not_called()

	@patch.object(PressScheduledJobType, "is_event_due", return_value=False)
	@patch("press.overrides.enqueue")
	def test_poll_pending_jobs_is_not_enqueued_before_it_is_due(self, enqueue, _):
		self.assertFalse(self.get_job_type(POLL_PENDING_JOBS).enqueue())

		enqueue.assert_not_called()

	@patch.object(PressScheduledJobType, "is_job_in_queue", return_value=False)
	@patch("frappe.core.doctype.scheduled_job_type.scheduled_job_type.enqueue")
	def test_other_jobs_keep_frappe_behaviour(self, enqueue, _):
		self.get_job_type("press.press.doctype.site.site.sync_sites").enqueue(force=True)

		# The fork passes at_front=False, Frappe 16 leaves it out
		self.assertFalse(enqueue.call_args.kwargs.get("at_front"))
