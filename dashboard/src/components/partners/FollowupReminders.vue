<template>
	<div v-if="reminders.data" class="text-base">
		<div class="mb-3 flex items-center justify-between">
			<h2 class="text-lg font-semibold text-ink-gray-9">Reminders</h2>
			<Button label="Add Reminder" @click="openReminderDialog()">
				<template #prefix><lucide-bell-plus class="size-4" /></template>
			</Button>
		</div>
		<div class="rounded-md border px-3">
			<div v-if="!reminders.data.length" class="py-3 text-sm text-ink-gray-5">
				No upcoming reminders
			</div>
			<div
				v-for="reminder in reminders.data"
				:key="reminder.name"
				class="flex items-center gap-3 border-t py-2.5 first:border-t-0"
			>
				<lucide-bell
					class="size-4 shrink-0"
					:class="reminder.is_due ? 'text-ink-amber-3' : 'text-ink-gray-5'"
				/>
				<div class="min-w-0 flex-1 leading-5">
					<div class="flex items-center gap-2 text-ink-gray-8">
						<span class="truncate">{{ title(reminder) }}</span>
						<Badge
							v-if="status(reminder)"
							:label="status(reminder).label"
							:theme="status(reminder).theme"
						/>
					</div>
					<div class="truncate text-sm leading-5 text-ink-gray-5">
						{{ details(reminder) }}
					</div>
				</div>
				<Button
					v-if="reminder.is_due"
					label="Log Follow-up"
					@click="emit('log', reminder)"
				/>
				<Dropdown :options="actions(reminder)" placement="right">
					<Button label="Reminder options">
						<template #icon><lucide-more-horizontal class="size-4" /></template>
					</Button>
				</Dropdown>
			</div>
		</div>
	</div>
</template>
<script setup>
import { Badge, createResource, Dropdown } from 'frappe-ui'
import { h } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { toast } from 'vue-sonner'
import { renderDialog } from '../../utils/components'
import dayjs from '../../utils/dayjs'
import { getToastErrorMessage } from '../../utils/toast'
import LeadReminderDialog from './LeadReminderDialog.vue'

const props = defineProps({
	leadId: { type: String, required: true },
	memberNames: { type: Object, default: () => ({}) },
})
const emit = defineEmits(['log'])
const route = useRoute()
const router = useRouter()

const reminders = createResource({
	url: 'press.api.partner.get_lead_reminders',
	makeParams: () => ({ lead: props.leadId }),
	auto: true,
	onSuccess: openLinkedReminder,
})

// The reminder mail links here with its reminder in the query
function openLinkedReminder(data) {
	const name = route.query.reminder
	if (!name) return
	router.replace({ query: { ...route.query, reminder: undefined } })
	const reminder = data?.find((row) => row.name === name)
	if (reminder) emit('log', reminder)
	else toast.info('That reminder is already closed')
}

const deleteReminder = createResource({
	url: 'press.api.partner.delete_lead_reminder',
	makeParams: ({ id }) => ({ lead: props.leadId, id }),
	onSuccess: () => {
		toast.success('Reminder removed')
		reminders.reload()
	},
	onError: (error) => toast.error(getToastErrorMessage(error)),
})

function openReminderDialog(reminder) {
	renderDialog(
		h(LeadReminderDialog, {
			modelValue: true,
			leadId: props.leadId,
			reminder,
			onSaved: () => {
				toast.success('Reminder saved')
				reminders.reload()
			},
		}),
	)
}

function actions(reminder) {
	return [
		!reminder.is_due && {
			label: 'Log Follow-up',
			onClick: () => emit('log', reminder),
		},
		{ label: 'Edit', onClick: () => openReminderDialog(reminder) },
		{
			label: 'Remove',
			onClick: () => deleteReminder.submit({ id: reminder.name }),
		},
	].filter(Boolean)
}

function title(reminder) {
	const day = dayjs(reminder.date)
	const label = day.format(day.year() === dayjs().year() ? 'MMM D' : 'll')
	const task = reminder.contact
		? `Follow up with ${reminder.contact}`
		: 'Follow up'
	return `${label}: ${task}`
}

function status(reminder) {
	if (!reminder.is_due) return null
	return dayjs(reminder.date).isSame(dayjs(), 'day')
		? { label: 'Today', theme: 'orange' }
		: { label: 'Overdue', theme: 'red' }
}

function details(reminder) {
	const name = props.memberNames[reminder.user] || reminder.user
	const email = reminder.sent
		? `Emailed to ${name}`
		: `Email reminder to ${name}`
	return [email, reminder.note].filter(Boolean).join(' · ')
}

defineExpose({ reload: () => reminders.reload() })
</script>
