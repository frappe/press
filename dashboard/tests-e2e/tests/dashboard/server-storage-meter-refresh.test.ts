import type { Page, Route } from '@playwright/test'
import { expect, test } from './coverage.fixture'

const APP_SERVER = 'f1-mumbai.frappe.cloud'
const DATABASE_SERVER = 'm1-mumbai.frappe.cloud'
const UNIFIED_SERVER = 'u1-mumbai.frappe.cloud'

// Prometheus scrapes node_exporter every 15s; the overview reads again after 20s
const RESCRAPE_DELAY_MS = 20000

const plan = {
	name: 'Unified 2vCPU 4GB',
	title: 'Unified Server Plan',
	price_usd: 120,
	price_inr: 10000,
	vcpu: 2,
	memory: 4096,
	disk: 35,
	platform: 'x86_64',
	premium: 0,
}

function serverDoc(name: string, databaseServer: string, disk: number) {
	return {
		name,
		title: name,
		status: 'Active',
		cluster: 'Mumbai',
		provider: 'AWS EC2',
		team: 'test@example.com',
		database_server: databaseServer,
		is_unified_server: name === databaseServer ? 1 : 0,
		is_provisioning_press_job_completed: 1,
		current_plan: plan,
		disk_size: 35,
		storage_plan: { price_inr: 8, price_usd: 0.1 },
		usage: { disk, memory: 2048, vcpu: 0 },
		actions: [],
	}
}

// Disk usage in GB that Prometheus reports for each server, changed by the tests
type DiskUsage = Record<string, number>

async function mockServers(page: Page, appServer: string, disk: DiskUsage) {
	const databaseServer =
		appServer === UNIFIED_SERVER ? UNIFIED_SERVER : DATABASE_SERVER
	await page.route(
		/\/api\/method\/press\.api\.client\.get\b/,
		async (route: Route) => {
			const params = new URL(route.request().url()).searchParams
			const doctype = params.get('doctype')
			const name = params.get('name') as string
			if (!['Server', 'Database Server'].includes(doctype ?? ''))
				return route.continue()

			await route.fulfill({
				status: 200,
				contentType: 'application/json',
				body: JSON.stringify({
					message: serverDoc(name, databaseServer, disk[name]),
				}),
			})
		},
	)
}

// The doc_update that Press publishes once a cleanup or a binlog purge finishes
async function publishStorageUpdate(
	page: Page,
	pageServer: string,
	server: string,
) {
	await page.evaluate(
		([name, storageUpdated]) => {
			const socket = (window as any).$socket
			for (const listener of socket.listeners('doc_update'))
				listener({ doctype: 'Server', name, storage_updated: storageUpdated })
		},
		[pageServer, server],
	)
}

test('the unified server storage meter shows a cleanup at the next scrape', async ({
	page,
}) => {
	const disk: DiskUsage = { [UNIFIED_SERVER]: 17.55 }
	await page.clock.install()
	await mockServers(page, UNIFIED_SERVER, disk)

	await page.goto(`/dashboard/servers/${UNIFIED_SERVER}/overview`)
	await expect(page.getByText('17.55 GB of 35 GB')).toBeVisible({
		timeout: 15000,
	})

	// The cleanup job finishes before Prometheus scrapes the freed space
	const staleReload = page.waitForResponse(/press\.api\.client\.get\b/)
	await publishStorageUpdate(page, UNIFIED_SERVER, UNIFIED_SERVER)
	await staleReload
	disk[UNIFIED_SERVER] = 9.12
	await page.clock.fastForward(RESCRAPE_DELAY_MS)

	await expect(page.getByText('9.12 GB of 35 GB')).toBeVisible({
		timeout: 5000,
	})
})

test('the database server storage meter updates after a binlog purge', async ({
	page,
}) => {
	const disk: DiskUsage = { [APP_SERVER]: 12, [DATABASE_SERVER]: 30.5 }
	await mockServers(page, APP_SERVER, disk)

	await page.goto(`/dashboard/servers/${APP_SERVER}/overview`)
	await expect(page.getByText('30.5 GB of 35 GB')).toBeVisible({
		timeout: 15000,
	})

	disk[DATABASE_SERVER] = 14.25
	await publishStorageUpdate(page, APP_SERVER, DATABASE_SERVER)

	await expect(page.getByText('14.25 GB of 35 GB')).toBeVisible({
		timeout: 5000,
	})
	await expect(page.getByText('12 GB of 35 GB')).toBeVisible()
})
