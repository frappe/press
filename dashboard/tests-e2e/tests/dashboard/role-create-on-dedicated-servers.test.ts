import { expect, test } from './coverage.fixture'

const role = {
	name: 'role-dedicated',
	title: 'Dedicated Server Team',
	allow_creation_on_servers: 0,
	users: [],
	resources: [],
}

test('role permissions toggle "Create On Dedicated Servers" saves allow_creation_on_servers', async ({
	page,
}) => {
	await page.route(/\/api\/method\/press\.api\.client\.get\b/, async (route) => {
		const url = new URL(route.request().url())
		const doctype =
			url.searchParams.get('doctype') ?? route.request().postDataJSON()?.doctype
		if (doctype !== 'Press Role') return route.continue()
		await route.fulfill({
			status: 200,
			contentType: 'application/json',
			body: JSON.stringify({ message: role }),
		})
	})

	let update: Record<string, unknown> | undefined
	await page.route(/\/api\/method\/press\.api\.client\.set_value/, async (route) => {
		const body = route.request().postDataJSON()
		update = body?.fieldname
		await route.fulfill({
			status: 200,
			contentType: 'application/json',
			body: JSON.stringify({ message: { ...role, ...body?.fieldname } }),
		})
	})

	await page.goto(`/dashboard/settings/permissions/roles/${role.name}`)
	await page.getByRole('button', { name: 'Permissions' }).click()

	const toggle = page.getByRole('switch', { name: 'Create On Dedicated Servers' })
	await expect(toggle).toBeVisible()
	await expect(toggle).not.toBeChecked()

	await toggle.click()

	// setValueDebounced waits before it sends the update
	await expect.poll(() => update).toEqual({ allow_creation_on_servers: true })
})

test('new bench page offers only the dedicated servers of the role and sends the chosen one', async ({
	page,
}) => {
	const json = (message: unknown) => ({
		status: 200,
		contentType: 'application/json',
		body: JSON.stringify({ message }),
	})
	// a member whose role only has "Create On Dedicated Servers"
	await page.route(/\/api\/method\/press\.api\.account\.user_permissions/, (route) =>
		route.fulfill(json({ owner: false, admin: false, site_creation: true, bench_creation: true })),
	)
	await page.route(/\/api\/method\/press\.api\.bench\.options/, (route) =>
		route.fulfill(
			json({
				versions: [
					{
						name: 'Version 15',
						status: 'Stable',
						apps: [{ name: 'frappe', source: { name: 'frappe-source' } }],
					},
				],
				clusters: [{ name: 'Mumbai', title: 'Mumbai', image: '' }],
				creation_servers: [
					{ name: 'f1-dedicated.example.com', title: 'Team Dedicated', cluster: 'Mumbai' },
				],
			}),
		),
	)
	await page.route(/\/api\/method\/press\.api\.bench\.get_release_group_policy_for_bench/, (route) =>
		route.fulfill(json({ policies: [] })),
	)
	let request: { bench?: { server?: string } } | undefined
	await page.route(/\/api\/method\/press\.api\.bench\.new/, async (route) => {
		request = route.request().postDataJSON()
		await route.fulfill(json('bench-group-1'))
	})

	await page.goto('/dashboard/groups/new')
	await page.getByRole('button', { name: /Version 15/ }).click()

	await expect(page.getByText('Select Dedicated Server')).toBeVisible()
	await expect(page.getByText('Select Region')).toHaveCount(0)

	await page.getByRole('button', { name: /Team Dedicated/ }).click()
	await page.getByText('Enter Bench Title').locator('..').getByRole('textbox').fill('team-bench')
	await page.getByLabel(/I agree that the laws/).check()
	await page.getByRole('button', { name: 'Create Bench' }).click()

	await expect.poll(() => request?.bench?.server).toBe('f1-dedicated.example.com')
})
