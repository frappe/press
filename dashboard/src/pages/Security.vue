<template>
	<Header class="sticky top-0 z-10 bg-surface-white">
		<Breadcrumbs :items="[{ label: 'Security', route: '/security' }]" />
	</Header>
	<div class="mx-auto w-full max-w-4xl space-y-10 px-5 py-8">
		<div
			v-if="overview.loading && !data"
			class="flex items-center justify-center gap-2 py-20 text-ink-gray-6"
		>
			<Spinner class="w-4" />
			Loading...
		</div>
		<ErrorMessage v-else-if="overview.error" :message="overview.error" />
		<template v-else-if="data">
			<p
				v-if="data.is_preview"
				class="rounded bg-surface-gray-2 px-4 py-3 text-p-base text-ink-gray-7"
			>
				Preview for staff. Customers don't see this page yet.
			</p>
			<SecuritySteps :steps="data.steps" />
			<SecuritySection
				v-if="data.people"
				id="people"
				title="People"
				:description="
					data.people.enforce_2fa
						? 'Everyone who can open this team. Two-factor login (2FA) is required.'
						: 'Everyone who can open this team. Two-factor login (2FA) is not required.'
				"
				empty="This team has no members."
				:rows="peopleRows(data.people)"
			/>
			<SecuritySection
				id="sites"
				title="Sites"
				description="Versions, updates and database access of your sites."
				empty="There are no sites that you can see."
				:rows="siteRows(data.sites)"
			/>
			<SecuritySection
				v-if="data.servers.length"
				id="servers"
				title="Servers"
				description="Firewall and malware scan of your own servers."
				empty=""
				:rows="serverRows(data.servers)"
			/>
			<SecuritySection
				v-if="data.access"
				id="access"
				title="Other access"
				description="Support access, keys and webhooks. Remove what you don't recognise or no longer need."
				empty="No support access, SSH keys, API keys or webhooks."
				:rows="accessRows(data.access)"
			/>
			<SecuritySection
				id="activity"
				title="Recent activity"
				description="The latest security events of the last 30 days."
				empty="Nothing in the last 30 days."
				:rows="activityRows(data.activity)"
			/>
		</template>
	</div>
</template>

<script setup lang="ts">
import { Breadcrumbs, createResource, ErrorMessage, Spinner } from 'frappe-ui'
import { computed } from 'vue'
import Header from '../components/Header.vue'
import {
	accessRows,
	activityRows,
	type Overview,
	peopleRows,
	serverRows,
	siteRows,
} from '../components/security/overview'
import SecuritySection from '../components/security/SecuritySection.vue'
import SecuritySteps from '../components/security/SecuritySteps.vue'

const overview = createResource({
	url: 'press.api.security.get_overview',
	auto: true,
})
const data = computed<Overview | null>(() => overview.data)
</script>
