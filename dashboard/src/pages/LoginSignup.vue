<template>
	<div class="flex h-screen overflow-hidden">
		<div class="w-full overflow-auto">
			<LoginBox
				:title="title"
				:subtitle="subtitle"
				:class="{ 'pointer-events-none': $resources.signup.loading }"
			>
				<template v-slot:default>
					<div v-if="!(resetPasswordEmailSent || otpRequested)">
						<div
							class="mb-4 flex flex-col"
							v-if="!hasForgotPassword && !isOauthLogin && !is2FA"
						>
							<div class="flex flex-col gap-2">
								<Button
									v-if="isLogin && !usePassword"
									:route="{
										name: 'Login',
										query: { ...$route.query, use_password: 1 },
									}"
									icon-left="key"
								>
									Continue with password
								</Button>
								<Button
									v-else-if="isLogin && usePassword"
									:route="{
										name: 'Login',
										query: { ...$route.query, use_password: undefined },
									}"
									icon-left="mail"
								>
									Continue with verification code
								</Button>
								<Button
									:loading="$resources.googleLogin.loading"
									@click="continueWithGoogle"
								>
									<div class="flex items-center">
										<GoogleIcon class="w-4" />
										<span class="ml-2">Continue with Google</span>
									</div>
								</Button>
							</div>
						</div>
						<form class="flex flex-col" @submit.prevent="submitForm">
							<!-- 2FA Section -->
							<template v-if="is2FA && !is2FARecovery">
								<FormControl
									label="2FA Code from your Authenticator App"
									placeholder="123456"
									v-model="twoFactorCode"
									variant="outline"
									required
								/>
								<ErrorMessage
									class="mt-2"
									:message="$resources.verify2FA.error"
								/>
								<Button
									class="mt-4"
									label="Verify"
									variant="solid"
									:loading="
										$resources.verify2FA.loading ||
										$resources.recover2FA.loading ||
										$resources.resetPassword.loading ||
										$session.login.loading
									"
									@click="
										$resources.verify2FA.submit({
											user: email,
											totp_code: twoFactorCode,
										})
									"
								/>
								<Button
									class="mt-2"
									variant="ghost"
									label="Reset 2FA"
									@click="on2FARecovery = true"
								/>
							</template>

							<!-- 2FA Recovery Section -->
							<template v-else-if="is2FARecovery">
								<FormControl
									label="Recovery Code"
									placeholder="C6BD7F3DC3C5777D"
									v-model="twoFactorRecoveryCode"
									variant="outline"
									required
								/>
								<ErrorMessage
									class="mt-2"
									:message="$resources.recover2FA.error"
								/>
								<Button
									class="mt-4"
									label="Reset"
									variant="solid"
									:loading="
										$resources.verify2FA.loading ||
										$resources.recover2FA.loading ||
										$resources.resetPassword.loading ||
										$session.login.loading
									"
									@click="
										$resources.recover2FA.submit({
											user: email,
											recovery_code: twoFactorRecoveryCode,
										})
									"
								/>
								<Button
									class="mt-2"
									variant="ghost"
									label="Back to 2FA Verification"
									@click="on2FARecovery = false"
								/>
							</template>

							<!-- Forgot Password Section -->
							<template v-else-if="hasForgotPassword">
								<FormControl
									label="Email"
									type="email"
									placeholder="johndoe@mail.com"
									autocomplete="email"
									v-model="email"
									variant="outline"
									required
								/>
								<router-link
									class="mt-2 text-sm"
									v-if="hasForgotPassword"
									:to="{
										name: 'Login',
										query: { ...$route.query, forgot: undefined },
									}"
								>
									I remember my password
								</router-link>
								<Button
									type="submit"
									class="mt-4"
									:loading="$resources.resetPassword.loading"
									variant="solid"
								>
									Reset Password
								</Button>
							</template>

							<!-- Login Section -->
							<template v-else-if="isLogin">
								<FormControl
									label="Email"
									placeholder="johndoe@mail.com"
									autocomplete="email"
									v-model="email"
									:disabled="otpSent && !usePassword"
									variant="outline"
									required
								/>
								<p
									v-if="emailHasCapitalLetters"
									class="mt-2 text-sm text-yellow-700"
								>
									The email you entered has capital letters
								</p>
								<!-- OAuth Authentication -->
								<template v-if="isOauthLogin && !usePassword">
									<Button class="mt-4" variant="solid" type="submit">
										Log in with {{ oauthProviderName }}
									</Button>
								</template>

								<!-- Password Authentication -->
								<template v-if="!isOauthLogin && usePassword">
									<FormControl
										class="mt-4"
										label="Password"
										type="password"
										placeholder="•••••"
										v-model="password"
										variant="outline"
										name="password"
										autocomplete="current-password"
										required
									/>
									<div class="mt-2 flex flex-col gap-2">
										<router-link
											class="text-sm"
											:to="{
												name: 'Login',
												query: { ...$route.query, forgot: 1 },
											}"
										>
											Forgot Password?
										</router-link>
									</div>
									<Button
										class="mt-4"
										variant="solid"
										:loading="$session.login.loading"
										type="submit"
									>
										Log In
									</Button>
								</template>

								<!-- OTP Authentication -->
								<template v-else-if="!isOauthLogin && !usePassword">
									<!-- OTP Verification Input (when OTP is sent) -->
									<template v-if="otpSent">
										<FormControl
											class="mt-4"
											label="Verification code"
											placeholder="123456"
											variant="outline"
											ref="otpInput"
											v-model="otp"
											required
										/>
										<div class="mt-4 space-y-2">
											<Button
												class="w-full"
												:loading="$resources.verifyOTPAndLogin.loading"
												variant="solid"
												@click="verifyOTPAndLogin"
											>
												Submit verification code
											</Button>
											<Button
												class="w-full"
												:loading="$resources.sendOTP.loading"
												variant="outline"
												:disabled="otpResendCountdown > 0"
												@click="$resources.sendOTP.submit()"
											>
												Resend verification code
												{{ otpResendCountdown > 0
														? `in ${otpResendCountdown} seconds`
														: '' }}
											</Button>
										</div>
									</template>

									<!-- Initial OTP Request Button -->
									<template v-else>
										<Button
											class="mt-4"
											:loading="$resources.sendOTP.loading"
											variant="solid"
											@click="$resources.sendOTP.submit()"
										>
											Send verification code
										</Button>
									</template>
								</template>

								<!-- Error Messages -->
								<ErrorMessage
									class="mt-2"
									:message="
										$session.login.error ||
										$resources.is2FAEnabled.error ||
										$resources.sendOTP.error ||
										$resources.verifyOTPAndLogin.error
									"
								/>
							</template>

							<!-- Signup Section -->
							<template v-else>
								<FormControl
									label="Email"
									type="email"
									placeholder="johndoe@mail.com"
									autocomplete="email"
									variant="outline"
									v-model="email"
									required
								/>
								<div class="mt-4 flex items-center text-p-base">
									<input
										id="agreed-to-terms"
										type="checkbox"
										class="h-3.5 w-3.5 rounded-sm border-outline-gray-4 bg-surface-white text-ink-gray-9 transition hover:border-outline-gray-5 hover:shadow-sm focus:border-outline-gray-8 focus:ring-0 focus:ring-offset-0 focus-visible:ring-2 focus-visible:ring-outline-gray-3 active:border-outline-gray-6 active:bg-surface-gray-2"
										v-model="agreedToTerms"
										required
									/>
									<label for="agreed-to-terms" class="ml-2 text-ink-gray-6">
										I agree to the
										<a
											class="text-ink-gray-9 underline hover:text-ink-gray-7"
											href="https://frappecloud.com/policies"
											target="_blank"
											rel="noopener noreferrer"
										>
											Terms & Policies
										</a>
									</label>
								</div>
								<Button
									class="mt-4"
									:loading="$resources.signup.loading"
									variant="solid"
									type="submit"
								>
									Sign up with email
								</Button>
							</template>

							<ErrorMessage class="mt-2" :message="error" />
						</form>
						<div
							class="mt-4 flex flex-col"
							v-if="!hasForgotPassword && !isOauthLogin && !is2FA"
						>
							<div v-if="!(otpRequested || resetPasswordEmailSent)">
								<span class="text-p-base text-ink-gray-6">
									{{ $route.name == 'Login'
											? 'New member? '
											: 'Already have an account? ' }}
								</span>
								<router-link
									class="text-p-base text-ink-gray-9 underline hover:text-ink-gray-7"
									:to="{
										name: $route.name == 'Login' ? 'Signup' : 'Login',
										query: { ...$route.query, forgot: undefined },
									}"
								>
									{{ $route.name == 'Login' ? 'Create a new account.' : 'Log in.' }}
								</router-link>
							</div>
						</div>
					</div>
					<div v-else-if="otpRequested">
						<form class="flex flex-col">
							<FormControl
								label="Email"
								type="email"
								placeholder="johndoe@mail.com"
								autocomplete="email"
								v-model="email"
								variant="outline"
								required
							/>
							<FormControl
								label="Verification code"
								type="text"
								class="mt-4"
								placeholder="123456"
								maxlength="6"
								v-model="otp"
								required
								variant="outline"
							/>
							<ErrorMessage
								class="mt-2"
								:message="$resources.verifyOTP.error"
							/>
							<Button
								type="submit"
								class="mt-4"
								variant="solid"
								:loading="$resources.verifyOTP.loading"
								@click="$resources.verifyOTP.submit()"
							>
								Verify
							</Button>
							<Button
								class="mt-2"
								variant="outline"
								:loading="$resources.resendOTP.loading"
								@click="$resources.resendOTP.submit()"
								:disabled="otpResendCountdown > 0"
							>
								Resend verification code
								{{ otpResendCountdown > 0
										? `in ${otpResendCountdown} seconds`
										: '' }}
							</Button>
						</form>
						<div class="mt-4 space-y-2">
							<div v-if="$route.name === 'Signup'">
								<span class="text-base font-normal text-ink-gray-6">
									{{ 'By signing up, you agree to our ' }}
								</span>
								<a
									class="text-base font-normal text-ink-gray-9 underline hover:text-ink-gray-7"
									href="https://frappecloud.com/policies"
								>
									Terms & Policies
								</a>
							</div>
							<div>
								<span class="text-base font-normal text-ink-gray-6">
									{{ $route.name == 'Login'
											? 'New member? '
											: 'Already have an account? ' }}
								</span>
								<router-link
									class="text-base font-normal text-ink-gray-9 underline hover:text-ink-gray-7"
									:to="{
										name: $route.name == 'Login' ? 'Signup' : 'Login',
										query: { ...$route.query, forgot: undefined },
									}"
								>
									{{ $route.name == 'Login' ? 'Create a new account.' : 'Log in.' }}
								</router-link>
							</div>
						</div>
					</div>
					<div
						class="text-p-base text-ink-gray-7"
						v-else-if="resetPasswordEmailSent"
					>
						<p>
							You will receive an email with instructions to reset your password
							if an account with the provided email (<span class="font-medium"
								>{{ email }}</span
							>) exists.
						</p>
					</div>
				</template>
			</LoginBox>
		</div>

		<Dialog
			v-model="showReactivateAccountDialog"
			:options="{
				title: deletionDate ? 'Restore Account' : 'Reactivate Account',
				icon: deletionDate
					? { name: 'alert-triangle', appearance: 'danger' }
					: undefined,
				size: 'sm',
			}"
			@close="cancelReactivation"
		>
			<template v-slot:body-content>
				<div v-if="deletionDate" class="space-y-2 text-p-base text-ink-gray-7">
					<p>
						This account will be deleted on
						<strong class="text-ink-gray-9">{{ deletionDate }}</strong>. After
						that date, the account and all its data are permanently lost.
					</p>
					<p>Restore the account to cancel the deletion and resume billing.</p>
				</div>
				<p v-else class="text-p-base text-ink-gray-7">
					This account is disabled. Reactivating restores your account and
					resumes billing.
				</p>
				<ErrorMessage
					class="mt-2"
					:message="$resources.reactivateAccount.error"
				/>
			</template>

			<template v-slot:actions>
				<div class="flex justify-end gap-2">
					<Button @click="cancelReactivation">Cancel</Button>
					<Button
						variant="solid"
						:loading="$resources.reactivateAccount.loading"
						@click="$resources.reactivateAccount.submit()"
					>
						{{ deletionDate ? 'Restore account' : 'Reactivate' }}
					</Button>
				</div>
			</template>
		</Dialog>
	</div>
</template>

<script>
import { call } from 'frappe-ui'
import { h } from 'vue'
import { toast } from 'vue-sonner'
import GoogleIcon from '@/components/icons/GoogleIcon.vue'
import GoogleIconSolid from '@/components/icons/GoogleIconSolid.vue'
import { getAnonymousId } from '@/telemetry/pulse.js'
import LoginBox from '../components/auth/LoginBox.vue'
import CustomToast from '../components/CustomToast.vue'
import { dayjsLocal } from '../utils/dayjs'
import { getToastErrorMessage } from '../utils/toast'

export default {
	name: 'Signup',
	components: {
		LoginBox,
		GoogleIcon,
		CustomToast,
	},
	data() {
		return {
			email: '',
			account_request: '',
			otpRequested: false,
			otp: '',
			otpSent: false,
			twoFactorCode: '',
			twoFactorRecoveryCode: '',
			password: null,
			otpResendCountdown: 0,
			resetPasswordEmailSent: false,
			agreedToTerms: false,
			on2FARecovery: false,
			accessError: null,
			showReactivateAccountDialog: Boolean(window.account_disabled),
			deletionDate: window.account_deletion_date
				? dayjsLocal(window.account_deletion_date).format('D MMMM YYYY')
				: null,
		}
	},
	mounted() {
		this.email = localStorage.getItem('login_email')
		if (this.$route.name === 'Signup' && this.$route.query.product) {
			this.$pulse?.capture('signup_viewed', {
				product: this.$route.query.product,
			})
		}
		setInterval(() => {
			if (this.otpResendCountdown > 0) {
				this.otpResendCountdown -= 1
			}
		}, 1000)

		if (this.$route.query?.reason) {
			switch (this.$route.query.reason) {
				case 'INVALID_TEAM':
					toast.custom(
						h(CustomToast, {
							html: `
							You are not part of an active team<br/>
							<span class="text-sm text-ink-gray-8">
								If the issue persists, please contact
								<a href="https://support.frappe.io" class="font-medium underline" target="_blank" rel="noopener noreferrer">
									support.
								</a>
							</span>
						`,
						}),
						{ duration: 5000 },
					)
					break
				default:
					toast.error('An unknown error occurred. Please try logging in again.')
			}
		}
	},
	watch: {
		email() {
			this.resetSignupState()
		},
	},
	resources: {
		signup() {
			return {
				url: 'press.api.account.signup',
				params: {
					email: this.email,
					referrer: this.getReferrerIfAny(),
					product: this.$route.query.product,
					aid: getAnonymousId(),
					url_args: JSON.stringify(this.$route.query),
					agreed_to_terms: this.agreedToTerms,
				},
				onSuccess(account_request) {
					this.account_request = account_request
					this.otpRequested = true
					this.otpResendCountdown = 30
					toast.success('Verification code sent to your email')
				},
				onError: (error) => {
					if (error?.exc_type !== 'ValidationError') {
						return
					}
					let errorMessage = ''
					if ((error?.messages ?? []).length) {
						errorMessage = error?.messages?.[0]
					}
					// check if error message has `is already registered` substring
					if (errorMessage.includes('is already registered')) {
						localStorage.setItem('login_email', this.email)

						this.$router.push({
							name: 'Login',
							query: {
								product: this.$route.query?.product,
							},
						})
					}
				},
			}
		},
		verifyOTP() {
			return {
				url: 'press.api.account.verify_otp',
				params: {
					account_request: this.account_request,
					otp: this.otp,
				},
				onSuccess(key) {
					window.open(`/dashboard/setup-account/${key}`, '_self')
				},
			}
		},
		resendOTP() {
			return {
				url: 'press.api.account.resend_otp',
				params: {
					account_request: this.account_request,
				},
				onSuccess() {
					this.otp = ''
					this.otpResendCountdown = 30
					toast.success('Verification code sent to your email')
				},
				onError(err) {
					toast.error(
						getToastErrorMessage(err, 'Failed to resend verification code'),
					)
				},
			}
		},
		sendOTP() {
			return {
				url: 'press.api.account.send_otp',
				params: {
					email: this.email,
				},
				onSuccess() {
					this.otpSent = true
					this.otpResendCountdown = 30
					toast.success(
						'If an account exists for this email, we sent it a verification code',
					)
				},
				onError(err) {
					toast.error(
						getToastErrorMessage(err, 'Failed to send verification code'),
					)
				},
			}
		},
		verifyOTPAndLogin() {
			return {
				url: 'press.api.account.verify_otp_and_login',
				params: {
					email: this.email,
					otp: this.otp,
				},
				onSuccess(res) {
					this.afterLogin(res)
				},
				onError() {
					this.returnToLoginForm()
				},
			}
		},
		oauthLogin() {
			return {
				url: 'press.api.oauth.oauth_authorize_url',
				onSuccess(url) {
					localStorage.setItem('login_email', this.email)
					window.location.href = url
				},
			}
		},
		googleLogin() {
			return {
				url: 'press.api.google.login',
				makeParams() {
					return {
						product: this.$route.query.product,
						aid: getAnonymousId(),
						url_args: JSON.stringify(this.$route.query),
					}
				},
				onSuccess(url) {
					window.location.href = url
				},
			}
		},
		resetPassword() {
			return {
				url: 'press.api.account.send_reset_password_email',
				onSuccess() {
					this.resetPasswordEmailSent = true
				},
			}
		},
		signupSettings() {
			return {
				url: 'press.api.account.signup_settings',
				params: {
					product: this.$route.query.product,
				},
				auto: true,
			}
		},
		is2FAEnabled() {
			return {
				url: 'press.api.account.is_2fa_enabled',
			}
		},
		reactivateAccount() {
			return {
				url: 'press.api.account.reactivate_account',
				onSuccess(team) {
					localStorage.setItem('current_team', team)
					window.location.href = '/dashboard'
				},
			}
		},
		verify2FA() {
			return {
				url: 'press.api.account.verify_2fa',
				onSuccess: async () => {
					if (this.isLogin) {
						if (!this.usePassword) {
							await this.$resources.verifyOTPAndLogin.submit()
						} else {
							await this.login()
						}
					} else if (this.hasForgotPassword) {
						await this.$resources.resetPassword.submit({
							email: this.email,
							totp_code: this.twoFactorCode,
						})
					}
				},
			}
		},
		recover2FA() {
			return {
				url: 'press.api.account.recover_2fa',
				onSuccess: () => {
					toast.success(
						'2FA reset successfully. Please re-enable it as soon as possible!',
					)
					this.$router.push({
						name: 'Login',
						query: {
							two_factor: undefined,
						},
					})
				},
				onError: (err) => {
					toast.error(getToastErrorMessage(err, 'Failed to recover 2FA'))
				},
			}
		},
	},
	methods: {
		resetSignupState() {
			if (!this.isLogin && !this.hasForgotPassword && this.otpRequested) {
				this.otpRequested = false
				this.account_request = ''
				this.otp = ''
			}
		},
		async submitForm() {
			if (this.isLogin) {
				if (this.isOauthLogin) {
					this.$resources.oauthLogin.submit({
						provider: this.socialLoginKey,
					})
				} else if (!this.usePassword) {
					// OTP login is handled by separate buttons
					return
				} else if (this.email && this.password) {
					await this.checkTwoFactorAndLogin()
				}
			} else if (this.hasForgotPassword) {
				await this.checkTwoFactorAndResetPassword()
			} else {
				this.$resources.signup.submit()
			}
		},
		continueWithGoogle() {
			this.$resources.googleLogin.submit()
		},

		async checkTwoFactorAndLogin() {
			await this.$resources.is2FAEnabled.submit(
				{ user: this.email },
				{
					onSuccess: async (two_factor_enabled) => {
						if (two_factor_enabled) {
							this.$router.push({
								name: 'Login',
								query: {
									...this.$route.query,
									two_factor: 1,
								},
							})
						} else {
							await this.login()
						}
					},
				},
			)
		},

		async checkTwoFactorAndResetPassword() {
			await this.$resources.is2FAEnabled.submit(
				{ user: this.email },
				{
					onSuccess: async (two_factor_enabled) => {
						if (two_factor_enabled) {
							this.$router.push({
								name: 'Login',
								query: {
									two_factor: 1,
									forgot: 1,
								},
							})
						} else {
							await this.$resources.resetPassword.submit({
								email: this.email,
							})
						}
					},
				},
			)
		},

		verifyOTPAndLogin() {
			this.$resources.is2FAEnabled.submit(
				{ user: this.email },
				{
					onSuccess: async (two_factor_enabled) => {
						if (two_factor_enabled) {
							this.$router.push({
								name: 'Login',
								query: {
									...this.$route.query,
									two_factor: 1,
								},
							})
						} else {
							await this.$resources.verifyOTPAndLogin.submit()
						}
					},
				},
			)
		},
		getReferrerIfAny() {
			const params = location.search
			const searchParams = new URLSearchParams(params)
			return searchParams.get('referrer')
		},
		async login() {
			await this.$session.login.submit(
				{
					email: this.email,
					password: this.password,
				},
				{
					onSuccess: (res) => {
						this.afterLogin(res)
					},
					onError: () => this.returnToLoginForm(),
				},
			)
		},
		// The 2FA form shows only 2FA errors, so other login errors need the login form
		returnToLoginForm(accessError = null) {
			this.accessError = accessError
			this.twoFactorCode = ''
			this.$router.push({
				name: 'Login',
				query: { ...this.$route.query, two_factor: undefined },
			})
		},
		// The server can refuse a new session, for example a staff account outside the VPN
		async getAccessError() {
			try {
				await call('ping')
			} catch (error) {
				if (error.exc_type === 'AuthenticationError') return error
			}
		},
		cancelReactivation() {
			this.showReactivateAccountDialog = false
			this.$session.logoutWithoutReload.submit()
		},
		async afterLogin() {
			localStorage.setItem('login_email', this.email)

			const accessError = await this.getAccessError()
			if (accessError) {
				this.returnToLoginForm(accessError)
				return
			}

			// Restrict redirect to relative paths.
			const redirect = this.$route.query.redirect
			if (redirect && redirect.startsWith('/') && !redirect.startsWith('//')) {
				window.location.href = redirect
				return
			}

			try {
				const route = await call('press.api.account.get_route_on_login')
				const product = this.$route.query.product
				if (route === '/quickstart' && product) {
					window.location.href = `/dashboard/quickstart?product=${product}`
				} else {
					window.location.href = `/dashboard${route || '/'}`
				}
			} catch (e) {
				window.location.href = '/dashboard/'
			}
		},
	},
	computed: {
		error() {
			if (this.accessError) {
				return this.accessError
			}

			if (this.$resources.signup.error) {
				return this.$resources.signup.error
			}

			if (this.$resources.resetPassword.error) {
				return this.$resources.resetPassword.error
			}
		},
		isLogin() {
			return this.$route.name == 'Login' && !this.$route.query.forgot
		},
		hasForgotPassword() {
			return this.$route.name == 'Login' && this.$route.query.forgot
		},
		is2FA() {
			return this.$route.name == 'Login' && this.$route.query.two_factor
		},
		is2FARecovery() {
			return (
				this.$route.name == 'Login' &&
				this.$route.query.two_factor &&
				this.on2FARecovery
			)
		},
		emailDomain() {
			return this.email?.includes('@') ? this.email?.split('@').pop() : ''
		},
		emailHasCapitalLetters() {
			return /[A-Z]/.test(this.email || '')
		},
		isOauthLogin() {
			return (
				this.oauthEmailDomains.has(this.emailDomain) &&
				this.emailDomain.length > 0
			)
		},
		usePassword() {
			return Boolean(this.$route.query.use_password)
		},
		oauthProviders() {
			const domains = this.$resources.signupSettings.data?.oauth_domains
			let providers = {}

			if (domains) {
				domains.map(
					(d) =>
						(providers[d.email_domain] = {
							social_login_key: d.social_login_key,
							provider_name: d.provider_name,
						}),
				)
			}

			return providers
		},
		oauthEmailDomains() {
			return new Set(Object.keys(this.oauthProviders))
		},
		socialLoginKey() {
			return this.oauthProviders[this.emailDomain].social_login_key
		},
		oauthProviderName() {
			return this.oauthProviders[this.emailDomain].provider_name
		},
		title() {
			if (this.hasForgotPassword) {
				return 'Reset password'
			} else if (this.otpRequested) {
				return 'Verify your email address'
			} else if (this.isLogin) {
				return 'Log in to your Frappe Cloud account'
			}
			return 'Signup to your Frappe Cloud account'
		},
		subtitle() {
			if (this.hasForgotPassword) {
				return 'Enter your email address to reset your password'
			} else if (this.isLogin) {
				return 'Get started and explore the easiest way to use all Frappe apps'
			}

			return 'Hosting platform for Frappe apps'
		},
	},
}
</script>
