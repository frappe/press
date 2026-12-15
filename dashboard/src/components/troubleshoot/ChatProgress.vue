<template>
	<div class="flex flex-col gap-1.5 text-sm leading-5">
		<TransitionGroup tag="ol" name="ts-step" class="flex flex-col gap-1.5">
			<li
				v-for="(step, index) in progress.steps"
				:key="index"
				class="flex items-start gap-2"
				:class="step.state === 'done' ? 'text-ink-gray-6' : 'text-ink-gray-8'"
			>
				<template v-if="step.kind === 'thought'">
					<LucideBrain class="mt-0.5 size-4 shrink-0 text-ink-gray-5" />
					<span
						class="line-clamp-4 min-w-0 whitespace-pre-wrap break-words italic"
						>{{ step.detail }}</span
					>
				</template>
				<LucideCheck
					v-else-if="step.state === 'done'"
					class="mt-0.5 size-4 shrink-0 text-ink-green-3"
				/>
				<LucideLoaderCircle
					v-else
					class="mt-0.5 size-4 shrink-0 animate-spin text-ink-gray-5 motion-reduce:animate-none"
				/>
				<span
					v-if="step.kind !== 'thought'"
					class="min-w-0 break-words"
					:class="{ 'ts-shimmer': step.state === 'running' }"
					>{{ text(step) }}</span
				>
			</li>
		</TransitionGroup>
		<div
			v-if="progress.asking"
			class="flex flex-wrap items-center gap-2 rounded-md bg-surface-blue-2 px-3 py-2 text-ink-gray-8"
		>
			<LucideShieldQuestion class="size-4 shrink-0 text-ink-blue-3" />
			<span class="flex flex-col">
				<span
					>{{ readOnly
						? 'Waiting for the user to allow access'
						: 'Troubleshoot is waiting for you to allow access' }}</span
				>
				<span class="text-p-sm text-ink-gray-6">
					It goes on without it in 2 minutes, or when you ask something else.
				</span>
			</span>
			<Button
				v-if="!readOnly"
				size="sm"
				class="ml-auto"
				@click="$emit('review')"
			>
				Review
			</Button>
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
import type { Progress, ProgressStep } from './conversation'
import { progressLabel } from './steps'

const props = defineProps<{ progress: Progress; readOnly?: boolean }>()
defineEmits<{ review: [] }>()
const now = useNow({ interval: 1000 })

// What Troubleshoot does between tool calls: reads GitHub for one, or reads their results
const status = computed(() => {
	if (props.progress.asking) return ''
	if (props.progress.waiting) return 'Reading GitHub…'
	const running = props.progress.steps.some((step) => step.state === 'running')
	return running ? '' : 'Thinking…'
})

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
