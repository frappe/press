<template>
	<Tooltip :text="checked ? on : off">
		<label
			class="inline-flex h-7 shrink-0 cursor-pointer select-none items-center gap-2 whitespace-nowrap rounded-full border border-outline-gray-2 px-2.5 text-sm transition-colors duration-100 hover:bg-surface-gray-2 active:bg-surface-gray-3 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-outline-gray-3"
			:class="checked ? 'text-ink-gray-8' : 'text-ink-gray-6'"
		>
			<input
				type="checkbox"
				class="size-3.5 rounded-sm border-outline-gray-4 bg-surface-white text-ink-gray-9 focus:ring-0 focus:ring-offset-0"
				:checked
				@change="toggle($event.target as HTMLInputElement)"
			/>
			<span class="sm:hidden">{{ short || label }}</span>
			<span class="hidden sm:inline">{{ label }}</span>
		</label>
	</Tooltip>
</template>

<script setup lang="ts">
import { Tooltip } from 'frappe-ui'

// A switch under the chat box that lets Troubleshoot use a group of tools
const props = defineProps<{
	label: string
	// Shown instead of the label on a narrow screen
	short?: string
	checked?: boolean
	on: string
	off: string
}>()
const emit = defineEmits<{ 'update:checked': [checked: boolean] }>()

// The box shows what's saved until the parent takes the change, as a change can wait on a confirmation
function toggle(input: HTMLInputElement) {
	const wanted = input.checked
	input.checked = Boolean(props.checked)
	emit('update:checked', wanted)
}
</script>
