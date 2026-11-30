import type { Page } from '@playwright/test'
import { expect, test } from './coverage.fixture'

const SITE_NAME = 'test-nginx-logs.fc.frappe.dev'
const BUCKETS = 60

type Request = { start: number; end: number; status: string }

/** Local wall clock time, the format ES returns for the viewer's timezone. */
function label(milliseconds: number) {
	const date = new Date(milliseconds)
	const pad = (value: number) => String(value).padStart(2, '0')
	return (
		`${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
		` ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
	)
}

/** A burst of 500s in the middle of the window, like a login outage. */
function nginxLogs({ start, end, status }: Request) {
	const width = (end - start) / BUCKETS
	const times = Array.from({ length: BUCKETS }, (_, i) => start + i * width)
	const isOutage = (i: number) => i >= 28 && i <= 32
	const datasets = [
		{ path: '2xx, 3xx', values: times.map((_, i) => 40 + ((i * 7) % 30)) },
		{ path: '4xx', values: times.map((_, i) => i % 9) },
		{ path: '5xx', values: times.map((_, i) => (isOutage(i) ? 25 : 0)) },
	]
		.filter((dataset) => status === 'All' || dataset.path === '5xx')
		.map((dataset) => ({ ...dataset, stack: 'status' }))

	const rows = times
		.flatMap((time, i) => [
			{ time, method: 'GET', path: '/app/home', status: 200 },
			isOutage(i)
				? { time, method: 'POST', path: '/api/method/login', status: 500 }
				: { time, method: 'POST', path: '/api/method/login', status: 200 },
		])
		.filter((row) => status === 'All' || row.status >= 500)
		.reverse()
		.map((row) => ({
			timestamp: new Date(row.time).toISOString(),
			method: row.method,
			path: row.path,
			status: row.status,
			duration: '0.042',
			ip: '203.0.113.7',
		}))

	return { rows, histogram: { labels: times.map(label), datasets } }
}

async function mockNginxLogs(page: Page, requests: Request[]) {
	await page.route(
		/\/api\/method\/press\.api\.client\.get\b/,
		async (route) => {
			const url = new URL(route.request().url())
			if (url.searchParams.get('doctype') !== 'Site') return route.continue()
			await route.fulfill({
				status: 200,
				contentType: 'application/json',
				body: JSON.stringify({
					message: {
						name: SITE_NAME,
						status: 'Active',
						current_plan: { monitor_access: 1 },
						group_public: 0,
					},
				}),
			})
		},
	)

	await page.route(
		/\/api\/method\/press\.api\.nginx_logs\.get/,
		async (route) => {
			const body = route.request().postDataJSON()
			const request = {
				start: new Date(body.start).getTime(),
				end: new Date(body.end).getTime(),
				status: body.status,
			}
			requests.push(request)
			await route.fulfill({
				status: 200,
				contentType: 'application/json',
				body: JSON.stringify({ message: nginxLogs(request) }),
			})
		},
	)
}

test('dragging over the nginx log histogram narrows the table to the selection', async ({
	page,
}) => {
	await page.setViewportSize({ width: 1440, height: 900 })
	const requests: Request[] = []
	await mockNginxLogs(page, requests)

	await page.goto(
		`/dashboard/sites/${SITE_NAME}/insights/performance/nginx-log`,
	)

	const chart = page.locator('.chart').first()
	await expect(chart.locator('svg text').first()).toBeVisible({
		timeout: 30000,
	})
	await expect(page.getByText('/api/method/login').first()).toBeVisible()
	const day = requests.at(-1)!

	// Drag over the middle of the day, where the 500s are.
	const box = (await chart.boundingBox())!
	const plotStart = box.x + 60
	const plotWidth = box.width - 100
	const y = box.y + box.height / 2
	await page.waitForTimeout(2000) // drag-to-zoom arms on the first render
	await page.mouse.move(plotStart + plotWidth * 0.4, y)
	await page.mouse.down()
	await page.mouse.move(plotStart + plotWidth * 0.6, y, { steps: 10 })
	await page.mouse.up()

	await expect(page.getByRole('button', { name: 'Reset zoom' })).toBeVisible({
		timeout: 10000,
	})
	await expect.poll(() => requests.at(-1)!.start).toBeGreaterThan(day.start)

	const span = day.end - day.start
	const zoomed = requests.at(-1)!
	expect(Math.abs(zoomed.start - (day.start + span * 0.4))).toBeLessThan(
		span / 20,
	)
	expect(Math.abs(zoomed.end - (day.start + span * 0.6))).toBeLessThan(
		span / 20,
	)

	// The status filter keeps the zoomed window.
	await page.getByRole('combobox').first().click()
	await page.getByRole('option', { name: 'Server Errors (5xx)' }).click()
	await expect.poll(() => requests.at(-1)!.status).toBe('Server Errors (5xx)')
	expect(requests.at(-1)!.start).toBe(zoomed.start)
	await expect(page.getByText('500').first()).toBeVisible()

	// Reset zoom goes back to the whole day.
	await page.getByRole('button', { name: 'Reset zoom' }).click()
	await expect.poll(() => requests.at(-1)!.start).toBe(day.start)
	expect(requests.at(-1)!.end).toBe(day.end)
	await page.waitForTimeout(1500) // let the viewer see the reset chart
})
