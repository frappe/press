<template>
	<div class="flex min-w-0 items-center gap-1 [&_button_span]:truncate">
		<Autocomplete
			class="min-w-0 flex-1"
			placeholder="Pick a site, bench or server"
			:model-value="selected"
			:options="options"
			:loading="resources.loading"
			@update:model-value="pick"
		/>
		<Button
			v-if="resource"
			variant="ghost"
			aria-label="Clear"
			@click="resource = undefined"
		>
			<template #icon><LucideX class="size-4" /></template>
		</Button>
	</div>
</template>

<script setup lang="ts">
import { Autocomplete, Button, createResource } from 'frappe-ui'
import { computed } from 'vue'
import { RESOURCE_KINDS, type Resource } from './conversation'

interface ResourceGroup {
	doctype: Resource['doctype']
	items: { name: string; title: string }[]
}

const resource = defineModel<Resource | undefined>()

const resources = createResource({
	url: 'press.api.troubleshoot.get_resources',
	cache: 'troubleshoot-resources',
	auto: true,
})

const options = computed(() =>
	((resources.data ?? []) as ResourceGroup[])
		.filter((group) => group.items.length)
		.map((group) => ({
			group: RESOURCE_KINDS[group.doctype].plural,
			items: group.items.map((item) => ({
				label: item.title,
				value: `${group.doctype}:${item.name}`,
				resource: { doctype: group.doctype, ...item },
			})),
		})),
)

const selected = computed(() =>
	resource.value
		? `${resource.value.doctype}:${resource.value.name}`
		: undefined,
)

function pick(option?: { resource: Resource } | null) {
	resource.value = option?.resource
}
</script>
