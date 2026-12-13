<template>
	<p v-if="limitReached" class="text-center text-xs text-ink-red-4">
		Your team has used all of this month's Troubleshoot limit. It resets on
		{{ resetsOn }}.
	</p>
	<!-- The history pane, with its usage bar, is hidden on small screens -->
	<p
		v-else-if="usage.loaded"
		class="text-center text-xs text-ink-gray-5 md:hidden"
	>
		{{ usage.percentUsed }}% of this month's Troubleshoot limit used
	</p>
</template>

<script setup lang="ts">
import { limitReached, resetsOn, usage } from './usage'
</script>
