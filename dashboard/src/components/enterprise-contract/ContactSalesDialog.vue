<template>
	<Dialog v-model="show" :options="{ title: 'Talk to our team' }">
		<template #body-content>
			<div class="space-y-4">
				<p class="text-p-base text-ink-gray-7">
					Tell us how to reach you. Someone from Frappe will get back to you,
					usually within one working day.
				</p>
				<FormControl v-model="details.full_name" label="Name" />
				<FormControl v-model="details.email" type="email" label="Email" />
				<FormControl v-model="details.phone" label="Phone (optional)" />
				<FormControl v-model="details.company" label="Company (optional)" />
				<FormControl
					v-model="details.message"
					type="textarea"
					label="How can we help? (optional)"
					:rows="4"
				/>
				<ErrorMessage :message="send.error" />
			</div>
		</template>
		<template #actions>
			<Button
				class="w-full"
				variant="solid"
				label="Send"
				:disabled="!details.full_name.trim() || !details.email.trim()"
				:loading="send.loading"
				@click="send.submit({ details })"
			/>
		</template>
	</Dialog>
</template>

<script setup>
import {
	Button,
	createResource,
	Dialog,
	ErrorMessage,
	FormControl,
} from 'frappe-ui'
import { reactive } from 'vue'
import { toast } from 'vue-sonner'
import { getTeam } from '../../data/team'

const show = defineModel({ type: Boolean, default: false })

const team = getTeam()
const user = team.doc?.user_info || {}
const details = reactive({
	full_name: `${user.first_name || ''} ${user.last_name || ''}`.trim(),
	email: user.email || '',
	phone: '',
	company: team.doc?.billing_name || '',
	message: '',
})

const send = createResource({
	url: 'press.api.enterprise_contract.contact_sales',
	onSuccess() {
		show.value = false
		toast.success('Thanks. Our team will get in touch with you soon.')
	},
})
</script>
