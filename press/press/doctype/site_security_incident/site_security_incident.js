// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

// cspell:ignore minimizable

frappe.ui.form.on('Site Security Incident', {
	refresh(frm) {
		if (frm.is_new() || !frm.perm[0]?.email) return
		frm.add_custom_button(__('Send Mail'), async () => {
			const { message: draft } = await frm.call('get_text_draft')
			new IncidentMailDialog(frm, draft).show()
		})
	},
})

// Not Frappe's composer: its rich text editor breaks the layout of the email.
class IncidentMailDialog {
	constructor(frm, draft) {
		this.frm = frm
		this.draft = draft
		this.dialog = new frappe.ui.Dialog({
			title: __('Send Mail'),
			size: 'large',
			static: true,
			minimizable: true,
			no_submit_on_enter: true,
			fields: this.get_fields(),
			primary_action_label: __('Send'),
			primary_action: (values) => this.send(values),
			secondary_action_label: __('Discard'),
			secondary_action: () => this.dialog.hide(),
		})
	}

	show() {
		this.dialog.show()
		this.update_preview(this.draft.message)
	}

	get_fields() {
		return [
			{
				label: __('To'),
				fieldname: 'recipients',
				fieldtype: 'Data',
				options: 'Email',
				reqd: 1,
				default: this.draft.recipients.join(', '),
				description: __('Separate addresses with commas.'),
			},
			{
				label: __('CC'),
				fieldname: 'cc',
				fieldtype: 'Data',
				options: 'Email',
				description: __('The customer can see these addresses.'),
			},
			{
				label: __('Subject'),
				fieldname: 'subject',
				fieldtype: 'Data',
				reqd: 1,
				default: this.draft.subject,
			},
			{ fieldtype: 'Section Break' },
			{
				label: __('Message'),
				fieldname: 'message',
				fieldtype: 'Code',
				options: 'Markdown',
				wrap: true,
				reqd: 1,
				default: this.draft.message,
				onchange: () => this.update_preview(this.dialog.get_value('message')),
			},
			{ fieldtype: 'Section Break', label: __('Preview') },
			{
				fieldname: 'preview',
				fieldtype: 'HTML',
				options:
					'<iframe sandbox style="width: 100%; height: 600px; border: 0"></iframe>',
			},
		]
	}

	async update_preview(message) {
		this.previewed_message = message
		const { message: html } = await this.frm.call('preview_email', { message })
		// A newer edit is already being rendered
		if (this.previewed_message !== message) return
		this.dialog.fields_dict.preview.$wrapper.find('iframe').attr('srcdoc', html)
	}

	async send({ recipients, cc, subject, message }) {
		this.dialog.disable_primary_action()
		try {
			const { message: content } = await this.frm.call('render_email_html', {
				message,
			})
			const { message: sent } = await frappe.call({
				method: 'frappe.core.doctype.communication.email.make',
				args: {
					doctype: this.frm.doctype,
					name: this.frm.docname,
					recipients,
					cc,
					subject,
					content,
					send_email: 1,
				},
			})
			this.dialog.hide()
			this.show_result(sent)
			this.frm.reload_doc()
		} finally {
			this.dialog.enable_primary_action()
		}
	}

	show_result({ emails_not_sent_to }) {
		if (!emails_not_sent_to) {
			frappe.show_alert({ message: __('Email queued'), indicator: 'green' })
			return
		}
		frappe.msgprint(
			__('Email not sent to {0} (unsubscribed / disabled)', [
				frappe.utils.escape_html(emails_not_sent_to),
			]),
		)
	}
}
