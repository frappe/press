<template>
	<Dialog v-model="show" :options="{ title: 'Talk to our team' }">
		<template #body-content>
			<div class="space-y-4">
				<p class="text-p-base text-ink-gray-7">
					Tell us how to reach you. Someone from Frappe will get back to you,
					usually within one working day.
				</p>
				<div class="grid grid-cols-2 gap-4">
					<FormControl v-model="details.first_name" label="First name" />
					<FormControl v-model="details.last_name" label="Last name" />
				</div>
				<FormControl v-model="details.email" type="email" label="Email" />
				<FormControl
					v-model="details.phone"
					label="Phone number"
					placeholder="+91 98200 12345"
				/>
				<FormControl v-model="details.company" label="Organization name" />
				<div class="grid grid-cols-2 gap-4">
					<FormControl
						v-model="details.designation"
						type="select"
						label="Designation"
						:options="DESIGNATIONS"
					/>
					<FormControl
						v-model="details.number_of_employees"
						type="select"
						label="Number of employees"
						:options="EMPLOYEE_COUNTS"
					/>
				</div>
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
				:disabled="!complete"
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
import { computed, reactive } from 'vue'
import { toast } from 'vue-sonner'
import { getTeam } from '../../data/team'

const props = defineProps({
	plan: { type: String, default: null },
})
const show = defineModel({ type: Boolean, default: false })

// The choices on frappe.io's contact form, which the server checks again.
const DESIGNATIONS = [
	'CEO/Founder/GM',
	'CFO',
	'CTO/CIO',
	'Vice president',
	'Director/Head of Department',
	'IT/System manager',
	'Manager (Sales/Marketing/Customer)',
	'Developer/Analyst',
	'Student/Freelancer/Just looking',
	'Others',
]
const EMPLOYEE_COUNTS = [
	'1-10',
	'11-50',
	'51-200',
	'201-500',
	'501-1000',
	'1000+',
]
const REQUIRED = [
	'first_name',
	'last_name',
	'email',
	'phone',
	'company',
	'designation',
	'number_of_employees',
]

const team = getTeam()
const user = team.doc?.user_info || {}
const details = reactive({
	first_name: user.first_name || '',
	last_name: user.last_name || '',
	email: user.email || '',
	phone: '',
	company: team.doc?.billing_name || '',
	designation: '',
	number_of_employees: '',
	message: '',
	plan: props.plan,
})
const complete = computed(() =>
	REQUIRED.every((key) => String(details[key]).trim()),
)

const send = createResource({
	url: 'press.api.enterprise_contract.contact_sales',
	onSuccess() {
		show.value = false
		toast.success('Thanks. Our team will get in touch with you soon.')
	},
})
</script>
