import { getTeam } from '@/data/team'

// The team's master switch; Press staff turn it on per team in Desk
export function canUseTroubleshoot() {
	return Boolean(getTeam()?.doc?.troubleshoot_enabled)
}
