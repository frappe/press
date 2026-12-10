// Troubleshoot reads public GitHub code from the user's browser, without a login.
// GitHub then counts the calls against the user, not Press, and private repositories stay out of reach.

export interface BrowserFetch {
	url: string
	kind: 'tree' | 'file'
}

interface FetchResult {
	url: string
	status: number
	body: unknown
	reset?: number
}

// The server names the URLs; the browser fetches nothing outside these
const HOSTS = ['https://api.github.com/', 'https://raw.githubusercontent.com/']

export function fetchAll(fetches: BrowserFetch[]): Promise<FetchResult[]> {
	return Promise.all(fetches.map(fetchOne))
}

async function fetchOne({ url, kind }: BrowserFetch): Promise<FetchResult> {
	if (!HOSTS.some((host) => url.startsWith(host))) {
		return { url, status: 0, body: 'The browser fetches only from GitHub' }
	}
	try {
		// No cookies, so GitHub sees no login and answers only for public code
		const response = await fetch(url, {
			credentials: 'omit',
			referrerPolicy: 'no-referrer',
		})
		return { url, ...(await read(response, kind)) }
	} catch (error: any) {
		return { url, status: 0, body: String(error?.message || error) }
	}
}

async function read(response: Response, kind: BrowserFetch['kind']) {
	if (!response.ok) {
		const reset = Number(response.headers.get('x-ratelimit-reset')) || undefined
		return { status: response.status, body: await response.text(), reset }
	}
	if (kind === 'file') return { status: 200, body: await response.text() }
	// GitHub's tree is about 300 bytes a file; the server needs only these three fields
	const tree = await response.json()
	const rows = tree.tree.map((entry: any) => [
		entry.path,
		entry.type,
		entry.size ?? 0,
	])
	return { status: 200, body: { truncated: Boolean(tree.truncated), rows } }
}
