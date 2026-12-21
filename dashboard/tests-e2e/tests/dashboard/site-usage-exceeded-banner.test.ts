import type { Page, Route } from '@playwright/test'
import { expect, test } from './coverage.fixture'

const SITE_NAME = 'test-storage.fc.frappe.dev'

const BANNER =
	'Database or disk usage exceeds the plan limits. Upgrade the plan or reduce usage to avoid suspension.'

// group_public 0 keeps the shared bench upsell banner out of the way
const site = {
	name: SITE_NAME,
	status: 'Active',
	server: 'f1-mumbai.frappe.cloud',
	cluster: 'Mumbai',
	version: 'Version 15',
	eol_versions: [],
	is_monitoring_disabled: 0,
	is_dedicated_server: 0,
	group_public: 0,
	site_usage_exceeded: 1,
	usage_suspension_days_left: 3,
	current_plan: {
		name: 'Standard',
		cpu_time_per_day: 10,
		max_storage_usage: 20480,
		max_database_usage: 10240,
		private_benches: 1,
		price_inr: 750,
		price_usd: 10,
	},
}

async function mockSite(page: Page, overrides: Record<string, unknown> = {}) {
	await page.route(
		/\/api\/method\/press\.api\.client\.get\b/,
		async (route: Route) => {
			const url = new URL(route.request().url())
			if (url.searchParams.get('doctype') !== 'Site') return route.continue()

			await route.fulfill({
				status: 200,
				contentType: 'application/json',
				body: JSON.stringify({ message: { ...site, ...overrides } }),
			})
		},
	)
}

test('tells the user in how many days the site will be suspended', async ({
	page,
}) => {
	await mockSite(page)

	await page.goto(`/dashboard/sites/${SITE_NAME}/overview`)

	await expect(
		page.getByText(`${BANNER} The site will be suspended in 3 days.`),
	).toBeVisible({ timeout: 10000 })
})

test('tells the user the site will be suspended within one day on the last day', async ({
	page,
}) => {
	await mockSite(page, { usage_suspension_days_left: 0 })

	await page.goto(`/dashboard/sites/${SITE_NAME}/overview`)

	await expect(
		page.getByText(`${BANNER} The site will be suspended within one day.`),
	).toBeVisible({ timeout: 10000 })
})

test('shows no suspension date while storage limits are not enforced', async ({
	page,
}) => {
	await mockSite(page, { usage_suspension_days_left: null })

	await page.goto(`/dashboard/sites/${SITE_NAME}/overview`)

	await expect(page.getByText(BANNER)).toBeVisible({ timeout: 10000 })
	await expect(page.getByText('The site will be suspended')).not.toBeVisible()
})
