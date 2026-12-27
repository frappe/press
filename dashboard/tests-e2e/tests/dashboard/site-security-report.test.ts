import type { Page } from '@playwright/test'
import { expect, test } from './coverage.fixture'

const SITE_NAME = 'test-security-report.fc.frappe.dev'

const report = {
	site: SITE_NAME,
	result: 'Nothing specific found',
	breaches: [],
	last_seen: null,
	timezone: 'IST',
	actions: [],
	steps: [
		{ text: 'Change all passwords', done: false },
		{ text: 'Change the encryption key', done: true },
	],
	incident_page: 'https://docs.frappe.io/cloud',
	is_preview: false,
}

const json = (message: unknown) => ({
	status: 200,
	contentType: 'application/json',
	body: JSON.stringify({ message }),
})

async function openReport(page: Page, siteReport: object) {
	const site = {
		name: SITE_NAME,
		status: 'Active',
		// current_plan null prevents the upsell banner from appearing
		current_plan: null,
		eol_versions: [],
		actions: [],
		can_view_security_report: true,
	}
	await page.route(/press\.api\.client\.get\b/, (route) => {
		const doctype = new URL(route.request().url()).searchParams.get('doctype')
		return doctype === 'Site' ? route.fulfill(json(site)) : route.continue()
	})
	await page.route(/security_report\.get_site_report/, (route) =>
		route.fulfill(json(siteReport)),
	)
	await page.goto(`/dashboard/sites/${SITE_NAME}/security-report`)
}

test('a direct link opens the report, and a site without a record is not called safe', async ({
	page,
}) => {
	await openReport(page, report)

	await expect(
		page.getByText('this does not mean that your site was not affected'),
	).toBeVisible()
	await expect(page.getByText('What we found')).not.toBeVisible()
	await expect(
		page.getByRole('listitem').filter({ hasText: 'encryption key' }),
	).toContainText('Done')
})

test('an affected site shows what the attacker did', async ({ page }) => {
	await openReport(page, {
		...report,
		result: 'Affected',
		breaches: [
			{ explanation: 'The attacker read your site config.', seen_at: null },
		],
	})

	await expect(page.getByText('What we found')).toBeVisible()
	await expect(
		page.getByText('The attacker read your site config.'),
	).toBeVisible()
})
