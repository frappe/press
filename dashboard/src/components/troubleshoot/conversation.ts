import { call } from 'frappe-ui'

export type Role = 'user' | 'assistant'
export type MessageStatus = 'pending' | 'done' | 'error'

export interface Step {
	label: string
	detail?: string
}

export interface Message {
	id: number
	role: Role
	content: string
	status: MessageStatus
	steps?: Step[]
	error?: string
}

export type MessageInput = Omit<Message, 'id'>

let lastId = 0

export class Conversation {
	id = ++lastId
	messages: Message[]
	site: string | undefined = undefined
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
		this.reply()
	}

	retry() {
		if (this.messages.at(-1)?.status !== 'error') return
		this.messages.pop()
		this.reply()
	}

	private async reply() {
		this.messages.push(createMessage({ role: 'assistant', status: 'pending' }))
		// Read it back from the array so the updates below go through the reactive proxy
		const reply = this.messages.at(-1)!
		try {
			const response = await call('press.api.troubleshoot.reply', {
				site: this.site,
				messages: this.history(),
			})
			Object.assign(reply, { ...response, status: 'done' })
		} catch (error: any) {
			reply.status = 'error'
			reply.error = error?.messages?.join('\n') || error?.message
		}
	}

	private history() {
		return this.messages
			.filter((message) => message.status === 'done')
			.map(({ role, content }) => ({ role, content }))
	}
}

function createMessage(message: Partial<Message>): Message {
	return { content: '', status: 'done', role: 'user', ...message, id: ++lastId }
}
