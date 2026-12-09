import { call } from 'frappe-ui'
import { reactive } from 'vue'

interface ConsentState {
	notice: string
	version: number
	agreed: boolean
	loaded: boolean
	error: string
}

// Whether the user agreed, in the current team, to the notice about how Troubleshoot uses data
export const consent = reactive<ConsentState>({
	notice: '',
	version: 0,
	agreed: false,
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
