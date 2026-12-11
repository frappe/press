import { call } from './call'

export type Option = string | { label: string; value: string }

// Helpdesk's field conditions, parsed by Press; never Helpdesk's own JavaScript
export interface Condition {
	all: { field: string; is?: string; is_not?: string; in?: string[] }[]
	never?: boolean
}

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
	shown_if?: Condition | null
	// Troubleshoot always sends the field's default, so the draft doesn't show it
	fixed?: boolean
	required_if?: Condition | null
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

// Whether a condition holds for the form's values, as Press decides it when the ticket is filed
export function holds(
	condition: Condition | null | undefined,
	values: Record<string, unknown>,
) {
	if (!condition) return true
	if (condition.never) return false
	return condition.all.every((term) => {
		const value = String(values[term.field] ?? '')
		if (term.is !== undefined) return value === term.is
		if (term.is_not !== undefined) return value !== term.is_not
		return (term.in ?? []).includes(value)
	})
}
