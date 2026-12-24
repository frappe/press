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
					<Tooltip v-if="wasReset && isLoginSecret(group)">
						<template #content>
							<p class="max-w-64 text-p-sm">
								{{ RESET_INFO[group.field].text }}
							</p>
						</template>
						<Badge
							class="cursor-help"
							:theme="RESET_INFO[group.field].theme"
							label="Reset"
							tabindex="0"
						/>
					</Tooltip>
					<span v-else class="text-p-sm text-ink-gray-5">
						{{ group.count.toLocaleString() }}
					</span>
				</div>
				<p v-if="isLoginSecret(group)" class="mt-0.5 text-p-sm text-ink-gray-6">
					{{ group.steps }}
				</p>
				<div class="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-p-sm">
					<template
						v-for="document in group.documents"
						:key="document.link ?? document.name"
					>
						<a
							v-if="document.link"
							class="break-all text-ink-gray-7 underline hover:text-ink-gray-9"
							:href="document.link"
							target="_blank"
							rel="noopener"
						>
							{{ document.name }}
						</a>
						<span v-else class="break-all text-ink-gray-5">
							{{ document.name }}
							(no longer exists)
						</span>
					</template>
					<span
						v-if="group.count > group.documents.length"
						class="text-ink-gray-5"
					>
						and
						{{ (group.count - group.documents.length).toLocaleString() }}
						more
					</span>
				</div>
			</div>
		</div>
		<div class="mt-3 flex items-start justify-between gap-4">
			<p class="text-p-sm text-ink-gray-5">
				The Excel checklist has every name, but no passwords. It doesn't include
				passwords in Site Config or your own code, or ones that an app stores in
				its own way.
			</p>
			<Button
				class="shrink-0"
				iconLeft="download"
				:loading="download.loading && !downloadingLast"
				@click="downloadChecklist(checklistSaved ? jobId : '')"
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
			{{ lastChangeText }}
			We keep that checklist for 30 days.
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
import { Badge, createResource, ErrorMessage, Tooltip } from 'frappe-ui'
import { computed, ref } from 'vue'
import { date } from '../../utils/format'
import type { LastChange, SecretGroup } from './savedSecrets'

const TWO_FACTOR_LOGIN = 'two-factor login'
// Orange means that there is still something to do
const RESET_INFO: Record<string, { theme: 'orange' | 'green'; text: string }> =
	{
		api_secret: {
			theme: 'orange',
			text: 'The old API secrets stop working in a few minutes. Connected apps stay disconnected until you give each one a new secret.',
		},
		[TWO_FACTOR_LOGIN]: {
			theme: 'green',
			text: "The old codes stop working in a few minutes. Each person gets an email to set it up again at their next login. You don't need to do anything.",
		},
	}

const props = defineProps<{
	site: string
	resource: any
	/** The job of the key change that was just started */
	jobId: string
	/** Whether press kept the list from before that change */
	checklistSaved: boolean
	wasReset: boolean
}>()

const groups = computed<SecretGroup[]>(() => props.resource.data?.groups ?? [])
const lastChange = computed<LastChange | null>(() =>
	props.jobId ? null : props.resource.data?.last_change,
)

const lastChangeText = computed(() => {
	if (!lastChange.value) return ''
	const day = date(lastChange.value.changed_on, 'll')
	if (lastChange.value.status === 'Success') {
		return `You changed your key on ${day}.`
	}
	if (lastChange.value.status === 'Running') {
		return `The key change you started on ${day} is still running.`
	}
	return `The key change you started on ${day} didn't finish, so please change the key again.`
})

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
</script>
