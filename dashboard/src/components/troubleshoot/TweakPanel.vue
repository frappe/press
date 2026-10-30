<template>
	<div
		class="fixed bottom-4 right-4 z-20 flex w-72 flex-col gap-3 rounded-lg border border-outline-gray-2 bg-surface-white p-3 shadow-lg"
		:class="{ '!w-fit': !open }"
	>
		<button
			class="flex items-center justify-between gap-3 text-sm font-medium text-ink-gray-8"
			@click="open = !open"
		>
			<span>Tweaks</span>
			<span class="text-xs font-normal text-ink-gray-5">
				{{ open ? 'Hide' : 'dev only' }}
			</span>
		</button>
		<template v-if="open">
			<div
				v-for="option in options"
				:key="option.key"
				class="flex flex-col gap-1"
			>
				<span class="text-xs text-ink-gray-6">{{ option.label }}</span>
				<TabButtons
					:buttons="option.values.map((value) => ({ label: titleCase(value), value }))"
					:modelValue="tweaks[option.key]"
					@update:modelValue="(value: string) => update(option.key, value)"
				/>
			</div>
		</template>
	</div>
</template>

<script setup lang="ts">
import { TabButtons } from 'frappe-ui'
import { ref } from 'vue'
import type { Tweaks } from './tweaks'

const tweaks = defineModel<Tweaks>({ required: true })
const open = ref(true)

const options: { key: keyof Tweaks; label: string; values: string[] }[] = [
	{ key: 'layout', label: 'Messages', values: ['bubbles', 'thread'] },
	{ key: 'width', label: 'Column', values: ['narrow', 'wide'] },
	{
		key: 'preview',
		label: 'Preview',
		values: ['live', 'sample', 'thinking', 'error'],
	},
]

function update(key: keyof Tweaks, value: string) {
	tweaks.value = { ...tweaks.value, [key]: value }
}

function titleCase(value: string) {
	return value.charAt(0).toUpperCase() + value.slice(1)
}
</script>
