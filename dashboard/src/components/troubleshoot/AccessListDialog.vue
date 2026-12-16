<template>
	<Dialog v-model="open" :options="{ size: '2xl' }">
		<template #body>
			<div class="flex flex-col gap-5 p-6">
				<div class="flex flex-col gap-1">
					<h2 class="text-lg font-semibold text-ink-gray-9">
						Access in this chat
					</h2>
					<p class="text-p-base text-ink-gray-6">
						What Troubleshoot may read while it answers. It only reads, and only
						in this chat.
					</p>
				</div>

				<div class="rounded-lg border border-outline-gray-2">
					<div
						class="grid grid-cols-[1fr_7rem_7rem_2rem] items-center gap-2 border-b border-outline-gray-2 px-3 py-2 text-sm text-ink-gray-5"
					>
						<span>Site, bench or server</span>
						<span class="flex items-center justify-center gap-1">
							Database
							<Tooltip>
								<template #content>
									<span
										class="flex max-w-64 flex-col gap-1 py-0.5 leading-snug"
									>
										<span v-for="kind in KINDS" :key="kind.type"
											>For a {{ kind.label.toLowerCase() }}:
											{{ COVERS.database[kind.type] }}</span
										>
									</span>
								</template>
								<LucideInfo class="size-3.5 cursor-help" />
							</Tooltip>
						</span>
						<span class="flex items-center justify-center gap-1">
							Bench
							<Tooltip>
								<template #content>
									<span
										class="flex max-w-64 flex-col gap-1 py-0.5 leading-snug"
									>
										<span v-for="kind in KINDS" :key="kind.type"
											>For a {{ kind.label.toLowerCase() }}:
											{{ COVERS.bench[kind.type] }}</span
										>
									</span>
								</template>
								<LucideInfo class="size-3.5 cursor-help" />
							</Tooltip>
						</span>
						<span />
					</div>

					<ul class="divide-y divide-outline-gray-1">
						<li
							v-for="(row, index) in rows"
							:key="`${row.resource_type}:${row.resource}`"
							class="grid grid-cols-[1fr_7rem_7rem_2rem] items-center gap-2 px-3 py-2.5"
						>
							<span class="flex min-w-0 flex-col gap-0.5">
								<span class="flex min-w-0 items-center gap-2">
									<component
										:is="ICONS[row.resource_type]"
										class="size-4 shrink-0 text-ink-gray-5"
									/>
									<span
										class="truncate text-base text-ink-gray-9"
										:title="titleOf(row.resource_type, row.resource)"
									>
										{{ titleOf(row.resource_type, row.resource) }}
									</span>
									<Badge
										:label="row.picked ? 'Picked' : kindOf(row.resource_type)"
										:theme="row.picked ? 'blue' : 'gray'"
										size="sm"
									/>
								</span>
								<CoveredSites
									:type="row.resource_type"
									:name="row.resource"
									compact
									class="pl-6"
								/>
							</span>
							<span class="flex justify-center">
								<input
									v-model="row.database"
									type="checkbox"
									:aria-label="`Database of ${row.resource}`"
									class="size-4 rounded-sm border-outline-gray-4 bg-surface-white text-ink-gray-9 focus:ring-0 focus:ring-offset-0"
								/>
							</span>
							<span class="flex justify-center">
								<input
									v-model="row.bench"
									type="checkbox"
									:aria-label="`Bench of ${row.resource}`"
									class="size-4 rounded-sm border-outline-gray-4 bg-surface-white text-ink-gray-9 focus:ring-0 focus:ring-offset-0"
								/>
							</span>
							<!-- The same size with or without the button, so every row is as tall -->
							<span class="flex size-7 items-center justify-center">
								<Button
									v-if="!row.picked"
									variant="ghost"
									size="sm"
									:aria-label="`Remove ${row.resource}`"
									@click="rows.splice(index, 1)"
								>
									<template #icon><LucideX class="size-3.5" /></template>
								</Button>
							</span>
						</li>
						<li
							v-if="!rows.length"
							class="px-3 py-4 text-center text-sm text-ink-gray-5"
						>
							Nothing yet. Add a site, bench or server to let Troubleshoot read
							it.
						</li>
					</ul>

					<!-- Inline, as a dropdown would open behind the dialog -->
					<div class="flex flex-col gap-1 border-t border-outline-gray-2 p-2">
						<TextInput
							v-model="search"
							placeholder="Add a site, bench or server"
							:debounce="0"
						>
							<template #prefix
								><LucidePlus class="size-4 text-ink-gray-5" /></template
							>
						</TextInput>
						<ul v-if="search.trim()" class="flex flex-col">
							<li v-for="item in matches" :key="`${item.doctype}:${item.name}`">
								<button
									class="flex w-full items-center gap-2 rounded px-2 py-1.5 text-left text-base text-ink-gray-8 hover:bg-surface-gray-2 focus:outline-none focus-visible:bg-surface-gray-2"
									@click="add(item)"
								>
									<component
										:is="ICONS[item.doctype]"
										class="size-4 shrink-0 text-ink-gray-5"
									/>
									<span class="truncate">{{ item.title }}</span>
									<span class="ml-auto text-sm text-ink-gray-5"
										>{{ kindOf(item.doctype) }}</span
									>
								</button>
							</li>
							<li
								v-if="!matches.length"
								class="px-2 py-1.5 text-sm text-ink-gray-5"
							>
								No other site, bench or server matches.
							</li>
						</ul>
					</div>
				</div>

				<p
					v-if="pickedBenchOff"
					class="flex items-start gap-2 rounded-md bg-surface-amber-2 px-3 py-2 text-p-sm text-ink-gray-8"
				>
					<LucideTriangleAlert
						class="mt-0.5 size-4 shrink-0 text-ink-amber-3"
					/>
					Without Bench Access to the picked one, Troubleshoot can miss the
					cause, or give a less accurate diagnosis.
				</p>

				<div class="flex items-center justify-end gap-2">
					<Button :disabled="saving" @click="open = false">Cancel</Button>
					<Button variant="solid" :loading="saving" @click="save">Save</Button>
				</div>
			</div>
		</template>
	</Dialog>
</template>

<script setup lang="ts">
import { Badge, Button, Dialog, TextInput, Tooltip } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { toast } from 'vue-sonner'
import LucideBoxes from '~icons/lucide/boxes'
import LucideGlobe from '~icons/lucide/globe'
import LucideServer from '~icons/lucide/server'
import {
	COVERS,
	type GrantableType,
	grantable,
	KINDS,
	kindOf,
	loadResources,
	titleOf,
} from './access'
import CoveredSites from './CoveredSites.vue'
import type { Conversation, Grant } from './conversation'

interface Row {
	resource_type: GrantableType
	resource: string
	database: boolean
	bench: boolean
	// The resource the chat is about: its access is the switches under the chat box
	picked?: boolean
}

const ICONS = {
	Site: LucideGlobe,
	'Release Group': LucideBoxes,
	Server: LucideServer,
}

const props = defineProps<{ conversation: Conversation }>()
const open = defineModel<boolean>({ default: false })
const rows = ref<Row[]>([])
const saving = ref(false)
const search = ref('')

loadResources()

// Each opening starts from what's saved, so Cancel drops the edits
watch(open, (isOpen) => {
	if (!isOpen) return
	rows.value = currentRows()
	search.value = ''
})

function currentRows(): Row[] {
	const { resource, allowDatabase, allowBench, grants } = props.conversation
	const picked: Row[] = resource
		? [
				{
					resource_type: resource.doctype,
					resource: resource.name,
					database: allowDatabase,
					bench: allowBench,
					picked: true,
				},
			]
		: []
	return [
		...picked,
		...grants.map((grant) => ({
			resource_type: grant.resource_type,
			resource: grant.resource,
			database: Boolean(grant.database),
			bench: Boolean(grant.bench),
		})),
	]
}

// The team's sites, bench groups and servers not listed yet whose title has the search text, at most 6
const matches = computed(() => {
	const text = search.value.trim().toLowerCase()
	const listed = new Set(
		rows.value.map((row) => `${row.resource_type}:${row.resource}`),
	)
	return grantable()
		.filter((item) => !listed.has(`${item.doctype}:${item.name}`))
		.filter((item) => item.title.toLowerCase().includes(text))
		.slice(0, 6) as { doctype: GrantableType; name: string; title: string }[]
})

function add(item: { doctype: GrantableType; name: string }) {
	rows.value.push({
		resource_type: item.doctype,
		resource: item.name,
		database: false,
		bench: true,
	})
	search.value = ''
}

const pickedBenchOff = computed(() => {
	const picked = rows.value.find((row) => row.picked)
	return picked && !picked.bench && props.conversation.allowBench
})

async function save() {
	const picked = rows.value.find((row) => row.picked)
	const grants: Grant[] = rows.value
		.filter((row) => !row.picked && (row.database || row.bench))
		.map(({ resource_type, resource, database, bench }) => ({
			resource_type,
			resource,
			database,
			bench,
		}))
	saving.value = true
	try {
		if (picked && picked.database !== props.conversation.allowDatabase)
			await props.conversation.setAllowDatabase(picked.database)
		if (picked && picked.bench !== props.conversation.allowBench)
			await props.conversation.setAllowBench(picked.bench)
		await props.conversation.setGrants(grants)
		open.value = false
	} catch (error: any) {
		toast.error(error?.messages?.join('\n') || error?.message)
	} finally {
		saving.value = false
	}
}
</script>
