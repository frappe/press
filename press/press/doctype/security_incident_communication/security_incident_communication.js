// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

// Keep in step with BREACH_FIELDS in security_incident_communication.py.
const BREACH_FIELDS = [
	"admin_login_from_press",
	"stolen_login_used",
	"password_guessed",
	"api_key_created",
	"user_records_changed",
	"server_script_created",
	"sql_injection",
	"bench_commands_run",
	"ai_tools_called",
	"site_database_scanned",
	"site_config_read",
	"stored_passwords_read",
	"ai_settings_read",
	"emails_read",
	"database_dumped",
	"backups_opened",
];

const handlers = {
	all_breaches(frm) {
		if (!frm.doc.all_breaches) return;
		BREACH_FIELDS.forEach((field) => frm.set_value(field, 1));
	},
};

for (const field of BREACH_FIELDS) {
	// Saving ticks all_breaches again when every breach is ticked.
	handlers[field] = (frm) => {
		if (!frm.doc[field] && frm.doc.all_breaches) frm.set_value("all_breaches", 0);
	};
}

frappe.ui.form.on("Security Incident Communication", handlers);
