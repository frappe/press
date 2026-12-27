import { date } from '../../utils/format'

export interface Step {
	priority: 'High' | 'Medium' | 'Low'
	title: string
	text: string
	target: string
}

interface Site {
	name: string
	label: string
	version: string | null
	is_unsupported: boolean
	update_available: boolean
	database_users: number
	encryption_key_changed_on: string | null
}

interface Server {
	name: string
	label: string
	has_firewall: 0 | 1 | null
	can_scan: boolean
	scans_malware: 0 | 1
	last_scan: { status: string; modified: string } | null
}

interface People {
	enforce_2fa: boolean
	members: {
		name: string
		full_name: string | null
		role: 'Owner' | 'Admin' | 'Member'
		has_2fa: 0 | 1 | null
	}[]
	invitations: { email: string; expires_on: string }[]
}

interface Access {
	support: {
		name: string
		requested_by: string
		ends_on: string
		scopes: string[]
		resources: string[]
	}[]
	ssh_keys: { user: string; ssh_fingerprint: string; creation: string }[]
	api_users: string[]
	webhooks: { host: string; is_encrypted: boolean }[]
}

interface Event {
	title: string
	site: string | null
	by: string
	date: string
	reason: string | null
}

export interface Overview {
	steps: Step[]
	sites: Site[]
	servers: Server[]
	// Only for the owner and admins of the team
	people?: People
	access?: Access
	activity: Event[]
	is_preview: boolean
}

export interface Tag {
	label: string
	theme: 'gray' | 'orange' | 'red'
}

export interface Row {
	title: string
	subtitle?: string
	note?: string
	to?: string
	tags?: Tag[]
}

// No green tags: a check that passes doesn't prove that something is safe
const plain = (label: string): Tag => ({ label, theme: 'gray' })
const warning = (label: string): Tag => ({ label, theme: 'orange' })
const alert = (label: string): Tag => ({ label, theme: 'red' })

const day = (value: string) => date(value, 'D MMM YYYY')

function plural(number: number, one: string, many: string) {
	return `${number.toLocaleString()} ${number === 1 ? one : many}`
}

export function siteRows(sites: Site[]): Row[] {
	return sites.map((site) => ({
		title: site.label,
		subtitle: [
			site.version,
			site.encryption_key_changed_on &&
				`Encryption key changed on ${day(site.encryption_key_changed_on)}`,
			site.database_users &&
				plural(site.database_users, 'database user', 'database users'),
		]
			.filter(Boolean)
			.join(' · '),
		to: `/sites/${site.name}`,
		tags: [
			...(site.is_unsupported ? [alert('Unsupported version')] : []),
			...(site.update_available ? [warning('Update available')] : []),
		],
	}))
}

export function serverRows(servers: Server[]): Row[] {
	return servers.map((server) => ({
		title: server.label,
		subtitle: scanText(server),
		to: `/servers/${server.name}/security`,
		tags: [
			...(server.last_scan?.status === 'Infected'
				? [alert('Malware found')]
				: []),
			server.has_firewall ? plain('Firewall on') : warning('Firewall off'),
		],
	}))
}

function scanText({ can_scan, scans_malware, last_scan }: Server) {
	if (!can_scan) return 'Malware scan needs a server with 8 GB of RAM'
	if (!scans_malware) return 'Malware scan is off'
	if (!last_scan) return 'Malware scan is on, no scan finished yet'
	return `Last malware scan: ${last_scan.status}, ${day(last_scan.modified)}`
}

export function peopleRows({ members, invitations }: People): Row[] {
	return [
		...members.map((member) => ({
			title: member.full_name || member.name,
			subtitle: member.name,
			tags: [
				plain(member.role),
				member.has_2fa ? plain('2FA on') : warning('2FA off'),
			],
		})),
		...invitations.map(({ email, expires_on }) => ({
			title: email,
			subtitle: `Invitation ends on ${day(expires_on)}`,
			tags: [plain('Invited')],
		})),
	]
}

export function accessRows(access: Access): Row[] {
	return [
		...access.support.map((row) => ({
			title: `Support access for ${row.requested_by}`,
			subtitle: [...row.resources, ...row.scopes].join(' · '),
			note: `Ends ${date(row.ends_on, 'D MMM, HH:mm')}`,
			to: '/access-requests',
		})),
		...access.ssh_keys.map((key) => ({
			title: `SSH key of ${key.user}`,
			subtitle: key.ssh_fingerprint,
			note: `Added ${day(key.creation)}`,
		})),
		...access.api_users.map((user) => ({ title: `API key of ${user}` })),
		...access.webhooks.map(({ host, is_encrypted }) => ({
			title: `Webhook to ${host}`,
			to: '/settings/developer',
			tags: is_encrypted ? [] : [warning('Not encrypted')],
		})),
	]
}

// Scheduled actions run as Administrator, which means nothing to a customer
function actorName(user: string) {
	return user === 'Administrator' ? 'Frappe Cloud' : user
}

export function activityRows(events: Event[]): Row[] {
	return events.map((event) => ({
		title: event.site
			? `${event.title} by ${actorName(event.by)}`
			: `${event.title} ${event.by}`,
		subtitle: [event.site, event.reason].filter(Boolean).join(' · '),
		note: date(event.date, 'D MMM, HH:mm'),
		to: event.site ? `/sites/${event.site}/activity` : '/access-requests',
	}))
}
