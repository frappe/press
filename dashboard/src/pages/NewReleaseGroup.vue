<template>
	<div class="sticky top-0 z-10 shrink-0">
		<Header>
			<Breadcrumbs
				:items="
					server
						? [
								{
									label: 'Servers',
									route: '/servers',
								},
								{
									label: server,
									route: `/servers/${server}`,
								},
								{
									label: 'New Bench',
									route: '/groups/new',
								},
							]
						: [
								{ label: 'Benches', route: '/groups' },
								{ label: 'New Bench', route: '/groups/new' },
							]
				"
			/>
		</Header>
	</div>

	<div
		v-if="!$team.doc?.is_desk_user && !$session.hasBenchCreationAccess"
		class="mx-auto mt-60 w-fit rounded border border-dashed px-12 py-8 text-center text-ink-gray-6"
	>
		<lucide-alert-triangle class="mx-auto mb-4 h-6 w-6 text-red-600" />
		<ErrorMessage message="You aren't permitted to create new benches" />
	</div>

	<div v-else class="mx-auto max-w-2xl px-5">
		<div v-if="options" class="space-y-12 pb-[50vh] pt-12">
			<div>
				<div class="flex items-center justify-between">
					<h2 class="text-sm font-medium leading-6 text-ink-gray-9">
						Select Frappe Framework Version
					</h2>
				</div>
				<div class="mt-2">
					<div class="grid grid-cols-2 gap-3 sm:grid-cols-3">
						<button
							v-for="version in options.versions"
							:key="version.name"
							:class="[
								benchVersion === version.name
									? 'border-outline-gray-5 ring-1 ring-gray-900 hover:bg-surface-gray-2'
									: 'bg-surface-white text-ink-gray-9  hover:bg-surface-gray-1',
								'flex cursor-pointer items-center justify-between rounded border border-outline-gray-3 p-3 text-sm focus:outline-none',
							]"
							@click="benchVersion = version.name"
						>
							<span class="font-medium">{{ version.name }} </span>
							<span class="ml-1 text-ink-gray-6">
								{{ version.status }}
							</span>
						</button>
					</div>
				</div>
			</div>
			<div
				class="flex flex-col"
				v-if="
					options?.clusters.length &&
					benchVersion &&
					!targetServer &&
					!creationServers.length
				"
			>
				<h2 class="text-sm font-medium leading-6 text-ink-gray-9">
					Select Region
				</h2>
				<div class="mt-2 w-full space-y-2">
					<div class="grid grid-cols-2 gap-3">
						<button
							v-for="c in options?.clusters"
							:key="c.name"
							@click="benchRegion = c.name"
							:class="[
								benchRegion === c.name
									? 'border-outline-gray-5 ring-1 ring-gray-900 hover:bg-surface-gray-2'
									: 'border-outline-gray-3 bg-surface-white text-ink-gray-9 ring-gray-200 hover:bg-surface-gray-1',
								'flex w-full items-center rounded border p-3 text-left text-base text-ink-gray-9',
							]"
						>
							<div class="flex w-full items-center justify-between">
								<div class="flex w-full items-center space-x-2">
									<img :src="c.image" class="h-5 w-5" />
									<span class="text-sm font-medium">
										{{ c.title }}
									</span>
								</div>
								<Badge v-if="c.beta" :label="c.beta ? 'Beta' : ''" />
							</div>
						</button>
					</div>
				</div>
			</div>
			<div
				class="flex flex-col"
				v-if="creationServers.length && benchVersion && !server"
			>
				<h2 class="text-sm font-medium leading-6 text-ink-gray-9">
					Select Dedicated Server
				</h2>
				<div class="mt-2 grid grid-cols-2 gap-3">
					<button
						v-for="s in creationServers"
						:key="s.name"
						@click="selectedServer = s.name"
						:class="[
							selectedServer === s.name
								? 'border-outline-gray-5 ring-1 ring-gray-900 hover:bg-surface-gray-2'
								: 'border-outline-gray-3 bg-surface-white text-ink-gray-9 ring-gray-200 hover:bg-surface-gray-1',
							'flex w-full flex-col rounded border p-3 text-left text-sm',
						]"
					>
						<span class="font-medium">{{ s.title || s.name }}</span>
						<span class="text-ink-gray-6">{{ s.name }}</span>
					</button>
				</div>
			</div>
			<div v-if="benchVersion && (benchRegion || targetServer)" class="flex flex-col">
				<h2 class="text-sm font-medium leading-6 text-ink-gray-9">
					Enter Bench Title
				</h2>
				<div class="mt-2">
					<FormControl v-model="benchTitle" type="text" />
				</div>
			</div>
			<Summary
				v-if="benchVersion && (benchRegion || targetServer) && benchTitle"
				:options="summaryOptions"
			/>

			<div
				class="flex flex-col space-y-4"
				v-if="benchVersion && (benchRegion || targetServer) && benchTitle"
			>
				<div
					class="flex items-center rounded border border-outline-gray-1 bg-surface-gray-2 p-4 text-sm text-ink-gray-6"
				>
					<lucide-info class="mr-4 inline-block h-6 w-6" />
					<div>
						You can only create USD 25 or higher plan sites in the bench.
						<a
							href="https://docs.frappe.io/cloud/benches#pricing"
							target="_blank"
							class="underline"
							>Why?</a
						>
					</div>
				</div>
				<FormControl
					type="checkbox"
					v-model="agreedToRegionConsent"
					:label="`I agree that the laws of the region selected by me shall stand applicable to me and Frappe.`"
				/>
				<ErrorMessage class="my-2" :message="$resources.createBench.error" />
				<Button
					variant="solid"
					:disabled="!agreedToRegionConsent"
					@click="
						$resources.createBench.submit({
							bench: {
								title: benchTitle,
								version: benchVersion,
								cluster: benchRegion,
								saas_app: null,
								apps: getAppsToInstall(),
								server: targetServer || null,
							},
						})
					"
					:loading="$resources.createBench.loading"
				>
					Create Bench
				</Button>
			</div>
		</div>
	</div>
</template>
<script>
import { Badge } from 'frappe-ui';
import Header from '../components/Header.vue';
import ObjectList from '../components/ObjectList.vue';
import Summary from '../components/Summary.vue';
import { DashboardError } from '../utils/error';

export default {
	name: 'NewReleaseGroup',
	components: {
		Summary,
		Header,
		ObjectList,
	},
	props: ['server'],
	data() {
		return {
			benchTitle: '',
			benchVersion: '',
			benchRegion: '',
			selectedServer: '',
			agreedToRegionConsent: false,
		};
	},
	resources: {
		releaseGroupPolicyApps() {
			return {
				url: 'press.api.bench.get_release_group_policy_for_bench',
				makeParams() {
					return {
						version: this.benchVersion,
					};
				},
				auto: !!this.benchVersion,
			};
		},
		options() {
			return {
				url: 'press.api.bench.options',
				initialData: {
					versions: [],
					clusters: [],
				},
				auto: true,
			};
		},
		createBench() {
			return {
				url: 'press.api.bench.new',
				validate() {
					if (!this.benchTitle) {
						throw new DashboardError('Bench Title cannot be blank');
					}
					if (!this.benchVersion) {
						throw new DashboardError('Select a version to create bench');
					}
					if (!this.agreedToRegionConsent) {
						throw new DashboardError(
							'Please agree to the above consent to create bench',
						);
					}
				},
				onSuccess(groupName) {
					this.$router.push({
						name: 'Release Group Detail Apps',
						params: { name: groupName },
					});
				},
			};
		},
	},
	methods: {
		getAppsToInstall() {
			let apps = [
				this.options.versions
					.find((v) => v.name === this.benchVersion)
					.apps.find((app) => app.name === 'frappe'),
			].map((app) => {
				return {
					name: app.name,
					source: app.source.name,
				};
			});
			// add policy apps
			apps.push(
				...this.releaseGroupPolicyApps.map((app) => {
					return {
						name: app.app,
						source: app.source,
					};
				}),
			);
			return apps;
		},
	},
	computed: {
		options() {
			return this.$resources.options.data;
		},
		creationServers() {
			return this.options?.creation_servers || [];
		},
		targetServer() {
			return this.server || this.selectedServer;
		},
		releaseGroupPolicyApps() {
			return this.$resources.releaseGroupPolicyApps.data?.policies || [];
		},
		summaryOptions() {
			return [
				{
					label: 'Frappe Framework Version',
					value: this.benchVersion,
				},
				{
					label: 'Region',
					value: this.benchRegion,
					condition: () => !this.targetServer,
				},
				{
					label: 'Server',
					value: this.targetServer,
					condition: () => this.targetServer,
				},
				{
					label: 'Title',
					value: this.benchTitle,
				},
			];
		},
	},
};
</script>
