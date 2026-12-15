import { createResource } from 'frappe-ui'
import type { Grant, Resource } from './conversation'

// What each kind of access lets Troubleshoot read, in the words both access dialogs use
export const COVERS = {
	database:
		"Read-only SQL queries on the site's database. Each query is listed in the site's SQL Playground Log.",
	siteBench:
		"The site's log files and running database queries, and its bench's app code, disk usage, logs and processes.",
	groupBench:
		'For each bench in the group and the sites on it: app code, disk usage, log files, processes and running database queries.',
}

export type GrantableType = Grant['resource_type']

interface ResourceGroup {
	doctype: Resource['doctype']
	items: { name: string; title: string }[]
}

// The same list, and cache, as the resource picker
export const resources = createResource({
	url: 'press.api.troubleshoot.get_resources',
	cache: 'troubleshoot-resources',
})

export function loadResources() {
	if (!resources.data && !resources.loading) resources.fetch()
}

// The sites and bench groups a chat can be given access to
export function grantable(): Resource[] {
	return ((resources.data ?? []) as ResourceGroup[])
		.filter((group) => group.doctype !== 'Server')
		.flatMap((group) =>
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
	return type === 'Site' ? 'Site' : 'Bench'
}

export function benchCovers(type: GrantableType) {
	return type === 'Site' ? COVERS.siteBench : COVERS.groupBench
}
