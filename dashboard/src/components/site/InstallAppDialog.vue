<template>
	<Dialog
		v-model="show"
		:options="{
			title: 'Install app on your site',
			size: '4xl',
		}"
	>
		<template #body-content>
			<p v-if="$site.doc" class="mb-3 text-p-sm text-ink-gray-6">
				<template v-if="$site.doc.group_public">
					This list shows the apps on the shared bench of your site. To install
					another app, such as a Marketplace app,
					<a :href="moveToPrivateBenchDocs" target="_blank" class="underline"
						>move the site to a private bench group</a
					>.
				</template>
				<template v-else>
					This list shows the apps on the bench of your site. To install another
					app,
					<router-link
						:to="{
							name: 'Release Group Detail Apps',
							params: { name: $site.doc.group },
						}"
						class="underline"
						@click="show = false"
						>add it to the bench group</router-link
					>
					and deploy. Then update the site.
				</template>
			</p>
			<ObjectList :options="listOptions" />
		</template>
	</Dialog>
</template>

<script>
import { getCachedDocumentResource } from 'frappe-ui';
import { defineAsyncComponent, h } from 'vue';
import { toast } from 'vue-sonner';
import { renderDialog } from '../../utils/components';
import router from '../../router';
import ObjectList from '../ObjectList.vue';
import { getToastErrorMessage } from '../../utils/toast';

export default {
	props: {
		site: {
			type: String,
			required: true,
		},
	},
	emits: ['installed'],
	components: {
		ObjectList,
	},
	data() {
		return {
			show: true,
			moveToPrivateBenchDocs:
				'https://docs.frappe.io/cloud/site/site-migrations/move-site-from-shared-to-private-bench',
		};
	},
	computed: {
		$site() {
			return getCachedDocumentResource('Site', this.site);
		},
		listOptions() {
			const handleInstall = (row) => {
				if (this.$site.installApp.loading) return;

				if (
					row.plans &&
					row.plans.some((plan) => plan.price_inr > 0) &&
					row.team !== this.$site.doc?.team
				) {
					this.show = false;

					let SiteAppPlanSelectDialog = defineAsyncComponent(
						() => import('./SiteAppPlanSelectDialog.vue'),
					);

					renderDialog(
						h(SiteAppPlanSelectDialog, {
							app: row,
							currentPlan: null,
							onPlanSelected: (plan) => {
								toast.promise(
									this.$site.installApp.submit({
										app: row.app,
										plan: plan.name,
									}),
									{
										loading: 'Installing app...',
										success: (jobId) => {
											router.push({
												name: 'Site Job',
												params: {
													name: this.site,
													id: jobId,
												},
											});
											this.$emit('installed');
											this.show = false;
											return 'App will be installed shortly';
										},
										error: (e) => getToastErrorMessage(e),
									},
								);
							},
						}),
					);
				} else {
					toast.promise(
						this.$site.installApp.submit({
							app: row.app,
						}),
						{
							loading: 'Installing app...',
							success: (jobId) => {
								router.push({
									name: 'Site Job',
									params: {
										name: this.site,
										id: jobId,
									},
								});
								this.$emit('installed');
								this.show = false;
								return 'App will be installed shortly';
							},
							error: (e) => getToastErrorMessage(e),
						},
					);
				}
			};
			const openSiteUpdate = () => {
				this.show = false;
				const SiteUpdateDialog = defineAsyncComponent(
					() => import('../SiteUpdateDialog.vue'),
				);
				renderDialog(h(SiteUpdateDialog, { site: this.site }));
			};
			return {
				label: 'App',
				fieldname: 'app',
				fieldtype: 'ListSelection',
				emptyStateMessage:
					'No apps found' +
					(!this.$site.doc?.group_public
						? '. Please add them from your bench.'
						: ''),
				columns: [
					{
						label: 'Title',
						fieldname: 'title',
						class: 'font-medium',
						width: 2,
						format: (value, row) => value || row.app_title,
					},
					{
						label: 'Repo',
						fieldname: 'repository_owner',
						class: 'text-ink-gray-6',
						width: '10rem',
					},
					{
						label: 'Branch',
						fieldname: 'branch',
						class: 'text-ink-gray-6',
						width: '10rem',
					},
					{
						label: '',
						fieldname: '',
						align: 'right',
						type: 'Button',
						width: '7rem',
						Button({ row }) {
							if (row.needs_update) {
								return {
									label: 'Update Site',
									onClick: openSiteUpdate,
								};
							}
							return {
								label: 'Install',
								onClick: () => {
									handleInstall(row);
								},
							};
						},
					},
				],
				resource: () => {
					return {
						url: 'press.api.site.available_apps',
						params: {
							name: this.site,
						},
						auto: true,
					};
				},
			};
		},
	},
};
</script>
