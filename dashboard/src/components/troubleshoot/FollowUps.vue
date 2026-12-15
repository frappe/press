<template>
	<!-- Mounts with each answer, so the buttons fade up one after another -->
	<div
		class="ts-reveal flex flex-wrap gap-2 pl-10"
		aria-label="Suggested replies"
	>
		<Button
			v-for="reply in replies"
			:key="reply"
			variant="outline"
			class="!h-auto min-h-7 max-w-full !whitespace-normal py-1 text-left"
			@click="$emit('pick', reply)"
		>
			<template v-if="reply === TICKET_REPLY" #prefix>
				<LucideTicket class="size-3.5 shrink-0" />
			</template>
			{{ reply }}
		</Button>
	</div>
</template>

<script setup lang="ts">
import { Button } from 'frappe-ui'

// The server adds it to every answer's replies
const TICKET_REPLY = 'Write me a support ticket'

defineProps<{ replies: string[] }>()
defineEmits<{ pick: [reply: string] }>()
</script>

<style src="./motion.css"></style>
