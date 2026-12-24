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
			<div v-for="group in groups" :key="group.key" class="px-3 py-2.5">
				<div class="flex items-center justify-between gap-2">
					<span class="text-base font-medium text-ink-gray-8">
						{{ group.doctype }}
						<component
							:is="group.key === 'two-factor' ? 'span' : 'code'"
							class="ml-1 text-p-sm font-normal text-ink-gray-6"
							>{{ group.field }}</component
						>
					</span>
					<Badge
						v-if="group.isLoginSecret && wasReset"
						theme="green"
						label="Reset"
					/>
					<span v-else class="text-p-sm text-ink-gray-5">
						{{ group.names.length }}
					</span>
				</div>
				<p v-if="group.hint" class="mt-0.5 text-p-sm text-ink-gray-6">
					{{ group.hint }}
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
				</div>
			</div>
		</div>
		<p class="mt-2 text-p-sm text-ink-gray-5">
			We only read the names, never the passwords. Passwords you typed into Site
			Config or your own code aren't listed here.
			<span v-if="resource.data.has_more">
				Your site has more than fit here, so this list isn't complete.
			</span>
		</p>
	</div>
</template>

<script setup lang="ts">
import { Badge, ErrorMessage } from 'frappe-ui'
import { computed } from 'vue'

interface SavedSecret {
	doctype: string
	name: string
	fieldname: string
}

interface SecretGroup {
	key: string
	doctype: string
	field: string
	names: string[]
	hint?: string
	isLoginSecret?: boolean
}

const props = defineProps<{
	site: string
	resource: any
	wasReset: boolean
}>()

const groups = computed<SecretGroup[]>(() => {
	const data = props.resource.data
	if (!data) return []
	const groups = groupByField(data.secrets)
	if (data.two_factor_users.length) groups.push(twoFactorGroup(data))
	return groups
})

function groupByField(secrets: SavedSecret[]) {
	const groups = new Map<string, SecretGroup>()
	for (const { doctype, name, fieldname } of secrets) {
		const key = `${doctype}:${fieldname}`
		if (!groups.has(key)) groups.set(key, newGroup(key, doctype, fieldname))
		groups.get(key)!.names.push(name)
	}
	return [...groups.values()]
}

function newGroup(
	key: string,
	doctype: string,
	fieldname: string,
): SecretGroup {
	const group = { key, doctype, field: fieldname, names: [] }
	if (key !== 'User:api_secret') return group
	return {
		...group,
		hint: 'Other apps connect to your site with it. Open the user, click Generate Keys under API Access, and give the new secret to the app.',
		isLoginSecret: true,
	}
}

function twoFactorGroup(data: { two_factor_users: string[] }): SecretGroup {
	return {
		key: 'two-factor',
		doctype: 'User',
		field: 'two-factor login',
		names: data.two_factor_users,
		hint: props.wasReset
			? 'They get an email with the steps the next time they log in.'
			: 'Open the user and click Password > Reset OTP Secret.',
		isLoginSecret: true,
	}
}

function documentLink(doctype: string, name: string) {
	const page = doctype.toLowerCase().replaceAll(' ', '-')
	const url = `https://${props.site}/app/${page}`
	// A settings page has the same name as its doctype
	return name === doctype ? url : `${url}/${encodeURIComponent(name)}`
}
</script>
