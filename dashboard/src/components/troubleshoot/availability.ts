import { getTeam } from '@/data/team'

// Team.can_use_troubleshoot: the team's switch is on and the user's role allows it
export function canUseTroubleshoot() {
	return Boolean(getTeam()?.doc?.can_use_troubleshoot)
}
