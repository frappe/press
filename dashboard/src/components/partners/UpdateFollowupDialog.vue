<template>
	<Dialog v-model="show" :options="{ title }">
		<template #body-content>
			<div class="flex flex-col gap-4">
				<div
					v-for="section in sections"
					:key="section.name"
					class="grid gap-4"
					:class="`grid-cols-${section.columns}`"
				>
					<div v-for="field in section.fields" :key="field.name">
						<div
							v-if="field.fieldtype === 'Date'"
							class="text-ink-gray-6 h-1.5 text-xs"
						>
							{{ field.label }}
							<DatePicker
								class="mt-1.5"
								v-if="field.fieldtype === 'Date'"
								v-model="followup_details[field.fieldname]"
								:label="field.label || field.fieldname"
								:name="field.fieldname"
								:required="field.required"
								:format="'DD-MM-YYYY'"
							/>
						</div>
						<FormControl
							v-else
							v-model="followup_details[field.fieldname]"
							:label="field.label || field.fieldname"
							:type="getInputType(field)"
							:name="field.fieldname"
							:options="field.options"
						/>
					</div>
				</div>
				<div>
					<ErrorMessage class="mb-2" :message="updateFollowup.error" />
					<Button
						class="w-full"
						variant="solid"
						:label="id ? 'Update' : 'Add Follow-up'"
						:loading="updateFollowup.loading"
						@click="updateFollowup.submit()"
					/>
				</div>
			</div>
		</template>
	</Dialog>
</template>
<script setup>
import {
	createResource,
	DatePicker,
	Dialog,
	ErrorMessage,
	FormControl,
} from 'frappe-ui'
import { computed, reactive, ref } from 'vue'
import session from '../../data/session'
import { getTeam } from '../../data/team'
import { date } from '../../utils/format'

const props = defineProps({
	id: {
		type: String,
	},
	leadId: {
		type: String,
	},
	// The reminder this follow-up answers; saving closes it
	reminder: {
		type: Object,
	},
})
const emit = defineEmits(['saved'])
const show = defineModel()
const title = props.id ? 'Update Follow-up' : 'Add Follow-up'
const followup_details = reactive({
	followup_date: props.id ? '' : date(new Date(), 'YYYY-MM-DD'),
	followup_by: props.id ? '' : session.user,
	communication_type: '',
	spoke_to: props.reminder?.contact || '',
	designation: '',
	discussion: '',
	reminder: props.reminder?.name,
	reminder_date: '',
})

createResource({
	url: 'press.api.partner.fetch_followup_details',
	auto: Boolean(props.id),
	makeParams: () => {
		return { id: props.id, lead: props.leadId }
	},
	onSuccess: (data) => {
		if (!data?.length) return
		let res = data[0]
		Object.assign(followup_details, {
			followup_date: res.date ? new Date(res.date).toISOString() : '',
			followup_by: res.followup_by || '',
			communication_type: res.communication_type || '',
			spoke_to: res.spoke_to || '',
			designation: res.designation || '',
			discussion: res.discussion || '',
		})
	},
})

const updateFollowup = createResource({
	url: 'press.api.partner.update_followup_details',
	makeParams: () => {
		return {
			id: props.id || '',
			lead: props.leadId,
			followup_details: followup_details,
		}
	},
	onSuccess: () => {
		show.value = false
		emit('saved')
	},
})

const _communicationTypes = [
	'Email',
	'Phone call',
	'Onsite visit',
	'WhatsApp',
	'Telecon',
	'QFC',
	'Demo',
	'DC',
	'Online session',
]
const communicationTypes = computed(() => {
	return _communicationTypes.map((type) => ({
		label: type,
		value: type,
	}))
})

const team = getTeam()
const members = ref([])
team.getTeamMembers.submit().then((data) => {
	members.value = data.map((member) => ({
		label: member.full_name || member.name,
		value: member.name,
	}))
})

const sections = computed(() => {
	return [
		{
			name: 'Followup Details',
			columns: 2,
			fields: [
				{
					fieldtype: 'Date',
					label: 'Follow-up Date',
					fieldname: 'followup_date',
				},
				{
					fieldtype: 'Select',
					label: 'Follow-up By',
					fieldname: 'followup_by',
					options: members.value,
				},
			],
		},
		{
			name: 'Communication Type',
			columns: props.id ? 1 : 2,
			fields: [
				{
					fieldtype: 'Select',
					label: 'Communication Type',
					fieldname: 'communication_type',
					options: communicationTypes.value,
				},
				// Reminders are separate from the log, so an edit has none to set
				...(props.id
					? []
					: [
							{
								fieldtype: 'Date',
								label: 'Next Reminder (optional)',
								fieldname: 'reminder_date',
							},
						]),
			],
		},
		{
			name: 'Client Details',
			columns: 2,
			fields: [
				{
					fieldtype: 'Data',
					label: 'Spoke To',
					fieldname: 'spoke_to',
				},
				{
					fieldtype: 'Data',
					label: 'Designation',
					fieldname: 'designation',
				},
			],
		},
		{
			name: 'Notes',
			columns: 1,
			fields: [
				{
					fieldtype: 'Text',
					label: 'Discussion Notes',
					fieldname: 'discussion',
				},
			],
		},
	]
})

function getInputType(field) {
	return {
		Data: 'text',
		Int: 'number',
		Select: 'select',
		Check: 'checkbox',
		Password: 'password',
		Text: 'textarea',
		Date: 'date',
	}[field.fieldtype || 'Data']
}
</script>
