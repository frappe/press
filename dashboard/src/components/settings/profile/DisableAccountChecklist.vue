<template>
	<section
		class="rounded-lg border border-outline-gray-2 p-3"
		:aria-labelledby="headingId"
	>
		<h4 :id="headingId" class="text-base font-medium text-ink-gray-9">
			Before you {{ deleting ? 'delete' : 'disable' }} the account:
		</h4>
		<p v-if="loading" class="mt-2 text-p-base text-ink-gray-6" role="status">
			Checking your teams…
		</p>
		<ul v-else class="mt-2 space-y-2" aria-live="polite">
			<li v-for="step in steps" :key="step.key" class="flex gap-2">
				<lucide-circle-check
					v-if="step.done"
					class="mt-0.5 h-4 w-4 shrink-0 text-ink-green-3"
					aria-hidden="true"
				/>
				<lucide-circle-alert
					v-else
					class="mt-0.5 h-4 w-4 shrink-0 text-ink-amber-3"
					aria-hidden="true"
				/>
				<div class="text-p-base text-ink-gray-7">
					<span class="sr-only">{{ step.done ? 'Done:' : 'To do:' }}</span>
					{{ step.label }}
					<router-link
						v-if="!step.done && step.inCurrentTeam"
						:to="step.route"
						class="ml-1 underline underline-offset-2 hover:text-ink-gray-9"
						@click="$emit('navigate')"
					>
						{{ step.linkLabel }}
					</router-link>
					<span v-else-if="!step.done" class="block text-p-sm text-ink-gray-6">
						Switch to that team to do it.
					</span>
				</div>
			</li>
		</ul>
		<a
			:href="docsLink"
			target="_blank"
			rel="noopener noreferrer"
			class="mt-3 inline-block text-p-sm text-ink-gray-6 underline underline-offset-2 hover:text-ink-gray-8"
		>
			Read how to disable or delete the account
		</a>
	</section>
</template>

<script setup>
import { createResource } from 'frappe-ui'
import { computed, useId, watchEffect } from 'vue'
import { getTeam } from '../../../data/team'
import { userCurrency } from '../../../utils/format'

const props = defineProps({
	deleting: { type: Boolean, default: false },
	// Each team that the user owns, from press.api.account.account_deletion_requirements
	ownedTeams: { type: Array, default: null },
	unpaidInvoices: { type: Array, default: () => [] },
	draftInvoice: { type: Object, default: null },
})
const emit = defineEmits(['navigate', 'update:ready'])

const docsLink = 'https://docs.frappe.io/cloud/billing/disable-account'
const headingId = useId()
const team = getTeam()

const activeServers = createResource({
	url: 'press.api.account.active_servers',
	auto: true,
})

const loading = computed(() => props.deleting && !props.ownedTeams)

// Same rule as has_unsettled_invoices in team.py
const minimumAmount = computed(() => (team.doc?.currency === 'INR' ? 450 : 5))

const amountDue = computed(() => {
	const unpaid = (props.unpaidInvoices || []).reduce(
		(total, invoice) => total + (invoice.amount_due || 0),
		0,
	)
	return unpaid + (props.draftInvoice?.amount_due || 0)
})

const disableSteps = computed(() => {
	const invoicesClear = amountDue.value <= minimumAmount.value
	const serverCount = activeServers.data?.length || 0
	return [
		{
			key: 'invoices',
			done: invoicesClear,
			inCurrentTeam: true,
			label: invoicesClear
				? 'No invoices to pay.'
				: `Pay the open invoices (${userCurrency(amountDue.value)}).`,
			route: { name: 'BillingInvoices' },
			linkLabel: 'Go to invoices',
		},
		{
			key: 'servers',
			done: serverCount === 0,
			inCurrentTeam: true,
			label: serverCount
				? `Drop the active servers (${serverCount}).`
				: 'No active servers.',
			route: { name: 'Server List' },
			linkLabel: 'Go to servers',
		},
	]
})

// The deletion covers every team that the user owns, so it checks them all
function deletionStep(key, blocked, labels) {
	const teams = (props.ownedTeams || []).filter(blocked)
	const count = teams.reduce((total, row) => total + Number(blocked(row)), 0)
	const names = teams.map((row) => row.title).join(', ')
	const inTeams =
		(props.ownedTeams || []).length > 1 && names ? ` in ${names}` : ''
	return {
		key,
		done: teams.length === 0,
		inCurrentTeam: teams.some((row) => row.team === team.doc?.name),
		label: teams.length ? labels.todo(count, inTeams) : labels.done,
		route: labels.route,
		linkLabel: labels.linkLabel,
	}
}

const deleteSteps = computed(() => [
	deletionStep('invoices', (row) => row.unpaid_invoices, {
		done: 'No invoices to pay.',
		todo: (_, inTeams) => `Pay the open invoices${inTeams}.`,
		route: { name: 'BillingInvoices' },
		linkLabel: 'Go to invoices',
	}),
	deletionStep('sites', (row) => row.sites, {
		done: 'No active sites.',
		todo: (count, inTeams) =>
			`Drop or move the active sites (${count})${inTeams}.`,
		route: { name: 'Site List' },
		linkLabel: 'Go to sites',
	}),
	deletionStep('servers', (row) => row.servers, {
		done: 'No active servers.',
		todo: (count, inTeams) =>
			`Drop or move the active servers (${count})${inTeams}.`,
		route: { name: 'Server List' },
		linkLabel: 'Go to servers',
	}),
])

const steps = computed(() =>
	props.deleting ? deleteSteps.value : disableSteps.value,
)

// The deletion needs every step done. Disable keeps its own dialogs for invoices and servers.
watchEffect(() =>
	emit(
		'update:ready',
		!loading.value && steps.value.every((step) => step.done),
	),
)
</script>
