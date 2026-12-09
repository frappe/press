<template>
	<Dialog
		v-model="showDialog"
		:options="{
			title: 'Prune Old Logs',
			size: 'xl',
			actions: [
				{
					label: actionLabel,
					variant: 'solid',
					theme: 'red',
					disabled: !canPrune,
					loading: pruneLogs.loading,
					onClick: handleConfirm,
				},
			],
		}"
	>
		<template #body-content>
			<div class="space-y-4">
				<p class="text-p-base text-ink-gray-7">
					Frappe keeps logs and change history that grow over time. Deleting old
					records frees up database space.
				</p>

				<AlertBanner
					v-if="prunableLogs.data?.running_job"
					type="info"
					title="Logs are already being pruned on this site."
				>
					<Button
						class="ml-auto"
						variant="outline"
						@click="openJob(prunableLogs.data.running_job)"
					>
						View Job
					</Button>
				</AlertBanner>

				<FormControl
					type="select"
					label="Delete records older than"
					v-model="olderThanDays"
					:options="olderThanOptions"
				/>

				<div>
					<div class="mb-2 flex items-center justify-between">
						<span class="text-xs text-ink-gray-5">Logs</span>
						<span class="text-xs text-ink-gray-5">Table size</span>
					</div>
					<div
						v-if="prunableLogs.loading"
						class="flex items-center justify-center gap-2 py-8 text-ink-gray-6"
					>
						<Spinner class="w-4" />
						Reading table sizes...
					</div>
					<p
						v-else-if="!doctypes.length"
						class="py-6 text-center text-p-base text-ink-gray-6"
					>
						No logs to prune were found on this site.
					</p>
					<div v-else class="divide-y rounded border">
						<label
							v-for="row in doctypes"
							:key="row.doctype"
							class="flex cursor-pointer items-start gap-3 px-3 py-2.5 hover:bg-surface-gray-1"
						>
							<FormControl
								class="mt-0.5"
								type="checkbox"
								:modelValue="selected.has(row.doctype)"
								@update:modelValue="toggle(row.doctype)"
							/>
							<div class="flex-1">
								<div class="text-base font-medium text-ink-gray-8">
									{{ row.doctype }}
								</div>
								<div
									v-if="DESCRIPTIONS[row.doctype]"
									class="mt-0.5 text-p-sm text-ink-gray-6"
								>
									{{ DESCRIPTIONS[row.doctype] }}
								</div>
							</div>
							<div class="text-right">
								<div class="text-base text-ink-gray-8">
									{{ bytes(row.size) }}
								</div>
								<div class="text-p-sm text-ink-gray-5">
									~{{ row.rows.toLocaleString() }}
									rows
								</div>
							</div>
						</label>
					</div>
					<p class="mt-2 text-p-sm text-ink-gray-5">
						The space freed depends on how many records are older than the
						cutoff. Tables are rebuilt after pruning to give the space back.
					</p>
				</div>

				<AlertBanner
					type="warning"
					title="Deleted records can only be brought back by restoring a backup."
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup lang="ts">
import { createResource } from 'frappe-ui'
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { toast } from 'vue-sonner'
import { bytes } from '../../utils/format'
import { getToastErrorMessage } from '../../utils/toast'
import AlertBanner from '../AlertBanner.vue'

interface PrunableLog {
	doctype: string
	size: number
	rows: number
}

const props = defineProps<{ site: string }>()

const router = useRouter()
const showDialog = defineModel<boolean>({ default: true })

// Logs at least this large are ticked when the dialog opens
const PRESELECT_MIN_BYTES = 10 * 1024 * 1024

const DESCRIPTIONS: Record<string, string> = {
	Version: 'Change history shown on the timeline of each document',
	'Deleted Document': 'Copies of deleted documents, used to restore them',
	'Error Log': 'Errors and tracebacks from the site',
	'Activity Log': 'Logins, logouts and other user activity',
	'Access Log': 'Records of exports and printed reports',
	'View Log': 'Records of who opened a document',
	'Route History': 'Pages visited by users in Desk',
	'Scheduled Job Log': 'Runs of scheduled background jobs',
	'Notification Log': 'In-app notifications sent to users',
	'Email Queue': 'Sent and failed emails, with their recipients',
	'Integration Request': 'Requests to and from payment and other integrations',
	'Webhook Request Log': 'Webhook calls made by the site',
	'Unhandled Email': 'Incoming emails that could not be processed',
	'API Request Log': 'Calls made to the site API',
	'Submission Queue': 'Documents submitted in the background',
}

const olderThanOptions = [
	{ label: '7 days', value: '7' },
	{ label: '30 days', value: '30' },
	{ label: '90 days', value: '90' },
	{ label: '6 months', value: '180' },
	{ label: '1 year', value: '365' },
]
const olderThanDays = ref('90')
const selected = ref(new Set<string>())

const prunableLogs = createResource({
	url: 'press.api.client.run_doc_method',
	makeParams: () => ({
		dt: 'Site',
		dn: props.site,
		method: 'get_prunable_logs',
		args: { reload: true },
	}),
	transform: (response: { message: any }) => response.message,
	auto: true,
	// frappe-ui calls onSuccess with the response before transform
	onSuccess: (response: { message: { doctypes: PrunableLog[] } }) => {
		selected.value = new Set(
			response.message.doctypes
				.filter((row) => row.size >= PRESELECT_MIN_BYTES)
				.map((row) => row.doctype),
		)
	},
})

const pruneLogs = createResource({
	url: 'press.api.client.run_doc_method',
	makeParams: () => ({
		dt: 'Site',
		dn: props.site,
		method: 'prune_logs',
		args: {
			doctypes: [...selected.value],
			older_than_days: Number(olderThanDays.value),
		},
	}),
})

const doctypes = computed<PrunableLog[]>(
	() => prunableLogs.data?.doctypes ?? [],
)

const canPrune = computed(
	() => selected.value.size > 0 && !prunableLogs.data?.running_job,
)

const actionLabel = computed(() => {
	const count = selected.value.size
	return count ? `Prune ${count} ${count === 1 ? 'Log' : 'Logs'}` : 'Prune'
})

function toggle(doctype: string) {
	const next = new Set(selected.value)
	if (!next.delete(doctype)) next.add(doctype)
	selected.value = next
}

function openJob(id: string) {
	showDialog.value = false
	router.push({ name: 'Site Job', params: { name: props.site, id } })
}

function handleConfirm() {
	if (pruneLogs.loading || !canPrune.value) return

	toast.promise(pruneLogs.submit(), {
		loading: 'Scheduling log pruning...',
		success: (response: { message: string }) => {
			openJob(response.message)
			return 'Log pruning scheduled'
		},
		error: (e: Error) => getToastErrorMessage(e),
	})
}
</script>
