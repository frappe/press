import { call as frappeCall } from 'frappe-ui'

// frappe-ui's call skips the dashboard's request function, so it sends no team.
// Without X-Press-Team, the server answers for the user's own team instead of the picked one.
export function call(method: string, args?: Record<string, unknown>) {
	const team =
		localStorage.getItem('current_team') || (window as any).default_team
	return frappeCall(method, args, {
		headers: team ? { 'X-Press-Team': team } : {},
	})
}
