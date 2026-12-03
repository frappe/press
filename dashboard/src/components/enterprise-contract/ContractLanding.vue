<template>
	<div class="mx-auto flex max-w-4xl flex-col gap-5 py-6">
		<template v-if="premiumServers.length">
			<div
				class="flex gap-3 rounded-md border border-green-200 bg-green-50 p-5"
			>
				<lucide-shield-check class="size-5 shrink-0 text-green-700" />
				<div class="flex flex-col gap-1">
					<h2 class="text-lg font-medium text-green-900">
						Enterprise support is included with your premium
						{{ premiumServers.length === 1 ? "server" : "servers" }}
					</h2>
					<p class="text-p-base text-green-800">
						Sites on these servers are already covered. You do not need a
						separate support contract for them.
					</p>
				</div>
			</div>
			<div class="overflow-hidden rounded-md border">
				<div
					class="border-b bg-surface-gray-1 px-5 py-2.5 text-sm text-ink-gray-6"
				>
					Covered servers
				</div>
				<router-link
					v-for="server in premiumServers"
					:key="server.name"
					:to="{ name: 'Server Detail', params: { name: server.name } }"
					class="flex justify-between border-b px-5 py-3 text-base text-ink-gray-8 last:border-b-0 hover:bg-surface-gray-1"
				>
					{{ server.title || server.name }}
					<span class="text-ink-gray-6">Premium</span>
				</router-link>
			</div>
			<h2 class="pt-3 text-lg font-medium text-ink-gray-9">
				Also running Frappe on your own servers?
			</h2>
		</template>

		<div
			v-for="plan in plans"
			:key="plan.name"
			class="overflow-hidden rounded-md border"
		>
			<div class="flex flex-col gap-6 p-6 md:flex-row">
				<div class="flex flex-1 flex-col gap-2">
					<div
						class="text-sm font-medium uppercase tracking-wide text-ink-gray-6"
					>
						OEM support from Frappe for self-hosted sites
					</div>
					<h2 class="text-2xl font-semibold text-ink-gray-9">
						{{ plan.title }}
					</h2>
					<p class="whitespace-pre-line text-p-base text-ink-gray-7">
						{{ plan.description || DEFAULT_DESCRIPTION }}
					</p>
				</div>
				<div
					class="flex flex-col justify-center gap-2 border-t pt-6 md:w-64 md:border-l md:border-t-0 md:pl-6 md:pt-0"
				>
					<div class="flex items-baseline gap-1.5">
						<span class="text-3xl font-semibold text-ink-gray-9">
							{{ money(plan.yearly_price, plan.currency) }}
						</span>
						<span class="text-base text-ink-gray-6">/ year</span>
					</div>
					<div class="text-p-sm text-ink-gray-6">{{ billingNote(plan) }}</div>
					<div v-if="orderBlocked" class="mt-2 text-p-base text-ink-gray-7">
						{{ orderBlocked }}
					</div>
					<Button
						v-else
						class="mt-2"
						variant="solid"
						size="md"
						label="Get Started"
						@click="emit('order')"
					/>
					<Button
						size="md"
						label="Talk to our team"
						@click="contactPlan = plan.name"
					/>
				</div>
			</div>
			<div
				class="grid grid-cols-1 border-t bg-surface-gray-1 md:grid-cols-none md:auto-cols-fr md:grid-flow-col"
			>
				<div
					v-for="group in groups(plan)"
					:key="group.title"
					class="flex flex-col gap-3 border-b p-5 last:border-b-0 md:border-b-0 md:border-r md:last:border-r-0"
				>
					<h3 class="text-base font-medium text-ink-gray-9">
						{{ group.title }}
					</h3>
					<ul class="flex flex-col gap-2 text-p-base text-ink-gray-8">
						<li v-for="(item, i) in group.items" :key="i" class="flex gap-2">
							<lucide-check class="mt-0.5 size-4 shrink-0 text-green-600" />
							{{ item }}
						</li>
					</ul>
				</div>
			</div>
		</div>

		<div class="flex flex-col gap-3">
			<h3 class="text-base font-medium text-ink-gray-9">How it works</h3>
			<ol class="grid grid-cols-1 gap-3 md:grid-cols-3">
				<li
					v-for="(step, i) in STEPS"
					:key="step.title"
					class="flex flex-col gap-1.5 rounded-md border p-4"
				>
					<span class="text-sm text-ink-gray-6">Step {{ i + 1 }}</span>
					<span class="text-base font-medium text-ink-gray-9">
						{{ step.title }}
					</span>
					<span class="text-p-base text-ink-gray-7"> {{ step.text }} </span>
				</li>
			</ol>
		</div>

		<div
			v-if="!premiumServers.length"
			class="flex flex-wrap items-center gap-4 rounded-md border p-5"
		>
			<div class="flex min-w-60 flex-1 flex-col gap-1">
				<h3 class="text-base font-medium text-ink-gray-9">
					Want Frappe to host it instead?
				</h3>
				<p class="text-p-base text-ink-gray-7">
					Enterprise Hosting on Frappe Cloud gives you dedicated servers with
					this support included. No separate contract is needed.
				</p>
			</div>
			<Button label="Compare plans" link="https://frappe.io/enterprise" />
		</div>
		<ContactSalesDialog
			v-if="contactPlan"
			:plan="contactPlan"
			@update:model-value="contactPlan = null"
			:model-value="true"
		/>
	</div>
</template>

<script setup>
import { Button } from 'frappe-ui'
import { ref } from 'vue'
import ContactSalesDialog from './ContactSalesDialog.vue'
import { money } from './format'

defineProps({
	plans: { type: Array, required: true },
	premiumServers: { type: Array, default: () => [] },
	orderBlocked: { type: String, default: null },
})
const emit = defineEmits(['order'])
// The plan whose Talk to our team was clicked, so sales sees which apps the customer wants.
const contactPlan = ref(null)

const STEPS = [
	{
		title: 'Order and pay',
		text: 'Name your legal entities and contact. The year starts on the day your payment is confirmed.',
	},
	{
		title: 'Frappe signs',
		text: 'We sign the agreement. Then you can download the signed copy from the contract page.',
	},
	{
		title: 'Renew yearly',
		text: 'Renewal opens before the year ends. We never charge you automatically.',
	},
]

// The monthly figure only when it is exact, so twelve of them add up to the yearly price.
function billingNote(plan) {
	const monthly = plan.yearly_price / 12
	const prefix = Number.isInteger(monthly)
		? `${money(monthly, plan.currency)} a month, billed yearly.`
		: 'Billed yearly.'
	return `${prefix} Excluding taxes.`
}

const DEFAULT_DESCRIPTION =
	'For organizations that run Frappe apps on their own servers. You get a signed agreement and priority support directly from Frappe, the maker of the apps.'

// Staff write the apps and support lines on the plan. Every contract also gives the rest.
function groups(plan) {
	return [
		{ title: 'Apps covered', items: plan.apps },
		{ title: 'Support from Frappe', items: plan.coverage },
		{
			title: 'Your contract',
			items: [
				...plan.limits,
				'All the legal entities you name',
				'Agreement downloadable here',
				'Same price on renewal during the price lock',
			],
		},
	].filter((group) => group.items.length)
}
</script>
