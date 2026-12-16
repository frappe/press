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
				v-if="resource"
				label="Site Database Access"
				short="Database"
				:checked="allowDatabase"
				:on="`Troubleshoot may run read-only queries on ${databaseOf}`"
				:off="`Let Troubleshoot run read-only queries on ${databaseOf}`"
				@update:checked="$emit('update:allowDatabase', $event)"
			/>
			<AccessToggle
				v-if="resource"
				label="Bench Access"
				short="Bench"
				:checked="allowBench"
				:on="`Troubleshoot may read ${benchOf}`"
				:off="`Let Troubleshoot read ${benchOf}`"
				@update:checked="$emit('update:allowBench', $event)"
			/>
			<Tooltip text="What Troubleshoot may read in this chat">
				<button
					class="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full border border-outline-gray-2 px-2.5 text-sm text-ink-gray-6 transition-colors duration-100 hover:bg-surface-gray-2 hover:text-ink-gray-8 focus:outline-none focus-visible:ring-2 focus-visible:ring-outline-gray-3"
					@click="$emit('openAccess')"
				>
					<LucideShieldCheck class="size-3.5" />
					<span class="hidden sm:inline">Access</span>
					<span
						v-if="grants"
						class="rounded-full bg-surface-gray-3 px-1.5 text-xs tabular-nums text-ink-gray-7"
						>+{{ grants }}</span
					>
				</button>
			</Tooltip>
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
	// How many other sites and bench groups the chat may read
	grants?: number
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
	openAccess: []
}>()
const resource = defineModel<Resource | undefined>('resource')

const text = ref('')
// What each switch covers for the picked site, bench group or server
const databaseOf = computed(
	() =>
		({
			Site: "this site's database",
			'Release Group': 'the database of each site in this bench group',
			Server: 'the database of each site on this server',
		})[resource.value?.doctype ?? 'Site'],
)
const benchOf = computed(
	() =>
		({
			Site: "this site's logs, and its bench's code, disk usage and processes",
			'Release Group':
				"this bench group's benches and sites: code, disk usage, logs and processes",
			Server:
				'the benches and sites on this server: code, disk usage, logs and processes',
		})[resource.value?.doctype ?? 'Site'],
)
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
