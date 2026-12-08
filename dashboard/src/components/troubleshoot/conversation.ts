import { call } from 'frappe-ui'
import { isConsentError, loadConsent } from './consent'
import { loadUsage } from './usage'

export type Role = 'user' | 'assistant'
export type MessageStatus = 'pending' | 'done' | 'error'

export interface Step {
	label: string
	detail?: string
}

// A support ticket the assistant drafted; the user edits and files it
export interface Ticket {
	draft: string
	subject: string
	description: string
	fields: Record<string, unknown>
	filed: string | null
}

export interface Message {
	id: number
	role: Role
	content: string
	status: MessageStatus
	steps?: Step[]
	ticket?: Ticket | null
	error?: string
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

interface Answer {
	content: string
	steps: Step[]
	ticket: Ticket | null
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
	updatedAt: Date

	constructor(messages: MessageInput[] = [], updatedAt = new Date()) {
		this.messages = messages.map(createMessage)
		this.updatedAt = updatedAt
	}

	get title() {
		return (
			this.messages.find((message) => message.role === 'user')?.content ??
			'New chat'
		)
	}

	get isEmpty() {
		return this.messages.length === 0
	}

	get isReplying() {
		return this.messages.at(-1)?.status === 'pending'
	}

	send(content: string) {
		const text = content.trim()
		if (!text || this.isReplying) return
		this.messages.push(createMessage({ role: 'user', content: text }))
		this.updatedAt = new Date()
		this.reply(text)
	}

	retry() {
		if (this.messages.at(-1)?.status !== 'error') return
		this.messages.pop()
		// The server keeps the question once it has a conversation, and retries its answer
		this.reply(this.name ? undefined : this.lastQuestion())
	}

	async setAllowDatabase(allow: boolean) {
		const before = this.allowDatabase
		this.allowDatabase = allow
		// Before the first question, it goes to the server with the question
		if (!this.name) return
		try {
			await call('press.api.troubleshoot.set_database_queries', {
				conversation: this.name,
				allow,
			})
		} catch (error) {
			this.allowDatabase = before
			throw error
		}
	}

	private async reply(message?: string) {
		this.messages.push(createMessage({ role: 'assistant', status: 'pending' }))
		// Read it back from the array so the updates below go through the reactive proxy
		const reply = this.messages.at(-1)!
		try {
			const { conversation } = await call('press.api.troubleshoot.reply', {
				message,
				conversation: this.name,
				resource_type: this.resource?.doctype,
				resource: this.resource?.name,
				allow_database_queries: this.allowDatabase,
			})
			this.name = conversation
			const answer = await waitForAnswer(conversation)
			Object.assign(reply, { ...answer, status: 'done' })
		} catch (error: any) {
			reply.status = 'error'
			reply.error = error?.messages?.join('\n') || error?.message
			if (isConsentError(reply.error)) loadConsent()
		} finally {
			// Each answer spends some of the team's monthly limit
			loadUsage()
		}
	}

	private lastQuestion() {
		return this.messages.filter((message) => message.role === 'user').at(-1)
			?.content
	}
}

async function waitForAnswer(name: string): Promise<Answer> {
	const deadline = Date.now() + POLL_LIMIT_MS
	while (Date.now() < deadline) {
		await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS))
		const conversation = await call('press.api.troubleshoot.get_conversation', {
			name,
		})
		if (conversation.status === 'Failed') {
			throw new Error(conversation.error || 'Troubleshoot could not answer')
		}
		if (conversation.status !== 'Running') {
			return conversation.messages.at(-1)
		}
	}
	throw new Error('Troubleshoot is taking too long. Try again in a minute.')
}

function createMessage(message: Partial<Message>): Message {
	return { content: '', status: 'done', role: 'user', ...message, id: ++lastId }
}
