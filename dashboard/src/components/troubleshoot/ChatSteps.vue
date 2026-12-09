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
			class="flex flex-col gap-2.5 border-l border-outline-gray-2 py-1 pl-3 pt-2"
		>
			<li
				v-for="(view, index) in views"
				:key="index"
				class="flex flex-col gap-1"
				:title="view.call"
			>
				<span class="leading-tight text-ink-gray-8">{{ view.label }}</span>
				<span
					v-if="view.subject"
					class="line-clamp-2 break-words font-mono text-xs leading-4 text-ink-gray-5"
					>{{ view.subject }}</span
				>
			</li>
		</ol>
	</details>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { Step } from './conversation'
import { stepView } from './steps'

const props = defineProps<{ steps: Step[] }>()
const views = computed(() =>
	props.steps.map((step) => stepView(step.label, step.detail)),
)
</script>
