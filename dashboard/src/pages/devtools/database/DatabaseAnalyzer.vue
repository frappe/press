<template>
	<Header class="sticky top-0 z-10 bg-surface-white">
		<div
			class="flex w-full flex-col gap-2 md:flex-row md:items-center md:justify-between"
		>
			<div class="flex flex-row items-center gap-2">
				<!-- Title -->
				<Breadcrumbs
					:items="[
						{ label: 'Dev Tools', route: '/database-analyzer' },
						{ label: 'Database Analyzer', route: '/database-analyzer' },
					]"
				/>
			</div>
			<div class="flex flex-row gap-2">
				<DevToolsAccessButton document-type="Site" :document-name="site" />
				<LinkControl
					class="cursor-pointer"
					:options="{
						doctype: 'Site',
						filters: {
							status: ['in', ['Active', 'Suspended', 'Broken', 'Inactive']],
						},
						devToolsLock: true,
					}"
					placeholder="Select a site"
					v-model="site"
				/>
				<Button
					:disabled="!site"
					variant="subtle"
					iconLeft="refresh-ccw"
					@click="refreshDatabaseUsage"
					:loading="
						site &&
						(refreshingDatabaseUsage ||
							(!isRequiredInformationReceived && !$resources.tableSchemas.error))
					"
					>Refresh</Button
				>
			</div>
		</div>
	</Header>
	<div class="m-5">
		<!-- body -->
		<div class="mt-2 flex flex-col" v-if="isRequiredInformationReceived">
			<!-- Database Size Analyzer -->
			<div>
				<div class="flex flex-row items-center justify-between">
					<p class="text-base font-medium text-ink-gray-8">
						Database Size Breakup
					</p>
					<div class="flex flex-row gap-2">
						<Button @click="this.showTableSchemaSizeDetailsDialog = true">
							View Details
						</Button>
						<Button
							@click="(_) => optimizeTable()"
							:loading="this.$resources.optimizeTable.loading"
						>
							Optimize Tables
						</Button>
					</div>
				</div>

				<!-- Slider -->
				<div
					class="mb-4 mt-4 flex h-7 w-full cursor-pointer items-start justify-start overflow-clip rounded border bg-surface-gray-1 pl-0"
					@click="showTableSchemaSizeDetailsDialog = true"
				>
					<div
						class="h-7"
						:style="{
							backgroundColor: '#E86C13',
							width: `${databaseSizeBreakup.data_size_percentage}%`,
						}"
					></div>
					<div
						class="h-7"
						:style="{
							backgroundColor: '#34BAE3',
							width: `${databaseSizeBreakup.index_size_percentage}%`,
						}"
					></div>
					<div
						class="h-7"
						:style="{
							backgroundColor: '#FFBF00',
							width: `${databaseSizeBreakup.claimable_size_percentage}%`,
						}"
					></div>
				</div>
				<!-- Table -->
				<div
					class="full flex w-full flex-col items-start justify-start overflow-y-auto rounded px-1.5"
				>
					<div class="flex w-full items-center justify-start gap-x-2 py-3">
						<div
							class="h-2 w-2 rounded-full"
							style="background-color: #e86c13"
						></div>
						<span class="text-sm text-ink-gray-8">Data Size</span
						><span class="ml-auto text-sm text-ink-gray-8">{{
							formatSizeInMB(this.databaseSizeBreakup.data_size)
						}}</span>
					</div>
					<div
						class="flex w-full items-center justify-start gap-x-2 border-t py-3"
					>
						<div
							class="h-2 w-2 rounded-full"
							style="background-color: #34bae3"
						></div>
						<span class="text-sm text-ink-gray-8">Index Size</span
						><span class="ml-auto text-sm text-ink-gray-8"
							>{{ formatSizeInMB(this.databaseSizeBreakup.index_size) }}
						</span>
					</div>
					<div
						class="flex w-full items-center justify-start gap-x-2 border-t py-3"
					>
						<div
							class="h-2 w-2 rounded-full"
							style="background-color: #ffbf00"
						></div>
						<span class="text-sm text-ink-gray-8">Claimable Space</span
						><span class="ml-auto text-sm text-ink-gray-8"
							>{{ formatSizeInMB(this.databaseSizeBreakup.claimable_size) }}
						</span>
					</div>
					<div
						class="flex w-full items-center justify-start gap-x-2 border-t py-3"
					>
						<div
							class="h-2 w-2 rounded-full"
							style="background-color: #e2e2e2"
						></div>
						<span class="text-sm text-ink-gray-8">Free Space</span
						><span class="ml-auto text-sm text-ink-gray-8"
							>{{ formatSizeInMB(this.databaseSizeBreakup.free_size) }}
						</span>
					</div>
				</div>
				<!-- Message -->
				<AlertBanner
					title="Do you want to cleanup the reclaimable space?"
					type="info"
					:showIcon="false"
					class="my-3"
				>
					<Button
						class="ml-auto"
						variant="outline"
						link="https://docs.frappe.io/cloud/sites/monitoring#how-to-check-for-reclaimable-space"
					>
						Documentation
					</Button>
				</AlertBanner>
			</div>

			<!-- Database Processes -->
			<ToggleContent
				class="mt-3"
				label="Database Processes"
				subLabel="Analyze the processes of the database"
			>
				<template #actions>
					<div>
						<Button
							:loading="this.$resources.databaseProcesses.loading"
							loading-text="Refreshing"
							icon-left="rotate-ccw"
							@click.stop="this.$resources.databaseProcesses.submit()"
							>Refresh</Button
						>
					</div>
				</template>
				<template #default>
					<div
						v-if="this.$resources.databaseProcesses.loading"
						class="flex h-60 w-full items-center justify-center gap-2 text-base text-ink-gray-7"
					>
						<Spinner class="w-4" /> Loading Database Processes
					</div>
					<ResultTable
						v-else
						class="mt-2"
						:columns="databaseProcesses.columns"
						:data="databaseProcesses.data"
						:alignColumns="alignColumns"
						:cellFormatters="cellFormatters"
						:fullViewFormatters="fullViewFormatters"
						actionHeaderLabel="Kill"
						:actionComponent="DatabaseProcessKillButton"
						:actionComponentProps="{
							site: this.site,
						}"
						:enableCSVExport="false"
						:borderLess="true"
					/>
				</template>
			</ToggleContent>

			<!-- Database Locks -->
			<ToggleContent
				class="mt-3"
				label="Database Locks"
				subLabel="Analyze the lock waits of the database"
			>
				<template #actions>
					<div class="flex flex-row items-center gap-4">
						<div
							class="flex flex-row items-center gap-2"
							@click.stop="() => {}"
						>
							<Switch v-model="autoRefreshDatabaseLocks" />
							<p class="text-base text-ink-gray-7">Auto Refresh</p>
						</div>
						<Button
							:loading="this.$resources.databaseLocks.loading"
							loading-text="Refreshing"
							icon-left="rotate-ccw"
							@click.stop="this.$resources.databaseLocks.submit()"
							>Refresh</Button
						>
					</div>
				</template>
				<template #default>
					<div
						v-if="
							this.$resources.databaseLocks.loading &&
							!databaseLocks?.data?.length
						"
						class="flex h-60 w-full items-center justify-center gap-2 text-base text-ink-gray-7"
					>
						<Spinner class="w-4" /> Loading Database Locks
					</div>
					<ResultTable
						v-else
						class="mt-2"
						:columns="databaseLocks.columns"
						:data="databaseLocks.data"
						:alignColumns="alignColumns"
						:cellFormatters="cellFormatters"
						:fullViewFormatters="fullViewFormatters"
						:enableCSVExport="false"
						:borderLess="true"
					/>
				</template>
			</ToggleContent>

			<!-- Queries Information -->
			<ToggleContent
				class="mt-3"
				label="SQL Query Analysis"
				subLabel="Check the concerning queries that might be affecting your database performance"
			>
				<div class="mt-1">
					<FTabs
						:tabs="queryTabs"
						v-model="queryTabIndex"
						v-if="queryTabs.length"
					>
						<template #tab-panel="{ tab }">
							<DatabasePerformanceSchemaDisabledNotice
								v-if="
									(tab.label === 'Time Consuming Queries' ||
										tab.label === 'Full Table Scan Queries') &&
									!isPerformanceSchemaEnabled
								"
								:isDedicatedServer="isDedicatedServer"
							/>
							<ResultTable
								v-else
								:columns="tab.columns"
								:data="tab.data"
								:alignColumns="alignColumns"
								:cellFormatters="cellFormatters"
								:fullViewFormatters="fullViewFormatters"
								:enableCSVExport="false"
								:borderLess="true"
								:isTruncateText="true"
							/>
						</template>
					</FTabs>
				</div>
			</ToggleContent>

			<!-- Indexes Information -->
			<ToggleContent
				class="mt-3"
				label="Database Index Analysis"
				subLabel="Analyze the indexes of the database"
			>
				<div class="mt-1">
					<FTabs
						:tabs="databaseIndexesTab"
						v-model="dbIndexTabIndex"
						v-if="databaseIndexesTab.length"
					>
						<template #tab-panel="{ tab }">
							<DatabasePerformanceSchemaDisabledNotice
								v-if="
									(tab.label === 'Unused Indexes' ||
										tab.label === 'Suggested Indexes') &&
									!isPerformanceSchemaEnabled
								"
								:isDedicatedServer="isDedicatedServer"
							/>
							<div v-else-if="tab.label === 'Suggested Indexes'">
								<div
									v-if="
										!isIndexSuggestionTriggered ||
										this.$resources.suggestDatabaseIndexes.loading ||
										this.fetchingDatabaseIndex
									"
									class="flex h-60 flex-col items-center justify-center gap-4"
								>
									<Button
										variant="outline"
										@click="
											() => {
												this.isIndexSuggestionTriggered = true;
												this.$resources.suggestDatabaseIndexes.submit();
											}
										"
										:loading="
											this.$resources.suggestDatabaseIndexes.loading ||
											this.fetchingDatabaseIndex
										"
										>Suggest Indexes</Button
									>
									<p class="text-base text-ink-gray-7">
										This may take a while to analyze
									</p>
								</div>
								<ResultTable
									v-else
									:columns="suggestedDatabaseIndexes.columns"
									:data="suggestedDatabaseIndexes.data"
									:alignColumns="alignColumns"
									:cellFormatters="cellFormatters"
									:fullViewFormatters="fullViewFormatters"
									:enableCSVExport="false"
									:borderLess="true"
									actionHeaderLabel="Add Index"
									:actionComponent="DatabaseAddIndexButton"
									:actionComponentProps="{
										site: this.site,
									}"
									:isTruncateText="true"
								/>
							</div>
							<ResultTable
								v-else
								:columns="tab.columns"
								:data="tab.data"
								:alignColumns="alignColumns"
								:cellFormatters="cellFormatters"
								:fullViewFormatters="fullViewFormatters"
								:isTruncateText="true"
								:enableCSVExport="false"
								:borderLess="true"
							/>
						</template>
					</FTabs>
				</div>
			</ToggleContent>

			<DatabaseTableSchemaSizeDetailsDialog
				v-if="this.site"
				:site="this.site"
				:tableSchemas="tableSchemas"
				v-model="showTableSchemaSizeDetailsDialog"
				:viewSchemaDetails="viewTableSchemaDetails"
				:optimizeTable="optimizeTable"
			/>

			<DatabaseTableSchemaDialog
				v-if="this.site"
				:site="this.site"
				:tableSchemas="tableSchemas"
				:pre-selected-schema="preSelectedSchemaForSchemaDialog"
				v-model="showTableSchemasDialog"
			/>
		</div>
		<div
			v-else-if="!site"
			class="flex h-full min-h-[80vh] w-full items-center justify-center gap-2 text-ink-gray-7"
		>
			Select a site to get started
		</div>
		<div
			v-else-if="$resources.tableSchemas.error"
			class="flex h-full min-h-[80vh] w-full items-center justify-center"
		>
			<ErrorMessage :message="$resources.tableSchemas.error" />
		</div>
		<div
			class="flex h-full min-h-[80vh] w-full items-center justify-center gap-2 text-ink-gray-7"
			v-else
		>
			<Spinner class="w-4" /> Loading Table Schemas
		</div>
	</div>
</template>
<script>
import Header from '../../../components/Header.vue';
import { Tabs, Breadcrumbs, Switch, ErrorMessage } from 'frappe-ui';
import LinkControl from '../../../components/LinkControl.vue';
import DevToolsAccessButton from '../../../components/devtools/DevToolsAccessButton.vue';
import ObjectList from '../../../components/ObjectList.vue';
import { h, markRaw } from 'vue';
import { toast } from 'vue-sonner';
import { formatValue } from '../../../utils/format';
import ToggleContent from '../../../components/ToggleContent.vue';
import ResultTable from '../../../components/devtools/database/SQLResultTable.vue';
import DatabaseProcessKillButton from '../../../components/devtools/database/DatabaseProcessKillButton.vue';
import DatabaseTableSchemaDialog from '../../../components/devtools/database/DatabaseTableSchemaDialog.vue';
import DatabaseTableSchemaSizeDetailsDialog from '../../../components/devtools/database/DatabaseTableSchemaSizeDetailsDialog.vue';
import DatabaseAddIndexButton from '../../../components/devtools/database/DatabaseAddIndexButton.vue';
import DatabasePerformanceSchemaDisabledNotice from '../../../components/devtools/database/DatabasePerformanceSchemaDisabledNotice.vue';
import { confirmDialog } from '../../../utils/components';
import { set } from '@vueuse/core';

export default {
	name: 'DatabaseAnalyzer',
	components: {
		Header,
		Breadcrumbs,
		FTabs: Tabs,
		LinkControl,
		ObjectList,
		ToggleContent,
		ResultTable,
		DatabaseTableSchemaDialog,
		DatabaseTableSchemaSizeDetailsDialog,
		DatabaseProcessKillButton,
		DatabasePerformanceSchemaDisabledNotice,
		Switch,
		ErrorMessage,
		DevToolsAccessButton,
	},
	data() {
		return {
			site: null,
			errorMessage: null,
			isIndexSuggestionTriggered: false,
			queryTabIndex: 0,
			dbIndexTabIndex: 0,
			autoRefreshDatabaseLocks: true,
			showTableSchemaSizeDetailsDialog: false,
			preSelectedSchemaForSchemaDialog: null,
			showTableSchemasDialog: false,
			fetchingDatabaseIndex: false,
			forceSchemaRefresh: false,
			DatabaseProcessKillButton: markRaw(DatabaseProcessKillButton),
			DatabaseAddIndexButton: markRaw(DatabaseAddIndexButton),
			refreshingDatabaseUsage: false,
		};
	},
	mounted() {
		const url = new URL(window.location.href);
		const site_name = url.searchParams.get('site');
		if (site_name) {
			this.site = site_name;
		}
	},
	watch: {
		autoRefreshDatabaseLocks(val) {
			if (val && this.site) {
				this.$resources.databaseLocks.data = null;
				this.$resources.databaseLocks.submit();
			}
		},
		site(site_name) {
			if (!site_name) return;
			// set site to query param ?site=site_name
			const url = new URL(window.location.href);
			url.searchParams.set('site', site_name);
			window.history.pushState({}, '', url);

			// reset state
			this.data = null;
			this.errorMessage = null;
			this.fetchTableSchemas({
				site_name: site_name,
			});
			this.$resources.site.submit();
			this.$resources.databasePerformanceReport.submit({
				dt: 'Site',
				dn: site_name,
				method: 'get_database_performance_report',
			});
			this.$resources.databaseProcesses.submit({
				dt: 'Site',
				dn: site_name,
				method: 'fetch_database_processes',
			});
			this.$resources.databaseLocks.submit({
				dt: 'Site',
				dn: site_name,
				method: 'fetch_database_locks',
			});
		},
	},
	resources: {
		site() {
			return {
				url: 'press.api.client.get',
				initialData: {},
				makeParams: () => {
					return { doctype: 'Site', name: this.site };
				},
				auto: false,
			};
		},
		tableSchemas() {
			return {
				url: 'press.api.client.run_doc_method',
				initialData: {},
				auto: false,
				makeParams: () => {
					return {
						dt: 'Site',
						dn: this.site,
						method: 'fetch_database_table_schema',
						args: {
							reload: this.forceSchemaRefresh,
						},
					};
				},
				onSuccess: (data) => {
					this.forceSchemaRefresh = false;
					if (data?.message?.loading) {
						setTimeout(this.fetchTableSchemas, 5000);
					}
				},
			};
		},
		optimizeTable() {
			return {
				url: 'press.api.client.run_doc_method',
				initialData: {},
				auto: false,
				onSuccess: (data) => {
					console.log(data);
					if (data?.message) {
						if (data?.message?.success) {
							toast.success(data?.message?.message);
							console.log(
								`/sites/${this.site}/insights/jobs/${data?.message?.job_name}`,
							);
							this.$router.push(
								`/sites/${this.site}/insights/jobs/${data?.message?.job_name}`,
							);
						} else {
							toast.error(data?.message?.message);
						}
					}
				},
			};
		},
		databasePerformanceReport() {
			return {
				url: 'press.api.client.run_doc_method',
				initialData: {},
				makeParams: () => {
					return {
						dt: 'Site',
						dn: this.site,
						method: 'get_database_performance_report',
					};
				},
				auto: false,
			};
		},
		suggestDatabaseIndexes() {
			return {
				url: 'press.api.client.run_doc_method',
				initialData: {},
				makeParams: () => {
					return {
						dt: 'Site',
						dn: this.site,
						method: 'suggest_database_indexes',
					};
				},
				onSuccess: (data) => {
					if (data?.message) {
						this.fetchingDatabaseIndex =
							this.$resources.suggestDatabaseIndexes?.data?.message?.loading ??
							false;
						if (this.fetchingDatabaseIndex) {
							setTimeout(() => {
								this.$resources.suggestDatabaseIndexes.submit();
							}, 5000);
						}
					}
				},
				auto: false,
			};
		},
		databaseProcesses() {
			return {
				url: 'press.api.client.run_doc_method',
				initialData: {},
				makeParams: () => {
					return {
						dt: 'Site',
						dn: this.site,
						method: 'fetch_database_processes',
					};
				},
				auto: false,
			};
		},
		databaseLocks() {
			return {
				url: 'press.api.client.run_doc_method',
				initialData: {},
				makeParams: () => {
					return {
						dt: 'Site',
						dn: this.site,
						method: 'fetch_database_locks',
					};
				},
				onSuccess: (data) => {
					const locks = data?.message ?? [];
					if (locks.length > 0) {
						// Locks found - stop auto refresh
						this.autoRefreshDatabaseLocks = false;
					} else if (this.autoRefreshDatabaseLocks) {
						// No locks yet - keep polling
						setTimeout(() => {
							if (this.autoRefreshDatabaseLocks && this.site) {
								this.$resources.databaseLocks.submit();
							}
						}, 5000);
					}
				},
				auto: false,
			};
		},
		refreshDatabaseUsage() {
			return {
				url: 'press.api.client.run_doc_method',
				makeParams() {
					return {
						dt: 'Site',
						dn: this.site,
						method: 'refresh_database_usage',
					};
				},
				onSuccess: (e) => {
					let isSynced = e?.message?.synced ?? true;
					let refreshAfterSeconds = e?.message?.refresh_after_seconds ?? 0;
					let refreshAfterMinutes = Math.ceil(refreshAfterSeconds / 60);
					if (isSynced) {
						this.refreshingDatabaseUsage = false;
						let message = refreshAfterSeconds
							? `Database usage refreshed. You can refresh again after ${refreshAfterMinutes} minute(s).`
							: 'Database usage refreshed.';
						toast.success(message);
						this.fetchTableSchemas({
							reload: true,
						});
					} else {
						setTimeout(() => {
							this.$resources.refreshDatabaseUsage.reload();
						}, 3000);
					}
				},
				auto: false,
			};
		},
	},
	computed: {
		site_info() {
			return this.$resources.site.data;
		},
		isRequiredInformationReceived() {
			if (this.$resources.site?.loading ?? true) return false;
			if (this.$resources.tableSchemas.loading) return false;
			if (this.$resources.tableSchemas?.data?.message?.loading) return false;
			if (!this.$resources.tableSchemas?.data?.message?.data) return false;
			if (this.$resources.tableSchemas?.data?.message?.data == {}) return false;
			if (!this.$resources.databasePerformanceReport?.data?.message)
				return false;
			return true;
		},
		tableSchemas() {
			if (!this.isRequiredInformationReceived) return [];
			let result = this.$resources.tableSchemas?.data?.message?.data ?? [];
			return result;
		},
		tableSizeInfo() {
			if (!this.isRequiredInformationReceived) return [];
			let data = [];
			for (const tableName in this.tableSchemas) {
				const table = this.tableSchemas[tableName];
				data.push({
					table_name: tableName,
					data_size_mb: (table.size.data_length / (1024 * 1024)).toFixed(3),
					index_size_mb: (table.size.index_length / (1024 * 1024)).toFixed(3),
					data_free_mb: (table.size.data_free / (1024 * 1024)).toFixed(3),
					total_size_mb: (table.size.total_size / (1024 * 1024)).toFixed(3),
					no_of_columns: table.columns.length,
				});
			}
			return data;
		},
		tableAnalysisTableOptions() {
			if (!this.isRequiredInformationReceived) return [];
			return {
				data: () => this.tableSizeInfo,
				hideControls: true,
				columns: [
					{
						label: 'Table Name',
						fieldname: 'table_name',
						width: 0.5,
						type: 'Component',
						component({ row }) {
							return h(
								'div',
								{
									class: 'truncate text-base cursor-copy',
									onClick() {
										if ('clipboard' in navigator) {
											navigator.clipboard.writeText(row.table_name);
											toast.success('Copied to clipboard');
										}
									},
								},
								[row.table_name],
							);
						},
					},
					{
						label: 'Size (MB)',
						fieldname: 'total_size_mb',
						width: 0.5,
					},
					{
						label: 'No of Columns',
						fieldname: 'no_of_columns',
						width: 0.5,
					},
				],
			};
		},
		databaseSizeBreakup() {
			if (!this.isRequiredInformationReceived) return null;
			let data_size = this.tableSizeInfo.reduce(
				(a, b) => a + parseFloat(b.data_size_mb),
				0,
			);
			data_size = data_size.toFixed(2);

			let index_size = this.tableSizeInfo.reduce(
				(a, b) => a + parseFloat(b.index_size_mb),
				0,
			);
			index_size = index_size.toFixed(2);

			let claimable_size = this.tableSizeInfo.reduce(
				(a, b) => a + parseFloat(b.data_free_mb),
				0,
			);

			let database_size_limit =
				this.site_info.current_plan.max_database_usage.toFixed(2);

			return {
				data_size,
				index_size,
				claimable_size,
				database_size_limit,
				free_size: (
					database_size_limit -
					data_size -
					index_size -
					claimable_size
				).toFixed(2),
				data_size_percentage: parseInt((data_size / database_size_limit) * 100),
				index_size_percentage: parseInt(
					(index_size / database_size_limit) * 100,
				),
				claimable_size_percentage: parseInt(
					(claimable_size / database_size_limit) * 100,
				),
			};
		},
		isDedicatedServer() {
			return Boolean(this.site_info?.is_dedicated_server);
		},
		isPerformanceSchemaEnabled() {
			const result = this.$resources.databasePerformanceReport?.data?.message;
			if (!result) return false;
			return result['is_performance_schema_enabled'];
		},
		queryTabs() {
			if (!this.isRequiredInformationReceived) return [];
			const result = this.$resources.databasePerformanceReport?.data?.message;
			if (!result) return [];
			let prepared_result = [
				{
					label: 'Slow Queries',
					columns: ['Rows Examined', 'Rows Sent', 'Calls', 'Duration', 'Query'],
					data: result['slow_queries'].map((e) => {
						return [e.rows_examined, e.rows_sent, e.count, e.duration, e.query];
					}),
				},
				{
					label: 'Time Consuming Queries',
					columns: ['Percentage', 'Calls', 'Avg Time', 'Query'],
					data: result['top_10_time_consuming_queries'].map((e) => {
						return [
							Math.round(e['percent'], 1),
							e['calls'],
							e['avg_time_ms'],
							e['query'],
						];
					}),
				},
				{
					label: 'Full Table Scan Queries',
					columns: ['Rows Examined', 'Rows Sent', 'Calls', 'Query'],
					data: result['top_10_queries_with_full_table_scan'].map((e) => {
						return [e['rows_examined'], e['rows_sent'], e['calls'], e['query']];
					}),
				},
			];
			return prepared_result;
		},
		databaseIndexesTab() {
			if (!this.isRequiredInformationReceived) return [];
			const result = this.$resources.databasePerformanceReport?.data?.message;
			if (!result) return [];
			let prepared_result = [
				{
					label: 'Suggested Indexes',
					columns: ['Table', 'Column', 'Index Name', 'Sample Query'],
					data: [],
				},
				{
					label: 'Redundant Indexes',
					columns: [
						'Table Name',
						'Dominant Index',
						'Dominant Index Columns',
						'Redundant Index',
						'Redundant Index Columns',
					],
					data: result['redundant_indexes'].map((e) => {
						return [
							e['table_name'],
							e['dominant_index_name'],
							e['dominant_index_columns'],
							e['redundant_index_name'],
							e['redundant_index_columns'],
						];
					}),
				},
				{
					label: 'Unused Indexes',
					columns: ['Table Name', 'Index Name'],
					data: result['unused_indexes'].map((e) => {
						return [e['table_name'], e['index_name']];
					}),
				},
			];
			return prepared_result;
		},
		suggestedDatabaseIndexes() {
			if (!this.isRequiredInformationReceived) return [];
			const result =
				this.$resources.suggestDatabaseIndexes?.data?.message?.data ?? [];
			let data = [];
			for (const record of result) {
				for (const index of record.suggested_indexes) {
					data.push([index.table, index.column, record.normalized]);
				}
			}
			return {
				columns: ['Table', 'Column', 'Slow Query'],
				data: data,
			};
		},
		databaseProcesses() {
			if (!this.isRequiredInformationReceived) return null;
			const result = this.$resources.databaseProcesses.data?.message ?? [];
			return {
				columns: ['ID', 'State', 'Time', 'User', 'Host', 'Command', 'Query'],
				data: result.map((e) => {
					return [
						e['id'],
						e['state'],
						e['time'],
						e['db_user'],
						e['db_user_host'],
						e['command'],
						e['query'],
					];
				}),
			};
		},
		databaseLocks() {
			if (!this.isRequiredInformationReceived) return null;
			// 		fields = ["lock_id", "trx_id", "trx_query", "lock_mode", "lock_type", "lock_table", "lock_index", "trx_state", "trx_operation_state", "trx_started", "trx_rows_locked", "trx_rows_modified"]

			const result = this.$resources.databaseLocks.data?.message ?? [];
			return {
				columns: [
					'ID',
					'Type',
					'Mode',
					'Table',
					'Index',
					'State',
					'Started',
					'Query',
					'Rows Locked',
					'Rows Modified',
				],
				data: result.map((e) => {
					return [
						e['trx_id'],
						e['lock_type'],
						e['lock_mode'],
						e['lock_table'],
						e['lock_index'],
						e['trx_state'],
						this.formatTrxStarted(e['trx_started']),
						e['trx_query'],
						e['trx_rows_locked'],
						e['trx_rows_modified'],
					];
				}),
			};
		},
		cellFormatters() {
			return {
				'Rows Examined': (v) => formatValue(v, 'commaSeperatedNumber'),
				'Rows Sent': (v) => formatValue(v, 'commaSeperatedNumber'),
				Calls: (v) => formatValue(v, 'commaSeperatedNumber'),
				'Avg Time': (v) => formatValue(v, 'durationMilliseconds'),
				Duration: (v) => formatValue(v, 'durationSeconds'),
				Time: (v) => formatValue(v, 'durationSeconds'),
			};
		},
		fullViewFormatters() {
			return {
				Query: (v) => formatValue(v, 'sql'),
			};
		},
		alignColumns() {
			return {
				Percentage: 'right',
				'Rows Examined': 'right',
				'Rows Sent': 'right',
				Calls: 'right',
				'Avg Time': 'right',
				Duration: 'right',
				Time: 'right',
			};
		},
	},
	methods: {
		fetchTableSchemas({ site_name = null, reload = false } = {}) {
			if (!site_name) site_name = this.site;
			if (!site_name) return;
			this.forceSchemaRefresh = reload;
			this.$resources.tableSchemas.submit();
		},
		optimizeTable(tableName = null) {
			this.showTableSchemaSizeDetailsDialog = false;

			confirmDialog({
				title: 'Optimize Database Tables',
				message: tableName
					? `Do you want to optimize the table <strong>${tableName}</strong> to reclaim space?<br>`
					: `Frappe Cloud will find tables where reclaimable space exceeds 100 MB or 20% of the table size.<br>Are you sure you want to optimize the database tables?<br>`,
				primaryAction: {
					label: 'Optimize',
					variant: 'solid',
					onClick: ({ hide }) => {
						hide();
						this.$resources.optimizeTable.submit({
							dt: 'Site',
							dn: this.site,
							method: 'optimize_tables',
							args: {
								tables: tableName ? [tableName] : [],
							},
						});
					},
				},
			});
		},
		viewTableSchemaDetails(tableName) {
			this.showTableSchemaSizeDetailsDialog = false;
			this.preSelectedSchemaForSchemaDialog = tableName;
			this.showTableSchemasDialog = true;
		},
		formatSizeInMB(mb) {
			if (!mb) return '0 MB';
			if (isNaN(mb)) return '0 MB';
			try {
				let floatMB = parseFloat(mb);
				if (floatMB < 1) {
					let kb = floatMB * 1024; // Convert MB to KB
					return `${Math.round(kb)} KB`; // Return KB without decimal
				} else if (floatMB < 1024) {
					return `${Math.round(floatMB)} MB`; // Return MB without decimal
				} else {
					let gb = floatMB / 1024; // Convert MB to GB
					return `${gb.toFixed(1)} GB`; // Return GB with 1 decimal
				}
			} catch (error) {
				return `${mb} MB`; // Return MB without decimal
			}
		},
		refreshDatabaseUsage() {
			this.refreshingDatabaseUsage = true;
			this.$resources.refreshDatabaseUsage.submit();
		},
		formatTrxStarted(value) {
			if (!value) return '';
			try {
				const diff = parseInt((new Date() - new Date(value)) / 1000);
				return this.$format.formatSeconds(diff) + ' ago';
			} catch (error) {
				return value;
			}
		},
	},
};
</script>
