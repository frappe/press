<template>
	<div
		v-if="resource.loading"
		class="flex items-center justify-center gap-2 py-8 text-ink-gray-6"
	>
		<Spinner class="w-4" />
		Getting the list from your site...
	</div>
	<div v-else-if="resource.error" class="space-y-2">
		<ErrorMessage :message="resource.error" />
		<Button @click="resource.reload()">Try again</Button>
	</div>
	<p v-else-if="!groups.length" class="text-p-base text-ink-gray-6">
		Your site has no saved passwords or secrets.
	</p>
	<div v-else>
		<div class="max-h-72 divide-y overflow-y-auto rounded border">
			<div
				v-for="group in groups"
				:key="`${group.doctype}:${group.field}`"
				class="px-3 py-2.5"
			>
				<div class="flex items-center justify-between gap-2">
					<span class="text-base font-medium text-ink-gray-8">
						{{ group.doctype }}
						<component
							:is="group.field === TWO_FACTOR_LOGIN ? 'span' : 'code'"
							class="ml-1 text-p-sm font-normal text-ink-gray-6"
							>{{ group.field }}</component
						>
					</span>
					<Badge
						v-if="wasReset && isLoginSecret(group)"
						theme="green"
						label="Reset"
					/>
					<span v-else class="text-p-sm text-ink-gray-5">
						{{ group.count.toLocaleString() }}
					</span>
				</div>
				<p v-if="isLoginSecret(group)" class="mt-0.5 text-p-sm text-ink-gray-6">
					{{ group.steps }}
				</p>
				<div class="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-p-sm">
					<a
						v-for="name in group.names"
						:key="name"
						class="break-all text-ink-gray-7 underline hover:text-ink-gray-9"
						:href="documentLink(group.doctype, name)"
						target="_blank"
						rel="noopener"
					>
						{{ name }}
					</a>
					<span v-if="group.count > group.names.length" class="text-ink-gray-5">
						and {{ (group.count - group.names.length).toLocaleString() }} more
					</span>
				</div>
			</div>
		</div>
		<div class="mt-3 flex items-start justify-between gap-4">
			<p class="text-p-sm text-ink-gray-5">
				The Excel checklist has every name with a link, but no passwords.
				Passwords you typed into Site Config or your own code aren't included.
			</p>
			<Button
				class="shrink-0"
				iconLeft="download"
				:loading="download.loading && !downloadingLast"
				@click="downloadChecklist(jobId)"
			>
				Download checklist
			</Button>
		</div>
	</div>
	<div
		v-if="lastChange"
		class="mt-3 flex items-center justify-between gap-4 rounded-md bg-surface-gray-2 px-3 py-2.5"
	>
		<p class="text-p-sm text-ink-gray-7">
			You changed your key on {{ date(lastChange.changed_on, 'll') }}. We keep
			that checklist for 30 days.
		</p>
		<Button
			class="shrink-0"
			variant="outline"
			:loading="download.loading && downloadingLast"
			@click="downloadChecklist(lastChange.job, true)"
		>
			Download it
		</Button>
	</div>
	<ErrorMessage class="mt-2" :message="download.error" />
</template>

<script setup lang="ts">
import { Badge, createResource, ErrorMessage } from 'frappe-ui'
import { computed, ref } from 'vue'
import { date } from '../../utils/format'
import type { SecretGroup } from './savedSecrets'

const TWO_FACTOR_LOGIN = 'two-factor login'

const props = defineProps<{
	site: string
	resource: any
	/** The job of the key change that was just started */
	jobId: string
	wasReset: boolean
}>()

const groups = computed<SecretGroup[]>(() => props.resource.data?.groups ?? [])
const lastChange = computed(() =>
	props.jobId ? null : props.resource.data?.last_change,
)

const downloadingLast = ref(false)
const download = createResource({
	url: 'press.api.client.run_doc_method',
	onSuccess: (response: { message: { file_name: string; content: string } }) =>
		saveFile(response.message.file_name, response.message.content),
})

function downloadChecklist(job: string, last = false) {
	downloadingLast.value = last
	download.submit({
		dt: 'Site',
		dn: props.site,
		method: 'download_saved_secrets',
		args: { job: job || null },
	})
}

function saveFile(name: string, base64: string) {
	const bytes = Uint8Array.from(atob(base64), (char) => char.charCodeAt(0))
	const link = document.createElement('a')
	link.href = URL.createObjectURL(new Blob([bytes]))
	link.download = name
	link.click()
	URL.revokeObjectURL(link.href)
}

function isLoginSecret({ doctype, field }: SecretGroup) {
	return (
		doctype === 'User' && (field === 'api_secret' || field === TWO_FACTOR_LOGIN)
	)
}

function documentLink(doctype: string, name: string) {
	const page = doctype.toLowerCase().replaceAll(' ', '-')
	const url = `https://${props.site}/app/${page}`
	// A settings page has the same name as its doctype
	return name === doctype ? url : `${url}/${encodeURIComponent(name)}`
}
</script>
