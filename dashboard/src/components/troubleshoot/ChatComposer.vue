<template>
	<div
		class="flex flex-col gap-1 rounded-2xl border border-outline-gray-2 bg-surface-white p-2 transition focus-within:border-outline-gray-4"
	>
		<textarea
			ref="textarea"
			v-model="text"
			rows="1"
			class="block max-h-52 w-full resize-none overflow-y-auto border-0 bg-transparent px-2 py-1.5 text-base leading-6 text-ink-gray-9 placeholder:text-ink-gray-4 focus:outline-none focus:ring-0"
			:placeholder
			@keydown="onKeydown"
		/>

		<div class="flex items-center justify-between gap-2">
			<ResourcePicker v-if="!resourceLocked" v-model="resource" class="w-64" />
			<span
				v-else-if="resource"
				class="truncate px-2 text-sm text-ink-gray-6"
				:title="resource.name"
			>
				{{ resourceLabel(resource) }}
			</span>
			<span v-else />
			<Tooltip
				v-if="resource?.doctype === 'Site'"
				:text="
					allowDatabase
						? 'Troubleshoot may run read-only queries on this site\'s database. Click to stop it.'
						: 'Let Troubleshoot run read-only queries on this site\'s database'
				"
			>
				<button
					type="button"
					class="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full border px-2.5 text-sm transition-colors duration-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-outline-gray-3"
					:class="
						allowDatabase
							? 'border-transparent bg-surface-blue-2 text-ink-blue-3 hover:bg-surface-blue-3'
							: 'border-outline-gray-2 text-ink-gray-6 hover:bg-surface-gray-2 hover:text-ink-gray-8 active:bg-surface-gray-3'
					"
					:aria-pressed="allowDatabase"
					@click="$emit('update:allowDatabase', !allowDatabase)"
				>
					<LucideDatabase class="size-3.5" />
					Database
				</button>
			</Tooltip>
			<span v-if="resource?.doctype === 'Site'" class="flex-1" />
			<Button
				variant="solid"
				class="!rounded-full"
				aria-label="Send"
				:disabled="!canSend"
				@click="submit"
			>
				<template #icon><LucideArrowUp class="size-4" /></template>
			</Button>
		</div>
	</div>
</template>

<script setup lang="ts">
import { Button, Tooltip } from 'frappe-ui'
import { computed, nextTick, ref, watch } from 'vue'
import { type Resource, resourceLabel } from './conversation'
import ResourcePicker from './ResourcePicker.vue'

const props = defineProps<{
	busy?: boolean
	placeholder?: string
	// The server reads the resource only with the first question
	resourceLocked?: boolean
	allowDatabase?: boolean
}>()
const emit = defineEmits<{
	send: [text: string]
	'update:allowDatabase': [allow: boolean]
}>()
const resource = defineModel<Resource | undefined>('resource')

const text = ref('')
const textarea = ref<HTMLTextAreaElement>()
const canSend = computed(() => !props.busy && text.value.trim() !== '')

watch(text, () => nextTick(resize))

function submit() {
	if (!canSend.value) return
	emit('send', text.value)
	text.value = ''
}

function onKeydown(event: KeyboardEvent) {
	// Enter sends, Shift+Enter adds a line, and IME composition keeps its Enter
	if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return
	event.preventDefault()
	submit()
}

function resize() {
	const element = textarea.value
	if (!element) return
	element.style.height = 'auto'
	element.style.height = `${element.scrollHeight}px`
}

function fill(value: string) {
	text.value = value
	textarea.value?.focus()
}

defineExpose({ fill, focus: () => textarea.value?.focus() })
</script>
