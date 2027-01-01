import type { Page } from '@playwright/test'
import { expect, test } from './coverage.fixture'

const DISABLE_LINK = '/dashboard/settings/profile?disable=1'
const OWNER = 'owner@example.com'

function reply(message: unknown) {
	return {
		status: 200,
		contentType: 'application/json',
		body: JSON.stringify({ message }),
	}
}

// Changes only the owner and the teams of the real team document
async function mockTeam(page: Page, change: (team: any, user: string) => void) {
	await page.route(
		/\/api\/method\/press\.api\.client\.get\b/,
		async (route) => {
			if (!isTeamRequest(route.request())) return route.fallback()
			const response = await route.fetch()
			const body = await response.json()
			change(body.message, body.message.user_info.name)
			await route.fulfill({ response, json: body })
		},
	)
}

function isTeamRequest(request) {
	const doctype = new URL(request.url()).searchParams.get('doctype')
	return (doctype ?? request.postDataJSON()?.doctype) === 'Team'
}

async function mockRequirements(page: Page, totals: object, teams: object[]) {
	await page.route(/account_deletion_requirements/, (route) =>
		route.fulfill(
			reply({
				grace_period_days: 21,
				archive_after_suspend_days: 21,
				teams,
				totals,
			}),
		),
	)
}

async function openDeleteDialog(page: Page) {
	await page.goto(DISABLE_LINK)
	const dialog = page.getByRole('dialog')
	await dialog.getByLabel('Delete my account instead').check()
	return dialog
}

test('a team that the user does not own shows no dialog and asks to switch team', async ({
	page,
}) => {
	await mockTeam(page, (team, user) => {
		team.user = OWNER
		team.valid_teams = [
			{ name: team.name, user: OWNER },
			{ name: 'own-team', user },
		]
	})

	await page.goto(DISABLE_LINK)

	await expect(
		page.getByText(
			"You don't own this team. To disable or delete your account, switch to your own team.",
		),
	).toBeVisible()
	await expect(page.getByRole('dialog')).toHaveCount(0)
	await expect(
		page.getByRole('button', { name: 'Disable', exact: true }),
	).toHaveCount(0)
})

test('a user who owns no team is asked to contact support', async ({
	page,
}) => {
	await mockTeam(page, (team) => {
		team.user = OWNER
		team.valid_teams = [{ name: team.name, user: OWNER }]
	})

	await page.goto(DISABLE_LINK)

	await expect(
		page.getByText(
			"You don't own this team. To disable or delete your account, contact support.",
		),
	).toBeVisible()
	await expect(page.getByRole('dialog')).toHaveCount(0)
})

test('the owner of one team sees what the deletion removes', async ({
	page,
}) => {
	await mockRequirements(
		page,
		{ teams: 1, sites: 12, benches: 3, members: 4 },
		[{ team: 'team-1', title: 'Acme', servers: 2, unpaid_invoices: false }],
	)

	const dialog = await openDeleteDialog(page)

	await expect(dialog).toContainText(
		'This will delete your account and your team, with its 12 sites, 3 benches and 4 members.',
	)
	await expect(dialog).toContainText('Drop the active servers (2).')
	await expect(dialog).not.toContainText('Acme')
})

test('the owner of several teams sees totals, and the checklist names the team', async ({
	page,
}) => {
	await mockRequirements(
		page,
		{ teams: 2, sites: 14, benches: 0, members: 5 },
		[
			{ team: 'team-1', title: 'Acme', servers: 2, unpaid_invoices: false },
			{
				team: 'team-2',
				title: 'Second Team',
				servers: 0,
				unpaid_invoices: false,
			},
		],
	)

	const dialog = await openDeleteDialog(page)

	await expect(dialog).toContainText(
		'This will delete your account and the 2 teams you own, with their 14 sites and 5 members.',
	)
	await expect(dialog).toContainText('Drop the active servers (2) in Acme.')
})

test('the deletion text of an empty team does not mention sites, benches or members', async ({
	page,
}) => {
	await mockRequirements(page, { teams: 1, sites: 0, benches: 0, members: 0 }, [
		{ team: 'team-1', title: 'Acme', servers: 0, unpaid_invoices: false },
	])

	const dialog = await openDeleteDialog(page)

	await expect(dialog).toContainText(
		/This will delete your account and your team\. Until .+, you can log in and restore your account\./,
	)
})
