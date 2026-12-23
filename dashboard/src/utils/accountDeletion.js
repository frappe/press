import { plural } from './format'

const RESOURCES = [
	['sites', 'site', 'sites'],
	['benches', 'bench', 'benches'],
	['members', 'member', 'members'],
]

/** The totals come from press.api.account.account_deletion_requirements. */
export function describeDeletion(totals, deletionDate) {
	const restore = 'you can log in and restore your account.'
	const deleted = `This will delete ${listDeleted(totals)}.`
	if (!totals?.sites) return `${deleted} Until ${deletionDate}, ${restore}`

	// Free and trial sites keep running until the archive
	const sites = `Your paid sites are suspended now, and all your sites are archived on ${deletionDate}.`
	return `${deleted} ${sites} Until then, ${restore}`
}

function listDeleted(totals) {
	if (!totals) return 'your account and the teams that you own'
	if (!totals.teams) return 'your account'

	const oneTeam = totals.teams === 1
	const teams = oneTeam ? 'your team' : `the ${totals.teams} teams you own`
	const resources = listResources(totals)
	const contents = resources
		? `, with ${oneTeam ? 'its' : 'their'} ${resources}`
		: ''
	return `your account and ${teams}${contents}`
}

function listResources(totals) {
	const parts = RESOURCES.filter(([key]) => totals[key]).map(
		([key, one, many]) => `${totals[key]} ${plural(totals[key], one, many)}`,
	)
	const last = parts.pop()
	return parts.length ? `${parts.join(', ')} and ${last}` : last
}
