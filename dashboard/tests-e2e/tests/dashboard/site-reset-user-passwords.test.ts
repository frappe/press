import { expect, test } from './coverage.fixture'

const SITE_NAME = 'test-reset-passwords.fc.frappe.dev'

function siteMock(version: string) {
	const securityAction = (
		action: string,
		button_label: string,
		doc_method: string,
	) => ({
		action,
		button_label,
		doc_method,
		description: `${action} description`,
		group: 'Security Actions',
	})
	return {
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
			version,
			actions: [
				securityAction(
					'Reset all user passwords',
					'Reset',
					'reset_user_passwords',
				),
				securityAction(
					'Change database password',
					'Change',
					'rotate_database_password',
				),
			],
		},
	}
}

async function openResetDialog(
	page: Parameters<typeof test>[1]['page'],
	version = 'Version 15',
	codeSource: object = { method: 'app' },
) {
	const json = (body: object) => ({
		status: 200,
		contentType: 'application/json',
		body: JSON.stringify(body),
	})
	await page.route(
		/\/api\/method\/press\.api\.client\.get\b/,
		async (route) => {
			const url = new URL(route.request().url())
			if (url.searchParams.get('doctype') !== 'Site') {
				return route.continue()
			}
			await route.fulfill(json(siteMock(version)))
		},
	)
	await page.route(/\/api\/method\/press\.api\.client\.get_list/, (route) =>
		route.fulfill(json({ message: [] })),
	)
	await page.route(
		/\/api\/method\/press\.api\.client\.run_doc_method/,
		(route) =>
			route.fulfill(
				json({ docs: [siteMock(version).message], message: codeSource }),
			),
	)

	await page.goto(`/dashboard/sites/${SITE_NAME}/actions`)
	await expect(page.getByText('Security Actions')).toBeVisible()
	await page.getByRole('button', { name: 'Reset', exact: true }).click()
	const dialog = page.getByRole('dialog', { name: 'Reset All User Passwords' })
	await expect(dialog).toBeVisible()
	return dialog
}

test('reset all user passwords needs the site name and a code before it is sent', async ({
	page,
}) => {
	const sent: { method: string; args: object }[] = []
	page.on('request', (request) => {
		if (/client\.run_doc_method/.test(request.url())) {
			const { method, args } = request.postDataJSON()
			sent.push({ method, args })
		}
	})
	const methods = () => sent.map(({ method }) => method)
	const dialog = await openResetDialog(page)
	const next = dialog.getByRole('button', { name: 'Continue' })

	await dialog.getByRole('textbox').fill('another-site')
	await next.click()
	await expect(dialog.getByText('Site name does not match.')).toBeVisible()
	expect(methods()).not.toContain('request_password_reset_code')

	await dialog.getByRole('textbox').fill(SITE_NAME)
	await next.click()
	await expect(dialog.getByText('Open your authenticator app')).toBeVisible()
	const confirm = dialog.getByRole('button', { name: 'Reset passwords' })
	await expect(confirm).toBeDisabled()
	expect(methods()).not.toContain('reset_user_passwords')

	await dialog.getByLabel('Verification code').fill('123456')
	await confirm.click()
	await expect(page.getByText(/^Passwords reset\./)).toBeVisible()
	expect(sent).toContainEqual({
		method: 'reset_user_passwords',
		args: { verification_code: '123456' },
	})
	await expect(dialog).toBeHidden()
})

test('reset all user passwords says where the code was emailed', async ({
	page,
}) => {
	const dialog = await openResetDialog(page, 'Version 15', {
		method: 'email',
		email: 'owner@example.com',
		sent: true,
	})
	await dialog.getByRole('textbox').fill(SITE_NAME)
	await dialog.getByRole('button', { name: 'Continue' }).click()

	await expect(dialog.getByText('owner@example.com')).toBeVisible()
	await dialog.getByRole('button', { name: 'Send a new code' }).click()
	await expect(page.getByText('We sent you a new code.')).toBeVisible()
})

for (const [version, text] of [
	['Version 14', 'Anyone who is already logged in may stay logged in'],
	['Version 15', 'Everyone will be logged out within a few minutes'],
]) {
	test(`reset all user passwords says what happens to sessions on ${version}`, async ({
		page,
	}) => {
		const dialog = await openResetDialog(page, version)
		await expect(dialog.getByText(text)).toBeVisible()
	})
}
