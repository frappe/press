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
			class="flex flex-col gap-1.5 border-l border-outline-gray-2 py-1 pl-3 pt-2"
		>
			<li v-for="step in steps" :key="step.label" class="flex flex-col">
				<span class="text-ink-gray-8">{{ step.label }}</span>
				<span v-if="step.detail" class="text-ink-gray-5"
					>{{ step.detail }}</span
				>
			</li>
		</ol>
	</details>
</template>

<script setup lang="ts">
import type { Step } from './conversation'

defineProps<{ steps: Step[] }>()
</script>
