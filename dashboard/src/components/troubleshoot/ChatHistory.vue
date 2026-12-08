<template>
	<aside
		class="sticky top-0 hidden h-screen w-60 shrink-0 flex-col gap-4 overflow-y-auto border-r bg-surface-white p-2 md:flex"
	>
		<Button class="w-full !justify-start" @click="$emit('new')">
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
			<button
				v-for="conversation in group.conversations"
				:key="conversation.id"
				class="flex items-center gap-2 rounded px-2 py-1.5 text-left text-sm transition"
				:class="
					conversation === history.active
						? 'bg-surface-gray-2 text-ink-gray-9'
						: 'text-ink-gray-7 hover:bg-surface-gray-1'
				"
				:title="conversation.title"
				@click="$emit('open', conversation)"
			>
				<span class="flex min-w-0 flex-1 flex-col">
					<span class="truncate">{{ conversation.title }}</span>
					<span
						v-if="conversation.resource"
						class="truncate text-xs text-ink-gray-5"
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
		</div>

		<UsageBar />
	</aside>
</template>

<script setup lang="ts">
import { Button } from 'frappe-ui'
import { type Conversation, resourceLabel } from './conversation'
import { history } from './history'
import UsageBar from './UsageBar.vue'

defineEmits<{ new: []; open: [conversation: Conversation] }>()
</script>
