<template>
	<section class="scroll-mt-20">
		<div class="mb-3">
			<h2 class="text-lg font-medium text-ink-gray-9">{{ title }}</h2>
			<p class="mt-1 text-p-base text-ink-gray-6">{{ description }}</p>
		</div>
		<FormControl
			v-if="rows.length > PAGE_SIZE"
			v-model="search"
			class="mb-3"
			type="text"
			:placeholder="`Search ${title.toLowerCase()}`"
		/>
		<div
			v-if="matches.length"
			class="divide-y rounded border border-outline-gray-1"
		>
			<component
				:is="row.to ? 'router-link' : 'div'"
				v-for="(row, index) in matches.slice(0, shown)"
				:key="index"
				v-bind="row.to ? { to: row.to } : {}"
				class="flex items-center justify-between gap-4 px-4 py-3"
				:class="{ 'hover:bg-surface-gray-1': row.to }"
			>
				<div class="min-w-0">
					<p class="truncate text-base text-ink-gray-8">{{ row.title }}</p>
					<p
						v-if="row.subtitle"
						class="mt-1 truncate text-p-sm text-ink-gray-6"
					>
						{{ row.subtitle }}
					</p>
				</div>
				<div class="flex shrink-0 items-center gap-2">
					<span v-if="row.note" class="text-p-sm text-ink-gray-6">
						{{ row.note }}
					</span>
					<Badge
						v-for="tag in row.tags"
						:key="tag.label"
						:theme="tag.theme"
						:label="tag.label"
					/>
				</div>
			</component>
		</div>
		<p
			v-else
			class="rounded border border-outline-gray-1 px-4 py-6 text-center text-p-base text-ink-gray-6"
		>
			{{ search ? 'Nothing matches your search.' : empty }}
		</p>
		<Button
			v-if="matches.length > shown"
			class="mt-3"
			@click="shown += PAGE_SIZE"
		>
			Show more
		</Button>
	</section>
</template>

<script setup lang="ts">
import { Badge, Button, FormControl } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import type { Row } from './overview'

const PAGE_SIZE = 10

const props = defineProps<{
	title: string
	description: string
	empty: string
	rows: Row[]
}>()

const search = ref('')
const shown = ref(PAGE_SIZE)
const matches = computed(() => {
	const query = search.value.trim().toLowerCase()
	if (!query) return props.rows
	return props.rows.filter(({ title, subtitle, tags }) =>
		[title, subtitle, ...(tags ?? []).map((tag) => tag.label)]
			.join(' ')
			.toLowerCase()
			.includes(query),
	)
})
watch(search, () => (shown.value = PAGE_SIZE))
</script>
