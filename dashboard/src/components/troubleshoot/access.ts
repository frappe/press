import { createResource } from 'frappe-ui'
import type { Grant, Resource } from './conversation'

export type GrantableType = Grant['resource_type']

// What each kind of access lets Troubleshoot read, in the words both access dialogs use
export const COVERS: Record<
	'database' | 'bench',
	Record<GrantableType, string>
> = {
	database: {
		Site: "Read-only SQL queries on the site's database. Each query is listed in the site's SQL Playground Log.",
		'Release Group':
			"Read-only SQL queries on the database of each site in the bench group. Each query is listed in that site's SQL Playground Log.",
		Server:
			"Read-only SQL queries on the database of each site on the server. Each query is listed in that site's SQL Playground Log.",
	},
	bench: {
		Site: "The site's log files and running database queries, and its bench's app code, disk usage, logs and processes.",
		'Release Group':
			'For each bench in the group and the sites on it: app code, disk usage, log files, processes and running database queries.',
		Server:
			'For each bench on the server and the sites on it: app code, disk usage, log files, processes and running database queries.',
	},
}

// The request dialog's sentence for each access, followed by the resource's name
export const VERBS: Record<
	'database' | 'bench',
	Record<GrantableType, string>
> = {
	database: {
		Site: 'Query the database of',
		'Release Group': 'Query the databases of the sites in the bench group',
		Server: 'Query the databases of the sites on the server',
	},
	bench: {
		Site: 'Read the logs and bench of',
		'Release Group': 'Read the benches in the bench group',
		Server: 'Read the benches on the server',
	},
}

export const KINDS: { type: GrantableType; label: string }[] = [
	{ type: 'Site', label: 'Site' },
	{ type: 'Release Group', label: 'Bench' },
	{ type: 'Server', label: 'Server' },
]

interface ResourceGroup {
	doctype: Resource['doctype']
	// A site also says its bench group and server
	items: { name: string; title: string; group?: string; server?: string }[]
}

// The same list, and cache, as the resource picker
export const resources = createResource({
	url: 'press.api.troubleshoot.get_resources',
	cache: 'troubleshoot-resources',
})

export function loadResources() {
	if (!resources.data && !resources.loading) resources.fetch()
}

// The sites, bench groups and servers a chat can be given access to
export function grantable(): Resource[] {
	return ((resources.data ?? []) as ResourceGroup[]).flatMap((group) =>
		group.items.map((item) => ({ doctype: group.doctype, ...item })),
	)
}

// A bench group's name is a random ID; the dashboard shows its title
export function titleOf(type: GrantableType, name: string) {
	const found = grantable().find(
		(item) => item.doctype === type && item.name === name,
	)
	return found?.title || name
}

export function kindOf(type: GrantableType) {
	return KINDS.find((kind) => kind.type === type)?.label ?? type
}

// The team's sites that a bench group's or server's access covers; a site covers only itself
export function sitesIn(type: GrantableType, name: string): string[] {
	if (type === 'Site') return []
	const field = type === 'Server' ? 'server' : 'group'
	const sites = ((resources.data ?? []) as ResourceGroup[]).find(
		(group) => group.doctype === 'Site',
	)
	return (sites?.items ?? [])
		.filter((site) => site[field] === name)
		.map((site) => site.name)
		.sort()
}
