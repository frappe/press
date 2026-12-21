<template>
	<div v-if="message.role === 'user'" class="flex justify-end">
		<div
			class="max-w-[85%] whitespace-pre-wrap break-words rounded-2xl bg-surface-gray-2 px-4 py-2.5 text-base leading-6 text-ink-gray-9"
		>
			{{ message.content }}
		</div>
	</div>

	<div v-else class="flex gap-3">
		<div
			class="flex size-7 shrink-0 items-center justify-center rounded-full bg-surface-gray-2"
		>
			<LucideSparkles class="size-4 text-ink-gray-7" />
		</div>

		<div class="flex min-w-0 flex-1 flex-col gap-2 pt-0.5">
			<ChatSteps v-if="message.steps?.length" :steps="message.steps" />

			<ChatProgress
				v-if="
					message.status === 'pending' &&
					(message.progress?.steps.length || message.progress?.asking)
				"
				:progress="message.progress"
				:read-only="readOnly"
				:request="accessRequest"
				@review="$emit('reviewAccess')"
			/>
			<p
				v-else-if="message.status === 'pending'"
				class="ts-shimmer w-fit text-base leading-6 text-ink-gray-8"
			>
				Investigating…
			</p>

			<div
				v-else-if="message.status === 'error'"
				class="flex flex-col items-start gap-2"
			>
				<p class="text-base leading-6 text-ink-red-4">
					{{ message.error || "Couldn't get a reply." }}
				</p>
				<Button v-if="!readOnly" size="sm" @click="$emit('retry')">
					<template #prefix><LucideRotateCcw class="size-3.5" /></template>
					Retry
				</Button>
			</div>

			<p
				v-else-if="message.stopped"
				class="flex items-center gap-2 text-base leading-6 text-ink-gray-5"
			>
				<span class="block size-2.5 rounded-[2px] bg-current" />
				{{ readOnly ? 'The user stopped this answer.' : 'You stopped this answer.' }}
			</p>

			<!-- Keyed on the content, so a new answer reveals and a redraw of the same one doesn't -->
			<div
				v-else
				:key="message.content"
				class="ts-reveal prose prose-sm max-w-none text-base leading-6 text-ink-gray-9 prose-p:my-2 prose-p:text-ink-gray-9 prose-ol:my-2 prose-ul:my-2 prose-li:my-0.5 prose-code:font-medium prose-code:before:content-none prose-code:after:content-none [&>*:first-child]:mt-0"
				v-html="html"
			/>
			<TicketDraft
				v-if="message.status === 'done' && message.ticket && conversation"
				:conversation="conversation"
				:ticket="message.ticket"
				:read-only="readOnly"
			/>
			<TicketReplyDraft
				v-if="message.status === 'done' && message.ticket_reply && conversation"
				:conversation="conversation"
				:reply="message.ticket_reply"
				:read-only="readOnly"
			/>
		</div>
	</div>
</template>

<script setup lang="ts">
import { Button } from 'frappe-ui'
import { computed } from 'vue'
import ChatProgress from './ChatProgress.vue'
import ChatSteps from './ChatSteps.vue'
import type { AccessRequestRow, Message } from './conversation'
import { renderMarkdown } from './markdown'
import TicketDraft from './TicketDraft.vue'
import TicketReplyDraft from './TicketReplyDraft.vue'

const props = defineProps<{
	message: Message
	// The conversation's name on the server, which a ticket or reply draft is sent against
	conversation?: string
	readOnly?: boolean
	accessRequest?: AccessRequestRow[] | null
}>()
defineEmits<{ retry: []; reviewAccess: [] }>()

const html = computed(() => renderMarkdown(props.message.content))
</script>

<style src="./motion.css"></style>
