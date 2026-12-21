<template>
	<div class="flex flex-col gap-3 rounded-lg border border-outline-gray-2 p-4">
		<div class="flex items-center gap-2 text-base font-medium text-ink-gray-8">
			<LucideMessageSquareReply class="size-4" />
			{{ sent ? 'Reply added' : 'Reply draft' }}
			to ticket {{ reply.ticket }}
		</div>
		<p class="truncate text-p-base text-ink-gray-8" :title="reply.subject">
			{{ reply.subject }}
		</p>

		<div v-if="sent" class="flex items-center justify-between gap-3">
			<p class="text-p-sm text-ink-gray-6">
				Added to the ticket's thread for Frappe Cloud support.
			</p>
			<Button :link="sent">
				<template #suffix><LucideExternalLink class="size-3.5" /></template>
				View ticket
			</Button>
		</div>
		<p v-else-if="readOnly" class="text-p-sm text-ink-gray-6">
			Drafted by Troubleshoot. The user hasn't sent it.
		</p>
		<div v-else class="flex items-center justify-between gap-3">
			<p class="text-p-sm text-ink-gray-6">
				Troubleshoot drafted this to add to your ticket. Review it, change
				anything, then send it.
			</p>
			<Button variant="solid" @click="open = true">
				<template #prefix><LucideSend class="size-4" /></template>
				Review and send
			</Button>
		</div>

		<Dialog
			v-model="open"
			:options="{ title: `Reply to ticket ${reply.ticket}`, size: '2xl' }"
		>
			<template #body-content>
				<div class="flex flex-col gap-3">
					<FormControl
						v-model="message"
						type="textarea"
						label="Message"
						:rows="12"
						:maxlength="10000"
					/>
					<p class="text-p-sm text-ink-gray-6">
						It goes on the ticket's thread from Troubleshoot's support account,
						and reopens the ticket for support. A line after it gives your email
						and a link to this chat, so support can read it.
					</p>
					<p v-if="sendError" role="alert" class="text-p-sm text-ink-red-4">
						{{ sendError }}
					</p>
				</div>
			</template>
			<template #actions>
				<Button
					class="w-full"
					variant="solid"
					:loading="sending"
					:disabled="!message.trim()"
					@click="send"
				>
					<template #prefix><LucideSend class="size-4" /></template>
					Add to the ticket
				</Button>
			</template>
		</Dialog>
	</div>
</template>

<script setup lang="ts">
import { Button, Dialog, FormControl } from 'frappe-ui'
import { ref } from 'vue'
import { toast } from 'vue-sonner'
import { call } from './call'
import type { TicketReply } from './conversation'

const props = defineProps<{
	conversation: string
	reply: TicketReply
	// Staff reading the chat see the draft, and only its owner can send it
	readOnly?: boolean
}>()

const message = ref(props.reply.message)
const sent = ref(props.reply.sent)
const sending = ref(false)
// Shown in the dialog: a toast fades while the form stays open
const sendError = ref('')
const open = ref(false)

async function send() {
	sending.value = true
	sendError.value = ''
	try {
		const { ticket } = await call('press.api.troubleshoot.send_ticket_reply', {
			conversation: props.conversation,
			draft: props.reply.draft,
			message: message.value,
		})
		sent.value = ticket
		open.value = false
		toast.success(`Added to ticket ${props.reply.ticket}`)
	} catch (error: any) {
		sendError.value =
			error?.messages?.join('\n') || error?.message || 'Could not add the reply'
	} finally {
		sending.value = false
	}
}
</script>
