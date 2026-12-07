import { call } from 'frappe-ui'

export type Option = string | { label: string; value: string }

export interface FormField {
	fieldname: string
	label: string
	type: string
	required: boolean
	user_only: boolean
	default?: string
	options?: Option[]
	depends_on?: string
	options_by_parent?: Record<string, string[]>
}

export interface TicketForm {
	fields: FormField[]
	description_template: string
}

let loading: Promise<TicketForm> | undefined

// Helpdesk's form changes rarely, so the drafts on a page share one copy
export function loadTicketForm(): Promise<TicketForm> {
	loading ??= call('press.api.troubleshoot.get_ticket_form').catch((error) => {
		loading = undefined
		throw error
	})
	return loading
}
