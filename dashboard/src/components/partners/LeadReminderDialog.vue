<template>
	<Dialog v-model="show" :options="{ title }">
		<template #body-content>
			<div class="flex flex-col gap-4">
				<div class="grid grid-cols-2 gap-4">
					<div class="text-xs text-ink-gray-5">
						Remind On
						<DatePicker
							v-model="details.date"
							class="mt-1.5 w-full"
							format="DD-MM-YYYY"
						/>
					</div>
					<FormControl
						v-model="details.user"
						type="select"
						label="Send Email To"
						:options="members"
					/>
				</div>
				<FormControl
					v-model="details.contact"
					label="Who To Contact"
					autocomplete="off"
				/>
				<FormControl
					v-model="details.note"
					type="textarea"
					label="Note (optional)"
				/>
				<ErrorMessage :message="saveReminder.error" />
				<Button
					class="w-full"
					variant="solid"
					:label="title"
					:loading="saveReminder.loading"
					@click="saveReminder.submit()"
				/>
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
import { reactive, ref } from 'vue'
import session from '../../data/session'
import { getTeam } from '../../data/team'

const props = defineProps({
	leadId: { type: String, required: true },
	reminder: { type: Object },
})
const emit = defineEmits(['saved'])
const show = defineModel()
const title = props.reminder ? 'Update Reminder' : 'Add Reminder'

const details = reactive({
	date: props.reminder?.date || '',
	user: props.reminder?.user || session.user,
	contact: props.reminder?.contact || '',
	note: props.reminder?.note || '',
})

const members = ref([])
getTeam()
	.getTeamMembers.submit()
	.then((data) => {
		members.value = data.map((member) => ({
			label: member.full_name || member.name,
			value: member.name,
		}))
	})

const saveReminder = createResource({
	url: 'press.api.partner.save_lead_reminder',
	makeParams: () => ({
		lead: props.leadId,
		id: props.reminder?.name,
		details,
	}),
	onSuccess: () => {
		show.value = false
		emit('saved')
	},
})
</script>
