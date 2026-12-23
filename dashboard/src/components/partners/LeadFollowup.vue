<template>
	<div class="mx-auto w-full max-w-5xl">
		<FollowupReminders
			ref="reminders"
			class="mb-5"
			:lead-id="route.params.leadId"
			:member-names="memberNames"
			@log="(reminder) => openFollowupDialog('', reminder)"
		/>
		<ObjectList :key="listVersion" :options="leadfollowups">
			<template #header-left>
				<h2 class="text-lg font-semibold text-ink-gray-9">Follow-ups</h2>
			</template>
		</ObjectList>
	</div>
</template>
<script setup>
import { createResource } from 'frappe-ui'
import { computed, h, ref } from 'vue'
import { useRoute } from 'vue-router'
import { toast } from 'vue-sonner'
import { getTeam } from '../../data/team'
import { confirmDialog, icon, renderDialog } from '../../utils/components'
import { date } from '../../utils/format'
import ObjectList from '../ObjectList.vue'
import FollowupNote from './FollowupNote.vue'
import FollowupReminders from './FollowupReminders.vue'
import UpdateFollowupDialog from './UpdateFollowupDialog.vue'

const route = useRoute()
const reminders = ref(null)
const listVersion = ref(0)

function reload() {
	listVersion.value++
	reminders.value?.reload()
}

const memberNames = ref({})
getTeam()
	.getTeamMembers.submit()
	.then((members) => {
		memberNames.value = Object.fromEntries(
			members.map((member) => [member.name, member.full_name]),
		)
	})
	.catch(() => {}) // the column falls back to emails

const cellClass = 'self-start py-3'

function twoLineCell(title, subtitle) {
	return h('div', { class: 'min-w-0 text-base leading-5' }, [
		h('div', { class: 'truncate text-ink-gray-9' }, title || '–'),
		h('div', { class: 'truncate text-sm leading-5 text-ink-gray-5' }, subtitle),
	])
}

function openFollowupDialog(id, reminder) {
	renderDialog(
		h(UpdateFollowupDialog, {
			modelValue: true,
			id,
			leadId: route.params.leadId,
			reminder,
			onSaved: () => {
				toast.success(
					reminder ? 'Follow-up saved and reminder closed' : 'Follow-up saved',
				)
				reload()
			},
		}),
	)
}

const leadfollowups = computed(() => {
	return {
		doctype: 'Lead Followup',
		filters: {
			parent: route.params.leadId,
			parenttype: 'Partner Lead',
		},
		fields: ['communication_type', 'designation'],
		rowHeight: 'auto',
		rowActionsClass: cellClass,
		columns: [
			{
				label: 'Date',
				fieldname: 'date',
				width: '110px',
				cellClass,
				type: 'Component',
				component: ({ row }) =>
					twoLineCell(date(row.date, 'll'), row.communication_type),
			},
			{
				label: 'Spoke To',
				fieldname: 'spoke_to',
				width: '140px',
				cellClass,
				type: 'Component',
				component: ({ row }) => twoLineCell(row.spoke_to, row.designation),
			},
			{
				label: 'Notes',
				fieldname: 'discussion',
				type: 'Component',
				component: ({ row }) =>
					h(FollowupNote, { note: row.discussion || '–' }),
				width: 'minmax(240px, 1fr)',
				cellClass,
			},
			{
				label: 'Follow-up By',
				fieldname: 'followup_by',
				width: '140px',
				cellClass,
				class: 'leading-5',
				format: (email) => memberNames.value[email] || email,
			},
		],
		rowActions: ({ row }) => {
			return [
				{
					label: 'Update',
					onClick: () => openFollowupDialog(row.name),
				},
				{
					label: 'Remove',
					onClick: () => {
						confirmDialog({
							title: 'Delete Followup',
							message:
								'Are you sure you want to delete this followup from ' +
								row.followup_by +
								'?',
							primaryAction: {
								label: 'Delete',
								variant: 'solid',
								theme: 'red',
								onClick: ({ hide }) => {
									return deleteFollowup
										.submit({
											id: row.name,
											lead: route.params.leadId,
										})
										.then(() => {
											hide()
											reload()
										})
								},
							},
						})
					},
				},
			]
		},
		primaryAction: () => {
			return {
				label: 'Add Follow-up',
				variant: 'solid',
				slots: {
					prefix: icon('plus'),
				},
				onClick: () => openFollowupDialog(''),
			}
		},
		orderBy: 'date desc, idx desc',
	}
})

const deleteFollowup = createResource({
	url: 'press.api.partner.delete_followup',
	onSuccess: () => {
		toast.success('Followup deleted successfully')
	},
})
</script>
