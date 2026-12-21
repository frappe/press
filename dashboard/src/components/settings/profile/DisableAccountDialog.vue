<template>
	<Dialog
		v-model="open"
		:options="{ title, icon, size: 'lg' }"
		:disable-outside-click-to-close="scheduled"
		@close="onClose"
	>
		<template #body-content>
			<div v-if="scheduled" class="space-y-3 text-p-base text-ink-gray-7">
				<p role="status">
					We will delete your account on
					<strong class="text-ink-gray-9">{{ deletionDate }}</strong>.
				</p>
				<p>
					Until then, you can log in and restore your account to cancel the
					deletion. We will now log you out.
				</p>
			</div>

			<div v-else class="space-y-4">
				<div :id="consequencesId" class="text-p-base text-ink-gray-7">
					<p>
						{{ deleting ? 'When you confirm:' : 'By confirming this action:' }}
					</p>
					<ul class="mt-2 list-disc space-y-1.5 pl-5 marker:text-ink-gray-4">
						<li v-for="line in consequences" :key="line">{{ line }}</li>
					</ul>
				</div>

				<div
					v-if="canChooseDelete"
					class="rounded-lg border p-3 transition-colors"
					:class="
						deleting
							? 'border-outline-red-2 bg-surface-red-1'
							: 'border-outline-gray-2'
					"
				>
					<Checkbox
						v-model="deleting"
						label="Delete my account instead"
						:aria-describedby="deleteHintId"
					/>
					<p
						:id="deleteHintId"
						class="mt-1 pl-[1.375rem] text-p-sm"
						:class="deleting ? 'text-ink-red-4' : 'text-ink-gray-6'"
					>
						Permanently delete the account, the teams that you own and all their
						data{{ gracePeriodText }}.
					</p>
				</div>

				<div
					v-if="deleting"
					role="alert"
					class="flex gap-2 rounded-lg border border-outline-red-2 bg-surface-red-2 p-3 text-p-base text-ink-red-4"
				>
					<lucide-triangle-alert
						class="mt-0.5 h-4 w-4 shrink-0"
						aria-hidden="true"
					/>
					<div>
						<p class="font-semibold">This cannot be undone.</p>
						<p class="mt-0.5">
							After {{ deletionDate }}, all your data is permanently lost. We
							cannot recover it.
						</p>
					</div>
				</div>

				<div
					v-if="deleting && requirements.error"
					role="alert"
					class="flex items-center justify-between gap-3 rounded-lg border border-outline-red-2 p-3"
				>
					<ErrorMessage :message="requirements.error" />
					<Button
						class="shrink-0"
						label="Try again"
						:loading="requirements.loading"
						@click="requirements.reload()"
					/>
				</div>
				<DisableAccountChecklist
					v-else
					:deleting="deleting"
					:owned-teams="requirements.data?.teams || null"
					:unpaid-invoices="unpaidInvoices"
					:draft-invoice="draftInvoice"
					v-model:ready="checklistReady"
					@navigate="open = false"
				/>

				<FormControl
					v-if="needs2FA"
					label="Enter your 2FA code to confirm"
					v-model="totpCode"
					autocomplete="one-time-code"
					inputmode="numeric"
				/>

				<Checkbox
					v-if="deleting"
					v-model="acknowledged"
					label="I understand that my account and all its data will be permanently deleted."
				/>

				<ErrorMessage :message="error" />
			</div>
		</template>

		<template #actions>
			<div v-if="scheduled" class="flex justify-end">
				<Button variant="solid" label="Log out" @click="logOut" />
			</div>
			<div
				v-else
				class="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end"
			>
				<Button label="Cancel" @click="open = false" />
				<Button
					v-if="deleting"
					variant="solid"
					theme="red"
					label="Delete account"
					loading-text="Deleting account"
					:loading="scheduleDeletion.loading"
					:disabled="!canDelete"
					:aria-describedby="consequencesId"
					@click="scheduleDeletion.submit({ totp_code: totpCode || null })"
				/>
				<Button
					v-else
					variant="solid"
					label="Disable account"
					:loading="disabling"
					:disabled="!canDisable"
					:aria-describedby="consequencesId"
					@click="emit('disable', totpCode)"
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup>
import { Checkbox, createResource, ErrorMessage, FormControl } from 'frappe-ui'
import { computed, ref, useId, watch } from 'vue'
import { session } from '../../../data/session'
import { getTeam } from '../../../data/team'
import dayjs, { dayjsLocal } from '../../../utils/dayjs'
import DisableAccountChecklist from './DisableAccountChecklist.vue'

const props = defineProps({
	unpaidInvoices: { type: Array, default: () => [] },
	draftInvoice: { type: Object, default: null },
	disabling: { type: Boolean, default: false },
	disableError: { type: [String, Object, Error], default: null },
})
const emit = defineEmits(['disable'])
const open = defineModel({ type: Boolean, default: false })

const team = getTeam()
const consequencesId = useId()
const deleteHintId = useId()
const deleting = ref(false)
const acknowledged = ref(false)
const checklistReady = ref(false)
const totpCode = ref('')
const scheduledFor = ref(null)

// Only staff can delete for now, to try it on production before customers
const canChooseDelete = computed(() => Boolean(team.doc?.is_desk_user))

// Disable needs it too, for the archive period of suspended sites
const requirements = createResource({
	url: 'press.api.account.account_deletion_requirements',
	auto: true,
})

const scheduleDeletion = createResource({
	url: 'press.api.account.schedule_account_deletion',
	onSuccess(deleteAfter) {
		scheduledFor.value = deleteAfter
	},
})

const scheduled = computed(() => Boolean(scheduledFor.value))
const needs2FA = computed(() => Boolean(team.doc?.user_info?.is_2fa_enabled))
const has2FACode = computed(() => !needs2FA.value || Boolean(totpCode.value))
const gracePeriodDays = computed(() => requirements.data?.grace_period_days)
const archiveDays = computed(
	() => requirements.data?.archive_after_disable_days,
)

const canDisable = computed(() => has2FACode.value)
const canDelete = computed(
	() =>
		canDisable.value &&
		!requirements.error &&
		checklistReady.value &&
		acknowledged.value &&
		Boolean(gracePeriodDays.value),
)

const deletionDate = computed(() => {
	if (scheduledFor.value) {
		return dayjsLocal(scheduledFor.value).format('D MMMM YYYY')
	}
	if (!gracePeriodDays.value) return 'the deletion date'
	return dayjs().add(gracePeriodDays.value, 'day').format('D MMMM YYYY')
})

const gracePeriodText = computed(() =>
	gracePeriodDays.value ? ` after ${gracePeriodDays.value} days` : '',
)

const title = computed(() => {
	if (scheduled.value) return 'Account scheduled for deletion'
	return deleting.value ? 'Delete Account' : 'Disable Account'
})

const icon = computed(() =>
	deleting.value || scheduled.value
		? { name: 'alert-triangle', appearance: 'danger' }
		: { name: 'pause-circle', appearance: 'warning' },
)

const consequences = computed(() => {
	if (deleting.value) {
		return [
			'Your account is disabled now, and billing stops.',
			`Your active sites are suspended now, and archived on ${deletionDate.value}.`,
			`You can log in and restore the account until ${deletionDate.value}.`,
		]
	}
	const archived = archiveDays.value
		? ` after ${archiveDays.value} days`
		: ' later'
	return [
		'Your account is disabled, and billing stops.',
		`Your active sites are suspended now, and archived${archived}.`,
		'You can log in later to enable your account again.',
	]
})

const error = computed(() =>
	deleting.value ? scheduleDeletion.error : props.disableError,
)

// The confirmation must be given again for each choice
watch(deleting, () => {
	acknowledged.value = false
	scheduleDeletion.reset()
})

// The account is disabled now, so the dashboard cannot load anything more.
// The parent unmounts the dialog when it closes, so this runs on close and not in a watcher.
function onClose() {
	if (scheduled.value) logOut()
}

function logOut() {
	session.logout.submit()
}
</script>
