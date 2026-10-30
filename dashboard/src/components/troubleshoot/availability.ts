import { getTeam } from '@/data/team'

// Staff only until the assistant's backend ships for every team
export function canUseTroubleshoot() {
	return Boolean(getTeam()?.doc?.is_desk_user)
}
