import { createResource } from 'frappe-ui'

// Mirrors ARCHIVE_LIFETIME_DAYS in backup_download_request.py
export const ARCHIVE_LIFETIME_DAYS = 3

const resources = new Map()

// One resource per site, so the backups list's actions and the strip share it
export function getBackupDownloadRequests(site) {
	if (!resources.has(site)) {
		resources.set(
			site,
			createResource({
				url: 'press.api.client.run_doc_method',
				makeParams: () => ({
					dt: 'Site',
					dn: site,
					method: 'get_backup_download_requests',
				}),
				transform: (data) => data?.message || [],
				initialData: [],
				auto: true,
			}),
		)
	}
	return resources.get(site)
}
