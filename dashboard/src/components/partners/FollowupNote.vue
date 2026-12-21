<template>
	<!-- w-0 min-w-full stops a long note from stretching the table -->
	<div class="w-0 min-w-full text-base leading-5">
		<p
			ref="noteElement"
			class="whitespace-pre-line break-words"
			:class="{ 'line-clamp-4': !expanded }"
		>
			{{ note }}
		</p>
		<button
			v-if="overflows"
			type="button"
			class="mt-1 text-sm text-ink-gray-5 hover:text-ink-gray-8"
			:aria-expanded="expanded"
			@click.stop="expanded = !expanded"
		>
			{{ expanded ? 'Show less' : 'Show more' }}
		</button>
	</div>
</template>
<script setup>
import { useResizeObserver } from '@vueuse/core'
import { ref } from 'vue'

defineProps({ note: { type: String, default: '' } })

const noteElement = ref(null)
const expanded = ref(false)
const overflows = ref(false)

useResizeObserver(noteElement, ([{ target }]) => {
	// An expanded note never overflows, so keep the last clamped result
	if (!expanded.value)
		overflows.value = target.scrollHeight > target.clientHeight
})
</script>
