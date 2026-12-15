import { reactive } from 'vue'
import dayjs, { dayjsLocal } from '@/utils/dayjs'
import { call } from './call'

interface ConsentState {
	notice: string
	version: number
	updated: string | null
	agreed: boolean
	// What the notice added since the user last agreed, newest first
	releases: string[]
	loaded: boolean
	error: string
}

// Whether the user agreed, in the current team, to the notice about how Troubleshoot uses data
export const consent = reactive<ConsentState>({
	notice: '',
	version: 0,
	updated: null,
	agreed: false,
	releases: [],
	loaded: false,
	error: '',
})

export async function loadConsent() {
	try {
		Object.assign(consent, await call('press.api.troubleshoot.get_consent'))
		consent.error = ''
	} catch (error: any) {
		consent.error = error?.messages?.join('\n') || error?.message
	} finally {
		consent.loaded = true
	}
}

export async function agreeToConsent() {
	Object.assign(
		consent,
		await call('press.api.troubleshoot.agree_to_consent', {
			version: consent.version,
		}),
	)
}

// The server refuses a question when the notice changed after the page loaded
export function isConsentError(message?: string) {
	return Boolean(message?.includes('Agree to how Troubleshoot uses your data'))
}

// When the notice last changed: how long ago for 3 days, then the date and time
export function noticeUpdated(updated: string | null, now = dayjs()) {
	if (!updated) return ''
	const at = dayjsLocal(updated)
	const minutes = now.diff(at, 'minute')
	if (minutes < 1) return 'Last updated just now'
	if (minutes < 60) return `Last updated ${plural(minutes, 'minute')} ago`
	if (minutes < 24 * 60)
		return `Last updated ${plural(now.diff(at, 'hour'), 'hour')} ago`
	const days = now.diff(at, 'day')
	if (days <= 3) return `Last updated ${plural(days, 'day')} ago`
	return `Last updated ${at.format('D MMM YYYY, h:mm A')}`
}

function plural(count: number, unit: string) {
	return `${count} ${unit}${count === 1 ? '' : 's'}`
}
