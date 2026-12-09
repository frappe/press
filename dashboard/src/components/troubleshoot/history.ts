import { reactive } from 'vue'
import dayjs from '@/utils/dayjs'
import { call } from './call'
import { Conversation, type PastConversation } from './conversation'

interface Group {
	label: string
	conversations: Conversation[]
}

class ConversationHistory {
	conversations: Conversation[] = []
	active = new Conversation()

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
		this.active.send(text)
		if (!this.conversations.includes(this.active))
			this.conversations.push(this.active)
	}

	start() {
		this.active = new Conversation()
	}

	open(conversation: Conversation) {
		this.active = conversation
		return conversation.load()
	}

	// The user's past conversations from the server, after the ones of this visit
	async load() {
		const rows: PastConversation[] = await call(
			'press.api.troubleshoot.get_conversations',
		)
		const known = new Set(this.conversations.map((c) => c.name))
		for (const row of rows) {
			if (!known.has(row.name)) this.conversations.push(Conversation.past(row))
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
