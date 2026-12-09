<template>
	<details class="group text-sm">
		<summary
			class="flex w-fit cursor-pointer list-none items-center gap-1 rounded text-ink-gray-6 hover:text-ink-gray-8 [&::-webkit-details-marker]:hidden"
		>
			<span
				>Checked {{ steps.length }}
				{{ steps.length === 1 ? 'source' : 'sources' }}</span
			>
			<LucideChevronRight class="size-3.5 transition group-open:rotate-90" />
		</summary>

		<ol
			class="flex flex-col gap-2 border-l border-outline-gray-2 py-1 pl-3 pt-2 font-mono text-xs leading-5"
		>
			<li
				v-for="(step, index) in steps"
				:key="index"
				class="break-words text-ink-gray-5"
			>
				<span class="font-semibold text-ink-gray-8"
					>{{ step.label }}</span
				>({{ callArguments(step.detail) }})
			</li>
		</ol>
	</details>
</template>

<script setup lang="ts">
import type { Step } from './conversation'

defineProps<{ steps: Step[] }>()

// The model sends a tool's arguments as JSON; show them as name="value" pairs
function callArguments(detail?: string): string {
	if (!detail) return ''
	try {
		const args = JSON.parse(detail)
		if (!args || typeof args !== 'object' || Array.isArray(args)) return detail
		return Object.entries(args)
			.map(([name, value]) => `${name}=${JSON.stringify(value)}`)
			.join(', ')
	} catch {
		return detail
	}
}
</script>
