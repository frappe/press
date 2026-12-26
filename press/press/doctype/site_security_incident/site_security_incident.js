// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on("Site Security Incident", {
	refresh(frm) {
		if (frm.is_new() || !frm.perm[0]?.email) return;
		frm.add_custom_button(__("Send Mail"), () => {
			frm.call("get_email_draft").then(({ message: draft }) => {
				// Opens the composer with the draft, so it can be edited before sending.
				new frappe.views.CommunicationComposer({
					frm,
					doc: frm.doc,
					recipients: draft.recipients.join(", "),
					subject: draft.subject,
					message: draft.message,
				});
			});
		});
	},
});
