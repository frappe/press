<template>
	<!-- One v-bind object: Biome cannot parse an attribute named doctype -->
	<AccessRequestButton v-if="target" v-bind="target" />
</template>

<script setup lang="ts">
import { createResource } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { getTeam } from '../../data/team'
import AccessRequestButton from '../AccessRequestButton.vue'

const props = defineProps<{
	documentType: 'Site' | 'Bench'
	documentName?: string | null
}>()

const team = getTeam()

// Only employees can request access, so nobody else needs the check
const canRequestAccess = computed(() => Boolean(team.doc?.can_request_access))

const lock = createResource({
	url: 'press.api.access.dev_tools_lock',
	method: 'GET',
})

// The lock of the selected document, null when it needs no request
const locked = ref<{ doctype: string; docname: string } | null>(null)
let latestCheck = 0

// The counter drops the answer for a document that a newer selection replaced
async function checkLock() {
	const check = ++latestCheck
	locked.value = null
	if (!canRequestAccess.value || !props.documentName) return
	const result = await lock
		.fetch({ doctype: props.documentType, docname: props.documentName })
		.catch(() => null)
	if (check === latestCheck && result?.locked) locked.value = result
}

watch(
	[canRequestAccess, () => props.documentType, () => props.documentName],
	checkLock,
	{ immediate: true },
)

// A bench takes its consent from the release group, so request it there
const target = computed(() => {
	if (!locked.value) return null
	return {
		doctype: locked.value.doctype,
		docname: locked.value.docname,
		locked: true,
	}
})
</script>
