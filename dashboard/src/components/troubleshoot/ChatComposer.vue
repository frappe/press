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

		<!-- The picked resource gives way with an ellipsis, so the switches and Send always fit -->
		<div class="flex min-w-0 items-center gap-2">
			<ResourcePicker
				v-if="!resourceLocked"
				v-model="resource"
				class="w-64 min-w-28 shrink"
			/>
			<span
				v-else-if="resource"
				class="min-w-0 truncate px-2 text-sm text-ink-gray-6"
				:title="resourceLabel(resource)"
			>
				{{ resourceLabel(resource) }}
			</span>
			<AccessToggle
				v-if="resource?.doctype === 'Site'"
				label="Site Database Access"
				short="Database"
				:checked="allowDatabase"
				on="Troubleshoot may run read-only queries on this site's database"
				off="Let Troubleshoot run read-only queries on this site's database"
				@update:checked="$emit('update:allowDatabase', $event)"
			/>
			<AccessToggle
				label="Bench Access"
				short="Bench"
				:checked="allowBench"
				on="Troubleshoot may read bench code, storage, logs and processes"
				off="Let Troubleshoot read bench code, storage, logs and processes"
				@update:checked="$emit('update:allowBench', $event)"
			/>
			<div class="ml-auto flex shrink-0 items-center gap-2">
				<ContextMeter v-if="context?.used" :context="context" />
				<!-- While Troubleshoot answers, Stop takes Send's place -->
				<Tooltip v-if="stoppable" text="Stop answering">
					<Button
						variant="solid"
						class="!rounded-full"
						aria-label="Stop"
						:loading="stopping"
						@click="$emit('stop')"
					>
						<template #icon>
							<span class="block size-2.5 rounded-[2px] bg-current" />
						</template>
					</Button>
				</Tooltip>
				<Button
					v-else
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
	</div>
</template>

<script setup lang="ts">
import { Button, Tooltip } from 'frappe-ui'
import { computed, nextTick, ref, watch } from 'vue'
import AccessToggle from './AccessToggle.vue'
import ContextMeter from './ContextMeter.vue'
import { type ContextUsage, type Resource, resourceLabel } from './conversation'
import ResourcePicker from './ResourcePicker.vue'

const props = defineProps<{
	busy?: boolean
	placeholder?: string
	// The server reads the resource only with the first question
	resourceLocked?: boolean
	allowDatabase?: boolean
	allowBench?: boolean
	// Shown once the chat has an answer, next to Send
	context?: ContextUsage
	// An answer is running: Stop shows in Send's place
	stoppable?: boolean
	stopping?: boolean
}>()
const emit = defineEmits<{
	send: [text: string]
	stop: []
	'update:allowDatabase': [allow: boolean]
	'update:allowBench': [allow: boolean]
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
