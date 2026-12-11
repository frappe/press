# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

from types import SimpleNamespace

from frappe.tests.utils import FrappeTestCase

from press.press.report.mariadb_deadlock_browser.mariadb_deadlock_browser import deadlock_summary


def transaction(transaction_id: str, conflicted_transaction_id: str) -> SimpleNamespace:
	return SimpleNamespace(
		transaction_id=transaction_id,
		conflicted_transaction_id=conflicted_transaction_id,
		table=f"tab{transaction_id}",
		conflicted_table=f"tab{conflicted_transaction_id}",
		query=f"UPDATE tab{transaction_id}",
	)


class TestMariaDBDeadlockBrowser(FrappeTestCase):
	def test_deadlock_whose_other_side_did_not_parse_is_skipped_and_the_rest_are_kept(self):
		# The holder of "orphan"'s lock is missing, as when parse_log drops a record it can't read
		transactions = [transaction("orphan", "unparsed"), transaction("a", "b"), transaction("b", "a")]

		summary = deadlock_summary(transactions)

		self.assertEqual(
			summary,
			[
				{
					"txn_id": "a",
					"table": "taba",
					"conflicted_txn_id": "b",
					"conflicted_table": "tabb",
					"query": "UPDATE taba",
					"conflicted_query": "UPDATE tabb",
				}
			],
		)
