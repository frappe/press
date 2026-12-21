<template>
	<div>
		<!-- Banners -->
		<component
			:is="banner.dismissable ? 'DismissableBanner' : 'AlertBanner'"
			v-if="banner"
			v-bind="banner"
			class="mb-4"
		>
			<Button v-if="banner.button" v-bind="banner.button" class="ml-auto" />
		</component>

		<div class="flex items-center justify-between">
			<slot name="header-left" v-bind="context">
				<div v-if="showControls" class="flex items-center space-x-2">
					<TextInput
						v-if="this.options.searchField"
						placeholder="Search"
						class="max-w-[20rem]"
						:debounce="500"
						v-model="searchQuery"
					>
						<template #prefix>
							<lucide-search class="h-4 w-4 text-ink-gray-5" />
						</template>
						<template #suffix>
							<span class="text-sm text-ink-gray-5" v-if="searchQuery">
								{{ searchQuerySummary }}
							</span>
						</template>
					</TextInput>
					<ObjectListFilters
						v-if="filterControls.length"
						:filterControls="filterControls"
						@update:filter="onFilterControlChange"
					/>
				</div>
				<div v-else></div>
			</slot>
			<div class="ml-2 flex shrink-0 items-center space-x-2">
				<slot name="header-right" v-bind="context" />
				<Tooltip
					v-if="options.experimental"
					text="This is an experimental feature"
				>
					<div class="rounded-md  bg-surface-pink-1 p-1.5">
						<lucide-flask-conical class="h-4 w-4 text-purple-500" />
					</div>
				</Tooltip>
				<Tooltip v-if="options.documentation" text="View documentation">
					<div class="rounded-md bg-surface-gray-2 p-1.5">
						<a :href="options.documentation" target="_blank">
							<lucide-help-circle class="h-4 w-4" />
						</a>
					</div>
				</Tooltip>
				<Button
					label="Refresh"
					v-if="$list"
					@click="$list.reload()"
					:loading="isLoading"
				>
					<template #icon>
						<Tooltip text="Refresh">
							<lucide-refresh-ccw class="h-4 w-4" />
						</Tooltip>
					</template>
				</Button>

				<ActionButton
					v-for="button in actions"
					v-bind="button"
					:key="button.label"
					:context="context"
				/>
				<ActionButton v-bind="secondaryAction" :context="context" />
				<ActionButton v-bind="primaryAction" :context="context" />

				<Dropdown v-if="moreActions.length" :options="moreActions">
					<Button label="Actions">
						<template #suffix>
							<LucideChevronsUpDown class="size-3.5" />
						</template>
					</Button>
				</Dropdown>
			</div>
		</div>
		<div class="mt-3 min-h-0 flex-1">
			<ListView
				:columns="columns"
				:rows="filteredRows"
				ref="listView"
				:options="{
					selectable: this.options.selectable || this.selectionMode,
					onRowClick: this.options.onRowClick
						? (row) => this.options.onRowClick(row, context)
						: null,
					getRowRoute: this.options.route
						? (row) => this.options.route(row)
						: null,
					rowHeight: this.options.rowHeight,
					emptyState: {},
				}"
				row-key="name"
				@update:selections="onSelectionsUpdate"
			>
				<template v-if="options.groupHeader" #group-header="{ group }">
					<component :is="options.groupHeader({ ...context, group })" />
				</template>
				<template #cell="{ item, row, column }">
					<ObjectListCell
						:class="[
							column == columns[0] ? ' text-ink-gray-9' : ' text-ink-gray-7',
						]"
						:row="row"
						:column="column"
						:context="context"
					/>
				</template>
			</ListView>
			<div class="px-5" v-if="filteredRows.length === 0">
				<div
					class="text-center text-sm leading-10 text-ink-gray-5 pb-[1.75rem]"
					v-if="isLoading"
				>
					Loading...
				</div>
				<div v-else-if="listError" class="py-4 text-center">
					<ErrorMessage :message="listError" />
				</div>
				<component
					v-else-if="options.emptyState"
					:is="options.emptyState(context)"
				/>
				<div
					v-else
					class="text-center text-sm leading-10 text-ink-gray-5 pb-[1.75rem]"
				>
					{{ emptyStateMessage }}
				</div>
			</div>
			<div
				class="flex items-center justify-end gap-3 p-2"
				:class="{
					'bg-surface-white bottom-0 sticky': $list?.next && $list?.hasNextPage,
				}"
				v-if="$list"
			>
				<span class="text-sm text-ink-gray-5" v-if="totalCount != null">
					{{ totalCount }} {{ countLabel }}
				</span>
				<Button
					v-if="$list.next && $list.hasNextPage"
					@click="$list.next()"
					:loading="isLoading"
				>
					Load more
				</Button>
			</div>
		</div>
	</div>
</template>
<script>
import {
	debounce,
	ErrorMessage,
	ListHeader,
	ListRow,
	ListView,
	TextInput,
	Tooltip,
} from 'frappe-ui'
import { reactive, ref } from 'vue'
import { throttle } from '../utils/throttle'
import ActionButton from './ActionButton.vue'
import AlertBanner from './AlertBanner.vue'
import DismissableBanner from './DismissableBanner.vue'
import ObjectListCell from './ObjectListCell.vue'
import ObjectListFilters from './ObjectListFilters.vue'

let subscribed = {}

export default {
	name: 'ObjectList',
	props: ['options'],
	emits: ['update:selections'],
	expose: ['reloadListView'],
	components: {
		AlertBanner,
		DismissableBanner,
		ActionButton,
		ObjectListCell,
		ObjectListFilters,
		ListView,
		ListHeader,
		ListRow,
		TextInput,
		Tooltip,
		ErrorMessage,
	},
	setup(_, { expose }) {
		const listView = ref(null)
		const toggleRowSelection = (row) => {
			listView.value.toggleRow(row)
		}

		expose({ toggleRowSelection })
		return { listView }
	},
	data() {
		return {
			searchQuery: '',
			selectionMode: false,
			selectedNames: [],
			reloadPending: false,
		}
	},
	watch: {
		documentStatus(newValue, oldValue) {
			if (oldValue && newValue !== oldValue) {
				this.$list?.reload()
			}
		},
		searchQuery(value) {
			if (this.options.searchField && this.$list?.list) {
				if (value) {
					this.$list.update({
						filters: {
							...this.$list.filters,
							[this.options.searchField]: ['like', `%${value.toLowerCase()}%`],
						},
						start: 0,
						pageLength: this.options.pageLength || 20,
					})
				} else {
					this.$list.update({
						filters: {
							...this.$list.filters,
							[this.options.searchField]: undefined,
						},
						start: 0,
						pageLength: this.options.pageLength || 20,
					})
				}
				this.$list.reload()
			}
		},
	},
	resources: {
		list() {
			if (this.options.data) return
			if (this.options.list) return
			if (this.options.resource) {
				return this.options.resource(this.context)
			}
			return {
				type: 'list',
				cache: [
					'ObjectList',
					this.options.doctype || this.options.url,
					this.options.filters,
				],
				url: this.options.url || null,
				doctype: this.options.doctype,
				pageLength: this.options.pageLength || 20,
				fields: [
					'name',
					...(this.options.fields || []),
					...this.options.columns.map((column) => column.fieldname),
				],
				filters: this.options.filters || {},
				orderBy: this.options.orderBy,
				auto: true,
				onError: (e) => {
					if (this.$list.data) {
						this.$list.data = []
					}
				},
			}
		},
		extraResource() {
			if (!this.options.extraResource) return
			// Access list.data to register it as a reactive dep so the watcher
			// re-fires when the list loads (Vue short-circuits on undefined otherwise).
			const listRes = this.$resources.list
			if (listRes) void listRes.data
			return this.options.extraResource(this.context)
		},
		count() {
			if (!this.options.count) return
			if (typeof this.options.count === 'function') {
				return this.options.count(this.context)
			}
			return this.options.count
		},
	},
	created() {
		this.reloadAfterTyping = debounce(this.reloadWhenIdle, 300)
		// Watched here because the list resource does not exist before created
		this.$watch('isLoading', this.runPendingReload)
	},
	beforeUpdate() {
		if (this.$list?.list) {
			const filters = this.$list.list?.params?.filters || {}
			for (let control of this.filterControls) {
				// A local control drives the page, not the query, so nothing syncs it back
				if (control.local) continue
				if (control.value !== filters[control.fieldname]) {
					control.value = filters[control.fieldname]
				}
			}
		}
	},
	mounted() {
		if (this.options.data) return
		if (this.options.list) {
			const resource = this.$list.list || this.$list
			if (!resource.fetched && !resource.loading && this.$list.auto != false) {
				resource.fetch()
			}
		}
		if (this.options.doctype) {
			const doctype = this.options.doctype
			if (subscribed[doctype]) return
			this.$socket.emit('doctype_subscribe', doctype)
			subscribed[doctype] = true

			const throttledReload = throttle(this.$list.reload, 5000)
			this.$socket.on('list_update', (data) => {
				const names = (this.$list.data || []).map((d) => d.name)
				if (data.doctype === doctype && names.includes(data.name)) {
					throttledReload()
				}
			})
		}
	},
	beforeUnmount() {
		if (this.options.doctype) {
			const doctype = this.options.doctype
			this.$socket.emit('doctype_unsubscribe', doctype)
			subscribed[doctype] = false
		}
	},
	computed: {
		documentStatus() {
			if (!this.options.reloadOnDocField) return
			return this.options.context?.documentResource?.doc?.[
				this.options.reloadOnDocField
			]
		},
		$list() {
			if (this.$resources.list) return this.$resources.list

			if (this.options.list) {
				if (typeof this.options.list === 'function') {
					return this.options.list(this.options.context)
				}
				return this.options.list
			}
		},
		columns() {
			let columns = []
			for (let column of this.options.columns || []) {
				if (column.condition && !column.condition(this.context)) continue
				columns.push({
					...column,
					label: column.label,
					key: column.fieldname,
					align: column.align || 'left',
				})
			}
			if (this.options.rowActions) {
				columns.push({
					label: '',
					key: '__actions',
					type: 'Actions',
					width: '32px',
					align: 'right',
					headerClass: 'sticky right-0 -mr-2 pr-2 rounded-r bg-surface-gray-2',
					cellClass: [
						'sticky right-0 -mr-2 pr-2 rounded-r bg-surface-white',
						(this.options.onRowClick || this.options.route) &&
							'group-hover/row:bg-surface-menu-bar',
						this.options.rowActionsClass,
					],
					actions: (row) => this.options.rowActions({ ...this.context, row }),
				})
			}
			return columns
		},
		rows() {
			let rows = this.options.data
				? this.options.data(this.context)
				: this.$list?.data || []
			if (this.selectionMode && this.options.rowDisabled) {
				rows = rows.map((row) =>
					this.options.rowDisabled(row, this.context)
						? { ...row, disabled: true }
						: row,
				)
			}
			return rows
		},
		selectedRows() {
			return this.rows.filter((row) => this.selectedNames.includes(row.name))
		},
		filteredRows() {
			if (this.options.searchField || !this.searchQuery) return this.rows
			let query = this.searchQuery.toLowerCase()

			return this.rows
				.map((row) => {
					if (row.rows && row.group) {
						// group
						let filteredRows = row.rows.filter((row) =>
							this.filterRow(query, row),
						)

						if (filteredRows.length) {
							return {
								...row,
								rows: row.rows.filter((row) => this.filterRow(query, row)),
							}
						}
					}
					if (this.filterRow(query, row)) {
						return row
					}
					return false
				})
				.filter(Boolean)
		},
		searchQuerySummary() {
			if (this.options.searchField) return

			let summary
			if (this.filteredRows.length === 0) {
				summary = 'No results'
			} else if (this.filteredRows[0].rows) {
				let total = this.rows.reduce((acc, group) => acc + group.rows.length, 0)
				let filtered = this.filteredRows.reduce(
					(acc, group) => acc + group.rows.length,
					0,
				)
				summary = `${filtered} of ${total}`
			} else {
				summary = `${this.filteredRows.length} of ${this.rows.length}`
			}
			return summary
		},
		filterControls() {
			if (!this.options.filterControls) return []
			let controls = this.options.filterControls(this.context)
			return controls
				.filter((control) => control.fieldname)
				.map((control) => {
					return reactive({ ...control, value: this.filterValue(control) })
				})
		},
		actions() {
			if (!this.options.actions) return []
			let actions = this.options.actions(this.context)
			return actions.filter((action) => {
				if (action.condition) {
					return action.condition(this.context)
				}
				return true
			})
		},
		moreActions() {
			if (!this.options.moreActions) return []
			const actions = this.options.moreActions(this.context)
			return actions.filter((action) => {
				if (action.condition) {
					return action.condition(this.context)
				}
				return true
			})
		},
		primaryAction() {
			if (!this.options.primaryAction) return null
			let props = this.options.primaryAction(this.context)
			if (!props) return null
			return props
		},
		secondaryAction() {
			if (!this.options.secondaryAction) return null
			let props = this.options.secondaryAction(this.context)
			if (!props) return null
			return props
		},
		context() {
			return {
				...this.options.context,
				listResource: this.$list,
				extraResource: this.$resources.extraResource,
				selectionMode: this.selectionMode,
				selectedRows: this.selectedRows,
				enterSelectionMode: this.enterSelectionMode,
				exitSelectionMode: this.exitSelectionMode,
			}
		},
		isLoading() {
			if (this.options.data)
				return this.options.isLoading?.(this.context) || false
			return this.$list?.list?.loading || this.$list?.loading
		},
		listError() {
			return this.$list?.list?.error || this.$list?.error
		},
		totalCount() {
			return this.$resources.count?.data
		},
		countLabel() {
			return (this.options.title || 'items').toLowerCase()
		},
		showControls() {
			return (
				(this.searchQuery ||
					this.rows.length > 5 ||
					this.filterControls.length) &&
				!this.options.hideControls
			)
		},
		emptyStateMessage() {
			return this.options.emptyStateMessage || 'No results found'
		},
		banner() {
			if (this.options.banner) {
				return this.options.banner(this.context)
			}
		},
	},
	methods: {
		reloadListView() {
			this.$resources.list.reload()
		},
		onSelectionsUpdate(selections) {
			this.selectedNames = Array.from(selections)
			this.$emit('update:selections', selections)
		},
		enterSelectionMode() {
			this.selectionMode = true
		},
		exitSelectionMode() {
			this.selectionMode = false
			this.selectedNames = []
			this.listView?.toggleAllRows(false)
		},
		filterRow(query, row) {
			let values = this.options.columns.map((column) => {
				let value = row[column.fieldname]
				if (column.deploys) {
					value = column.format(value, row)
				}
				return value
			})
			for (let value of values) {
				if (value && value.toLowerCase?.().includes(query)) {
					return true
				}
			}
			return false
		},
		reloadWhenIdle() {
			// One request at a time, so a slow old answer cannot replace a newer one
			if (this.isLoading) this.reloadPending = true
			else this.$list.reload()
		},
		runPendingReload(loading) {
			if (loading || !this.reloadPending) return
			this.reloadPending = false
			this.$list.reload()
		},
		filterValue(control) {
			// Controls are rebuilt on every load, so read back what the resource was sent
			const params = this.options.resource && this.$list?.params
			if (params && control.fieldname in params) {
				return params[control.fieldname]
			}
			return control.default || undefined
		},
		onFilterControlChange(control) {
			// update params directly if resource is provided
			// else update filters in list resource
			//
			// Note: this needs makeParams method in list resource to work
			// In makeParams, return params if it exists so that old params won't overwrite the one we are setting
			//
			// If you provide `updateFilters` function to options, it will be called with the updated filters
			// This is useful, when we are not using any standard resource and still want to update filters

			// A local control changes what the page shows, so it never reaches the resource
			if (control.local) {
				this.options.updateFilters?.({ [control.fieldname]: control.value })
				return
			}

			if (this.options.resource && !this.$list.filters) {
				const params = {
					...this.$list.params,
					[control.fieldname]: control.value,
				}
				this.$list.update({ params })
				if (control.type === 'data') this.reloadAfterTyping()
				else this.reloadWhenIdle()
				return
			}
			if (this.options.updateFilters) {
				this.options.updateFilters({
					[control.fieldname]: control.value,
				})
				if (!this.options.autoReloadAfterUpdateFilterCallback) {
					return
				}
			}

			let filters = { ...this.$list.filters }
			for (let c of this.filterControls) {
				if (c.local) continue
				filters[c.fieldname] = c.value
			}
			this.$list.update({
				filters,
				start: 0,
				pageLength: this.options.pageLength || 20,
			})
			this.$list.reload()
		},
	},
}
</script>
