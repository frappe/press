import type { Message } from './conversation'
import type { PastConversation } from './history'

type SampleMessage = Omit<Message, 'id'>

const question: SampleMessage = {
	role: 'user',
	content:
		'Our site has been really slow since about 11am. Opening Sales Invoice list takes 20+ seconds.',
}

const answer: SampleMessage = {
	role: 'assistant',
	status: 'done',
	steps: [
		{ label: 'Platform incidents', detail: 'None on the server or cluster' },
		{ label: 'App server CPU', detail: 'Normal, peak 41%' },
		{
			label: 'Database server CPU',
			detail: 'Spike to 96% from 10:52 to 12:20',
		},
		{
			label: 'Slow queries',
			detail: '5 normalized queries, top one 6.8 s average',
		},
	],
	content: [
		'The slowness comes from one database query, not from the server or a neighbor.',
		'',
		'**What I found**',
		'- Database CPU went to 96% at 10:52, the same time the slowness started.',
		'- 82% of the slow-query time in that window came from this site.',
		'- The top query reads `tabSales Invoice` filtered by `customer_name`. It examines about 1.9 million rows to return 20.',
		'',
		'**Likely cause.** `customer_name` has no index, so every list load scans the whole table.',
		'',
		'**Next steps**',
		'1. Add an index on `customer_name` from **Customize Form** → Sales Invoice.',
		'2. Reload the list and check the time again.',
	].join('\n'),
}

const followUp: SampleMessage = {
	role: 'user',
	content: 'Could another site on the same server be the cause?',
}

export const sampleConversations: Record<string, SampleMessage[]> = {
	sample: [question, answer],
	thinking: [
		question,
		answer,
		followUp,
		{ role: 'assistant', content: '', status: 'pending' },
	],
	error: [
		question,
		{
			role: 'assistant',
			content: '',
			status: 'error',
			error: 'The investigation timed out while reading the slow query log.',
		},
	],
}

const past: [string, string, number][] = [
	[
		'Background jobs are stuck in the queue since the last update',
		'The long queue worker has been down since the update at 09:40. Restart the bench from **Benches → Actions → Restart**.',
		0,
	],
	[
		'Reports time out with 504 Gateway Timeout',
		'`frappe.desk.query_report.run` averages 58 s on this site. The General Ledger report has no date filter, so it reads every row.',
		1,
	],
	[
		'Disk usage warning on our private bench',
		'Backups take 71% of the disk. Offsite backups are on, so you can lower the local retention to 3 days.',
		3,
	],
	[
		'Site shows 502 Bad Gateway after a scheduled update',
		'The update ended in **Fatal** and left the web worker stopped. Recover the update from the site page, then check the error log.',
		12,
	],
]

export function samplePast(): PastConversation[] {
	return past.map(([question, answer, daysAgo]) => ({
		messages: [
			{ role: 'user', content: question, status: 'done' },
			{ role: 'assistant', content: answer, status: 'done' },
		],
		updatedAt: new Date(Date.now() - daysAgo * 86_400_000 - 3_600_000),
	}))
}
