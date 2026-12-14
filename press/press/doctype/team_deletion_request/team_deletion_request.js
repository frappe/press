// Copyright (c) 2021, Frappe and contributors
// For license information, please see license.txt

// Shown only after the owner confirms. Before that, the request reveals nothing about the team.
const DELETION_DETAILS = [
	'section_break_4',
	'deletion_steps',
	'users_anonymized',
	'step_timings',
]

frappe.ui.form.on('Team Deletion Request', {
	onload: function (frm) {
		frappe.realtime.on('doc_update', (data) => {
			if (!frm.is_dirty()) {
				frm.reload_doc()
			}
		})
	},
	refresh: function (frm) {
		const awaiting_owner =
			!frm.is_new() && frm.doc.status === 'Pending Verification'
		frm.toggle_display(DELETION_DETAILS, !frm.is_new() && !awaiting_owner)
		if (awaiting_owner) {
			frm.set_intro(
				__(
					'We sent the team owner an email with further instructions. Ask the customer to check their email.',
				),
				'blue',
			)
		}
		if (frm.doc.status === 'Failed' && frm.perm[0].write) {
			frm.add_custom_button(__('Retry'), () =>
				frm.call('retry_deletion').then(() => frm.reload_doc()),
			)
		}
	},
})
