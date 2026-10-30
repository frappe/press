import { reactive } from 'vue'
import dayjs from '@/utils/dayjs'
import { Conversation, type MessageInput } from './conversation'

export interface PastConversation {
	messages: MessageInput[]
	updatedAt: Date
}

interface Group {
	label: string
	conversations: Conversation[]
}

// Kept for the browser session only, until the backend stores conversations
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
	}

	replace(past: PastConversation[], active: MessageInput[]) {
		this.conversations = past.map(
			({ messages, updatedAt }) => new Conversation(messages, updatedAt),
		)
		this.active = new Conversation(active)
		this.conversations.push(this.active)
	}

	clear() {
		this.conversations = []
		this.start()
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
