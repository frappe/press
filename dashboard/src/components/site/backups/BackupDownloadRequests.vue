<template>
	<section v-if="requests.length" class="space-y-2">
		<div class="flex items-center justify-between gap-3">
			<h2 class="text-base font-medium text-ink-gray-8">Backup downloads</h2>
			<Button
				v-if="total > requests.length"
				variant="ghost"
				@click="showHistory = true"
			>
				Show more
				<template #suffix>
					<span class="text-ink-gray-5">{{ total }}</span>
				</template>
			</Button>
		</div>
		<BackupDownloadRequestCard
			v-for="request in requests"
			:key="request.name"
			:request="request"
			:site="site"
			:now="now"
		/>
		<BackupDownloadHistoryDialog
			v-if="showHistory"
			v-model="showHistory"
			:site="site"
			:now="now"
		/>
	</section>
</template>

<script setup>
import { Button } from 'frappe-ui'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { toast } from 'vue-sonner'
import dayjs from '../../../utils/dayjs'
import { useSocketEvent } from '../../../utils/useSocketEvent'
import BackupDownloadHistoryDialog from './BackupDownloadHistoryDialog.vue'
import BackupDownloadRequestCard from './BackupDownloadRequestCard.vue'
import {
	getBackupDownloadRequests,
	reloadBackupDownloadRequests,
} from './backupDownloadRequests'

const props = defineProps({
	// The Site document resource
	site: { type: Object, required: true },
})

const POLL_SECONDS = 30
const resource = getBackupDownloadRequests(props.site.name)
const requests = computed(() => resource.data?.requests || [])
const total = computed(() => resource.data?.total || 0)
const showHistory = ref(false)
const now = ref(dayjs())

// Countdowns tick every 30s; an open request is also re-read, in case a socket event was missed
let timer
onMounted(() => {
	timer = setInterval(() => {
		now.value = dayjs()
		if (
			requests.value.some((r) => ['Pending', 'Preparing'].includes(r.status))
		) {
			resource.reload()
		}
	}, POLL_SECONDS * 1000)
})
onUnmounted(() => clearInterval(timer))

useSocketEvent('site_backup_download_request_update', (data) => {
	if (data?.site === props.site.name)
		reloadBackupDownloadRequests(props.site.name)
})

watch(
	() => requests.value.map((r) => [r.name, r.status]),
	(current, previous) => {
		const before = new Map(previous)
		for (const [name, status] of current) {
			if (
				status === 'Ready' &&
				['Pending', 'Preparing'].includes(before.get(name))
			) {
				toast.success('Your backup files are ready to download')
			}
		}
	},
)
</script>
