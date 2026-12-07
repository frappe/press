import { getTeam } from '@/data/team'

// Team.can_use_troubleshoot: the team's switch is on and it pays for a site or server
export function canUseTroubleshoot() {
	return Boolean(getTeam()?.doc?.can_use_troubleshoot)
}
