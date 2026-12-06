import type { Page } from '@playwright/test'
import { expect, test } from './coverage.fixture'

const SITE_NAME = 'test-request-logs.fc.frappe.dev'
const BUCKETS = 60

type Window = { start: number; end: number }

/** Local wall clock time, the format ES returns for the viewer's timezone. */
function label(milliseconds: number) {
	const date = new Date(milliseconds)
	const pad = (value: number) => String(value).padStart(2, '0')
	return (
		`${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
		` ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
	)
}

function bucketTimes({ start, end }: Window) {
	const width = (end - start) / BUCKETS
	return Array.from({ length: BUCKETS }, (_, i) => start + i * width)
}

/** Steady traffic with a burst of slow 500s in the middle of the window. */
function histogram(window: Window) {
	const times = bucketTimes(window)
	const isOutage = (i: number) => i >= 28 && i <= 32
	return {
		labels: times.map(label),
		datasets: [
			{ path: '2xx, 3xx', values: times.map((_, i) => 30 + ((i * 7) % 20)) },
			{ path: '4xx', values: times.map((_, i) => i % 5) },
			{ path: '5xx', values: times.map((_, i) => (isOutage(i) ? 18 : 0)) },
		].map((dataset) => ({ ...dataset, stack: 'status' })),
	}
}

/** The top 10 requests by CPU time, the shape analytics.request_logs returns. */
function requestLogs(window: Window) {
	const times = bucketTimes(window)
	return times.slice(26, 36).map((time, i) => ({
		timestamp: new Date(time).toISOString(),
		request: {
			method: 'POST',
			path: i % 2 ? '/api/method/run_doc_method' : '/api/method/login',
			status_code: i % 2 ? 200 : 500,
		},
		duration: (12 - i) * 1_000_000,
	}))
}

function fulfill(route, message: unknown) {
	return route.fulfill({
		status: 200,
		contentType: 'application/json',
		body: JSON.stringify({ message }),
	})
}

async function mockRequestLogs(page: Page, rows: Window[], charts: Window[]) {
	await page.route(
		/\/api\/method\/press\.api\.client\.get\b/,
		async (route) => {
			const url = new URL(route.request().url())
			if (url.searchParams.get('doctype') !== 'Site') return route.continue()
			await fulfill(route, {
				name: SITE_NAME,
				status: 'Active',
				current_plan: { monitor_access: 1 },
				group_public: 0,
			})
		},
	)

	await page.route(
		/\/api\/method\/press\.api\.analytics\.request_logs/,
		async (route) => {
			const body = route.request().postDataJSON()
			const window = {
				start: new Date(body.start_time).getTime(),
				end: new Date(body.end_time).getTime(),
			}
			rows.push(window)
			await fulfill(route, requestLogs(window))
		},
	)

	await page.route(
		/\/api\/method\/press\.api\.log_histogram\.request_logs/,
		async (route) => {
			const body = route.request().postDataJSON()
			const window = {
				start: new Date(body.start).getTime(),
				end: new Date(body.end).getTime(),
			}
			charts.push(window)
			await fulfill(route, histogram(window))
		},
	)
}

test('dragging over the request log histogram narrows the table to the selection', async ({
	page,
}) => {
	await page.setViewportSize({ width: 1440, height: 900 })
	const rows: Window[] = []
	const charts: Window[] = []
	await mockRequestLogs(page, rows, charts)

	await page.goto(
		`/dashboard/sites/${SITE_NAME}/insights/performance/request-log`,
	)

	const chart = page.locator('.chart').first()
	await expect(chart.locator('svg text').first()).toBeVisible({
		timeout: 30000,
	})
	await expect(page.getByText('/api/method/login').first()).toBeVisible()
	const day = charts.at(-1)!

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
	await expect.poll(() => charts.at(-1)!.start).toBeGreaterThan(day.start)

	// The table asks for the same window as the chart.
	const span = day.end - day.start
	const zoomed = charts.at(-1)!
	expect(Math.abs(zoomed.start - (day.start + span * 0.4))).toBeLessThan(
		span / 20,
	)
	expect(Math.abs(zoomed.end - (day.start + span * 0.6))).toBeLessThan(
		span / 20,
	)
	await expect.poll(() => rows.at(-1)!.start).toBe(zoomed.start)
	expect(rows.at(-1)!.end).toBe(zoomed.end)

	// Reset zoom goes back to the whole day, for the chart and the table.
	await page.getByRole('button', { name: 'Reset zoom' }).click()
	await expect.poll(() => charts.at(-1)!.start).toBe(day.start)
	await expect.poll(() => rows.at(-1)!.start).toBe(day.start)
	await page.waitForTimeout(1500) // let the viewer see the reset chart
})
