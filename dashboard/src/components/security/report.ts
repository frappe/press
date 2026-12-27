export type Result =
	| 'Affected'
	| 'Likely affected'
	| 'Possibly affected'
	| 'Nothing specific found'

export interface TeamReport {
	sites: { site: string; label: string; archived: boolean; result: Result }[]
	incident_page: string
	is_preview: boolean
}

export interface SiteReport {
	site: string
	result: Result
	breaches: { explanation: string; seen_at: string | null }[]
	last_seen: string | null
	timezone: string
	actions: string[]
	steps: { text: string; done: boolean }[]
	incident_page: string
	is_preview: boolean
}

// No green: the attacker also scanned databases of sites without a record
export const RESULT_THEMES: Record<Result, 'red' | 'orange' | 'gray'> = {
	Affected: 'red',
	'Likely affected': 'orange',
	'Possibly affected': 'orange',
	'Nothing specific found': 'gray',
}

export const RESULT_TEXTS: Record<Result, string> = {
	Affected: 'Our records show that the attacker reached this site.',
	'Likely affected':
		'Our logs suggest that the attacker reached this site. We cannot confirm every item below.',
	'Possibly affected':
		'The attacker may have reached this site. We have no direct proof for this site itself.',
	'Nothing specific found':
		'We found no activity aimed at this site in particular. The attacker also scanned site databases across our regions, so this does not mean that your site was not affected. Please follow the steps below.',
}
