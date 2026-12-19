<template>
	<Dialog v-model="show" :options="{ title: 'Backup downloads', size: '4xl' }">
		<template #body-content>
			<p class="mb-4 text-sm text-ink-gray-5">
				Every download prepared for this site. Prepared files are deleted
				{{ ARCHIVE_LIFETIME_DAYS }}
				days after they are ready.
			</p>
			<div v-if="resource.loading && !requests.length" class="space-y-3">
				<div
					v-for="i in 2"
					:key="i"
					class="h-40 animate-pulse rounded-lg bg-surface-gray-2"
				/>
			</div>
			<div v-else class="max-h-[65vh] space-y-3 overflow-y-auto pr-1">
				<BackupDownloadRequestCard
					v-for="request in requests"
					:key="request.name"
					:request="request"
					:site="site"
					:now="now"
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
import { Dialog } from 'frappe-ui'
import { computed } from 'vue'
import BackupDownloadRequestCard from './BackupDownloadRequestCard.vue'
import {
	ARCHIVE_LIFETIME_DAYS,
	getBackupDownloadRequests,
} from './backupDownloadRequests'

const props = defineProps({
	site: { type: Object, required: true },
	now: { type: Object, required: true },
})
const show = defineModel({ type: Boolean })

const resource = getBackupDownloadRequests(props.site.name, { history: true })
resource.reload()
const requests = computed(() => resource.data?.requests || [])
</script>
