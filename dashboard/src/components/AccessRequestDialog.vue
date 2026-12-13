<template>
	<Dialog
		v-model="open"
		:options="{
			title: 'Access Request',
			actions: [
				{
					label: 'Cancel',
					variant: 'outline',
					onClick: () => (open = false),
				},
				{
					label: 'Request',
					variant: 'solid',
					onClick: () => request.submit(),
				},
			],
		}"
	>
		<template #body-content>
			<div class="space-y-4 text-base">
				<p>Are you sure you want to request access to this resource?</p>
				<div class="space-y-2">
					<p><span class="font-medium">Type:</span> {{ props.doctype }}</p>
					<p><span class="font-medium">Resource:</span> {{ props.docname }}</p>
				</div>
				<Textarea
					size="sm"
					placeholder="Why do you need access?"
					v-model="reason"
				/>
				<div
					v-if="
						Object.values(permissionsMeta).find(
							(permission) => permission.enabled,
						)
					"
					class="space-y-2"
				>
					<p class="font-medium">Permissions:</p>
					<div class="grid grid-cols-2 gap-2">
						<template v-for="(permission, key) in permissionsMeta" :key="key">
							<Checkbox
								v-if="permission.enabled"
								:model-value="permissionsState[key]"
								:label="permission.label"
								@update:model-value="
									(value: boolean) => {
										permissionsState[key] = value;
									}
								"
							/>
						</template>
					</div>
				</div>
			</div>
		</template>
	</Dialog>
</template>

<script setup lang="ts">
import { Checkbox, createResource, Textarea } from 'frappe-ui'
import { computed, reactive, ref } from 'vue'
import { toast } from 'vue-sonner'

const props = defineProps<{
	doctype: string
	docname: string
}>()

const open = ref(true)
const reason = ref('')

const permissionsState = reactive({
	login_as_administrator: false,
	site_domains: false,
	site_release_group: false,
	bench_ssh: false,
	server_ssh: false,
	ai_assistant: true,
})

const permissionsMeta = computed(() => ({
	login_as_administrator: {
		label: 'Login as Administrator',
		enabled: props.doctype === 'Site',
	},
	site_domains: {
		label: 'Domains',
		enabled: props.doctype === 'Site',
	},
	site_release_group: {
		label: 'Release Group',
		enabled: props.doctype === 'Site',
	},
	bench_ssh: {
		label: 'SSH Access',
		enabled:
			props.doctype === 'Release Group' || permissionsState.site_release_group,
	},
	server_ssh: {
		label: 'Server SSH',
		enabled: props.doctype === 'Server',
	},
	ai_assistant: {
		label: 'AI Assistant (read-only)',
		enabled: ['Site', 'Release Group', 'Server', 'Database Server'].includes(
			props.doctype,
		),
	},
}))

const request = createResource({
	url: 'press.api.client.insert',
	makeParams: () => {
		const keys = Object.keys(permissionsState) as Array<
			keyof typeof permissionsState
		>
		const permission = Object.fromEntries(
			keys.map((key) => [
				key,
				permissionsMeta.value[key].enabled && permissionsState[key],
			]),
		)

		return {
			doc: {
				doctype: 'Support Access',
				reason: reason.value,
				resources: [
					{
						document_type: props.doctype,
						document_name: props.docname,
					},
				],
				...permission,
			},
		}
	},
	onSuccess: () => {
		open.value = false
		toast.success('Access request submitted')
	},
	onError: () => toast.error('There was an error submitting your request'),
})
</script>
