<template>
	<div class="mx-auto max-w-3xl space-y-4">
		<div
			v-if="report.loading"
			class="flex items-center justify-center gap-2 py-20 text-ink-gray-6"
		>
			<Spinner class="w-4" />
			Loading the report...
		</div>
		<ErrorMessage v-else-if="report.error" :message="report.error" />
		<template v-else-if="data">
			<PreviewNotice v-if="data.is_preview" />

			<section class="rounded border border-outline-gray-1 p-5">
				<div class="flex items-center justify-between gap-4">
					<h2 class="text-lg font-semibold">
						Security incident of 23 December 2026
					</h2>
					<Badge
						size="lg"
						:theme="RESULT_THEMES[data.result]"
						:label="data.result"
					/>
				</div>
				<p class="mt-2 text-p-base text-ink-gray-7">
					{{ RESULT_TEXTS[data.result] }}
				</p>
				<Link
					class="mt-2"
					:href="data.incident_page"
					target="_blank"
					rel="noopener"
				>
					Read the incident page
				</Link>
			</section>

			<section
				v-if="hasRecord"
				class="rounded border border-outline-gray-1 p-5"
			>
				<h2 class="text-lg font-semibold">What we found</h2>
				<ul v-if="data.breaches.length" class="mt-3 divide-y">
					<li
						v-for="breach in data.breaches"
						:key="breach.explanation"
						class="py-2.5"
					>
						<p class="text-p-base text-ink-gray-8">{{ breach.explanation }}</p>
						<p v-if="breach.seen_at" class="text-p-sm text-ink-gray-5">
							{{ breach.seen_at }}
							({{ data.timezone }})
						</p>
					</li>
				</ul>
				<p v-else class="mt-2 text-p-base text-ink-gray-7">
					We found activity that concerns this site and are still checking the
					details.
				</p>
				<p v-if="data.last_seen" class="mt-2 text-p-sm text-ink-gray-6">
					Last activity we saw from the attacker:
					{{ data.last_seen }}
					({{ data.timezone }}).
				</p>
				<p class="mt-2 text-p-sm text-ink-gray-6">
					The investigation is still going on, so this list may not be complete.
					Treat every password and secret saved in your site as stolen.
				</p>
			</section>

			<section
				v-if="data.actions.length"
				class="rounded border border-outline-gray-1 p-5"
			>
				<h2 class="text-lg font-semibold">What we have done</h2>
				<ul class="mt-3 list-disc space-y-1.5 pl-5">
					<li
						v-for="action in data.actions"
						:key="action"
						class="text-p-base text-ink-gray-8"
					>
						{{ action }}
					</li>
				</ul>
			</section>

			<section class="rounded border border-outline-gray-1 p-5">
				<div class="flex items-center justify-between gap-4">
					<h2 class="text-lg font-semibold">What you need to do</h2>
					<Button
						:route="{ name: 'Site Detail Actions', params: { name: site } }"
					>
						Open security actions
					</Button>
				</div>
				<ol class="mt-3 list-decimal space-y-2.5 pl-5">
					<li
						v-for="step in data.steps"
						:key="step.text"
						class="text-p-base text-ink-gray-8"
					>
						{{ step.text }}
						<Badge v-if="step.done" class="ml-1" theme="green" label="Done" />
					</li>
				</ol>
			</section>

			<p class="text-p-sm text-ink-gray-6">
				Do you see something you don't recognise, or need help with a step?
				<a
					class="underline"
					href="https://support.frappe.io"
					target="_blank"
					rel="noopener"
					>Contact support</a
				>. Never send passwords or keys in a ticket.
			</p>
		</template>
	</div>
</template>

<script setup lang="ts">
import { Badge, Button, createResource, ErrorMessage, Spinner } from 'frappe-ui'
import { computed } from 'vue'
import Link from '../Link.vue'
import PreviewNotice from '../security/PreviewNotice.vue'
import {
	RESULT_TEXTS,
	RESULT_THEMES,
	type SiteReport,
} from '../security/report'

const props = defineProps<{ site: string }>()

const report = createResource({
	url: 'press.api.security_report.get_site_report',
	params: { site: props.site },
	auto: true,
})
const data = computed<SiteReport | null>(() => report.data)
const hasRecord = computed(
	() => data.value?.result !== 'Nothing specific found',
)
</script>
