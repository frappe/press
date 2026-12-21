<template>
	<div
		v-if="$site?.doc"
		class="grid grid-cols-1 items-start gap-5 lg:grid-cols-2"
	>
		<CustomAlerts
			:disable-last-child-bottom-margin="true"
			container-class="col-span-1 lg:col-span-2"
			ctx_type="Site"
			:ctx_name="[$site?.doc?.name, $site?.doc.server, $site?.doc?.cluster]"
		/>
		<AlertBanner
			v-if="$site?.doc?.is_server_disk_full"
			class="col-span-1 lg:col-span-2"
			type="error"
			title="This site's server is out of disk space. Until space is freed up, the site may stop responding and backups may fail, leaving your data unprotected."
		>
			<Button
				class="ml-auto min-w-[7rem]"
				variant="outline"
				link="https://docs.frappe.io/cloud/storage-addons"
			>
				More Info
			</Button>
		</AlertBanner>
		<AlertBanner
			v-if="$site?.doc?.is_database_io_high"
			class="col-span-1 lg:col-span-2"
			type="warning"
			title="The database server of this site waits on the disk for more than half of its time. With more memory, it can serve more queries from memory."
		>
			<Button
				class="ml-auto min-w-[7rem]"
				variant="outline"
				link="https://docs.frappe.io/cloud/servers/guidelines-for-choosing-a-server-plan"
			>
				More Info
			</Button>
		</AlertBanner>
		<AlertBanner
			v-if="$site?.doc?.is_database_cpu_high"
			class="col-span-1 lg:col-span-2"
			type="warning"
			title="The CPU of the database server of this site is busy for more than half of its time. Slow queries are the usual cause. Examine the slow query report of this site."
		>
			<Button
				class="ml-auto min-w-[7rem]"
				variant="outline"
				link="https://docs.frappe.io/cloud/faq/mariadb-slow-queries-in-your-site"
			>
				More Info
			</Button>
		</AlertBanner>

		<AlertBanner
			v-if="$site?.doc?.creation_failed"
			class="col-span-1 lg:col-span-2"
			type="error"
			:title="`Site creation failed. You can restore the site from a backup (from another site) or drop this site to create a new one. The site will be automatically dropped after ${$site?.doc?.creation_failure_retention_days} days if not restored.`"
		> </AlertBanner>

		<AlertBanner
			v-if="$site?.doc?.status === 'Suspended' && $site?.doc?.suspension_reason"
			class="col-span-1 lg:col-span-2"
			type="error"
			:title="`Suspension Reason: ${$site?.doc?.suspension_reason || 'Not Specified'}`"
		>
			<Button
				class="ml-auto min-w-[7rem]"
				variant="outline"
				link="https://docs.frappe.io/cloud/faq/site#my-site-is-suspended-what-do-i-do"
			>
				More Info
			</Button>
		</AlertBanner>

		<AlertBanner
			v-if="$site?.doc?.status === 'Active' && $site?.doc?.site_usage_exceeded"
			class="col-span-1 lg:col-span-2"
			type="warning"
			:title="usageExceededBannerTitle"
		>
			<Button
				class="ml-auto min-w-[7rem]"
				variant="outline"
				:route="pruneLogsRoute"
			>
				Prune Logs
			</Button>
			<Button
				class="ml-2 min-w-[7rem]"
				variant="outline"
				link="https://docs.frappe.io/cloud/faq/site#my-site-is-suspended-what-do-i-do"
			>
				More Info
			</Button>
		</AlertBanner>

		<AlertBanner
			v-else-if="isNearingDatabaseLimit"
			class="col-span-1 lg:col-span-2"
			type="warning"
			:title="databaseLimitBannerTitle"
		>
			<Button
				class="ml-auto min-w-[7rem]"
				variant="outline"
				:route="pruneLogsRoute"
			>
				Prune Logs
			</Button>
		</AlertBanner>

		<AlertBanner
			v-if="isNearingDailyComputeLimit"
			class="col-span-1 lg:col-span-2"
			type="warning"
			:title="dailyComputeLimitBannerTitle"
		>
			<Button
				class="ml-auto min-w-[7rem]"
				variant="outline"
				link="https://docs.frappe.io/cloud/daily-usage-limit-reached"
			>
				More Info
			</Button>
		</AlertBanner>

		<AlertBanner
			v-if="$site.doc.is_monitoring_disabled && $site.doc.status !== 'Archived'"
			class="col-span-1 lg:col-span-2"
			title="Site monitoring is disabled, which means we won’t be able to notify you of any downtime. Please re-enable monitoring at your earliest convenience."
			:id="$site.name"
			type="warning"
		> </AlertBanner>
		<DismissableBanner
			v-else-if="$site.doc.eol_versions.includes($site.doc.version)"
			class="col-span-1 lg:col-span-2"
			title="Your site is on an End of Life version. Upgrade to the latest version to get support, latest features and security updates."
			:id="`${$site.name}-eol`"
		>
			<Button
				class="ml-auto min-w-[7rem]"
				variant="outline"
				link="https://docs.frappe.io/cloud/sites/version-upgrade"
			>
				Upgrade Now
			</Button>
		</DismissableBanner>
		<DismissableBanner
			v-else-if="
				$site.doc.current_plan &&
				!$site.doc.current_plan?.private_benches &&
				$site.doc.group_public &&
				!$site.doc.current_plan?.is_trial_plan &&
				$site.doc.status !== 'Archived'
			"
			class="col-span-1 lg:col-span-2"
			:title="sharedBenchBannerTitle"
			:id="$site.name"
			type="gray"
		>
			<Button class="ml-auto" variant="outline" @click="showPlanChangeDialog">
				Upgrade Plan
			</Button>
		</DismissableBanner>

		<DismissableBanner
			v-else-if="
				$site.doc.current_plan &&
				$site.doc.current_plan?.private_benches &&
				$site.doc.group_public &&
				$site.doc.status !== 'Archived'
			"
			class="col-span-1 lg:col-span-2"
			title="Your site is eligible to move to a private bench with server scripts and custom apps support enabled."
			:id="$site.name"
		>
			<Button class="ml-auto" variant="outline" @click="moveToPrivateBench">
				Move to Private Bench
			</Button>
		</DismissableBanner>

		<div class="col-span-1 rounded-md border lg:col-span-2">
			<div class="grid grid-cols-2 lg:flex lg:*:flex-grow">
				<div class="border-b border-r p-5 lg:border-b-0">
					<div class="flex h-full items-center justify-between">
						<div>
							<div class="text-base text-ink-gray-7">Current Plan</div>

							<div class="mt-2 flex justify-between">
								<div>
									<div class="leading-4">
										<span class="flex items-center text-base text-ink-gray-9">
											<template v-if="$site.doc.is_dedicated_server">
												Dedicated Server Site
											</template>

											<template v-else-if="$site.doc.trial_end_date">
												{{ trialDays($site.doc.trial_end_date) }}
											</template>

											<template v-else-if="currentPlan">
												{{ $format.planTitle(currentPlan) }}

												<span v-if="currentPlan.price_inr && $isMobile">
													/mo
												</span>

												<span v-if="currentPlan.price_inr && !$isMobile">
													/month
												</span>
											</template>

											<template v-else> No plan set </template>

											<div
												class="ml-2 text-sm leading-3 text-ink-gray-6"
												v-if="
											currentPlan &&
											currentPlan.support_included &&
											!currentPlan.is_trial_plan
											"
											>
												<Tooltip text="Product support included">
													<lucide-badge-check class="h-4 w-4" />
												</Tooltip>
											</div>
										</span>
									</div>
								</div>
							</div>
						</div>
						<template v-if="!$site.doc.is_dedicated_server">
							<Button @click="showPlanChangeDialog">
								{{ currentPlan?.is_trial_plan ? 'Upgrade' : 'Change' }}
							</Button>
						</template>
						<template v-else>
							<Tooltip
								text="No individual plans needed for sites on dedicated servers"
							>
								<LucideHelpCircle class="size-4" />
							</Tooltip>
						</template>
					</div>
				</div>
				<div
					v-if="!$site.doc.is_dedicated_server"
					class="border-b p-5 lg:border-b-0 lg:border-r"
				>
					<div
						class="flex items-center justify-between text-base text-ink-gray-7"
					>
						<span>Compute</span>
						<Tooltip text="How is Compute calculated?">
							<Button
								variant="ghost"
								link="https://docs.frappe.io/cloud/billing/how-is-cpu-usage-compute-calculated-and-throttled"
								icon="help-circle"
							/>
						</Tooltip>
					</div>
					<div class="mt-2">
						<Progress
							size="md"
							:value="
								currentPlan
									? (currentUsage.cpu / currentPlan.cpu_time_per_day) * 100
									: 0
							"
						/>
						<div>
							<div class="mt-2 flex justify-between">
								<div class="text-sm text-ink-gray-6">
									{{ currentUsageLoading ? '—' : currentUsage.cpu }}
									{{ $format.plural(currentUsage.cpu, 'hour', 'hours') }}
									<template v-if="currentPlan">
										of {{ currentPlan?.cpu_time_per_day }} hours
									</template>
								</div>
							</div>
						</div>
					</div>
				</div>
				<div class="border-r p-5">
					<div
						class="flex items-center justify-between text-base text-ink-gray-7"
					>
						<div class="flex w-full">
							<div class="flex-grow">Object Storage</div>

							<Tooltip
								text="Includes private and public file uploads. Backups are not counted"
							>
								<LucideHelpCircle class="inline size-4 ml-2" />
							</Tooltip>

							<div class="h-7"></div>
						</div>
					</div>
					<div class="mt-2">
						<Progress
							size="md"
							:value="
								currentPlan
									? (currentUsage.storage / currentPlan.max_storage_usage) * 100
									: 0
							"
						/>
						<div>
							<div class="mt-2 flex justify-between">
								<div class="text-sm text-ink-gray-6">
									{{ currentUsageLoading
											? '—'
											: formatBytes(currentUsage.storage) }}
									<template
										v-if="currentPlan && !$site.doc.is_dedicated_server"
									>
										of {{ formatBytes(currentPlan.max_storage_usage) }}
									</template>
								</div>
							</div>
						</div>
					</div>
				</div>
				<div class="p-5">
					<div
						class="min-h-[1.75rem] flex items-center justify-between space-x-2"
					>
						<span class="text-base text-ink-gray-7 mb-auto">Database</span>
						<div class="flex items-center space-x-2">
							<Button
								v-if="
									(currentPlan
										? (currentUsage.database / currentPlan.max_database_usage) *
											100
										: 0) >= 80
								"
								variant="ghost"
								link="https://docs.frappe.io/cloud/faq/site#what-is-using-up-all-my-database-size"
								icon="help-circle"
							/>
							<Button
								variant="ghost"
								icon="refresh-ccw"
								@click="refreshDatabaseUsage"
								:loading="refreshingDatabaseUsage"
							/>
						</div>
					</div>
					<div class="mt-2">
						<Progress
							size="md"
							:value="
								currentPlan
									? (currentUsage.database / currentPlan.max_database_usage) *
										100
									: 0
							"
						/>
						<div>
							<div class="mt-2 flex justify-between">
								<div class="text-sm text-ink-gray-6">
									{{ currentUsageLoading
											? '—'
											: formatBytes(currentUsage.database) }}
									<template
										v-if="currentPlan && !$site.doc.is_dedicated_server"
									>
										of
										{{ formatBytes(currentPlan.max_database_usage) }}
									</template>
								</div>
							</div>
						</div>
					</div>
				</div>
			</div>
		</div>
		<div class="rounded-md border">
			<div class="h-12 border-b px-5 py-4">
				<h2 class="text-lg font-medium text-ink-gray-9">Site Information</h2>
			</div>
			<div>
				<div
					v-for="d in siteInformation"
					:key="d.label"
					class="flex items-center px-5 py-3 last:pb-5 even:bg-surface-gray-1"
				>
					<div class="w-1/3 text-base text-ink-gray-6">{{ d.label }}</div>
					<div
						class="flex w-2/3 items-center space-x-2 text-base text-ink-gray-9"
					>
						<div v-if="d.prefix">
							<component :is="d.prefix" />
						</div>
						<span> {{ d.value }} </span>
						<component v-if="d.action" :is="d.action" />
						<div v-if="d.suffix">
							<component :is="d.suffix" />
						</div>
					</div>
				</div>
			</div>
		</div>

		<SiteDailyUsage :site="site" />

		<!-- Tags -->
		<div class="col-span-1 flex items-center space-x-2 lg:col-span-2">
			<Badge
				v-for="tag in $site.doc.tags"
				:key="tag.tag"
				:label="tag.tag_name"
				size="lg"
				class="group"
			>
				<template #suffix>
					<button
						@click="removeTag(tag)"
						class="ml-1 hidden transition group-hover:block"
					>
						<lucide-x class="mt-0.5 h-3 w-3" />
					</button>
				</template>
			</Badge>
			<Badge
				variant="outline"
				size="lg"
				label="Add Tag"
				class="cursor-pointer"
				@click="showAddTagDialog"
			>
				<template #suffix>
					<lucide-plus class="h-3 w-3" />
				</template>
			</Badge>
		</div>
	</div>
</template>
<script>
import { getCachedDocumentResource, Progress, Tooltip } from 'frappe-ui'
import { defineAsyncComponent, h } from 'vue'
import { toast } from 'vue-sonner'
import InfoIcon from '~icons/lucide/info'
import { getCheapestPrivateBenchPlan } from '../data/plans'
import { renderDialog } from '../utils/components'
import { plural } from '../utils/format'
import { openInNewTab, trialDays } from '../utils/site'
import { getToastErrorMessage } from '../utils/toast'
import AlertBanner from './AlertBanner.vue'
import BenchActionsDropdown from './BenchActionsDropdown.vue'
import CustomAlerts from './CustomAlerts.vue'
import DismissableBanner from './DismissableBanner.vue'
import SiteDailyUsage from './SiteDailyUsage.vue'

// A site is rate limited once it uses all the compute its plan allows for the day
const DAILY_COMPUTE_WARNING_THRESHOLD = 80
const DATABASE_USAGE_WARNING_THRESHOLD = 80

export default {
	name: 'SiteOverview',
	props: ['site'],
	components: {
		SiteDailyUsage,
		Progress,
		AlertBanner,
		DismissableBanner,
		CustomAlerts,
	},
	data() {
		return {
			isSetupWizardComplete: true,
			refreshingDatabaseUsage: false,
		}
	},
	mounted() {
		// Watch from here: a `watch` option reads $resources before it exists and caches it as undefined
		this.$watch(
			() => this.isNearingDatabaseLimit,
			(nearing) => nearing && this.$resources.prunableLogs.fetch(),
			{ immediate: true },
		)
		if (this.$site?.doc?.status === 'Active') {
			this.$site.isSetupWizardComplete.submit().then((res) => {
				this.isSetupWizardComplete = res
			})
		}
	},
	methods: {
		showPlanChangeDialog() {
			let SitePlansDialog = defineAsyncComponent(
				() => import('../components/ManageSitePlansDialog.vue'),
			)
			renderDialog(h(SitePlansDialog, { site: this.site }))
		},
		moveToPrivateBench() {
			let SiteMigrationDialog = defineAsyncComponent(
				() => import('./site/SiteMigration.vue'),
			)
			const defaultBenchName = this.$site?.doc?.group_title
				? `${this.$site.doc.group_title} - Cloned`
				: null
			renderDialog(
				h(SiteMigrationDialog, {
					site: this.site,
					defaultAction: 'Move Site To Different Server / Bench',
					defaultNewBenchName: defaultBenchName,
				}),
			)
		},
		showEnableMonitoringDialog() {
			let SiteEnableMonitoringDialog = defineAsyncComponent(
				() => import('./site/SiteEnableMonitoringDialog.vue'),
			)
			renderDialog(h(SiteEnableMonitoringDialog, { site: this.site }))
		},
		formatBytes(v) {
			return this.$format.bytes(v, 2, 2)
		},
		loginAsAdmin() {
			openInNewTab(this.$site.loginAsAdmin.submit({ reason: '' }))
		},
		loginAsTeam() {
			if (this.$site.doc?.additional_system_user_created) {
				openInNewTab(this.$site.loginAsTeam.submit({ reason: '' }))
			} else {
				this.loginAsAdmin()
			}
		},
		removeTag(tag) {
			toast.promise(
				this.$site.removeTag.submit({
					tag: tag.tag_name,
				}),
				{
					loading: 'Removing tag...',
					success: `Tag ${tag.tag_name} removed`,
					error: (e) => getToastErrorMessage(e),
				},
			)
		},
		showAddTagDialog() {
			const TagsDialog = defineAsyncComponent(
				() => import('../dialogs/TagsDialog.vue'),
			)
			renderDialog(h(TagsDialog, { doctype: 'Site', docname: this.site }))
		},
		trialDays,
		refreshDatabaseUsage() {
			this.refreshingDatabaseUsage = true
			this.$resources.refreshDatabaseUsage.submit()
		},
	},
	resources: {
		currentUsage() {
			return {
				url: 'press.api.client.run_doc_method',
				makeParams() {
					return {
						dt: 'Site',
						dn: this.site,
						method: 'get_current_usage',
					}
				},
				auto: true,
			}
		},
		prunableLogs() {
			return {
				url: 'press.api.client.run_doc_method',
				makeParams() {
					return {
						dt: 'Site',
						dn: this.site,
						method: 'get_prunable_logs',
					}
				},
				auto: false,
			}
		},
		refreshDatabaseUsage() {
			return {
				url: 'press.api.client.run_doc_method',
				makeParams() {
					return {
						dt: 'Site',
						dn: this.site,
						method: 'refresh_database_usage',
					}
				},
				onSuccess: (e) => {
					let isSynced = e?.message?.synced ?? true
					let refreshAfterSeconds = e?.message?.refresh_after_seconds ?? 0
					let refreshAfterMinutes = Math.ceil(refreshAfterSeconds / 60)
					if (isSynced) {
						this.refreshingDatabaseUsage = false
						let message = refreshAfterSeconds
							? `Database usage refreshed. You can refresh again after ${refreshAfterMinutes} minute(s).`
							: 'Database usage refreshed.'
						toast.success(message)
						this.$resources.currentUsage.reload()
					} else {
						setTimeout(() => {
							this.$resources.refreshDatabaseUsage.reload()
						}, 3000)
					}
				},
				auto: false,
			}
		},
	},
	computed: {
		sharedBenchBannerTitle() {
			const plan = getCheapestPrivateBenchPlan(this.$site.doc.server_provider)
			const benefits = plan
				? `Plans from ${this.$format.planTitle(plan)}/mo in this region allow a private bench`
				: 'Upgrade plan to enjoy more benefits'
			return `Your site is currently on a shared bench. ${benefits}. <a href='https://frappecloud.com/shared-hosting#benches' class='underline' target='_blank'>Learn more</a>.`
		},
		siteInformation() {
			return [
				{
					label: 'Owned by',
					value: this.$site.doc?.owner_email,
				},
				{
					label: 'Created by',
					value: this.$site.doc?.signup_by || this.$site.doc?.owner,
				},
				{
					label: 'Created on',
					value: this.$format.date(
						this.$site.doc?.signup_time || this.$site.doc?.creation,
					),
				},
				{
					label: 'Region',
					value: this.$site.doc?.cluster.title,
					prefix: h('img', {
						src: this.$site.doc?.cluster.image,
						alt: this.$site.doc?.cluster.title,
						class: 'h-4 w-4',
					}),
				},
				{
					label: 'Bench',
					value: this.$site.doc?.bench,
					action: this.$team?.doc?.is_desk_user
						? h(BenchActionsDropdown, {
								bench: this.$site.doc?.bench,
								releaseGroup: this.$site.doc?.group,
								class: 'ml-auto',
							})
						: null,
				},
				{
					label: 'Inbound IP',
					value: this.$site.doc?.inbound_ip,
					suffix: h(
						Tooltip,
						{
							text: 'Use this for adding A records for your site',
						},
						() => h(InfoIcon, { class: 'h-4 w-4 text-ink-gray-5' }),
					),
				},
				{
					label: 'Outbound IP',
					value: this.$site.doc?.outbound_ip,
					suffix: h(
						Tooltip,
						{
							text: 'Use this for whitelisting our server on a 3rd party service',
						},
						() => h(InfoIcon, { class: 'h-4 w-4 text-ink-gray-5' }),
					),
				},
			]
		},
		currentPlan() {
			if (!this.$site?.doc?.current_plan || !this.$team?.doc) return null

			const currency = this.$team.doc.currency
			return {
				price:
					currency === 'INR'
						? this.$site.doc.current_plan.price_inr
						: this.$site.doc.current_plan.price_usd,
				price_per_day:
					currency === 'INR'
						? this.$site.doc.current_plan.price_per_day_inr
						: this.$site.doc.current_plan.price_per_day_usd,
				currency: currency === 'INR' ? '₹' : '$',
				...this.$site.doc.current_plan,
			}
		},
		currentUsage() {
			return (
				this.$resources?.currentUsage?.data?.message ?? {
					cpu: 0,
					storage: 0,
					database: 0,
				}
			)
		},
		currentUsageLoading() {
			return this.$resources?.currentUsage?.loading ?? true
		},
		dailyComputeUsage() {
			const limit = this.currentPlan?.cpu_time_per_day
			if (!limit || this.currentUsageLoading) return 0
			return Math.round((this.currentUsage.cpu / limit) * 100)
		},
		isNearingDailyComputeLimit() {
			if (this.$site?.doc?.status !== 'Active') return false
			if (this.$site?.doc?.is_dedicated_server) return false
			return this.dailyComputeUsage >= DAILY_COMPUTE_WARNING_THRESHOLD
		},
		databaseUsagePercent() {
			const limit = this.currentPlan?.max_database_usage
			if (!limit || this.currentUsageLoading) return 0
			return Math.round((this.currentUsage.database / limit) * 100)
		},
		isNearingDatabaseLimit() {
			if (this.$site?.doc?.status !== 'Active') return false
			if (this.$site?.doc?.is_dedicated_server) return false
			return this.databaseUsagePercent >= DATABASE_USAGE_WARNING_THRESHOLD
		},
		databaseLimitBannerTitle() {
			const logsSize =
				this.$resources.prunableLogs?.data?.message?.total_size ?? 0
			const logs = logsSize
				? ` Old logs, such as document versions and error logs, take up ${this.$format.bytes(logsSize)} of it.`
				: ''
			return `Database usage is at ${this.databaseUsagePercent}% of this plan's limit.${logs} Prune old logs or upgrade the plan to stay within the limit.`
		},
		usageExceededBannerTitle() {
			const title =
				'Database or disk usage exceeds the plan limits. Upgrade the plan or reduce usage to avoid suspension.'
			const daysLeft = this.$site?.doc?.usage_suspension_days_left
			if (daysLeft == null) return title
			if (daysLeft <= 1) return `${title} The site will be suspended within one day.`
			return `${title} The site will be suspended in ${daysLeft} days.`
		},
		pruneLogsRoute() {
			return {
				name: 'Site Detail Actions',
				params: { name: this.site },
				query: { action: 'Prune old logs' },
			}
		},
		dailyComputeLimitBannerTitle() {
			const used =
				this.dailyComputeUsage >= 100
					? 'This site has used all the compute time its plan includes for today. Some requests will fail until the count resets.'
					: `This site has used ${this.dailyComputeUsage}% of the compute time its plan includes for today. At 100%, requests start to fail.`
			return `${used}${this.dailyComputeResetText}`
		},
		dailyComputeResetText() {
			const hours = Math.ceil(
				this.currentUsage.hours_until_cpu_usage_resets ?? 0,
			)
			if (!hours) return ''
			return ` The count resets in ${hours} ${plural(hours, 'hour', 'hours')}.`
		},
		$site() {
			return getCachedDocumentResource('Site', this.site)
		},
	},
}
</script>
