<template>
	<div
		class="flex flex-col gap-1 rounded-2xl border border-outline-gray-2 bg-surface-white p-2 shadow-sm transition focus-within:border-outline-gray-4"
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
			<LinkControl
				v-model="site"
				class="w-56"
				size="sm"
				variant="subtle"
				placeholder="Pick a site"
				:options="{ doctype: 'Site', filters: { status: ['!=', 'Archived'] } }"
			/>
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
import { Button } from 'frappe-ui'
import { computed, nextTick, ref, watch } from 'vue'
import LinkControl from '@/components/LinkControl.vue'

const props = defineProps<{ busy?: boolean; placeholder?: string }>()
const emit = defineEmits<{ send: [text: string] }>()
const site = defineModel<string | undefined>('site')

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
