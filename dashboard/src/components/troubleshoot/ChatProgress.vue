<template>
	<div class="flex flex-col gap-1.5 text-sm leading-5">
		<TransitionGroup tag="ol" name="ts-step" class="flex flex-col gap-1.5">
			<li
				v-for="(step, index) in progress.steps"
				:key="index"
				class="flex items-start gap-2"
				:class="step.state === 'done' ? 'text-ink-gray-6' : 'text-ink-gray-8'"
			>
				<span
					v-if="step.kind === 'note'"
					class="line-clamp-3 min-w-0 whitespace-pre-wrap break-words pl-6 text-ink-gray-7"
					>{{ step.detail }}</span
				>
				<LucideCheck
					v-else-if="step.state === 'done'"
					class="mt-0.5 size-4 shrink-0 text-ink-green-3"
				/>
				<LucideLoaderCircle
					v-else
					class="mt-0.5 size-4 shrink-0 animate-spin text-ink-gray-5 motion-reduce:animate-none"
				/>
				<span
					v-if="step.kind !== 'note'"
					class="min-w-0 break-words"
					:class="{ 'ts-shimmer': step.state === 'running' }"
					>{{ text(step) }}</span
				>
			</li>
		</TransitionGroup>
		<div
			v-if="progress.asking"
			class="flex flex-col gap-3 rounded-lg border border-outline-gray-2 p-4"
		>
			<div
				class="flex items-center gap-2 text-base font-medium text-ink-gray-8"
			>
				<LucideShieldQuestion class="size-4" />
				Troubleshoot asks to read more
			</div>
			<p v-if="asked" class="text-p-base text-ink-gray-8">{{ asked }}</p>
			<p v-if="readOnly" class="text-p-sm text-ink-gray-6">
				Waiting for the user to allow it.
			</p>
			<div v-else class="flex items-center justify-between gap-3">
				<p class="text-p-sm text-ink-gray-6">
					It goes on without it in 2 minutes, or when you ask something else.
				</p>
				<Button variant="solid" @click="$emit('review')">
					<template #prefix><LucideShieldCheck class="size-4" /></template>
					Review access
				</Button>
			</div>
		</div>
		<p class="flex items-center gap-1.5 text-ink-gray-5">
			<span v-if="status" class="ts-shimmer">{{ status }}</span>
			<span v-if="status && elapsed" aria-hidden="true">·</span>
			<span class="text-xs tabular-nums">{{ elapsed }}</span>
		</p>
	</div>
</template>

<script setup lang="ts">
import { useNow } from '@vueuse/core'
import { Button } from 'frappe-ui'
import { computed } from 'vue'
import { titleOf } from './access'
import type { AccessRequestRow, Progress, ProgressStep } from './conversation'
import { progressLabel } from './steps'

const props = defineProps<{
	progress: Progress
	readOnly?: boolean
	// What Troubleshoot asks for, when this page has the request
	request?: AccessRequestRow[] | null
}>()
defineEmits<{ review: [] }>()
const now = useNow({ interval: 1000 })

// What Troubleshoot does between tool calls: reads GitHub for one, or reads their results
const status = computed(() => {
	if (props.progress.asking) return ''
	if (props.progress.waiting) return 'Reading GitHub…'
	const running = props.progress.steps.some((step) => step.state === 'running')
	return running ? '' : 'Thinking…'
})

// One line for the card, such as "Bench access to Production Bench"
const asked = computed(() =>
	(props.request ?? [])
		.map((row) => {
			const kinds = [row.database && 'Database', row.bench && 'Bench'].filter(
				Boolean,
			)
			const what = kinds.join(' and ')
			return `${what} access to ${titleOf(row.resource_type, row.resource)}`
		})
		.join(', '),
)

function text(step: ProgressStep) {
	const label = progressLabel(step.label, step.detail)
	return step.state === 'running' ? `${label}…` : label
}

const elapsed = computed(() => {
	const seconds = Math.max(
		0,
		Math.floor(
			(now.value.getTime() - props.progress.startedAt.getTime()) / 1000,
		),
	)
	const minutes = Math.floor(seconds / 60)
	return minutes ? `${minutes}m ${seconds % 60}s` : `${seconds}s`
})
</script>

<style src="./motion.css"></style>
