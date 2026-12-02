<template>
	<div v-if="error" class="mx-auto text-center w-fit">
		<p class="text-sm font-medium">
			{{ errorMessage }}
		</p>
	</div>
</template>

<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
	doctype: string
	docname: string
	error?: Error & { exc_type?: string }
}>()

const isPermissionError = computed(() => {
	return props.error?.message.endsWith('PermissionError')
})

const isNotFoundError = computed(() => {
	return props.error?.exc_type === 'DoesNotExistError'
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
