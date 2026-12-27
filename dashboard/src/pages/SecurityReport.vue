<template>
	<Header class="sticky top-0 z-10 bg-surface-white">
		<Breadcrumbs
			:items="[{ label: 'Security Report', route: '/security-report' }]"
		/>
	</Header>
	<div class="mx-auto w-full max-w-3xl space-y-4 px-5 py-8">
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
			<div>
				<h1 class="text-lg font-semibold">
					Security incident of 23 December 2026
				</h1>
				<p class="mt-2 text-p-base text-ink-gray-7">
					This is what we know about each of your sites so far. Open a site to
					see what we found and what you need to do. Please follow the steps for
					every site, also where we found nothing specific.
				</p>
				<Link
					class="mt-2"
					:href="data.incident_page"
					target="_blank"
					rel="noopener"
				>
					Read the incident page
				</Link>
			</div>

			<div class="flex flex-wrap gap-2">
				<Badge
					v-for="{ result, count } in counts"
					:key="result"
					size="lg"
					:theme="RESULT_THEMES[result]"
					:label="`${result}: ${count.toLocaleString()}`"
				/>
			</div>

			<FormControl
				v-if="data.sites.length > PAGE_SIZE"
				v-model="search"
				type="text"
				placeholder="Search sites"
			/>

			<div
				v-if="matches.length"
				class="divide-y rounded border border-outline-gray-1"
			>
				<router-link
					v-for="site in matches.slice(0, shown)"
					:key="site.site"
					:to="`/sites/${site.site}/security-report`"
					class="flex items-center justify-between gap-4 px-4 py-3 hover:bg-surface-gray-1"
				>
					<span class="min-w-0 truncate text-base text-ink-gray-8">
						{{ site.label }}
						<span v-if="site.archived" class="text-ink-gray-5">(archived)</span>
					</span>
					<Badge :theme="RESULT_THEMES[site.result]" :label="site.result" />
				</router-link>
			</div>
			<p v-else class="py-10 text-center text-p-base text-ink-gray-6">
				{{ search ? 'No site matches your search.' : 'This team has no sites.' }}
			</p>
			<Button v-if="matches.length > shown" @click="shown += PAGE_SIZE">
				Show more
			</Button>
		</template>
	</div>
</template>

<script setup lang="ts">
import {
	Badge,
	Breadcrumbs,
	Button,
	createResource,
	ErrorMessage,
	FormControl,
	Spinner,
} from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import Header from '../components/Header.vue'
import Link from '../components/Link.vue'
import PreviewNotice from '../components/security/PreviewNotice.vue'
import {
	RESULT_THEMES,
	type Result,
	type TeamReport,
} from '../components/security/report'

const PAGE_SIZE = 50

const report = createResource({
	url: 'press.api.security_report.get_team_report',
	auto: true,
})
const data = computed<TeamReport | null>(() => report.data)

const counts = computed(() =>
	(Object.keys(RESULT_THEMES) as Result[])
		.map((result) => ({
			result,
			count:
				data.value?.sites.filter((site) => site.result === result).length ?? 0,
		}))
		.filter(({ count }) => count),
)

const search = ref('')
const shown = ref(PAGE_SIZE)
const matches = computed(() => {
	const query = search.value.trim().toLowerCase()
	return (data.value?.sites ?? []).filter(
		({ site, label }) =>
			site.toLowerCase().includes(query) || label.toLowerCase().includes(query),
	)
})
watch(search, () => (shown.value = PAGE_SIZE))
</script>
