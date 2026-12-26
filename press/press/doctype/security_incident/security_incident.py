# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class SecurityIncident(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		api_key_leak: DF.Check
		brute_force_login: DF.Check
		compromised_credentials: DF.Check
		cross_site_scripting: DF.Check
		data_exfiltration: DF.Check
		data_tampering: DF.Check
		denial_of_service: DF.Check
		detected_on: DF.Date | None
		malicious_file_upload: DF.Check
		malicious_script: DF.Check
		notes: DF.TextEditor | None
		phishing_or_spam: DF.Check
		privilege_escalation: DF.Check
		ransomware: DF.Check
		site: DF.Link
		sql_injection: DF.Check
		team: DF.Link | None
		unauthorized_user_created: DF.Check
		website_defacement: DF.Check
	# end: auto-generated types

	pass
