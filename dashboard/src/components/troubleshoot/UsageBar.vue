<template>
	<div
		v-if="usage.loaded"
		class="sticky bottom-0 mt-auto border-t bg-surface-white px-2 pb-1 pt-3"
	>
		<div class="flex items-center justify-between text-base text-ink-gray-7">
			<span>Monthly limit</span>
			<Tooltip
				text="Troubleshoot can use a share of your team's paid plans each month"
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
