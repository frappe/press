// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on("Site Security Incident", {
	refresh(frm) {
		if (frm.is_new() || !frm.perm[0]?.email) return;
		frm.add_custom_button(__("Send Mail"), () => {
			frm.call("get_email_draft").then(({ message: draft }) => {
				// Opens the composer with the draft, so it can be edited before sending.
				const composer = new frappe.views.CommunicationComposer({
					frm,
					doc: frm.doc,
					recipients: draft.recipients.join(", "),
					subject: draft.subject,
					message: draft.message,
				});
				use_html_editor(composer, draft.message);
			});
		});
	},
});

// The rich text editor drops classes and rewrites lists, so the draft goes in the HTML editor.
async function use_html_editor(composer, message) {
	const dialog = composer.dialog;
	if (!dialog.fields_dict.use_html || !dialog.fields_dict.html_content) return;
	dialog.set_df_property("use_html", "hidden", 0);
	await dialog.set_value("use_html", 1);
	await dialog.set_value("html_content", message);
}
