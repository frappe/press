<template>
	<div class="flex flex-col gap-3 rounded-lg border border-outline-gray-2 p-4">
		<div class="flex items-center gap-2 text-base font-medium text-ink-gray-8">
			<LucideLifeBuoy class="size-4" />
			Support ticket draft
		</div>

		<div v-if="filed" class="flex items-center justify-between gap-3">
			<p class="text-p-base text-ink-gray-7">
				Filed with Frappe Cloud support. Replies come by email.
			</p>
			<Button :link="filed">
				<template #suffix><LucideExternalLink class="size-3.5" /></template>
				View ticket
			</Button>
		</div>

		<template v-else>
			<p class="text-p-sm text-ink-gray-6">
				Troubleshoot wrote this from the conversation. Change anything, then
				file it yourself.
			</p>
			<FormControl v-model="subject" label="Subject" :maxlength="140" />
			<FormControl
				v-model="description"
				type="textarea"
				label="Description"
				:rows="8"
			/>
			<p v-if="form.error" class="text-p-sm text-ink-red-4">
				{{ form.error }}
			</p>
			<template v-for="field in fields" :key="field.fieldname">
				<FormControl
					v-if="field.type === 'Check'"
					type="checkbox"
					:label="field.label"
					:modelValue="Boolean(values[field.fieldname])"
					@update:modelValue="values[field.fieldname] = $event ? 1 : 0"
				/>
				<FormControl
					v-else-if="field.choices"
					v-model="values[field.fieldname]"
					type="select"
					:label="labelOf(field)"
					:options="[{ label: '', value: '' }, ...field.choices]"
					:description="field.user_only ? 'Only you can answer this.' : ''"
				/>
				<FormControl
					v-else
					v-model="values[field.fieldname]"
					:label="labelOf(field)"
				/>
			</template>
			<p v-if="missing.length" class="text-p-sm text-ink-gray-6">
				Fill in {{ missing.join(', ') }} to file it.
			</p>
			<div>
				<Button
					variant="solid"
					:loading="filing"
					:disabled="missing.length > 0"
					@click="file"
				>
					<template #prefix><LucideTicket class="size-4" /></template>
					Create a support ticket
				</Button>
			</div>
		</template>
	</div>
</template>

<script setup lang="ts">
import { Button, call, FormControl } from 'frappe-ui'
import { computed, reactive, ref, watch } from 'vue'
import { toast } from 'vue-sonner'
import type { Ticket } from './conversation'
import {
	type FormField,
	holds,
	loadTicketForm,
	type TicketForm,
} from './ticketForm'

const props = defineProps<{ conversation: string; ticket: Ticket }>()

const subject = ref(props.ticket.subject)
const description = ref(props.ticket.description)
const values = reactive<Record<string, unknown>>({ ...props.ticket.fields })
const filed = ref(props.ticket.filed)
const filing = ref(false)
const form = reactive<{ fields: FormField[]; error: string }>({
	fields: [],
	error: '',
})

loadTicketForm()
	.then((loaded: TicketForm) => {
		form.fields = loaded.fields
		for (const field of loaded.fields) {
			if (values[field.fieldname] === undefined && field.default) {
				values[field.fieldname] = field.default
			}
		}
	})
	.catch((error) => {
		form.error = error?.messages?.join('\n') || error?.message
	})

// The fields Helpdesk shows for the values chosen so far, with their choices and whether they're required
const fields = computed(() =>
	form.fields
		.filter((field) => holds(field.shown_if, values))
		.map((field) => ({
			...field,
			choices: choicesOf(field),
			required:
				field.required ||
				Boolean(field.required_if && holds(field.required_if, values)),
		})),
)
const missing = computed(() =>
	fields.value
		.filter((field) => field.required && !values[field.fieldname])
		.map((field) => field.label),
)

function choicesOf(field: FormField) {
	const options = field.options_by_parent
		? field.options_by_parent[String(values[field.depends_on!] ?? '')] || []
		: field.options
	return options?.map((option) =>
		typeof option === 'string' ? { label: option, value: option } : option,
	)
}

// A child keeps its value only while the parent's options still offer it
watch(fields, (current) => {
	for (const field of current) {
		const value = values[field.fieldname]
		if (
			field.options_by_parent &&
			value &&
			!field.choices?.some((choice) => choice.value === value)
		) {
			values[field.fieldname] = ''
		}
	}
})

function labelOf(field: FormField) {
	return field.required ? `${field.label} *` : field.label
}

async function file() {
	filing.value = true
	try {
		const filledIn = Object.fromEntries(
			Object.entries(values).filter(
				([, value]) => value !== '' && value != null,
			),
		)
		const { ticket } = await call('press.api.troubleshoot.create_ticket', {
			conversation: props.conversation,
			draft: props.ticket.draft,
			subject: subject.value,
			description: description.value,
			fields: filledIn,
		})
		filed.value = ticket
		toast.success('Support ticket filed')
	} catch (error: any) {
		toast.error(error?.messages?.join('\n') || error?.message)
	} finally {
		filing.value = false
	}
}
</script>
