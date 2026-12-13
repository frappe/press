# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.team_deletion_request.timing import STEP_TIMING, record_duration
from press.utils.deleted_user import create_deleted_user

MONOTONIC = "press.press.doctype.team_deletion_request.timing.monotonic"


class TestRecordDuration(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		create_deleted_user()
		with patch("frappe.sendmail"):
			self.request = str(create_test_team().delete(workflow=True).name)

	def tearDown(self):
		frappe.db.rollback()

	def timings(self) -> list[tuple]:
		fields = ["idx", "step", "duration", "rows"]
		rows = frappe.get_all(STEP_TIMING, {"parent": self.request}, fields, order_by="idx asc")
		return [tuple(row.values()) for row in rows]

	@patch(MONOTONIC, side_effect=[100.0, 112.34])
	def test_block_records_its_duration_and_rows_on_the_request(self, _):
		with record_duration(self.request, "erase_users: tabTeam.user") as timing:
			timing.rows = 3

		self.assertEqual(self.timings(), [(1, "erase_users: tabTeam.user", 12.3, 3)])

	@patch(MONOTONIC, side_effect=[100.0, 100.5, 200.0, 202.0])
	def test_each_block_adds_the_next_row(self, _):
		for step in ("disable_team", "redact_team_data"):
			with record_duration(self.request, step):
				pass

		self.assertEqual(self.timings(), [(1, "disable_team", 0.5, 0), (2, "redact_team_data", 2.0, 0)])

	def test_the_request_loads_its_step_timings(self):
		with record_duration(self.request, "disable_team"):
			pass

		request = frappe.get_doc("Team Deletion Request", self.request)
		self.assertEqual([row.step for row in request.step_timings], ["disable_team"])

	@patch(MONOTONIC, side_effect=[100.0, 104.9])
	def test_block_faster_than_the_minimum_records_nothing(self, _):
		with record_duration(self.request, "erase_users: tabTeam.user", min_seconds=5):
			pass

		self.assertEqual(self.timings(), [])

	@patch(MONOTONIC, side_effect=[100.0, 200.0])
	def test_failed_block_records_nothing(self, _):
		with self.assertRaises(RuntimeError), record_duration(self.request, "disable_team"):
			raise RuntimeError("stripe is down")

		self.assertEqual(self.timings(), [])
