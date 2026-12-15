<template>
	<div class="flex flex-1 items-center justify-center px-4 py-10">
		<div
			class="flex w-full max-w-2xl flex-col gap-5 rounded-lg border border-outline-gray-2 p-6"
		>
			<div class="flex items-center gap-2">
				<LucideShieldCheck class="size-5 text-ink-gray-7" />
				<h1 class="text-xl font-semibold text-ink-gray-9">
					Before you use Troubleshoot
				</h1>
			</div>

			<p
				v-if="!consent.error && consent.releases.length"
				class="flex items-start gap-2 rounded-md bg-surface-blue-2 px-3 py-2 text-sm leading-5 text-ink-gray-8"
				title="New since you last agreed to this notice"
			>
				<LucideSparkles class="mt-0.5 size-4 shrink-0 text-ink-blue-3" />
				<span>
					<span class="font-medium">New:</span>
					{{ consent.releases.join(' · ') }}
				</span>
			</p>

			<p v-if="consent.error" class="text-p-base text-ink-red-4">
				{{ consent.error }}
			</p>
			<div
				v-else
				class="prose prose-sm max-w-none text-base leading-6 text-ink-gray-8 prose-p:my-2 prose-ul:my-2 prose-li:my-0.5 prose-code:font-medium prose-code:before:content-none prose-code:after:content-none [&>*:first-child]:mt-0"
				v-html="html"
			/>

			<div v-if="!consent.error" class="flex items-center gap-2">
				<span class="mr-auto text-sm text-ink-gray-5">{{ updated }}</span>
				<Button @click="router.push('/')">Not now</Button>
				<Button variant="solid" :loading="agreeing" @click="agree">
					I agree
				</Button>
			</div>
		</div>
	</div>
</template>

<script setup lang="ts">
import { Button } from 'frappe-ui'
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { toast } from 'vue-sonner'
import { agreeToConsent, consent, loadConsent, noticeUpdated } from './consent'
import { renderMarkdown } from './markdown'

const router = useRouter()
const agreeing = ref(false)
const html = computed(() => renderMarkdown(consent.notice))
const updated = computed(() => noticeUpdated(consent.updated))

async function agree() {
	agreeing.value = true
	try {
		await agreeToConsent()
	} catch (error: any) {
		toast.error(error?.messages?.join('\n') || error?.message)
		// The notice may have changed while it was open: show the new one
		await loadConsent()
	} finally {
		agreeing.value = false
	}
}
</script>
