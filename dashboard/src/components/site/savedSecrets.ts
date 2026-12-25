import { createResource } from 'frappe-ui'
import { reactive } from 'vue'

const POLL_INTERVAL_MS = 1000
const MAX_POLLS = 120
const FAILED =
	"We couldn't read the list from your site. Please try again in a few minutes."

export interface SecretGroup {
	doctype: string
	field: string
	steps: string
	count: number
	/** The link is null if the document no longer exists */
	documents: { name: string; link: string | null }[]
}

export interface LastChange {
	job: string
	status: 'Running' | 'Success' | 'Failure'
	changed_on: string
}

export interface SavedSecrets {
	groups: SecretGroup[]
	last_change: LastChange | null
}

/** A background job reads the names, because a big site can take longer than a request. */
export function useSavedSecrets(site: string) {
	const siteMethod = createResource({
		url: 'press.api.client.run_doc_method',
		transform: (response: { message: any }) => response.message,
	})
	const run = (method: string) =>
		siteMethod.submit({ dt: 'Site', dn: site, method })

	const state = reactive({
		data: null as SavedSecrets | null,
		/** Known before the list is ready, and also if reading it fails */
		lastChange: null as LastChange | null,
		loading: false,
		error: null as any,
		loaded: Promise.resolve(),
		reload: () => {
			state.loaded = load()
		},
	})

	async function load() {
		state.loading = true
		state.error = null
		try {
			await run('read_saved_secrets')
			state.data = await waitForResult()
		} catch (error) {
			state.error = error
		}
		state.loading = false
	}

	async function waitForResult(): Promise<SavedSecrets> {
		for (let poll = 0; poll < MAX_POLLS; poll++) {
			const result = await run('get_saved_secrets')
			state.lastChange = result.last_change
			if (result.status === 'Success') return result
			if (result.status !== 'Pending') break
			await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS))
		}
		throw FAILED
	}

	state.reload()
	return state
}
