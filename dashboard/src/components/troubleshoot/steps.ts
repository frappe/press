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
	read_bench_code: (args) => benchCodeLabel(String(args.tool), args.args),
	get_bench_storage_breakdown: (args) =>
		args.fresh
			? "Scanning the bench's disk space"
			: "Checking the bench's disk space",
	list_doctypes: 'Listing what it can look up',
	list_documents: (args) =>
		args.doctype ? `Looking up ${args.doctype} records` : undefined,
	get_document: (args) =>
		args.doctype ? `Reading the ${args.doctype} record` : undefined,
	run_read_only_query: (args) => {
		const table = String(args.query ?? '').match(/`tab([^`]+)`/)?.[1]
		return table
			? `Querying the ${table} table`
			: "Querying the site's database"
	},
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
	analytics_get_cpu_usage: (args) => withName('Checking CPU usage', args.name),
	analytics_get_memory_usage: (args) =>
		withName('Checking memory usage', args.name),
	analytics_get_average_request_duration_by_path: (args) =>
		withName('Finding the slowest requests', args.name, 'on'),
	analytics_get_background_job_duration_by_method: (args) =>
		withName('Finding the slowest background jobs', args.name, 'on'),
	analytics_get_slow_logs_by_query: (args) =>
		withName('Checking slow queries', args.name, 'on'),
	analytics_get_request_count_by_ip: (args) =>
		withName('Counting requests by IP address', args.name, 'on'),
	analytics_get_background_job_count_by_method: (args) =>
		withName('Counting background jobs', args.name, 'on'),
	analytics_get_background_job_usage: (args) =>
		withName('Checking background job usage', args.name, 'on'),
	analytics_daily_usage: 'Checking daily usage',
	analytics_slow_queries: 'Checking slow queries',
	analytics_deadlocks: 'Checking for deadlocks',
	analytics_mariadb_processlist: (args) =>
		withName('Checking the running database queries', args.site, 'on'),
	bench_get_processes: "Checking the bench's processes",
	site_current_plan: (args) =>
		withName('Checking the plan and usage', args.name),
	list_site_plans: (args) => withName('Comparing plans', args.site, 'for'),
	list_server_plans: (args) =>
		args.server
			? withName('Comparing plans', args.server, 'for')
			: args.cluster
				? `Comparing server plans in ${args.cluster}`
				: 'Comparing server plans',
	log_histogram_request_logs: "Counting the site's requests over time",
	nginx_logs_get: "Checking the site's request logs",
	server_analytics: (args) =>
		args.name
			? `Checking ${metricOf(args.query)} on ${args.name}`
			: "Checking the server's metrics",
	// A shared server goes unnamed: it isn't the user's, and its name says nothing to them
	shared_server_analytics: (args) =>
		`Checking the shared ${args.server === 'database' ? 'database server' : 'server'}'s ${metricOf(args.query)}`,
	server_get_request_by_site: (args) =>
		rankedSites(
			args.name,
			args.query,
			REQUEST_RANKS,
			'Comparing requests across the server',
		),
	server_get_slow_logs_by_site: (args) =>
		rankedSites(
			args.name,
			args.query,
			SLOW_QUERY_RANKS,
			'Comparing slow queries across the server',
		),
	log_browser_list_logs: (args) =>
		args.log_type === 'bench'
			? "Listing the bench's logs"
			: withName('Listing the logs', args.doc_name),
	log_browser_read_log: (args) => {
		if (!args.log_name) return undefined
		return args.search
			? `Searching ${args.log_name} for ${quoted(args.search)}`
			: `Reading ${args.log_name}`
	},
	read_github_code: (args) =>
		args.path ? `Reading ${args.path} on GitHub` : 'Reading code on GitHub',
	find_github_files: (args) =>
		args.text
			? `Finding ${quoted(args.text)} files on GitHub`
			: 'Searching code on GitHub',
	search_troubleshoot_kb: (args) =>
		withQuery('Searching the support knowledge base', args.query),
	read_troubleshoot_kb: (args) =>
		args.product
			? `Reading the ${args.product} knowledge base page`
			: undefined,
	search_frappe_docs: (args) =>
		withQuery('Searching the Frappe docs', args.query),
	read_frappe_docs: (args) =>
		args.route ? `Reading ${args.route} in the docs` : 'Reading the docs',
	search_frappe_forum: (args) =>
		withQuery('Searching the Frappe forum', args.query),
	read_frappe_forum_topic: (args) =>
		args.topic_id
			? `Reading forum topic ${args.topic_id}`
			: 'Reading a forum topic',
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

// What each read-only command does to its path; ls with no app path lists the apps
const BENCH_CODE_VERBS: Record<string, string> = {
	cat: 'Reading',
	head: 'Reading the start of',
	tail: 'Reading the end of',
	wc: 'Counting lines in',
	stat: 'Checking',
	ls: 'Listing',
}

function benchCodeLabel(tool: string, args: unknown): string {
	const words = Array.isArray(args) ? args.map(String) : []
	if (tool === 'grep') {
		const pattern = words[words.indexOf('-e') + 1]
		const where = benchPath(words.slice(words.indexOf('-e') + 2))
		const text =
			words.includes('-e') && pattern ? ` for ${quoted(pattern)}` : ''
		return `Searching ${where || "the bench's code"}${text}`
	}
	if (tool === 'find') {
		const index = words.findIndex((word) => /^-i?(name|path)$/.test(word))
		const name = index >= 0 ? words[index + 1] : ''
		return name ? `Finding ${quoted(name)} files` : "Searching the bench's code"
	}
	const path = benchPath(words)
	if (path) return `${BENCH_CODE_VERBS[tool] || 'Reading'} ${path}`
	return tool === 'ls' ? "Listing the bench's apps" : "Reading the bench's code"
}

// The last argument that isn't a flag or a flag's number, relative to the apps folder
function benchPath(words: string[]): string {
	const last = words.filter((word) => !/^-|^\d+$/.test(word)).at(-1)
	const path = String(last ?? '')
		.replace(/^\.\/+/, '')
		.replace(/\/+$/, '')
	return path === '.' ? '' : path
}

// Prometheus query names, as the user would say them
const METRICS: Record<string, string> = {
	cpu: 'CPU usage',
	network: 'network traffic',
	iops: 'disk reads and writes',
	space: 'disk space',
	loadavg: 'load',
	memory: 'memory usage',
	oom_kills: 'out-of-memory kills',
	database_uptime: 'database uptime',
	database_commands_count: 'database commands',
	database_connections: 'database connections',
	database_connections_refused: 'refused database connections',
	innodb_bp_size: 'buffer pool size',
	innodb_bp_size_of_total_ram: 'buffer pool share of memory',
	innodb_bp_miss_percent: 'buffer pool misses',
	innodb_avg_row_lock_time: 'row lock waits',
}

function metricOf(query: unknown): string {
	return METRICS[String(query)] || 'metrics'
}

const REQUEST_RANKS: Record<string, string> = {
	count: 'requests',
	duration: 'request time',
	average_duration: 'time per request',
}
const SLOW_QUERY_RANKS: Record<string, string> = {
	count: 'slow queries',
	duration: 'slow query time',
	average_duration: 'time per slow query',
}

function rankedSites(
	server: unknown,
	query: unknown,
	ranks: Record<string, string>,
	fallback: string,
): string {
	const rank = ranks[String(query)]
	if (!server || !rank) return fallback
	return `Comparing the sites on ${server} by ${rank}`
}

function withName(phrase: string, name: unknown, word = 'of'): string {
	return name ? `${phrase} ${word} ${name}` : phrase
}

function withQuery(phrase: string, query: unknown): string {
	return query ? `${phrase} for ${quoted(query)}` : phrase
}

// Long search text is cut, so a label stays on one line
function quoted(text: unknown): string {
	const value = String(text).trim()
	return `"${value.length > 40 ? `${value.slice(0, 39)}…` : value}"`
}

function parseArguments(detail?: string): Arguments {
	try {
		const args = JSON.parse(detail || '{}')
		return args && typeof args === 'object' && !Array.isArray(args) ? args : {}
	} catch {
		return {}
	}
}
