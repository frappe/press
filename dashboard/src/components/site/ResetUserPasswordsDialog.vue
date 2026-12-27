<template>
	<Dialog
		v-model="showDialog"
		:options="{ title: 'Reset All User Passwords', size: 'xl' }"
	>
		<template #body-content>
			<div v-if="step === 'confirm'" class="space-y-4">
				<div class="text-p-base text-ink-gray-8">
					Nobody will be able to log in to your site with their current
					password. That includes Administrator, and customers or anyone else
					with an account on your website.
					<ul class="mt-2 list-disc space-y-1 pl-5">
						<li v-if="mayKeepSessions">
							<b>Anyone who is already logged in may stay logged in</b>
							until they log out or their session expires.
						</li>
						<li v-else>
							Everyone will be logged out within a few minutes and will lose any
							unsaved work.
						</li>
						<li>
							To get back in, they need to click <b>Forgot password?</b> on the
							login page and choose a new password. We won't email them about
							this, so please tell them.
						</li>
						<li>
							The link to choose a new password comes by email, so check that
							your site can send email first. If it can't, click
							<b>Login As Administrator</b>
							here in the dashboard and set their passwords from the user list.
						</li>
						<li>Password reset emails they already have will stop working.</li>
						<li>
							Apps and scripts that log in with a username and password will
							stop working until you give them a new password.
						</li>
						<li>
							API secrets and two-factor login won't change. You can reset those
							with <b>Change encryption key</b>.
						</li>
						<li>
							If you restore an older backup, the old passwords come back, so
							you'll need to do this again.
						</li>
					</ul>
				</div>
				<FormControl
					v-model="confirmSiteName"
					label="Please type the site name to confirm."
					autocomplete="off"
					@keydown.enter="requestCode"
				/>
				<ErrorMessage :message="nameError || codeRequest.error" />
			</div>

			<div v-else class="space-y-4">
				<p class="text-p-base text-ink-gray-8">
					<template v-if="byEmail">
						We sent a 6-digit code to <b>{{ codeSource.email }}</b>. It works
						for 10 minutes.
					</template>
					<template v-else>
						Open your authenticator app and enter the code for your Frappe Cloud
						account.
					</template>
					Passwords are reset as soon as you confirm.
				</p>
				<FormControl
					v-model="code"
					label="Verification code"
					placeholder="123456"
					autocomplete="one-time-code"
					inputmode="numeric"
					autofocus
					@keydown.enter="resetPasswords"
				/>
				<ErrorMessage :message="reset.error || codeRequest.error" />
			</div>
		</template>

		<template #actions>
			<Button
				v-if="step === 'confirm'"
				class="w-full"
				variant="solid"
				label="Continue"
				:loading="codeRequest.loading"
				@click="requestCode"
			/>
			<div v-else class="flex items-center justify-between gap-2">
				<Button
					v-if="byEmail"
					variant="ghost"
					label="Send a new code"
					:loading="codeRequest.loading"
					@click="sendCode"
				/>
				<Button
					class="ml-auto"
					variant="solid"
					theme="red"
					label="Reset passwords"
					:disabled="!code.trim()"
					:loading="reset.loading"
					@click="resetPasswords"
				/>
			</div>
		</template>
	</Dialog>
</template>

<script setup lang="ts">
import {
	createResource,
	ErrorMessage,
	getCachedDocumentResource,
} from 'frappe-ui'
import { computed, ref } from 'vue'
import { toast } from 'vue-sonner'

type CodeSource = { method: 'app' | 'email'; email?: string; sent?: boolean }

const props = defineProps<{ site: string }>()

const showDialog = defineModel<boolean>({ default: true })
const step = ref<'confirm' | 'code'>('confirm')
const confirmSiteName = ref('')
const nameError = ref('')
const code = ref('')
const codeSource = ref<CodeSource>({ method: 'app' })

const byEmail = computed(() => codeSource.value.method === 'email')

// Before version 15, an agent without `clear_sessions` leaves them logged in. Remove this once all agents have it.
const mayKeepSessions = ['Version 12', 'Version 13', 'Version 14'].includes(
	getCachedDocumentResource('Site', props.site)?.doc?.version,
)

const siteMethod = (method: string, args: () => object = () => ({})) => ({
	url: 'press.api.client.run_doc_method',
	makeParams: () => ({ dt: 'Site', dn: props.site, method, args: args() }),
})

const codeRequest = createResource({
	...siteMethod('request_password_reset_code'),
	onSuccess(response: { message: CodeSource }) {
		codeSource.value = response.message
		if (step.value === 'code') {
			if (response.message.sent) toast.success('We sent you a new code.')
			else toast.info('We just sent a code. Wait 30 seconds to get a new one.')
		}
		step.value = 'code'
	},
})

const reset = createResource({
	...siteMethod('reset_user_passwords', () => ({
		verification_code: code.value,
	})),
	onSuccess() {
		showDialog.value = false
		toast.success(
			'Passwords reset. Let your users know they need to choose a new one.',
		)
	},
})

// The dialog shows the error of each request
const ignoreError = () => {}

function sendCode() {
	codeRequest.submit().catch(ignoreError)
}

function requestCode() {
	const matches = confirmSiteName.value.trim() === props.site
	nameError.value = matches ? '' : 'Site name does not match.'
	if (matches && !codeRequest.loading) sendCode()
}

function resetPasswords() {
	if (code.value.trim() && !reset.loading) reset.submit().catch(ignoreError)
}
</script>
