// Turns a tool call into a plain label and the values that matter, for the "Checked N sources" list.
type Args = Record<string, any>

export interface StepView {
	label: string
	subject: string
	call: string
}

const LABELS: Record<string, (args: Args) => [string, string?]> = {
	list_doctypes: () => ['List record types'],
	list_documents: (a) => [`List ${plural(a.doctype)}`, filtersText(a.filters)],
	get_document: (a) => [`Read ${a.doctype}`, a.name],
	read_bench_code: (a) => [
		'Read bench code',
		[a.tool, ...(a.args ?? [])].join(' '),
	],
	run_read_only_query: (a) => ['Query database', a.query],
	read_github_code: (a) => [
		'Read GitHub code',
		[a.repository, a.path].filter(Boolean).join('/'),
	],
	search_github_code: (a) => [
		'Search GitHub code',
		`${a.repository}: ${a.query}`,
	],
	get_support_ticket_form: () => ['Read the ticket form'],
	draft_support_ticket: (a) => ['Draft a support ticket', a.subject],
	analytics_get: (a) => ['Site analytics', a.name],
	bench_get_processes: (a) => ['Bench processes', a.name],
}

const ACRONYMS: Record<string, string> = {
	cpu: 'CPU',
	sql: 'SQL',
	mariadb: 'MariaDB',
	nginx: 'NGINX',
}

export function stepView(name: string, detail?: string): StepView {
	const args = parse(detail)
	const call = `${name}(${args ? callArguments(args) : (detail ?? '')})`
	const [label, subject] = args
		? (LABELS[name]?.(args) ?? [humanise(name), mainValue(args)])
		: [humanise(name), detail]
	return { label, subject: subject ?? '', call }
}

function parse(detail?: string): Args | null {
	try {
		const args = JSON.parse(detail || '{}')
		return args && typeof args === 'object' && !Array.isArray(args)
			? args
			: null
	} catch {
		return null
	}
}

function callArguments(args: Args): string {
	return Object.entries(args)
		.map(([name, value]) => `${name}=${JSON.stringify(value)}`)
		.join(', ')
}

// Dashboard methods are named <module>_<method>, like analytics_get_cpu_usage
function humanise(name: string): string {
	let words = name.split('_')
	if (words.length > 2 && ['get', 'read', 'list'].includes(words[1])) {
		words = words.slice(1)
	}
	if (words[0] === 'get' && words.length > 1) words = words.slice(1)
	const text = words.map((word) => ACRONYMS[word] ?? word).join(' ')
	return text.charAt(0).toUpperCase() + text.slice(1)
}

function mainValue(args: Args): string | undefined {
	const value = args.name ?? args.site ?? args.server ?? args.bench
	return typeof value === 'string' ? value : undefined
}

function plural(doctype?: string): string {
	if (!doctype) return 'records'
	// Site Activity → Site Activities, but Key → Keys
	const vowelY = ['ay', 'ey', 'oy', 'uy'].some((end) => doctype.endsWith(end))
	if (doctype.endsWith('y') && !vowelY) return `${doctype.slice(0, -1)}ies`
	return doctype.endsWith('s') ? doctype : `${doctype}s`
}

function filtersText(filters: unknown): string | undefined {
	if (!filters) return undefined
	if (Array.isArray(filters) || typeof filters !== 'object') {
		return JSON.stringify(filters)
	}
	return Object.entries(filters as Args)
		.map(([field, value]) =>
			Array.isArray(value)
				? `${field} ${value[0]} ${JSON.stringify(value[1])}`
				: `${field} = ${value}`,
		)
		.join(', ')
}
