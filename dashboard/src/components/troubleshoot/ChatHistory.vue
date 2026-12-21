<template>
	<aside
		class="sticky top-0 hidden h-screen w-60 shrink-0 flex-col gap-4 overflow-y-auto border-r bg-surface-white px-2 pt-2 md:flex"
	>
		<Button variant="ghost" class="w-full !justify-start" @click="$emit('new')">
			<template #prefix><LucideSquarePen class="size-4" /></template>
			New chat
		</Button>

		<p
			v-if="!history.conversations.length"
			class="px-2 text-sm leading-5 text-ink-gray-5"
		>
			Your past investigations show up here.
		</p>

		<div
			v-for="group in history.groups"
			:key="group.label"
			class="flex flex-col gap-0.5"
		>
			<span class="px-2 pb-1 text-xs font-medium text-ink-gray-5">
				{{ group.label }}
			</span>
			<Tooltip
				v-for="conversation in group.conversations"
				:key="conversation.id"
				placement="right"
			>
				<template #content>
					<span class="flex max-w-72 flex-col gap-0.5 py-0.5">
						<span class="leading-snug">{{ conversation.title }}</span>
						<span class="opacity-70">Started {{ started(conversation) }}</span>
					</span>
				</template>
				<button
					class="flex items-center gap-2 rounded px-2 py-1.5 text-left text-sm transition-colors duration-100 focus:outline-none focus-visible:bg-surface-gray-2"
					:class="
						conversation === history.active
							? 'bg-surface-gray-3 text-ink-gray-9 active:bg-surface-gray-4'
							: 'text-ink-gray-7 hover:bg-surface-gray-2 hover:text-ink-gray-9 active:bg-surface-gray-4'
					"
					@click="$emit('open', conversation)"
				>
					<span class="flex min-w-0 flex-1 flex-col gap-1">
						<span class="truncate leading-tight">{{ conversation.title }}</span>
						<span
							v-if="conversation.resource"
							class="truncate text-2xs leading-tight text-ink-gray-5"
						>
							{{ resourceLabel(conversation.resource) }}
						</span>
					</span>
					<span
						v-if="conversation.isReplying"
						class="size-1.5 shrink-0 animate-pulse rounded-full bg-surface-gray-5"
						aria-label="Replying"
					/>
				</button>
			</Tooltip>
		</div>
		<!-- Lets the last chat scroll up into the lighter part of the fade over the usage bar -->
		<div
			v-if="history.conversations.length"
			class="h-[4vh] shrink-0"
			aria-hidden="true"
		/>

		<UsageBar />
	</aside>
</template>

<script setup lang="ts">
import { Button, Tooltip } from 'frappe-ui'
import dayjs from '@/utils/dayjs'
import { type Conversation, resourceLabel } from './conversation'
import { history } from './history'
import UsageBar from './UsageBar.vue'

defineEmits<{ new: []; open: [conversation: Conversation] }>()

function started(conversation: Conversation) {
	return dayjs(conversation.startedAt).format('D MMM YYYY, h:mm A')
}
</script>
