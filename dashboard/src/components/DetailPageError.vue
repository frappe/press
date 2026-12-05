<template>
	<div v-if="error" class="mx-auto text-center w-fit max-w-full px-5">
		<p class="text-sm font-medium">
			{{ errorMessage }}
		</p>
		<pre
			v-if="traceback"
			class="mt-4 max-h-96 max-w-4xl overflow-auto rounded bg-surface-gray-2 p-3 text-left text-xs text-ink-gray-7"
		>{{ traceback }}</pre>
	</div>
</template>

<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
	doctype: string
	docname: string
	error?: Error & { exc_type?: string; exc?: string }
}>()

const isPermissionError = computed(() => {
	return props.error?.message.endsWith('PermissionError')
})

const isNotFoundError = computed(() => {
	return props.error?.exc_type === 'DoesNotExistError'
})

const isKnownError = computed(() => {
	return isPermissionError.value || isNotFoundError.value
})

// The server sends `exc` only to users who may see tracebacks.
const traceback = computed(() => {
	return isKnownError.value ? null : props.error?.exc
})

const errorMessage = computed(() => {
	if (isPermissionError.value) {
		return 'You do not have permission to view this resource'
	} else if (isNotFoundError.value) {
		return `Could not find "${props.docname}". Make sure that the link is correct.`
	} else {
		return props.error?.message || 'An unexpected error occurred'
	}
})
</script>
