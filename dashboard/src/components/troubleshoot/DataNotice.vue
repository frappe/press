<template>
	<p class="px-2 text-center text-2xs leading-[1.3] text-ink-gray-5">
		Your questions and the data Troubleshoot reads go to an AI model, and it can
		be wrong: check what it finds before you act on it.
		<button
			class="font-medium text-ink-gray-7 hover:text-ink-gray-9"
			@click="open = true"
		>
			See how your data is used.
		</button>
	</p>

	<Dialog
		v-model="open"
		:options="{ title: 'How Troubleshoot uses your data' }"
	>
		<template #body-content>
			<div
				class="prose prose-sm max-w-none text-base leading-6 text-ink-gray-8 prose-p:my-2 prose-ul:my-2 prose-li:my-0.5 prose-code:font-medium prose-code:before:content-none prose-code:after:content-none [&>*:first-child]:mt-0"
				v-html="html"
			/>
			<p v-if="updated" class="mt-4 text-sm text-ink-gray-5">{{ updated }}</p>
		</template>
	</Dialog>
</template>

<script setup lang="ts">
import { Dialog } from 'frappe-ui'
import { computed, ref } from 'vue'
import { consent, noticeUpdated } from './consent'
import { renderMarkdown } from './markdown'

const open = ref(false)
const html = computed(() => renderMarkdown(consent.notice))
// Worked out on opening, so it isn't stale from when the page loaded
const updated = computed(() => open.value && noticeUpdated(consent.updated))
</script>
