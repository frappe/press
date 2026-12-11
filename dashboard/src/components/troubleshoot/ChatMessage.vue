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
				v-if="message.status === 'pending' && message.progress?.steps.length"
				:progress="message.progress"
			/>
			<p
				v-else-if="message.status === 'pending'"
				class="shimmer text-base leading-6 text-ink-gray-8"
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
				<Button size="sm" @click="$emit('retry')">
					<template #prefix><LucideRotateCcw class="size-3.5" /></template>
					Retry
				</Button>
			</div>

			<div
				v-else
				class="prose prose-sm max-w-none text-base leading-6 text-ink-gray-9 prose-p:my-2 prose-p:text-ink-gray-9 prose-ol:my-2 prose-ul:my-2 prose-li:my-0.5 prose-code:font-medium prose-code:before:content-none prose-code:after:content-none [&>*:first-child]:mt-0"
				v-html="html"
			/>
			<TicketDraft
				v-if="message.status === 'done' && message.ticket && conversation"
				:conversation="conversation"
				:ticket="message.ticket"
			/>
		</div>
	</div>
</template>

<script setup lang="ts">
import { Button } from 'frappe-ui'
import { computed } from 'vue'
import ChatProgress from './ChatProgress.vue'
import ChatSteps from './ChatSteps.vue'
import type { Message } from './conversation'
import { renderMarkdown } from './markdown'
import TicketDraft from './TicketDraft.vue'

const props = defineProps<{
	message: Message
	// The conversation's name on the server, which a ticket draft files against
	conversation?: string
}>()
defineEmits<{ retry: [] }>()

const html = computed(() => renderMarkdown(props.message.content))
</script>

<style scoped>
/* A bright band sweeps across dimmed text; a mask keeps it theme-agnostic */
.shimmer {
	width: fit-content;
	mask-image: linear-gradient(90deg, #0008 40%, #000 50%, #0008 60%);
	mask-size: 200% 100%;
	-webkit-mask-image: linear-gradient(90deg, #0008 40%, #000 50%, #0008 60%);
	-webkit-mask-size: 200% 100%;
	animation: shimmer 1.8s linear infinite;
}

@keyframes shimmer {
	from {
		mask-position: 100% 0;
		-webkit-mask-position: 100% 0;
	}
	to {
		mask-position: -100% 0;
		-webkit-mask-position: -100% 0;
	}
}

@media (prefers-reduced-motion: reduce) {
	.shimmer {
		animation: none;
	}
}
</style>
