<template>
	<div class="space-y-5">
		<BackupDownloadRequests
			v-if="site.doc?.backup_download_requests_enabled"
			:site="site"
		/>
		<ObjectList :options="listOptions" />
	</div>
</template>

<script setup>
import { computed } from 'vue'
import { backupRecordsOptions } from '../../../objects/site/backups'
import ObjectList from '../../ObjectList.vue'
import BackupDownloadRequests from './BackupDownloadRequests.vue'

const props = defineProps({
	// The Site document resource
	site: { type: Object, required: true },
})

// What DetailTab builds for a list tab, so the backups list behaves as before
const listOptions = computed(() => {
	const options = backupRecordsOptions()
	return {
		...options,
		filters: options.filters(props.site),
		context: { documentResource: props.site },
	}
})
</script>
