<template>
	<Tooltip :text="details">
		<div
			class="flex h-7 shrink-0 items-center gap-1.5 px-1 text-xs tabular-nums text-ink-gray-5"
			role="meter"
			aria-label="Context used"
			aria-valuemin="0"
			aria-valuemax="100"
			:aria-valuenow="percent"
		>
			<svg viewBox="0 0 20 20" class="size-4 -rotate-90" aria-hidden="true">
				<circle
					cx="10"
					cy="10"
					:r="RADIUS"
					fill="none"
					stroke="currentColor"
					stroke-width="2.5"
					class="text-ink-gray-2"
				/>
				<circle
					cx="10"
					cy="10"
					:r="RADIUS"
					fill="none"
					stroke="currentColor"
					stroke-width="2.5"
					stroke-linecap="round"
					:stroke-dasharray="`${filled} ${CIRCUMFERENCE}`"
					class="transition-[stroke-dasharray] duration-500"
					:class="tone"
				/>
			</svg>
			{{ percent }}%
		</div>
	</Tooltip>
</template>

<script setup lang="ts">
import { Tooltip } from 'frappe-ui'
import { computed } from 'vue'
import type { ContextUsage } from './conversation'

const props = defineProps<{ context: ContextUsage }>()

const RADIUS = 8
const CIRCUMFERENCE = 2 * Math.PI * RADIUS
// Troubleshoot starts to wrap up at 95% of the window, as WINDOW_SHARE says on the server
const WRAP_UP = 95
const FULL = 99

const percent = computed(() =>
	Math.min(100, Math.round((props.context.used / props.context.window) * 100)),
)
const filled = computed(() => (percent.value / 100) * CIRCUMFERENCE)
const tone = computed(() =>
	percent.value >= FULL
		? 'text-ink-red-3'
		: percent.value >= WRAP_UP
			? 'text-ink-amber-2'
			: 'text-ink-gray-6',
)
const details = computed(
	() =>
		`${tokens(props.context.used)} of ${tokens(props.context.window)} context tokens used in the conversation`,
)

function tokens(count: number) {
	return count >= 1000
		? `${(count / 1000).toFixed(1).replace(/\.0$/, '')}k`
		: `${count}`
}
</script>
