<template>
	<div class="p-5" v-if="job">
		<AlertAddressableError
			v-if="error"
			class="mb-5"
			:name="error.name"
			:title="error.title"
			@done="$resources.errors.reload()"
		/>
		<Button
			:route="{
				name:
					object.doctype === 'Site'
						? 'Site Jobs'
						: `${object.doctype} Detail Jobs`,
			}"
		>
			<template #prefix>
				<lucide-arrow-left class="inline-block h-4 w-4" />
			</template>
			All jobs
		</Button>

		<div class="mt-3">
			<div>
				<div class="flex items-center">
					<h2 class="text-lg font-medium text-ink-gray-9">
						{{ job.job_type }}
					</h2>
					<Badge class="ml-2" :label="job.status" />
					<div class="ml-auto flex items-center space-x-2">
						<Button
							@click="$resources.job.reload()"
							:loading="$resources.job.get.loading"
						>
							<template #icon>
								<lucide-refresh-ccw class="h-4 w-4" />
							</template>
						</Button>
						<Button
							v-if="canCancel"
							@click="confirmCancel"
							:loading="$resources.cancelJob.loading"
							theme="red"
						>
							Cancel Job
						</Button>
						<Dropdown v-if="dropdownOptions.length" :options="dropdownOptions">
							<template v-slot="{ open }">
								<Button>
									<template #icon>
										<lucide-more-horizontal class="h-4 w-4" />
									</template>
								</Button>
							</template>
						</Dropdown>
					</div>
				</div>
				<div>
					<div
						class="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-5"
					>
						<div>
							<div class="text-sm font-medium text-ink-gray-5">Creation</div>
							<div class="mt-2 text-sm text-ink-gray-9">
								{{ $format.date(job.creation, 'lll') }}
							</div>
						</div>
						<div>
							<div class="text-sm font-medium text-ink-gray-5">Creator</div>
							<div class="mt-2 text-sm text-ink-gray-9">
								{{ job.owner_name }}
							</div>
						</div>
						<div>
							<div class="text-sm font-medium text-ink-gray-5">Duration</div>
							<div class="mt-2 text-sm text-ink-gray-9">
								{{ job.end ? $format.duration(job.duration) : '-' }}
							</div>
						</div>
						<div>
							<div class="text-sm font-medium text-ink-gray-5">Start</div>
							<div class="mt-2 text-sm text-ink-gray-9">
								{{ $format.date(job.start, 'lll') }}
							</div>
						</div>
						<div>
							<div class="text-sm font-medium text-ink-gray-5">End</div>
							<div class="mt-2 text-sm text-ink-gray-9">
								{{ job.end ? $format.date(job.end, 'lll') : '-' }}
							</div>
						</div>
					</div>
				</div>
			</div>

			<div class="mt-8 space-y-4">
				<JobStep v-for="step in job.steps" :step="step" :key="step.name" />
			</div>
		</div>
	</div>
</template>
<script>
import { FeatherIcon, Tooltip } from 'frappe-ui'
import { toast } from 'vue-sonner'
import AlertAddressableError from '../components/AlertAddressableError.vue'
import JobStep from '../components/JobStep.vue'
import { getObject } from '../objects'
import { confirmDialog } from '../utils/components'
import { finishedDuration } from '../utils/format'
import { getToastErrorMessage } from '../utils/toast'

// Keep in sync with DASHBOARD_CANCELLABLE_JOB_TYPES in agent_job.py
const cancellableJobTypes = [
	'Restore Site',
	'New Site from Backup',
	'Backup Site',
	'Update Site Migrate',
]

export default {
	name: 'JobPage',
	props: ['id', 'objectType'],
	components: { Tooltip, FeatherIcon, JobStep, AlertAddressableError },
	resources: {
		job() {
			return {
				type: 'document',
				doctype: 'Agent Job',
				name: this.id,
				transform(job) {
					for (let step of job.steps) {
						step.title = step.step_name
						step.duration = finishedDuration(step.duration, step.status)
						step.isOpen =
							this.job?.steps?.find((s) => s.name === step.name)?.isOpen ||
							false
					}

					// on delivery failure, there'll be no output for any step
					// so show the job output (error) in the first step
					if (['Undelivered', 'Delivery Failure'].includes(job.status)) {
						job.steps[0].output = job.output
					}

					return job
				},
				onSuccess() {
					this.lastLoaded = Date.now()
				},
			}
		},
		// a site update that skipped backups can't roll back, so it gets a stronger warning
		siteUpdate() {
			return {
				type: 'list',
				doctype: 'Site Update',
				auto: this.job?.job_type === 'Update Site Migrate',
				fields: ['skipped_backups'],
				filters: { update_job: this.id },
				limit: 1,
			}
		},
		cancelJob() {
			return {
				url: 'press.press.doctype.agent_job.agent_job.cancel_job_from_dashboard',
				makeParams: () => ({ name: this.id }),
			}
		},
		errors() {
			return {
				type: 'list',
				cache: ['Press Notification', 'Error', 'Agent Job', this.id],
				doctype: 'Press Notification',
				auto: true,
				fields: ['title', 'name'],
				filters: {
					document_type: 'Agent Job',
					document_name: this.id,
					is_actionable: true,
					class: 'Error',
					// the page itself opens for support, so the banner must too
					skip_team_filter_for_system_user_and_support_agent: true,
				},
				limit: 1,
				orderBy: 'creation desc',
			}
		},
	},
	computed: {
		object() {
			return getObject(this.objectType)
		},
		job() {
			return this.$resources.job.doc
		},
		error() {
			return this.$resources.errors?.data?.[0] ?? null
		},
		canCancel() {
			if (!['Pending', 'Running'].includes(this.job.status)) return false
			if (!cancellableJobTypes.includes(this.job.job_type)) return false
			if (this.job.job_type !== 'Update Site Migrate') return true

			// wait for the site update, so the dialog shows the right warning
			return Boolean(this.$resources.siteUpdate.data?.[0])
		},
		skippedBackups() {
			return Boolean(this.$resources.siteUpdate.data?.[0]?.skipped_backups)
		},
		dropdownOptions() {
			return [
				{
					label: 'View in Desk',
					icon: 'external-link',
					condition: () => this.$team?.doc?.is_desk_user,
					onClick: () => {
						window.open(
							`${window.location.protocol}//${window.location.host}/app/agent-job/${this.id}`,
							'_blank',
						)
					},
				},
			].filter((option) => option.condition?.() ?? true)
		},
	},
	mounted() {
		this.$socket.emit('doc_subscribe', 'Agent Job', this.id)
		this.$socket.on('agent_job_update', (data) => {
			if (data.id === this.id) {
				data.steps = data.steps.map((step) => {
					step.title = step.step_name
					step.duration = finishedDuration(step.duration, step.status)
					step.isOpen =
						this.job?.steps?.find((s) => s.name === step.name)?.isOpen || false
					return step
				})

				this.$resources.job.doc = {
					...this.$resources.job.doc,
					...data,
				}
			}
		})
		// reload job every minute, in case socket is not working
		this.reloadInterval = setInterval(() => {
			this.reload()
		}, 1000 * 60)
	},
	beforeUnmount() {
		this.$socket.emit('doc_unsubscribe', 'Agent Job', this.id)
		this.$socket.off('agent_job_update')
		clearInterval(this.reloadInterval)
	},
	methods: {
		confirmCancel() {
			if (this.skippedBackups) return this.confirmCancelWithoutBackup()

			// a cancelled site update rolls itself back, so it isn't destructive
			const isSiteUpdate = this.job.job_type === 'Update Site Migrate'
			const message = isSiteUpdate
				? 'The migration will stop and the site will roll back to how it was before the update. The database is restored from the backup taken before the update, and the site moves back to its previous bench.<br><br>You can update the site again later.'
				: `Are you sure you want to cancel this <b>${this.job.job_type}</b> job?<br><br>It will stop midway and <b>can't be resumed</b>.`

			confirmDialog({
				title: 'Cancel Job',
				message,
				primaryAction: {
					label: 'Cancel Job',
					variant: 'solid',
					theme: isSiteUpdate ? 'gray' : 'red',
					onClick: ({ hide }) => this.cancel(hide),
				},
			})
		},
		confirmCancelWithoutBackup() {
			confirmDialog({
				title: 'Cancel Update Without Backup',
				message: `<b>This update did not take a backup, so the site can't roll back.</b><br><br>
					If you cancel, the migration stops part of the way. The site stays on the new bench with a <b>partly migrated database</b>, and it is marked as <b>Broken</b>.<br><br>
					To use the site again, you must restore it from a backup. Cancel only if you have a recent backup of this site.`,
				fields: [
					{
						label: 'Please type the site name to confirm.',
						fieldname: 'confirmSiteName',
					},
				],
				primaryAction: {
					label: 'Cancel Update',
					variant: 'solid',
					theme: 'red',
					onClick: ({ hide, values }) => {
						if (values.confirmSiteName !== this.job.site) {
							throw new Error('Site name does not match')
						}
						this.cancel(hide)
					},
				},
			})
		},
		cancel(hide) {
			toast.promise(this.$resources.cancelJob.submit(), {
				loading: 'Cancelling job...',
				success: () => {
					hide()
					return 'Job will be cancelled shortly'
				},
				error: (e) => getToastErrorMessage(e, 'Failed to cancel job'),
			})
		},
		reload() {
			if (
				!this.$resources.job.loading &&
				// reload if job was loaded more than 5 seconds ago
				Date.now() - this.lastLoaded > 5000
			) {
				this.$resources.job.reload()
			}
		},
	},
}
</script>
