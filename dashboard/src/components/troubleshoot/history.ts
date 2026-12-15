import { reactive } from 'vue'
import dayjs, { dayjsLocal } from '@/utils/dayjs'
import { call } from './call'
import { Conversation, type PastConversation } from './conversation'

interface Group {
	label: string
	conversations: Conversation[]
}

class ConversationHistory {
	conversations: Conversation[] = []
	active = new Conversation()
	private loading: Promise<void> | undefined

	get groups(): Group[] {
		const groups: Group[] = []
		for (const conversation of this.sorted()) {
			const label = groupLabel(conversation.updatedAt)
			if (groups.at(-1)?.label !== label)
				groups.push({ label, conversations: [] })
			groups.at(-1)!.conversations.push(conversation)
		}
		return groups
	}

	send(text: string) {
		if (!this.conversations.includes(this.active)) {
			this.active.startedAt = new Date()
			this.conversations.push(this.active)
		}
		this.active.send(text)
	}

	start() {
		this.active = new Conversation()
	}

	open(conversation: Conversation) {
		this.active = conversation
		// Through the reactive copy: a chat not in the list isn't one yet, and its load would go unseen
		return this.active.load()
	}

	// A chat named in the URL, which may be older than the listed ones
	async openByName(name: string) {
		if (this.active.name === name) return
		await this.loading?.catch(() => {})
		const listed = this.conversations.find((c) => c.name === name)
		const conversation =
			listed ??
			Conversation.past({
				name,
				title: '',
				resource_type: null,
				resource: null,
				resource_title: null,
				creation: new Date().toISOString(),
				modified: new Date().toISOString(),
			})
		return this.open(conversation)
	}

	load() {
		this.loading = this.fetch()
		return this.loading
	}

	// The user's past conversations from the server, after the ones of this visit.
	// A listed one takes the server's last change, as another tab may have moved it on.
	private async fetch() {
		const rows: PastConversation[] = await call(
			'press.api.troubleshoot.get_conversations',
		)
		const listed = new Map(this.conversations.map((c) => [c.name, c]))
		for (const row of rows) {
			const conversation = listed.get(row.name)
			if (conversation)
				conversation.updatedAt = dayjsLocal(row.modified).toDate()
			else this.conversations.push(Conversation.past(row))
		}
	}

	private sorted() {
		return [...this.conversations].sort(
			(a, b) => b.updatedAt.getTime() - a.updatedAt.getTime(),
		)
	}
}

export const history = reactive(
	new ConversationHistory(),
) as ConversationHistory

function groupLabel(date: Date) {
	const days = dayjs().startOf('day').diff(dayjs(date).startOf('day'), 'day')
	if (days === 0) return 'Today'
	if (days === 1) return 'Yesterday'
	if (days < 7) return 'Previous 7 days'
	return 'Older'
}
