<template>
	<p
		v-if="type !== 'Site'"
		class="flex min-w-0 gap-1.5 text-ink-gray-5"
		:class="compact ? 'items-center text-xs leading-4' : 'items-start text-p-sm'"
		:title="compact && sites.length ? sites.join('\n') : undefined"
	>
		<LucideGlobe
			class="shrink-0"
			:class="compact ? 'size-3' : 'mt-0.5 size-3.5'"
		/>
		<span :class="compact ? 'truncate' : 'break-words'">
			<template v-for="(part, index) in parts" :key="index">
				<span v-if="part.site" class="font-medium text-ink-gray-7"
					>{{ part.text }}</span
				>
				<template v-else>{{ part.text }}</template>
			</template>
		</span>
	</p>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import LucideGlobe from '~icons/lucide/globe'
import { type GrantableType, sitesIn } from './access'

const props = defineProps<{
	type: GrantableType
	name: string
	// One line that truncates, for the Access list's rows; the hover lists every site
	compact?: boolean
}>()

// Up to 3 names; a longer list names 2 and counts the rest
const SHOWN = 3

const sites = computed(() => sitesIn(props.type, props.name))

// The line as text and site names, each name drawn in bold
const parts = computed(() => {
	const all = sites.value
	if (!all.length) {
		const where =
			props.type === 'Server' ? 'on this server' : 'in this bench group'
		return [{ text: `No sites ${where} yet`, site: false }]
	}
	const count = `${all.length} ${all.length === 1 ? 'site' : 'sites'}`
	// The count first, since the names may not fit on the line
	if (props.compact)
		return [
			{ text: `${count}: `, site: false },
			...all.flatMap((site, index) => [
				...(index ? [{ text: ', ', site: false }] : []),
				{ text: site, site: true },
			]),
		]
	const shown = all.length <= SHOWN ? all : all.slice(0, SHOWN - 1)
	const more = all.length - shown.length
	const out = [{ text: 'Covers ', site: false }]
	shown.forEach((site, index) => {
		if (index) {
			const last = index === shown.length - 1 && !more
			out.push({ text: last ? ' and ' : ', ', site: false })
		}
		out.push({ text: site, site: true })
	})
	if (more)
		out.push({
			text: ` and ${more} other ${more === 1 ? 'site' : 'sites'}`,
			site: false,
		})
	return out
})
</script>
