<template>
	<div class="mx-auto w-full max-w-5xl">
		<ObjectList :options="leadfollowups">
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
import { confirmDialog, renderDialog } from '../../utils/components'
import { date } from '../../utils/format'
import ObjectList from '../ObjectList.vue'
import FollowupNote from './FollowupNote.vue'
import UpdateFollowupDialog from './UpdateFollowupDialog.vue'

const route = useRoute()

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
		h('div', { class: 'truncate text-ink-gray-9' }, title),
		h('div', { class: 'truncate text-sm leading-5 text-ink-gray-5' }, subtitle),
	])
}

function openFollowupDialog(id, listResource) {
	renderDialog(
		h(UpdateFollowupDialog, {
			modelValue: true,
			id,
			leadId: route.params.leadId,
			onSaved: () => {
				toast.success('Followup saved successfully')
				listResource.reload()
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
				component: ({ row }) => h(FollowupNote, { note: row.discussion || '' }),
				width: 'minmax(240px, 1fr)',
				cellClass,
			},
			{
				label: 'Followup By',
				fieldname: 'followup_by',
				width: '140px',
				cellClass,
				class: 'leading-5',
				format: (email) => memberNames.value[email] || email,
			},
		],
		rowActions: ({ row, listResource }) => {
			return [
				{
					label: 'Update',
					onClick: () => openFollowupDialog(row.name, listResource),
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
											listResource.reload()
										})
								},
							},
						})
					},
				},
			]
		},
		primaryAction: ({ listResource }) => {
			return {
				label: 'Add Followup',
				variant: 'solid',
				slots: {
					prefix: 'plus',
				},
				onClick: () => openFollowupDialog('', listResource),
			}
		},
		orderBy: 'date desc',
	}
})

const deleteFollowup = createResource({
	url: 'press.api.partner.delete_followup',
	onSuccess: () => {
		toast.success('Followup deleted successfully')
	},
})
</script>
