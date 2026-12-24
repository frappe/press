import type { Page, Route } from '@playwright/test'
import { expect, test } from './coverage.fixture'

const VPN_MESSAGE = 'Connect to the staff VPN to use this account'
const OTP_MESSAGE = 'Invalid OTP. Please try again.'

test.use({ storageState: { cookies: [], origins: [] } })

function fulfill(route: Route, message: unknown) {
	return route.fulfill({
		status: 200,
		contentType: 'application/json',
		body: JSON.stringify({ message }),
	})
}

function refuse(route: Route, status: number, type: string, message: string) {
	return route.fulfill({
		status,
		contentType: 'application/json',
		body: JSON.stringify({
			exc_type: type,
			_server_messages: JSON.stringify([JSON.stringify({ message })]),
		}),
	})
}

async function mockLogin(page: Page, twoFactor: boolean) {
	await page.route(/\/api\/method\//, (route) => fulfill(route, null))
	await page.route(/get_context_for_dev/, (route) => fulfill(route, {}))
	await page.route(/account\.is_2fa_enabled/, (route) =>
		fulfill(route, twoFactor),
	)
}

async function refuseAccess(page: Page) {
	await page.route(/\/api\/method\/(ping|.*get_route_on_login)$/, (route) =>
		refuse(route, 401, 'AuthenticationError', VPN_MESSAGE),
	)
}

async function submitEmailedCode(page: Page, query = '') {
	await page.goto(`/dashboard/login${query}`)
	await page.getByLabel('Email').fill('employee@example.com')
	await page.getByRole('button', { name: 'Send verification code' }).click()
	await page.getByLabel('Verification code').fill('123456')
	await page.getByRole('button', { name: 'Submit verification code' }).click()
}

async function submitTwoFactorCode(page: Page) {
	await page.getByLabel('2FA Code').fill('654321')
	await page.getByRole('button', { name: 'Verify' }).click()
}

test('wrong emailed code after a correct 2FA code shows the error on the login form', async ({
	page,
}) => {
	await mockLogin(page, true)
	await page.route(/account\.verify_otp_and_login/, (route) =>
		refuse(route, 417, 'ValidationError', OTP_MESSAGE),
	)

	await submitEmailedCode(page)
	await submitTwoFactorCode(page)

	await expect(page.getByText(OTP_MESSAGE)).toBeVisible()
	await expect(
		page.getByRole('button', { name: 'Resend verification code' }),
	).toBeVisible()
})

for (const twoFactor of [true, false]) {
	test(`staff account outside the VPN sees the VPN message with 2FA ${twoFactor ? 'on' : 'off'}`, async ({
		page,
	}) => {
		await mockLogin(page, twoFactor)
		await refuseAccess(page)

		await submitEmailedCode(page)
		if (twoFactor) await submitTwoFactorCode(page)

		await expect(page.getByText(VPN_MESSAGE)).toBeVisible()
		await expect(page).toHaveURL(/\/dashboard\/login/)
	})
}

test('staff account outside the VPN sees the VPN message when the login has a redirect', async ({
	page,
}) => {
	await mockLogin(page, false)
	await refuseAccess(page)

	await submitEmailedCode(page, '?redirect=/dashboard/sites')

	await expect(page.getByText(VPN_MESSAGE)).toBeVisible()
	await expect(page).toHaveURL(/\/dashboard\/login/)
})

test('wrong password after a correct 2FA code shows the error on the password form', async ({
	page,
}) => {
	await mockLogin(page, true)
	await page.route(/\/api\/method\/login$/, (route) =>
		refuse(route, 401, 'AuthenticationError', 'Invalid login credentials'),
	)

	await page.goto('/dashboard/login?use_password=1')
	await page.getByLabel('Email').fill('customer@example.com')
	await page.getByLabel('Password').fill('wrong')
	await page.getByRole('button', { name: 'Log In' }).click()
	await submitTwoFactorCode(page)

	await expect(page.getByText('Invalid login credentials')).toBeVisible()
	await expect(page.getByLabel('Password')).toBeVisible()
})

test('login goes to the redirect when the server accepts the session', async ({
	page,
}) => {
	await mockLogin(page, false)

	await submitEmailedCode(page, '?redirect=/dashboard/signup')

	await expect(page).toHaveURL(/\/dashboard\/signup/)
})
