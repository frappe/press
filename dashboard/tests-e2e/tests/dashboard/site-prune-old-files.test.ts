import { expect, test } from './coverage.fixture'

const SITE_NAME = 'test-prune-files.fc.frappe.dev'
const MiB = 1024 * 1024

const siteMock = {
	message: {
		name: SITE_NAME,
		status: 'Active',
		// current_plan null prevents the upsell banner from appearing
		current_plan: null,
		group_public: 0,
		setup_wizard_complete: 1,
		server: 'f1-test',
		server_title: 'Test Server',
		group: 'bench-test',
		group_title: 'Test Bench',
		actions: [
			{
				action: 'Prune old files',
				description:
					'Delete old public files, private files and onsite backups to free up disk space',
				button_label: 'Prune',
				doc_method: 'prune_files',
				group: 'Dangerous Actions',
			},
		],
	},
}

function prunableFilesMock(runningJob: string | null = null) {
	return {
		message: {
			file_types: [
				{ file_type: 'Public Files', size: 1843 * MiB },
				{ file_type: 'Private Files', size: 612 * MiB },
				{ file_type: 'Backups', size: 4310 * MiB },
			],
			total_size: 6765 * MiB,
			measured_on: '2026-12-17 13:21:00',
			running_job: runningJob,
		},
	}
}

async function openPruneFilesDialog(
	page: Parameters<typeof test>[1]['page'],
	runningJob: string | null = null,
) {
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
			const body = route.request().postDataJSON()
			const message =
				body.method === 'get_prunable_files'
					? prunableFilesMock(runningJob)
					: { message: 'job-prune-files' }
			await route.fulfill({
				status: 200,
				contentType: 'application/json',
				body: JSON.stringify(message),
			})
		},
	)

	await page.goto(`/dashboard/sites/${SITE_NAME}/actions`)
	await page.getByRole('button', { name: 'Prune' }).click()

	const dialog = page.getByRole('dialog', { name: 'Prune Old Files' })
	await expect(
		dialog.getByRole('checkbox', { name: /^Onsite backups/ }),
	).toBeVisible()
	return dialog
}

test('prune old files dialog shows each kind of file with its size and ticks only backups', async ({
	page,
}) => {
	const dialog = await openPruneFilesDialog(page)

	await expect(dialog.getByText('1.8 GB')).toBeVisible()
	await expect(dialog.getByText('612 MB')).toBeVisible()
	await expect(dialog.getByText('4.21 GB')).toBeVisible()

	await expect(
		dialog.getByRole('checkbox', { name: /^Public files/ }),
	).not.toBeChecked()
	await expect(
		dialog.getByRole('checkbox', { name: /^Private files/ }),
	).not.toBeChecked()
	await expect(
		dialog.getByRole('checkbox', { name: /^Onsite backups/ }),
	).toBeChecked()

	// Optional capture for docs/PR screenshots
	if (process.env.PLAYWRIGHT_DIALOG_SHOT) {
		await dialog.screenshot({ path: process.env.PLAYWRIGHT_DIALOG_SHOT })
	}
})

test('prune old files sends the selected kinds and the cutoff to prune_files', async ({
	page,
}) => {
	const dialog = await openPruneFilesDialog(page)

	await dialog.getByRole('checkbox', { name: /^Public files/ }).click()
	const pruneRequest = page.waitForRequest(
		(request) =>
			/\/api\/method\/press\.api\.client\.run_doc_method/.test(request.url()) &&
			request.postDataJSON()?.method === 'prune_files',
	)
	await dialog.getByRole('button', { name: 'Prune Files' }).click()

	const body = (await pruneRequest).postDataJSON()
	expect(body.args.file_types.sort()).toEqual(['Backups', 'Public Files'])
	expect(body.args.older_than_days).toBe(90)
})

test('prune old files cannot start while another prune runs on the site', async ({
	page,
}) => {
	const dialog = await openPruneFilesDialog(page, 'job-running')

	await expect(
		dialog.getByText('Files are already being pruned on this site.'),
	).toBeVisible()
	await expect(
		dialog.getByRole('button', { name: 'Prune Files' }),
	).toBeDisabled()
})
