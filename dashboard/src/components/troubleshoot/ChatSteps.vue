<template>
	<details class="group text-sm">
		<summary
			class="flex w-fit cursor-pointer list-none items-center gap-1 rounded text-ink-gray-6 hover:text-ink-gray-8 [&::-webkit-details-marker]:hidden"
		>
			<span>{{ summary }}</span>
			<LucideChevronRight class="size-3.5 transition group-open:rotate-90" />
		</summary>

		<ol
			class="flex flex-col gap-2 border-l border-outline-gray-2 py-1 pl-3 pt-2"
		>
			<li v-for="(step, index) in steps" :key="index">
				<p
					v-if="step.kind === 'thought'"
					class="whitespace-pre-wrap break-words text-sm italic leading-5 text-ink-gray-6"
				>
					{{ step.detail }}
				</p>
				<p v-else class="break-words font-mono text-xs leading-5">
					<span class="font-semibold text-ink-gray-8"
						>{{ view(step).label }}</span
					>
					<span class="text-ink-gray-5">{{ view(step).args }}</span>
				</p>
			</li>
		</ol>
	</details>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { Step } from './conversation'
import { stepView } from './steps'

const props = defineProps<{ steps: Step[] }>()

// Counts the tool calls; an answer that only thought says so
const summary = computed(() => {
	const sources = props.steps.filter((step) => step.kind !== 'thought').length
	if (!sources) return 'Thought it through'
	return `Checked ${sources} ${sources === 1 ? 'source' : 'sources'}`
})

function view(step: Step) {
	return stepView(step.label, step.detail)
}
</script>
