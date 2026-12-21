// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on('Account Deletion Request', {
	refresh(frm) {
		if (frm.is_new()) return
		if (frm.doc.status === 'Pending') {
			frm.add_custom_button(__('Start Deletion'), () => {
				frappe.confirm(
					__(
						'Delete the account {0}, the teams that it owns and its personal data? This cannot be undone.',
						[frm.doc.email.bold()],
					),
					() => frm.call('start_deletion').then(() => frm.reload_doc()),
				)
			})
		}
		if (frm.doc.status === 'Failed') {
			frm.add_custom_button(__('Retry Deletion'), () =>
				frm.call('retry_deletion').then(() => frm.reload_doc()),
			)
		}
	},
})
