import { expect, test } from './coverage.fixture'

const SERVER = 'f9999-virginia.frappe.cloud'
const GROUP = 'bench-9996'

const json = (message: unknown) => ({
	status: 200,
	contentType: 'application/json',
	body: JSON.stringify({ message }),
})

const plan = (name: string, extra: object) => ({
	name,
	price_usd: 0,
	price_inr: 0,
	cpu_time_per_day: 1,
	max_database_usage: 1024,
	max_storage_usage: 5120,
	private_benches: 1,
	dedicated_server_plan: 0,
	support_included: 0,
	restricted_plan: 0,
	clusters: [],
	allowed_apps: [],
	bench_versions: [],
	cloud_providers: [],
	...extra,
})

test('Add Site on a dedicated server offers dedicated plans and the region domain', async ({
	page,
}) => {
	await page.route(/\/api\/method\/press\.api\.client\.get_list/, (route) => {
		const doctype = route.request().postDataJSON()?.doctype
		if (doctype === 'Server')
			return route.fulfill(
				json([
					{
						name: SERVER,
						title: 'Dedicated',
						status: 'Active',
						provider: 'AWS EC2',
						cluster: 'Virginia',
						cluster_title: 'N. Virginia',
						is_unified_server: 1,
					},
				]),
			)
		if (doctype === 'Release Group')
			return route.fulfill(
				json([
					{
						name: GROUP,
						title: 'Dedicated Bench',
						version: 'Version 16',
						active_benches: 1,
						site_count: 0,
					},
				]),
			)
		return route.fulfill(json([]))
	})
	await page.route(
		/\/api\/method\/press\.api\.site\.options_for_new/,
		(route) =>
			route.fulfill(
				json({
					domain: 'frappe.cloud',
					cluster_specific_root_domains: [
						{ name: 'v.frappe.cloud', cluster: 'Virginia' },
					],
					versions: [
						{
							name: 'Version 16',
							group: {
								name: GROUP,
								clusters: [{ name: 'Virginia' }],
								bench_app_sources: [],
								dedicated_server_config: {
									case: 'dedicated_only_single',
									dedicated_servers: [
										{
											name: SERVER,
											cluster: 'Virginia',
											provider: 'AWS EC2',
											public: 0,
											price_usd: 150,
											product_warranty: { total: 5, consumed: 0 },
										},
									],
								},
							},
						},
					],
				}),
			),
	)
	await page.route(/\/api\/method\/press\.api\.site\.get_site_plans/, (route) =>
		route.fulfill(
			json([
				plan('Plan 10', { price_usd: 10, price_inr: 800 }),
				plan('Unlimited', { dedicated_server_plan: 1, cpu_time_per_day: 24 }),
				plan('Unlimited - Supported', {
					dedicated_server_plan: 1,
					support_included: 1,
					cpu_time_per_day: 10,
				}),
			]),
		),
	)
	const insertRequest = page.waitForRequest(
		/\/api\/method\/press\.api\.client\.insert/,
	)
	await page.route(/\/api\/method\/press\.api\.client\.insert/, (route) =>
		route.fulfill(json({ name: 'dedicated.v.frappe.cloud' })),
	)

	await page.goto('/dashboard/servers')
	// Expand the bench row to reach its "Add site" button.
	await page.getByText('Version 16').click()
	await page.getByRole('button', { name: 'Add site' }).click()
	const dialog = page.getByRole('dialog')
	await dialog.getByRole('button', { name: 'Next' }).click()
	// The region's root domain, as on the New Site page.
	await expect(dialog.getByText('.v.frappe.cloud')).toBeVisible()
	await dialog.getByPlaceholder('Enter site name').fill('dedicated')
	await dialog.getByRole('button', { name: 'Next' }).click()

	// Only the $0 dedicated-server plans, not the shared ones.
	await expect(
		dialog.getByRole('button', { name: /Product Warranty/ }),
	).toBeVisible()
	await expect(dialog.getByText('compute hour')).toHaveCount(0)
	await dialog.getByRole('button', { name: 'Add and deploy site' }).click()

	const { doc } = (await insertRequest).postDataJSON()
	expect(doc.server).toBe(SERVER)
	expect(doc.domain).toBe('v.frappe.cloud')
	// The server has warranty quota left, so the supported plan is preselected.
	expect(doc.subscription_plan).toBe('Unlimited - Supported')
})
