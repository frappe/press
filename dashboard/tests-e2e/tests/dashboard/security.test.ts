import type { Page } from '@playwright/test'
import { expect, test } from './coverage.fixture'

const overview = {
	steps: [],
	sites: [],
	servers: [],
	activity: [],
	is_preview: false,
}

async function openPage(page: Page, message: object) {
	await page.route(/press\.api\.security\.get_overview/, (route) =>
		route.fulfill({
			status: 200,
			contentType: 'application/json',
			body: JSON.stringify({ message }),
		}),
	)
	await page.goto('/dashboard/security')
}

test('without open steps the page says what it does not check', async ({
	page,
}) => {
	await openPage(page, overview)

	await expect(page.getByText('No open steps')).toBeVisible()
	await expect(page.getByText('This page checks only')).toBeVisible()
	// A member with a limited role gets no data about people and access
	await expect(page.getByRole('heading', { name: 'People' })).toHaveCount(0)
	await expect(page.getByRole('heading', { name: 'Other access' })).toHaveCount(
		0,
	)
})

test('a step opens the page that fixes it', async ({ page }) => {
	await openPage(page, {
		...overview,
		steps: [
			{
				priority: 'High',
				title: "You don't use two-factor login",
				text: 'With it, a stolen password is not enough to open your account.',
				target: '/settings/profile',
			},
		],
	})

	await page
		.getByRole('listitem')
		.filter({ hasText: "You don't use two-factor login" })
		.getByRole('button', { name: 'Open' })
		.click()
	await expect(page).toHaveURL(/\/settings\/profile/)
})

test('a long list of sites can be searched', async ({ page }) => {
	const sites = Array.from({ length: 12 }, (_, index) => ({
		name: `site-${index}.example.com`,
		label: `site-${index}.example.com`,
		version: 'Version 15',
		is_unsupported: index === 11,
		update_available: false,
		database_users: 0,
		encryption_key_changed_on: null,
	}))
	await openPage(page, { ...overview, sites })

	await expect(page.getByText('site-11.example.com')).toHaveCount(0)
	await page.getByPlaceholder('Search sites').fill('unsupported')
	await expect(page.getByText('site-11.example.com')).toBeVisible()
	await expect(page.getByText('site-0.example.com')).toHaveCount(0)
})
