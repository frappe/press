<template>
	<section>
		<h2 class="mb-3 text-lg font-medium text-ink-gray-9">To do</h2>
		<ul
			v-if="steps.length"
			class="divide-y rounded border border-outline-gray-1"
		>
			<li
				v-for="step in steps"
				:key="step.title"
				class="flex items-center justify-between gap-4 px-4 py-3"
			>
				<div class="flex min-w-0 items-start gap-3">
					<Badge
						class="mt-0.5 w-16 shrink-0 justify-center"
						:theme="THEMES[step.priority]"
						:label="step.priority"
					/>
					<div>
						<p class="text-base font-medium text-ink-gray-8">
							{{ step.title }}
						</p>
						<p class="mt-1 text-p-sm text-ink-gray-6">{{ step.text }}</p>
					</div>
				</div>
				<Button class="shrink-0" @click="open(step)">
					{{ step.target.startsWith('#') ? 'Show' : 'Open' }}
				</Button>
			</li>
		</ul>
		<div v-else class="rounded border border-outline-gray-1 px-4 py-6">
			<p class="text-base font-medium text-ink-gray-8">No open steps</p>
			<p class="mt-1 text-p-sm text-ink-gray-6">
				This page checks only what is listed below. It can't see the users, keys
				and scripts inside your sites, so review those yourself.
			</p>
		</div>
	</section>
</template>

<script setup lang="ts">
import { Badge, Button } from 'frappe-ui'
import { useRouter } from 'vue-router'
import type { Step } from './overview'

const THEMES = { High: 'red', Medium: 'orange', Low: 'gray' } as const

defineProps<{ steps: Step[] }>()

const router = useRouter()

function open({ target }: Step) {
	if (!target.startsWith('#')) return router.push(target)
	document.querySelector(target)?.scrollIntoView({ behavior: 'smooth' })
}
</script>
