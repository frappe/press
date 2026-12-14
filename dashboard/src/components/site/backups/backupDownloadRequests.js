import { createResource } from 'frappe-ui'

// Mirror ARCHIVE_LIFETIME_DAYS and MANIFEST_SUFFIX in site_backup_download_request.py
export const ARCHIVE_LIFETIME_DAYS = 3
const MANIFEST_SUFFIX = '.manifest.jsonl.gz'

// A backup in the shared store has manifests where its files tars would be
export function isManifestBackup(backup) {
	return [backup.public_url, backup.private_url].some((url) =>
		url?.endsWith(MANIFEST_SUFFIX),
	)
}

const resources = new Map()

// One resource per site and view, so the list's actions, the tab and the dialog share it
export function getBackupDownloadRequests(site, { history = false } = {}) {
	const key = `${site}:${history ? 'history' : 'tab'}`
	if (!resources.has(key)) {
		resources.set(
			key,
			createResource({
				url: 'press.api.client.run_doc_method',
				makeParams: () => ({
					dt: 'Site',
					dn: site,
					method: 'get_backup_download_requests',
					args: { history },
				}),
				transform: (data) => data?.message || { requests: [], total: 0 },
				initialData: { requests: [], total: 0 },
				auto: !history,
			}),
		)
	}
	return resources.get(key)
}

export function reloadBackupDownloadRequests(site) {
	for (const history of [false, true]) {
		const resource = resources.get(`${site}:${history ? 'history' : 'tab'}`)
		if (resource && (!history || resource.fetched)) resource.reload()
	}
}
