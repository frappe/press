import { toast } from 'vue-sonner'
import { dayjsLocal } from '@/utils/dayjs'
import { fetchAll } from './browserFetch'
import { call } from './call'
import { isConsentError, loadConsent } from './consent'
import { loadUsage } from './usage'

export type Role = 'user' | 'assistant'
export type MessageStatus = 'pending' | 'done' | 'error'

export interface Step {
	label: string
	detail?: string
	// A line the model wrote between tool calls, such as what it checks next
	kind?: 'note'
}

// A tool call of the answer Troubleshoot is working on
export interface ProgressStep extends Step {
	state: 'done' | 'running'
}

// What the pending answer shows while Troubleshoot works
export interface Progress {
	steps: ProgressStep[]
	startedAt: Date
	// The answer waits for this browser to read GitHub for it
	waiting: boolean
	// The answer waits for the user to allow access Troubleshoot asked for
	asking: boolean
}

// A site, bench group or server besides the picked one that the chat may read
export interface Grant {
	resource_type: 'Site' | 'Release Group' | 'Server'
	resource: string
	database: boolean | number
	bench: boolean | number
}

// What Troubleshoot asks to read, and why
export interface AccessRequestRow extends Grant {
	reason?: string
}

// A support ticket the assistant drafted; the user edits and files it
export interface Ticket {
	draft: string
	subject: string
	description: string
	fields: Record<string, unknown>
	filed: string | null
}

// A reply the assistant drafted to one of the user's tickets; the user edits and sends it
export interface TicketReply {
	draft: string
	ticket: number
	subject: string
	url: string
	message: string
	sent: string | null
}

export interface Message {
	id: number
	role: Role
	content: string
	status: MessageStatus
	steps?: Step[]
	ticket?: Ticket | null
	ticket_reply?: TicketReply | null
	// Replies the user can send next with a click
	follow_ups?: string[]
	// The user stopped this answer before it finished
	stopped?: boolean
	error?: string
	progress?: Progress
}

export type MessageInput = Omit<Message, 'id'>

// What a conversation is about, picked before its first question
export interface Resource {
	doctype: 'Site' | 'Release Group' | 'Server'
	name: string
	title: string
}

// The dashboard's words for each kind of resource
export const RESOURCE_KINDS: Record<
	Resource['doctype'],
	{ label: string; plural: string }
> = {
	Site: { label: 'Site', plural: 'Sites' },
	'Release Group': { label: 'Bench', plural: 'Benches' },
	Server: { label: 'Server', plural: 'Servers' },
}

export function resourceLabel(resource: Resource) {
	return `${RESOURCE_KINDS[resource.doctype].label} · ${resource.title}`
}

// A row of get_conversations, for the sidebar
export interface PastConversation {
	name: string
	title: string
	resource_type: Resource['doctype'] | null
	resource: string | null
	resource_title: string | null
	creation: string
	modified: string
}

// Tokens the chat fills of the model's context window, as of the last reply
export interface ContextUsage {
	used: number
	window: number
}

// The rating card: whether Troubleshoot asked for a rating, and what the user gave
export interface Feedback {
	requested: boolean
	rating: number | null
	text: string
	dismissed: boolean
}

// What each poll of get_conversation brings while an answer is on its way
interface Poll {
	status: string
	context?: ContextUsage
	feedback?: Feedback
	progress?: { steps: ProgressStep[]; run_started: string } | null
	browser_fetches?: unknown[]
	access_request?: AccessRequestRow[] | null
}

interface Answer {
	content: string
	steps: Step[]
	ticket: Ticket | null
	ticket_reply: TicketReply | null
	follow_ups: string[]
}

const POLL_INTERVAL_MS = 1500
// The server reports a run as failed 20 minutes after it started; wait past that
const POLL_LIMIT_MS = 25 * 60 * 1000

let lastId = 0

export class Conversation {
	id = ++lastId
	// The conversation's name on the server, once the first question is in
	name: string | undefined = undefined
	messages: Message[]
	resource: Resource | undefined = undefined
	// The user let Troubleshoot run read-only queries on the picked site's database
	allowDatabase = false
	// The user let Troubleshoot read bench code, logs and processes through the Agent
	allowBench = true
	// Other sites and bench groups the user let the chat read
	grants: Grant[] = []
	// What Troubleshoot asks to read; the answer waits on the user's decision
	accessRequest: AccessRequestRow[] | null = null
	// Each wait for an answer; a newer one stops the older
	private wait = 0
	// Frappe Cloud staff reading a customer's chat: they see it, and change nothing
	readOnly = false
	// The user asked to stop the answer; the next poll brings it back stopped
	stopping = false
	// Whose chat staff are reading
	owner: string | null = null
	context: ContextUsage | undefined = undefined
	feedback: Feedback = {
		requested: false,
		rating: null,
		text: '',
		dismissed: false,
	}
	updatedAt: Date
	// When the first question was asked, in the browser's time zone
	startedAt = new Date()
	// A past conversation shows its title until its messages are fetched
	storedTitle: string | undefined = undefined
	loaded = true
	refreshing = false

	constructor(messages: MessageInput[] = [], updatedAt = new Date()) {
		this.messages = messages.map(createMessage)
		this.updatedAt = updatedAt
	}

	get title() {
		return (
			this.messages.find((message) => message.role === 'user')?.content ??
			this.storedTitle ??
			'New chat'
		)
	}

	get isEmpty() {
		return this.loaded && this.messages.length === 0
	}

	// One from an earlier visit, listed before its messages are fetched
	static past(row: PastConversation) {
		const conversation = new Conversation([], dayjsLocal(row.modified).toDate())
		conversation.name = row.name
		conversation.storedTitle = row.title
		conversation.startedAt = dayjsLocal(row.creation).toDate()
		conversation.loaded = false
		if (row.resource_type && row.resource) {
			conversation.resource = {
				doctype: row.resource_type,
				name: row.resource,
				title: row.resource_title || row.resource,
			}
		}
		return conversation
	}

	// Fetch a past conversation's messages, and wait on its answer if it is still running
	async load() {
		if (this.loaded || !this.name) return
		this.loaded = true
		let conversation
		try {
			conversation = await call('press.api.troubleshoot.get_conversation', {
				name: this.name,
			})
		} catch (error) {
			this.loaded = false
			throw error
		}
		this.apply(conversation)
	}

	// Another tab may have asked or answered since; this tab's own wait already polls
	async refresh() {
		if (!this.name || !this.loaded || this.isReplying) return
		this.refreshing = true
		try {
			const conversation = await call(
				'press.api.troubleshoot.get_conversation',
				{ name: this.name },
			)
			this.context = conversation.context
			this.mergeFeedback(conversation.feedback)
			if (this.isStale(conversation)) this.apply(conversation)
		} finally {
			this.refreshing = false
		}
	}

	// A redraw drops edits to an open ticket draft, so only a chat that moved on is redrawn
	private isStale(conversation: { status: string; messages: unknown[] }) {
		const failed = this.messages.at(-1)?.status === 'error'
		const shown = this.messages.filter((m) => m.status !== 'error').length
		if (conversation.status === 'Failed')
			return !failed || conversation.messages.length !== shown
		if (conversation.status !== 'Idle') return true
		// A question the server refused, such as over the limit, stays with its error
		return conversation.messages.length > shown - (failed ? 1 : 0)
	}

	private apply(conversation: any) {
		this.messages = conversation.messages.map(createMessage)
		this.allowDatabase = Boolean(conversation.allow_database_queries)
		this.allowBench = Boolean(conversation.allow_bench_access)
		this.grants = conversation.grants ?? []
		this.readOnly = Boolean(conversation.read_only)
		this.owner = conversation.owner ?? null
		this.context = conversation.context
		this.mergeFeedback(conversation.feedback)
		if (['Running', 'Waiting'].includes(conversation.status)) {
			this.resume(conversation)
		} else if (conversation.status === 'Failed') {
			// The server kept the question, so Retry asks for its answer again
			this.messages.push(
				createMessage({
					role: 'assistant',
					status: 'error',
					error: conversation.error,
				}),
			)
		}
	}

	// The last answer, whose replies the page offers while nothing else is on its way
	get lastAnswer() {
		const last = this.messages.at(-1)
		return last?.role === 'assistant' && last.status === 'done'
			? last
			: undefined
	}

	get isReplying() {
		return this.messages.at(-1)?.status === 'pending'
	}

	// The answer waits for the user to allow access; a new question is a no and goes on
	get isAsking() {
		const last = this.messages.at(-1)
		return last?.status === 'pending' && Boolean(last.progress?.asking)
	}

	// A question waits for a refresh, which would redraw over it
	get isBusy() {
		return (this.isReplying && !this.isAsking) || this.refreshing
	}

	// The answer can be stopped once the server has the chat
	get canStop() {
		return this.isReplying && Boolean(this.name) && !this.readOnly
	}

	async stop() {
		if (!this.canStop || this.stopping) return
		this.stopping = true
		try {
			await call('press.api.troubleshoot.stop_answer', {
				conversation: this.name,
			})
		} catch (error: any) {
			this.stopping = false
			toast.error(
				error?.messages?.join('\n') ||
					error?.message ||
					"Couldn't stop the answer",
			)
		}
	}

	send(content: string) {
		const text = content.trim()
		if (!text || this.isBusy) return
		if (this.isAsking) {
			// The server takes the question as a no to the request; this page stops waiting on it
			this.wait++
			this.messages.pop()
			this.accessRequest = null
		}
		this.messages.push(createMessage({ role: 'user', content: text }))
		this.updatedAt = new Date()
		this.reply(text)
	}

	retry() {
		if (this.refreshing || this.messages.at(-1)?.status !== 'error') return
		this.messages.pop()
		// The server keeps the question once it has a conversation, and retries its answer
		this.reply(this.name ? undefined : this.lastQuestion())
	}

	async setAllowDatabase(allow: boolean) {
		await this.setAccess('allowDatabase', 'set_database_queries', allow)
	}

	async setAllowBench(allow: boolean) {
		await this.setAccess('allowBench', 'set_bench_access', allow)
	}

	private async setAccess(
		key: 'allowDatabase' | 'allowBench',
		method: string,
		allow: boolean,
	) {
		const before = this[key]
		this[key] = allow
		// Before the first question, it goes to the server with the question
		if (!this.name) return
		try {
			await call(`press.api.troubleshoot.${method}`, {
				conversation: this.name,
				allow,
			})
		} catch (error) {
			this[key] = before
			throw error
		}
	}

	private pending() {
		this.messages.push(createMessage({ role: 'assistant', status: 'pending' }))
		// Read it back from the array so the updates go through the reactive proxy
		return this.messages.at(-1)!
	}

	private async resume(conversation: Poll) {
		const reply = this.pending()
		const wait = ++this.wait
		this.track(conversation)
		try {
			// Only the chat's own page fetches from GitHub for its paused answer
			const answer = await waitForAnswer(
				this.name!,
				(c) => this.track(c),
				!this.readOnly,
				() => wait === this.wait,
			)
			this.answered(reply, answer)
		} catch (error: any) {
			if (error instanceof Superseded) return
			reply.status = 'error'
			reply.error = error?.messages?.join('\n') || error?.message
		} finally {
			this.stopping = false
		}
	}

	private async reply(message?: string) {
		const reply = this.pending()
		const wait = ++this.wait
		try {
			const { conversation } = await call('press.api.troubleshoot.reply', {
				message,
				conversation: this.name,
				resource_type: this.resource?.doctype,
				resource: this.resource?.name,
				allow_database_queries: this.allowDatabase,
				allow_bench_access: this.allowBench,
				// Grants made before the first question; later ones save as they change
				grants: this.name ? undefined : this.grants,
				// So the model reads times such as "since 11am" in the user's time zone
				time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
			})
			this.name = conversation
			const answer = await waitForAnswer(
				conversation,
				(c) => this.track(c),
				true,
				() => wait === this.wait,
			)
			this.answered(reply, answer)
		} catch (error: any) {
			if (error instanceof Superseded) return
			reply.status = 'error'
			reply.error = error?.messages?.join('\n') || error?.message
			if (isConsentError(reply.error)) loadConsent()
		} finally {
			this.stopping = false
			// Each answer spends some of the team's monthly limit
			loadUsage()
		}
	}

	// Each answer, like each question, moves the chat up the history
	private answered(reply: Message, answer: Answer) {
		Object.assign(reply, { ...answer, status: 'done' })
		this.updatedAt = new Date()
	}

	// Each poll brings the context used so far, so the meter moves while Troubleshoot works.
	// A method, not an arrow field: called on the reactive proxy, its update reaches the page.
	private track(conversation: Poll) {
		this.context = conversation.context
		this.mergeFeedback(conversation.feedback)
		this.accessRequest =
			conversation.status === 'Waiting' && conversation.access_request?.length
				? conversation.access_request
				: null
		const reply = this.messages.at(-1)
		if (reply?.status === 'pending') reply.progress = progressOf(conversation)
	}

	// Stars save as soon as they're picked; the card shows them before the server answers
	async rate(stars: number) {
		const before = this.feedback.rating
		this.feedback.rating = stars
		this.feedback.dismissed = false
		try {
			await call('press.api.troubleshoot.rate_conversation', {
				name: this.name,
				rating: stars,
			})
		} catch (error) {
			this.feedback.rating = before
			throw error
		}
	}

	async saveFeedback(text: string) {
		await call('press.api.troubleshoot.save_feedback', {
			name: this.name,
			feedback: text,
		})
		this.feedback.text = text.trim()
	}

	async dismissFeedback() {
		this.feedback.dismissed = true
		await call('press.api.troubleshoot.dismiss_feedback', { name: this.name })
	}

	// Replaces the other sites and bench groups the chat may read
	async setGrants(grants: Grant[]) {
		if (!this.name) {
			this.grants = grants
			return
		}
		const result = await call('press.api.troubleshoot.set_access', {
			conversation: this.name,
			grants,
		})
		this.grants = result.grants
	}

	// Allows what the user ticked of Troubleshoot's request, or nothing, and lets the answer go on
	async answerAccessRequest(granted: Grant[]) {
		const result = await call('press.api.troubleshoot.answer_access_request', {
			conversation: this.name,
			grants: granted,
		})
		this.grants = result.grants
		this.accessRequest = null
		const reply = this.messages.at(-1)
		if (reply?.progress) reply.progress.asking = false
	}

	// What this page set wins: a poll sent before a click may answer after it
	private mergeFeedback(server?: Feedback) {
		if (!server) return
		this.feedback = {
			requested: this.feedback.requested || server.requested,
			rating: this.feedback.rating ?? server.rating,
			text: this.feedback.text || server.text,
			dismissed: this.feedback.dismissed || server.dismissed,
		}
	}

	private lastQuestion() {
		return this.messages.filter((message) => message.role === 'user').at(-1)
			?.content
	}
}

// A wait the page stopped, because a newer question took over the chat
class Superseded extends Error {}

async function waitForAnswer(
	name: string,
	onPoll: (conversation: Poll) => void,
	fetches = true,
	current: () => boolean = () => true,
): Promise<Answer> {
	let deadline = Date.now() + POLL_LIMIT_MS
	while (Date.now() < deadline) {
		await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS))
		if (!current()) throw new Superseded()
		const conversation = await call('press.api.troubleshoot.get_conversation', {
			name,
		})
		if (!current()) throw new Superseded()
		onPoll(conversation)
		if (conversation.status === 'Failed') {
			throw new Error(conversation.error || 'Troubleshoot could not answer')
		}
		if (conversation.status === 'Waiting' && conversation.access_request) {
			// The user decides in their own time, so the wait has no limit
			deadline = Date.now() + POLL_LIMIT_MS
		} else if (
			conversation.status === 'Waiting' &&
			fetches &&
			conversation.browser_fetches?.length
		) {
			// The answer waits for this browser to read GitHub for it
			await call('press.api.troubleshoot.submit_browser_fetches', {
				conversation: name,
				results: await fetchAll(conversation.browser_fetches),
			})
		} else if (!['Running', 'Waiting'].includes(conversation.status)) {
			return conversation.messages.at(-1)
		}
	}
	throw new Error('Troubleshoot is taking too long. Try again in a minute.')
}

function progressOf({
	status,
	progress,
	browser_fetches,
	access_request,
}: Poll): Progress | undefined {
	if (!progress) return undefined
	return {
		steps: progress.steps,
		// Server times are in the system time zone
		startedAt: dayjsLocal(progress.run_started).toDate(),
		waiting: status === 'Waiting' && Boolean(browser_fetches?.length),
		asking: status === 'Waiting' && Boolean(access_request?.length),
	}
}

function createMessage(message: Partial<Message>): Message {
	return { content: '', status: 'done', role: 'user', ...message, id: ++lastId }
}
