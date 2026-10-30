<template>
	<span
		class="shimmer-sparkles inline-block"
		:style="{ '--icon': `url(${JSON.stringify(sparklesUrl)})` }"
		aria-hidden="true"
	/>
</template>

<script setup lang="ts">
import sparklesUrl from 'lucide-static/icons/sparkles.svg?url'
</script>

<style scoped>
/* The icon's shape masks a gradient whose highlight band slides diagonally.
   The first and last thirds match, so the loop restarts without a jump. */
.shimmer-sparkles {
	background: linear-gradient(
		135deg,
		#7c3aed 0%,
		#db2777 33.3%,
		#fbbf24 50%,
		#7c3aed 66.7%,
		#db2777 100%
	);
	background-size: 300% 300%;
	animation: sparkle-shimmer 3s linear infinite;
	mask: var(--icon) center / contain no-repeat;
	-webkit-mask: var(--icon) center / contain no-repeat;
}

@keyframes sparkle-shimmer {
	from {
		background-position: 100% 100%;
	}
	to {
		background-position: 0% 0%;
	}
}

@media (prefers-reduced-motion: reduce) {
	.shimmer-sparkles {
		animation: none;
		background-position: 50% 50%;
	}
}
</style>
