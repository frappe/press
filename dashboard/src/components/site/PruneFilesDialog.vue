<template>
	<Dialog
		v-model="showDialog"
		:options="{
			title: 'Prune Old Files',
			size: 'xl',
			actions: [
				{
					label: 'Prune Files',
					variant: 'solid',
					theme: 'red',
					disabled: !canPrune,
					loading: pruneFiles.loading,
					onClick: handleConfirm,
				},
			],
		}"
	>
		<template #body-content>
			<div class="space-y-4">
				<p class="text-p-base text-ink-gray-7">
					Uploaded files and onsite backups grow over time. Deleting old files
					frees up disk space.
				</p>

				<AlertBanner
					v-if="prunableFiles.data?.running_job"
					type="info"
					title="Files are already being pruned on this site."
				>
					<Button
						class="ml-auto"
						variant="outline"
						@click="openJob(prunableFiles.data.running_job)"
					>
						View Job
					</Button>
				</AlertBanner>

				<FormControl
					type="select"
					label="Delete files older than"
					v-model="olderThanDays"
					:options="olderThanOptions"
				/>

				<div>
					<div class="mb-2 flex items-center justify-between">
						<span class="text-xs text-ink-gray-5">Files</span>
						<span class="text-xs text-ink-gray-5">Total size</span>
					</div>
					<div
						v-if="prunableFiles.loading"
						class="flex items-center justify-center gap-2 py-8 text-ink-gray-6"
					>
						<Spinner class="w-4" />
						Reading disk usage...
					</div>
					<div v-else class="divide-y rounded border">
						<label
							v-for="row in fileTypes"
							:key="row.file_type"
							class="flex cursor-pointer items-start gap-3 px-3 py-2.5 hover:bg-surface-gray-1"
						>
							<FormControl
								class="mt-0.5"
								type="checkbox"
								:modelValue="selected.has(row.file_type)"
								@update:modelValue="toggle(row.file_type)"
							/>
							<div class="flex-1">
								<div class="text-base font-medium text-ink-gray-8">
									{{ FILE_TYPES[row.file_type]?.label ?? row.file_type }}
								</div>
								<div class="mt-0.5 text-p-sm text-ink-gray-6">
									{{ FILE_TYPES[row.file_type]?.description }}
								</div>
							</div>
							<div class="text-base text-ink-gray-8">
								{{ bytes(row.size) }}
							</div>
						</label>
					</div>
					<p class="mt-2 text-p-sm text-ink-gray-5">
						Sizes include files of every age. The space freed depends on how
						many files are older than the cutoff.
						<span v-if="measuredOn">Sizes were measured {{ measuredOn }}.</span>
					</p>
				</div>

				<AlertBanner
					type="warning"
					title="Documents lose the attachments and images that are deleted. Deleted files can only be brought back by restoring an offsite backup."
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
import { bytes, date } from '../../utils/format'
import { getToastErrorMessage } from '../../utils/toast'
import AlertBanner from '../AlertBanner.vue'

interface PrunableFile {
	file_type: string
	size: number
}

const props = defineProps<{ site: string }>()

const router = useRouter()
const showDialog = defineModel<boolean>({ default: true })

const FILE_TYPES: Record<string, { label: string; description: string }> = {
	'Public Files': {
		label: 'Public files',
		description: 'Uploads that anyone with the link can open, such as images',
	},
	'Private Files': {
		label: 'Private files',
		description: 'Attachments that only signed-in users can open',
	},
	Backups: {
		label: 'Onsite backups',
		description:
			'Backup files kept on the server. Offsite backups are not changed',
	},
}

const olderThanOptions = [
	{ label: '7 days', value: '7' },
	{ label: '30 days', value: '30' },
	{ label: '90 days', value: '90' },
	{ label: '6 months', value: '180' },
	{ label: '1 year', value: '365' },
]
const olderThanDays = ref('90')
// Only backups are ticked when the dialog opens, as uploaded files are often still in use
const selected = ref(new Set<string>(['Backups']))

const prunableFiles = createResource({
	url: 'press.api.client.run_doc_method',
	makeParams: () => ({
		dt: 'Site',
		dn: props.site,
		method: 'get_prunable_files',
	}),
	transform: (response: { message: any }) => response.message,
	auto: true,
})

const pruneFiles = createResource({
	url: 'press.api.client.run_doc_method',
	makeParams: () => ({
		dt: 'Site',
		dn: props.site,
		method: 'prune_files',
		args: {
			file_types: [...selected.value],
			older_than_days: Number(olderThanDays.value),
		},
	}),
})

const fileTypes = computed<PrunableFile[]>(
	() => prunableFiles.data?.file_types ?? [],
)

const measuredOn = computed(() =>
	prunableFiles.data?.measured_on
		? date(prunableFiles.data.measured_on, 'lll')
		: null,
)

const canPrune = computed(
	() => selected.value.size > 0 && !prunableFiles.data?.running_job,
)

function toggle(fileType: string) {
	const next = new Set(selected.value)
	if (!next.delete(fileType)) next.add(fileType)
	selected.value = next
}

function openJob(id: string) {
	showDialog.value = false
	router.push({ name: 'Site Job', params: { name: props.site, id } })
}

function handleConfirm() {
	if (pruneFiles.loading || !canPrune.value) return

	toast.promise(pruneFiles.submit(), {
		loading: 'Scheduling file pruning...',
		success: (response: { message: string }) => {
			openJob(response.message)
			return 'File pruning scheduled'
		},
		error: (e: Error) => getToastErrorMessage(e),
	})
}
</script>
