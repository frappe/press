<template>
	<Dialog v-model="showDialog" :options="{ title, size: 'xl' }">
		<template #body-content>
			<div v-if="step === 'change'" class="space-y-5">
				<p class="text-p-base text-ink-gray-7">
					Your site locks the passwords saved in it, such as your email
					password, with a secret key. This gives your site a new key and locks
					everything again with it.
					<b class="font-medium text-ink-gray-8">
						You won't lose any saved passwords, and everyone keeps their login
						password.
					</b>
				</p>

				<div>
					<h4 class="text-base font-medium text-ink-gray-8">What to expect</h4>
					<ul
						class="mt-2 list-disc space-y-1.5 pl-5 text-p-base text-ink-gray-7"
					>
						<li>
							Your site is in maintenance mode for a few minutes, so pick a
							quiet time.
						</li>
						<li>
							We first let your site finish what it's working on, such as
							sending emails, preparing reports or importing data. If that takes
							more than five minutes, we stop, your key stays the same, and you
							can try again later.
							<template v-if="resetLoginSecrets">
								API secrets and two-factor login are reset either way.
							</template>
						</li>
						<li>
							Connected apps may fail for up to a minute after the change. They
							start working again on their own.
						</li>
						<li>
							Links in emails you already sent, such as unsubscribe and approval
							links, stop working.
						</li>
						<li>
							Older backups need the old key. When you restore one, include its
							site config file, then change the key again.
						</li>
					</ul>
				</div>

				<div class="rounded-md bg-surface-gray-2 p-4">
					<h4 class="text-base font-medium text-ink-gray-8">
						Worried that someone got into your site?
					</h4>
					<p class="mt-1 text-p-base text-ink-gray-7">
						We're sorry you have to deal with this. A new key can't protect
						passwords that were already copied, so
						<b class="font-medium text-ink-gray-8"
							>please change those passwords too</b
						>. Next, we'll show you which ones.
					</p>
					<label class="mt-3 flex cursor-pointer items-start gap-2.5">
						<FormControl
							class="mt-0.5"
							type="checkbox"
							v-model="resetLoginSecrets"
							:disabled="isChanging"
						/>
						<span>
							<span class="block text-base font-medium text-ink-gray-8">
								Also reset API secrets and two-factor login
							</span>
							<span class="mt-1 block text-p-sm text-ink-gray-6">
								Tick this if someone may have copied them. The old ones stop
								working.
							</span>
							<span class="mt-2 block text-p-sm text-ink-gray-6">
								<b class="font-medium text-ink-gray-8">API secrets</b>
								are the passwords other apps use to connect to your site. Those
								apps stop until you give them a new one.
							</span>
							<span class="mt-2 block text-p-sm text-ink-gray-6">
								<b class="font-medium text-ink-gray-8">Two-factor login</b>
								is the code people enter from an authenticator app. They get an
								email to set it up again when they next log in, so check first
								that your site can send email.
							</span>
						</span>
					</label>
				</div>

				<FormControl
					v-model="confirmSiteName"
					:label="`To confirm, type your site name: ${props.site}`"
					autocomplete="off"
					:disabled="isChanging"
				/>
				<ErrorMessage :message="changeKey.error" />
				<p class="text-p-sm text-ink-gray-5">
					For developers: this is the Frappe Framework encryption key,
					<code>encryption_key</code>
					in your site config.
				</p>
			</div>

			<div v-else class="space-y-5">
				<AlertBanner
					v-if="jobId"
					title="Your key is being changed. This takes a few minutes, and you can close this window."
				>
					<Button class="ml-3 shrink-0" variant="outline" @click="openJob">
						View progress
					</Button>
				</AlertBanner>
				<div class="space-y-2 text-p-base text-ink-gray-7">
					<p v-if="jobId && resetLoginSecrets">
						<b class="font-medium text-ink-gray-8">
							You reset API secrets and two-factor login.
						</b>
						Give your connected apps a new API secret. Let your team know that
						they'll get an email to set up two-factor again when they next log
						in.
					</p>
					<p v-else-if="jobId">
						<b class="font-medium text-ink-gray-8">Just being careful?</b>
						Once the key is changed, there's nothing else to do.
					</p>
					<p>
						<b class="font-medium text-ink-gray-8">
							Worried that someone got into your site?
						</b>
						Change the ones below, starting with email and payments. For each
						one, create a new password or secret with that service, save it on
						your site, then turn off the old one. Ask everyone to change their
						login password too. You don't have to do it all at once. Download
						the checklist to tick them off as you go.
						<template v-if="checklistSaved">
							You can also get it later from this same window, for 30 days.
						</template>
					</p>
				</div>
				<SavedSecretsList
					:site="props.site"
					:resource="savedSecrets"
					:jobId="jobId"
					:checklistSaved="checklistSaved"
					:wasReset="Boolean(jobId) && resetLoginSecrets"
				/>
			</div>
		</template>

		<template #actions>
			<div class="flex items-center justify-between gap-2">
				<template v-if="step === 'change'">
					<Button variant="ghost" @click="step = 'list'">
						See what's saved on your site
					</Button>
					<Button
						variant="solid"
						theme="red"
						:disabled="confirmSiteName.trim() !== props.site"
						:loading="isChanging"
						:loadingText="waitingForList ? 'Saving your list first' : ''"
						@click="submit"
					>
						Change key
					</Button>
				</template>
				<template v-else>
					<Button v-if="!jobId" variant="ghost" @click="step = 'change'">
						Back
					</Button>
					<Button class="ml-auto" @click="showDialog = false">Close</Button>
				</template>
			</div>
		</template>
	</Dialog>
</template>

<script setup lang="ts">
import { createResource, ErrorMessage } from 'frappe-ui'
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import AlertBanner from '../AlertBanner.vue'
import SavedSecretsList from './SavedSecretsList.vue'
import { useSavedSecrets } from './savedSecrets'

const props = defineProps<{ site: string }>()

const router = useRouter()
const showDialog = defineModel<boolean>({ default: true })

const step = ref<'change' | 'list'>('change')
const resetLoginSecrets = ref(false)
const confirmSiteName = ref('')
const jobId = ref('')
const checklistSaved = ref(false)

const title = computed(() => {
	if (step.value === 'change') return 'Change Encryption Key'
	return jobId.value ? 'What to Do Next' : 'Saved Passwords and Secrets'
})

// Read before the change, because a reset removes some of the names
const savedSecrets = useSavedSecrets(props.site)
const waitingForList = ref(false)

const changeKey = createResource({
	url: 'press.api.client.run_doc_method',
	makeParams: () => ({
		dt: 'Site',
		dn: props.site,
		method: 'rotate_encryption_key',
		args: { reset_login_secrets: resetLoginSecrets.value },
	}),
	onSuccess(response: { message: { job: string; checklist_saved: boolean } }) {
		jobId.value = response.message.job
		checklistSaved.value = response.message.checklist_saved
		step.value = 'list'
	},
})

// What was confirmed must not change while it's being sent
const isChanging = computed(() => changeKey.loading || waitingForList.value)

async function submit() {
	// A reset needs the list, so read it again if something failed before
	if (resetLoginSecrets.value && (savedSecrets.error || changeKey.error)) {
		savedSecrets.reload()
	}
	// Press keeps this list with the key change, so let it finish first
	waitingForList.value = true
	await savedSecrets.loaded
	waitingForList.value = false
	// Closing the window during the wait cancels the change
	if (showDialog.value) changeKey.submit()
}

function openJob() {
	showDialog.value = false
	router.push({
		name: 'Site Job',
		params: { name: props.site, id: jobId.value },
	})
}
</script>
