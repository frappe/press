# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import set_request

from press.auth import hook

STAFF_NETWORKS = ["100.100.0.0/20"]
VPN_ADDRESS = "100.100.0.3"
PUBLIC_ADDRESS = "203.0.113.7"
DASHBOARD_API_PATH = "/api/method/press.api.account.get"
DESK_API_PATH = "/api/method/frappe.client.get_list"
REALTIME_API_PATH = "/api/method/frappe.realtime.get_user_info"
REFUSED_MESSAGE = "Connect to the staff VPN to use this account"


def create_user(*roles: str) -> str:
	"""Frappe sets the user type from the roles: a role with desk access makes a System User."""
	user = frappe.get_doc(
		{
			"doctype": "User",
			"email": f"{frappe.generate_hash(length=10)}@staff-network.test",
			"first_name": "Staff Network",
			"send_welcome_email": 0,
		}
	)
	for role in roles:
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 0}).insert()
	user.append_roles(*roles)
	user.insert(ignore_permissions=True)
	return str(user.name)


def create_desk_staff() -> str:
	user = create_user("Press Support L1")
	assert frappe.db.get_value("User", user, "user_type") == "System User"
	return user


class TestAuthHookLimitsStaffToStaffNetwork(IntegrationTestCase):
	def setUp(self):
		config = patch.dict(frappe.conf, {"staff_networks": STAFF_NETWORKS})
		config.start()
		self.addCleanup(config.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.request = None
		frappe.db.rollback()

	def run_hook_as(self, user: str, path: str = DASHBOARD_API_PATH, address: str = PUBLIC_ADDRESS):
		frappe.set_user(user)
		set_request(method="GET", path=path)
		frappe.local.request_ip = address
		hook()

	def assert_refused(self, user: str, path: str = DASHBOARD_API_PATH, address: str = PUBLIC_ADDRESS):
		with self.assertRaises(frappe.AuthenticationError) as context:
			self.run_hook_as(user, path, address)
		self.assertEqual(str(context.exception), REFUSED_MESSAGE)

	def test_customer_with_only_press_user_role_passes_from_public_network(self):
		self.run_hook_as(create_user("Press User"))

	def test_partner_passes_from_public_network(self):
		# A new site gives this role desk access, because it comes from a DocType's permissions and no fixture
		if frappe.db.exists("Role", "Partner"):
			frappe.db.set_value("Role", "Partner", "desk_access", 0)
		self.run_hook_as(create_user("Press User", "Partner"))

	def test_customer_with_older_press_admin_role_passes_from_public_network(self):
		self.run_hook_as(create_user("Press Admin"))

	def test_guest_passes_on_public_endpoint_from_public_network(self):
		self.run_hook_as("Guest", "/api/method/ping")

	def test_system_user_is_refused_from_public_network(self):
		self.assert_refused(create_desk_staff(), DESK_API_PATH)

	def test_administrator_is_refused_from_public_network(self):
		self.assert_refused("Administrator", DESK_API_PATH)

	def test_press_employee_without_desk_access_is_refused_from_public_network(self):
		self.assert_refused(create_user("Press User", "Press Employee"))

	def test_system_user_from_address_just_outside_staff_network_is_refused(self):
		self.assert_refused(create_desk_staff(), DESK_API_PATH, "100.100.16.1")

	def test_system_user_passes_from_staff_network(self):
		self.run_hook_as(create_desk_staff(), DESK_API_PATH, VPN_ADDRESS)

	def test_press_employee_passes_from_staff_network(self):
		self.run_hook_as(create_user("Press User", "Press Employee"), address=VPN_ADDRESS)

	def test_system_user_passes_on_realtime_check_from_public_network(self):
		self.run_hook_as(create_desk_staff(), REALTIME_API_PATH)

	def test_system_user_passes_from_public_network_when_staff_networks_are_not_set(self):
		with patch.dict(frappe.conf, {"staff_networks": None}):
			self.run_hook_as(create_desk_staff(), DESK_API_PATH)
