// Shows a tool call as code: list_documents(doctype="Site", …)
export interface StepView {
	label: string
	args: string
}

export function stepView(name: string, detail?: string): StepView {
	return { label: name, args: `(${callArguments(detail)})` }
}

// The model sends a tool's arguments as JSON; show them as name="value" pairs
function callArguments(detail?: string): string {
	if (!detail) return ''
	try {
		const args = JSON.parse(detail)
		if (!args || typeof args !== 'object' || Array.isArray(args)) return detail
		return Object.entries(args)
			.map(([name, value]) => `${name}=${JSON.stringify(value)}`)
			.join(', ')
	} catch {
		return detail
	}
}

type Arguments = Record<string, unknown>
type Phrase = string | ((args: Arguments) => string | undefined)

// What the live list says each tool is doing; a function names the thing it reads when it can
const PROGRESS_LABELS: Record<string, Phrase> = {
	read_bench_code: (args) =>
		['grep', 'find'].includes(String(args.tool))
			? "Searching the bench's code"
			: readingPath(String(args.tool), args.args),
	get_bench_storage_breakdown: "Checking the bench's disk space",
	list_doctypes: 'Listing what it can look up',
	list_documents: (args) =>
		args.doctype ? `Looking up ${args.doctype} records` : undefined,
	get_document: (args) =>
		args.doctype ? `Reading the ${args.doctype} record` : undefined,
	run_read_only_query: "Querying the site's database",
	get_support_ticket_form: 'Reading the support ticket form',
	draft_support_ticket: 'Drafting a support ticket',
	draft_ticket_reply: (args) =>
		args.ticket
			? `Drafting a reply to ticket ${args.ticket}`
			: 'Drafting a reply to your ticket',
	list_my_support_tickets: 'Listing your past support tickets',
	read_my_support_ticket: (args) =>
		args.ticket
			? `Reading support ticket ${args.ticket}`
			: 'Reading a support ticket',
	analytics_get: "Checking the site's analytics",
	analytics_get_cpu_usage: 'Checking CPU usage',
	analytics_get_memory_usage: 'Checking memory usage',
	analytics_get_average_request_duration_by_path:
		'Finding the slowest requests',
	analytics_get_background_job_duration_by_method:
		'Finding the slowest background jobs',
	analytics_get_slow_logs_by_query: 'Checking slow queries',
	analytics_get_request_count_by_ip: 'Counting requests by IP address',
	analytics_get_background_job_count_by_method: 'Counting background jobs',
	analytics_get_background_job_usage: 'Checking background job usage',
	analytics_daily_usage: 'Checking daily usage',
	analytics_slow_queries: 'Checking slow queries',
	analytics_deadlocks: 'Checking for deadlocks',
	analytics_mariadb_processlist: 'Checking the running database queries',
	bench_get_processes: "Checking the bench's processes",
	site_current_plan: "Checking the site's plan and usage",
	list_site_plans: 'Comparing site plans',
	list_server_plans: 'Comparing server plans',
	log_histogram_request_logs: "Counting the site's requests over time",
	nginx_logs_get: "Checking the site's request logs",
	server_analytics: "Checking the server's metrics",
	shared_server_analytics: "Checking the shared server's metrics",
	server_get_request_by_site: 'Comparing requests across the server',
	server_get_slow_logs_by_site: 'Comparing slow queries across the server',
	log_browser_list_logs: 'Listing the logs',
	log_browser_read_log: (args) =>
		args.log_name ? `Reading ${args.log_name}` : undefined,
	read_github_code: (args) =>
		args.path ? `Reading ${args.path} on GitHub` : 'Reading code on GitHub',
	find_github_files: 'Searching code on GitHub',
	search_troubleshoot_kb: 'Searching the support knowledge base',
	read_troubleshoot_kb: (args) =>
		args.product
			? `Reading the ${args.product} knowledge base page`
			: undefined,
	search_frappe_docs: 'Searching the Frappe docs',
	read_frappe_docs: (args) =>
		args.route ? `Reading ${args.route} in the docs` : 'Reading the docs',
	search_frappe_forum: 'Searching the Frappe forum',
	read_frappe_forum_topic: 'Reading a forum topic',
}

// A short phrase for a tool call in the live list, without its raw arguments
export function progressLabel(name: string, detail?: string): string {
	const phrase = PROGRESS_LABELS[name]
	if (typeof phrase === 'string') return phrase
	return phrase?.(parseArguments(detail)) || readableName(name)
}

// bench_get_processes → "Get processes": the first word names the doctype or module
function readableName(name: string): string {
	const words = name.split('_')
	const text = (words.length > 2 ? words.slice(1) : words).join(' ')
	return text.charAt(0).toUpperCase() + text.slice(1)
}

// Paths are relative to the bench's apps folder, so "." is that folder
function readingPath(tool: string, args: unknown): string {
	const last = Array.isArray(args)
		? args.filter((arg) => !String(arg).startsWith('-')).at(-1)
		: undefined
	const path = String(last ?? '')
		.replace(/^\.\/+/, '')
		.replace(/\/+$/, '')
	const verb = tool === 'ls' ? 'Listing' : 'Reading'
	if (path && path !== '.') return `${verb} ${path}`
	return tool === 'ls' ? "Listing the bench's apps" : "Reading the bench's code"
}

function parseArguments(detail?: string): Arguments {
	try {
		const args = JSON.parse(detail || '{}')
		return args && typeof args === 'object' && !Array.isArray(args) ? args : {}
	} catch {
		return {}
	}
}
