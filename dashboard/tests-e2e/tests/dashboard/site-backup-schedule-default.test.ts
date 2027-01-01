import { expect, test } from './coverage.fixture'

const SITE_NAME = 'test-backup-schedule.fc.frappe.dev'

const siteMock = {
	message: {
		name: SITE_NAME,
		status: 'Active',
		current_plan: null,
		group_public: 0,
		can_manage_backup_schedule: 1,
		// The header needs these for the breadcrumbs and the version notice
		server: 'f1-test',
		server_title: 'Test Server',
		group: 'bench-test',
		group_title: 'Test Bench',
		version: 'Version 15',
		eol_versions: [],
	},
}

// Returned by Site.get_backup_schedule for a site on the default schedule
const scheduleMock = {
	custom: false,
	offsite: true,
	can_set_offsite: true,
	can_set_time: true,
	times: [],
}

// Optional capture for docs/PR screenshots
async function capture(page, envVariable) {
	if (!process.env[envVariable]) return
	await page.getByRole('dialog').screenshot({ path: process.env[envVariable] })
}

test('the backup schedule dialog says that default backups run once a day', async ({
	page,
}) => {
	await page.route(
		/\/api\/method\/press\.api\.client\.get\b/,
		async (route) => {
			const url = new URL(route.request().url())
			if (url.searchParams.get('doctype') !== 'Site') {
				return route.continue()
			}
			await route.fulfill({
				status: 200,
				contentType: 'application/json',
				body: JSON.stringify(siteMock),
			})
		},
	)
	await page.route(
		/\/api\/method\/press\.api\.client\.get_list/,
		async (route) => {
			await route.fulfill({
				status: 200,
				contentType: 'application/json',
				body: JSON.stringify({ message: [] }),
			})
		},
	)
	await page.route(
		/\/api\/method\/press\.api\.client\.run_doc_method/,
		async (route) => {
			if (route.request().postDataJSON()?.method !== 'get_backup_schedule') {
				return route.continue()
			}
			await route.fulfill({
				status: 200,
				contentType: 'application/json',
				body: JSON.stringify({ message: scheduleMock }),
			})
		},
	)

	await page.goto(`/dashboard/sites/${SITE_NAME}/backups`)
	await page.getByRole('button', { name: 'Backup Schedule' }).click()

	const dialog = page.getByRole('dialog', { name: 'Backup Schedule' })
	await expect(dialog).toContainText('Backup site at custom time')
	await capture(page, 'PLAYWRIGHT_BACKUP_SCHEDULE_SHOT')

	await expect(dialog).toContainText('Backups run once a day, at an hour we pick')
	await expect(dialog).not.toContainText('every 6 hours')
})
