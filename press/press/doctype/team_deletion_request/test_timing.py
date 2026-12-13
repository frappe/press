# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from press.press.doctype.team.test_team import create_test_team
from press.press.doctype.team_deletion_request.timing import record_duration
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

	def comments(self) -> list[str]:
		return frappe.get_all("Comment", {"reference_name": self.request}, pluck="content")

	@patch(MONOTONIC, side_effect=[100.0, 112.34])
	def test_block_comments_its_duration_and_rows_on_the_request(self, _):
		with record_duration(self.request, "Column tabTeam.user") as timing:
			timing.rows = 3

		self.assertEqual(self.comments(), ["Column tabTeam.user took 12.3 s for 3 rows"])

	@patch(MONOTONIC, side_effect=[100.0, 100.5])
	def test_block_without_rows_comments_only_its_duration(self, _):
		with record_duration(self.request, "Step disable_team"):
			pass

		self.assertEqual(self.comments(), ["Step disable_team took 0.5 s"])

	@patch(MONOTONIC, side_effect=[100.0, 104.9])
	def test_block_faster_than_the_minimum_records_nothing(self, _):
		with record_duration(self.request, "Column tabTeam.user", min_seconds=5):
			pass

		self.assertEqual(self.comments(), [])

	@patch(MONOTONIC, side_effect=[100.0, 200.0])
	def test_failed_block_records_nothing(self, _):
		with self.assertRaises(RuntimeError), record_duration(self.request, "Step disable_team"):
			raise RuntimeError("stripe is down")

		self.assertEqual(self.comments(), [])
