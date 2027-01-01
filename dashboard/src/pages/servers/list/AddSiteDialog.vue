<script setup lang="ts">
import { Button, Checkbox, createResource, Dialog, TextInput } from 'frappe-ui'
import { computed, onMounted, reactive, ref } from 'vue'
import SitePlansCards from '@/components/SitePlansCards.vue'
import { fetchPlans } from '@/data/plans'
import router from '@/router'

interface Props {
	bench: any
	server?: any
}

const show = ref(true)
const props = defineProps<Props>()
const searchQuery = ref('')
const subdomain = ref('')
const addedApps = reactive<any[]>([])
const siteOptions = ref<any>({})
const emit = defineEmits<{ siteCreated: [] }>()
const formType = ref('addApps')
const plan = ref<any>(null)
const dedicatedServerConfig = ref<any>({})
const rootDomains = ref<any[]>([])

onMounted(fetchPlans)

const handleAppSelection = (cond: boolean, app: any) => {
	if (cond && !addedApps.includes(app)) addedApps.push(app)
	else addedApps.splice(addedApps.indexOf(app), 1)
}

const installableApps = createResource({
	url: 'press.api.site.options_for_new',
	auto: true,
	makeParams() {
		return { for_bench: props.bench.name }
	},
	transform(data: any) {
		const version = data.versions?.[0]
		siteOptions.value = {
			version: version?.name,
			domain: data.domain,
			group: version?.group?.name,
			cluster: version?.group?.clusters?.[0]?.name,
		}
		dedicatedServerConfig.value = version?.group?.dedicated_server_config || {}
		rootDomains.value = data.cluster_specific_root_domains || []
		const sources = version?.group?.bench_app_sources || []
		return sources
			.map((sourceName: string) => {
				const src = data.app_source_details?.[sourceName] || {}
				const mp = data.marketplace_details?.[src.app] || {}
				return {
					app: src.app,
					source: sourceName,
					title: mp.title || src.app_title,
					image: mp.image,
					description: mp.description,
				}
			})
			.filter((a: any) => a.app && a.app !== 'frappe')
	},
})

const filteredApps = computed(() => {
	const apps = installableApps.data ?? []
	const query = searchQuery.value.trim().toLowerCase()
	if (!query) return apps

	return apps.filter(
		(app: any) =>
			app.title?.toLowerCase().includes(query) ||
			app.description?.toLowerCase().includes(query) ||
			app.app?.toLowerCase().includes(query),
	)
})

// A server pins the site only together with its own cluster: `set_bench_for_server()`
// picks the group's bench on that server and rejects a cluster that isn't that
// bench's own. So take both from the caller or neither — pairing a server with
// the group's first cluster is what sent sites to the wrong one.
const placement = computed(() => {
	const { name, cluster } = props.server ?? {}
	if (name && cluster) return { server: name, cluster }
	return { cluster: siteOptions.value.cluster }
})

// The team's own (non-public) server the site goes to, if any. Its sites get
// the $0 dedicated-server plans, not the shared ones.
const dedicatedServer = computed(() => {
	const { case: placementCase, dedicated_servers: servers = [] } =
		dedicatedServerConfig.value
	if (props.server?.name)
		return servers.find((s: any) => s.name === props.server.name) ?? null
	// From the benches list there is no server: only a group whose benches
	// are all on one dedicated server is known to place the site there.
	if (placementCase === 'dedicated_only_single') return servers[0] ?? null
	return null
})

// A region can have its own root domain (for example `v.frappe.cloud`), same
// as on the New Site page.
const domain = computed(
	() =>
		rootDomains.value.find((d: any) => d.cluster === placement.value.cluster)
			?.name || siteOptions.value.domain,
)

const newSite = createResource({
	url: 'press.api.client.insert',
	onSuccess(site: any) {
		emit('siteCreated')
		show.value = false
		router.push({ name: 'Site Jobs', params: { name: site.name } })
	},
})

const next = () => {
	if (formType.value == 'addApps') formType.value = 'siteInput'
	else if (formType.value == 'siteInput') formType.value = 'plan'
	else submitForm()
}

const submitForm = () => {
	newSite.submit({
		doc: {
			doctype: 'Site',
			subdomain: subdomain.value,
			apps: [{ app: 'frappe' }, ...addedApps.map((x: any) => ({ app: x.app }))],
			...placement.value,
			group: siteOptions.value.group,
			domain: domain.value,
			subscription_plan: plan.value?.name,
		},
	})
}
</script>

<template>
	<Dialog v-model="show" :options="{ title: 'Add Site', size: '2xl' }">
		<template #body-content>
			<template v-if="formType == 'addApps'">
				<div class="flex items-center gap-x-2 mb-5 flex-wrap leading-relaxed">
					<span class="font-medium">Add apps from your bench</span>
					<LucideBoxes class="size-3.5" />
					{{ bench.title }}

					<span class="bg-surface-gray-4 size-1.5 rounded-full mx-1" />
					<LucidePackage class="size-3.5" />
					{{ bench.version }}

					<p class="text-ink-gray-5">
						Only apps installed on the site's bench are available for
						installation.
					</p>
				</div>

				<TextInput
					placeholder="Search for any Frappe app"
					v-model="searchQuery"
					:debounce="500"
				>
					<template #prefix>
						<lucide-search class="size-4 text-ink-gray-5" />
					</template>
				</TextInput>

				<div class="grid grid-cols-2 gap-4 mt-5">
					<label
						class="p-3 text-sm transition-colors duration-300 border rounded flex gap-2 has-[:checked]:border-outline-gray-5 hover:border-outline-gray-3"
						v-for="app in filteredApps"
						:key="app.app"
					>
						<img
							v-if="app.image"
							:src="app.image"
							class="size-8 rounded shrink-0"
						/>

						<div class="flex flex-col leading-relaxed overflow-hidden">
							<span class="font-medium">{{ app.title }}</span>
							<span class="text-ink-gray-5 truncate"
								>{{ app?.description }}</span
							>
						</div>
						<Checkbox
							:modelValue="addedApps.includes(app)"
							@update:modelValue="(x) => handleAppSelection(x, app)"
						/>
					</label>
				</div>
			</template>

			<template v-else-if="formType == 'plan'">
				<div class="mb-3 font-medium">Select a plan</div>

				<SitePlansCards
					v-model="plan"
					:isPrivateBenchSite="true"
					:isDedicatedServerSite="!!dedicatedServer"
					:serverPlanPrice="dedicatedServer?.price_usd"
					:serverSupportQuotaAvailable="
						dedicatedServer?.product_warranty?.total >
						dedicatedServer?.product_warranty?.consumed
					"
					:selectedProvider="dedicatedServer?.provider"
					:selectedCluster="placement.cluster"
					:selectedApps="addedApps"
					:selectedVersion="siteOptions.version"
				/>

				<ErrorMessage :message="newSite.error" class="mt-2" />
			</template>

			<template v-else>
				<label> Name your new site </label>
				<TextInput
					placeholder="Enter site name"
					v-model="subdomain"
					variant="outline"
					class="mt-3"
				>
					<template #suffix>
						<div
							class="flex items-center border-x rounded-r -mr-[7px]  bg-surface-gray-2 px-2 h-6.5 text-sm text-ink-gray-6"
						>
							.{{ domain }}
						</div>
					</template>
				</TextInput>

				<ErrorMessage :message="newSite.error" class="mt-2" />

				<div class="leading-relaxed mt-5">
					<span class="font-medium"
						>Product warranty enabled for this site
					</span>

					<p class="text-ink-gray-5">
						Support covers only issues of Frappe apps and not functional
						queries. You can raise a support ticket for Frappe Cloud issues
						anytime.
					</p>
				</div>
			</template>

			<div class="flex gap-2 mt-5">
				<a
					class="flex items-center gap-2 text-ink-gray-5"
					href="https://docs.frappe.io/cloud/installing-an-app#sites-on-private-bench-groups"
					v-if="formType == 'addApps'"
				>
					<LucideInfo class="size-4" />
					Looking for Marketplace Apps?
				</a>

				<Button
					v-else
					variant="ghost"
					@click="formType = formType == 'plan' ? 'siteInput' : 'addApps'"
				>
					<template #prefix>
						<LucideChevronLeft class="size-4" />
					</template>
					Back
				</Button>

				<Button class="ml-auto" @click="show = false"> Cancel </Button>

				<Button
					variant="solid"
					:disabled="formType == 'plan' && !plan"
					:loading="newSite.loading"
					@click="next"
				>
					{{ formType == 'plan' ? 'Add and deploy site' : 'Next' }}
				</Button>
			</div>
		</template>
	</Dialog>
</template>
