// Copyright (c) 2021, Frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on('Team Deletion Request', {
	onload: function (frm) {
		frappe.realtime.on('doc_update', (data) => {
			if (!frm.is_dirty()) {
				frm.reload_doc()
			}
		})
	},
	refresh: function (frm) {
		if (frm.doc.status === 'Failed' && frm.perm[0].write) {
			frm.add_custom_button(__('Retry'), () =>
				frm.call('retry_deletion').then(() => frm.reload_doc()),
			)
		}
	},
})
