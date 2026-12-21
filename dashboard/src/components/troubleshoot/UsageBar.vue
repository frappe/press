<template>
	<!-- Its bottom padding, not the list's, ends the column: a sticky bar stops at its scroller's padding -->
	<div
		v-if="usage.loaded"
		class="sticky bottom-0 mt-auto border-t bg-surface-white px-2 pb-3 pt-3"
	>
		<!-- Fades the chats scrolling under the bar. --surface-white is a hex, so color-mix sets its opacity -->
		<div
			class="pointer-events-none absolute inset-x-0 bottom-full h-[20vh] bg-[linear-gradient(to_bottom,transparent,color-mix(in_srgb,var(--surface-white)_90%,transparent))]"
			aria-hidden="true"
		/>
		<div class="flex items-center justify-between text-base text-ink-gray-7">
			<span>Monthly limit</span>
			<Tooltip
				text="Each month Troubleshoot can use a set amount, which grows with your team's paid plans"
			>
				<LucideHelpCircle class="size-4 text-ink-gray-5" />
			</Tooltip>
		</div>
		<Progress
			class="mt-2"
			size="md"
			:value="Math.min(usage.percentUsed, 100)"
		/>
		<div
			class="mt-2 flex justify-between text-sm"
			:class="limitReached ? 'text-ink-red-4' : 'text-ink-gray-6'"
		>
			<span>{{ limitReached ? 'Used up' : `${usage.percentUsed}% used` }}</span>
			<span>Resets {{ resetsOn }}</span>
		</div>
	</div>
</template>

<script setup lang="ts">
import { Progress, Tooltip } from 'frappe-ui'
import { limitReached, resetsOn, usage } from './usage'
</script>
