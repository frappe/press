<template>
	<!-- On the user's side, shaped like their messages: replies they can send with a click -->
	<div class="flex flex-col items-end gap-2" aria-label="Suggested replies">
		<span class="flex items-center gap-1.5 text-xs text-ink-gray-5">
			<LucideSparkles class="size-3.5" />
			Suggested replies
		</span>
		<!-- Mounts with each answer, so the replies fade up one after another -->
		<div class="ts-reveal flex flex-col items-end gap-2">
			<button
				v-for="reply in replies"
				:key="reply"
				class="flex max-w-[85%] items-center gap-2 rounded-2xl border border-dashed border-outline-gray-3 bg-surface-white px-4 py-2 text-left text-base leading-6 text-ink-gray-8 transition-colors duration-100 hover:border-solid hover:bg-surface-gray-2 focus:outline-none focus-visible:ring-2 focus-visible:ring-outline-gray-3 active:bg-surface-gray-3"
				@click="$emit('pick', reply)"
			>
				<LucideTicket
					v-if="asksForTicket(reply)"
					class="size-4 shrink-0 text-ink-gray-6"
				/>
				<span class="break-words">{{ reply }}</span>
			</button>
		</div>
	</div>
</template>

<script setup lang="ts">
defineProps<{ replies: string[] }>()
defineEmits<{ pick: [reply: string] }>()

// The model words its replies, so a ticket reply is any that mentions one
function asksForTicket(reply: string) {
	return /\bticket\b/i.test(reply)
}
</script>

<style src="./motion.css"></style>
