<template>
	<div class="flex items-center justify-between gap-1">
		<div>
			<h3 class="text-base font-medium">{{ props.actionLabel }}</h3>
			<p class="mt-1 text-p-base text-ink-gray-6">{{ props.description }}</p>
		</div>
		<Button
			v-if="site?.doc"
			class="whitespace-nowrap"
			@click="getSiteActionHandler(props.actionLabel)"
		>
			<p
				:class="
					redGroups.includes(group) ? 'text-red-600' : 'text-ink-gray-8'
				"
			>
				{{ props.buttonLabel }}
			</p>
		</Button>
	</div>
</template>

<script setup>
import { debounce, getCachedDocumentResource } from 'frappe-ui'
import { defineAsyncComponent, h, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { toast } from 'vue-sonner'
import { isLastSite } from '../data/team'
import router from '../router'
import { confirmDialog, renderDialog } from '../utils/components'
import { getToastErrorMessage } from '../utils/toast'
import CommunicationInfoDialog from './CommunicationInfoDialog.vue'

const props = defineProps({
	siteName: { type: String, required: true },
	actionLabel: { type: String, required: true },
	method: { type: String, required: true },
	description: { type: String, required: true },
	buttonLabel: { type: String, required: true },
	group: { type: String, required: false },
})

const redGroups = ['Security Actions', 'Dangerous Actions']

const site = getCachedDocumentResource('Site', props.siteName)
const route = useRoute()

onMounted(() => {
	const queryAction = route.query['action']
	if (props.actionLabel === queryAction) {
		getSiteActionHandler(queryAction)
	}
})

function getSiteActionHandler(action) {
	const actionDialogs = {
		'Manage Product Warranty': defineAsyncComponent(
			() => import('./ManageProductWarrantyDialog.vue'),
		),
		'Configure compute allocation': defineAsyncComponent(
			() => import('./ConfigureComputeAllocationDialog.vue'),
		),
		'Restore with files': defineAsyncComponent(
			() => import('./SiteDatabaseRestoreDialog.vue'),
		),
		'Restore from an existing site': defineAsyncComponent(
			() => import('./site/SiteDatabaseRestoreFromURLDialog.vue'),
		),
		'Manage database users': defineAsyncComponent(
			() => import('./SiteDatabaseAccessDialog.vue'),
		),
		'Version upgrade': defineAsyncComponent(
			() => import('./site/SiteVersionUpgradeDialog.vue'),
		),
		'Schedule backup': defineAsyncComponent(
			() => import('./site/SiteScheduleBackup.vue'),
		),
		'Prune old logs': defineAsyncComponent(
			() => import('./site/PruneLogsDialog.vue'),
		),
		'Prune old files': defineAsyncComponent(
			() => import('./site/PruneFilesDialog.vue'),
		),
		'Change encryption key': defineAsyncComponent(
			() => import('./site/ChangeEncryptionKeyDialog.vue'),
		),
	}
	const planActions = [
		'Manage Product Warranty',
		'Configure compute allocation',
	]

	if (planActions.includes(action) && !site.doc.current_plan) {
		toast.error('This site has no plan set. Please contact support.')
		return
	}

	if (actionDialogs[action]) {
		const dialog = h(actionDialogs[action], { site: site.doc.name })
		renderDialog(dialog)
		return
	}

	const actionHandlers = {
		'Notification Settings': onNotificationSettings,
		'Activate site': onActivateSite,
		'Deactivate site': onDeactivateSite,
		'Drop site': onDropSite,
		'Migrate site': onMigrateSite,
		'Transfer site': onTransferSite,
		'Cancel transfer request': onCancelTransfer,
		'Reset site': onSiteReset,
		'Reset all user passwords': onResetUserPasswords,
		'Require two-factor login': onRequireTwoFactorLogin,
		'Change database password': onRotateDatabasePassword,
		'Clear cache': onClearCache,
		'Schedule backup': onScheduleBackup,
	}
	if (actionHandlers[action]) {
		actionHandlers[action].call(this)
	}
}

function onNotificationSettings() {
	return renderDialog(
		h(CommunicationInfoDialog, {
			referenceDoctype: 'Site',
			referenceName: site.doc.name,
		}),
	)
}

function onDeactivateSite() {
	return confirmDialog({
		title: 'Deactivate Site',
		message: `
			Are you sure you want to deactivate this site?<br><br>
			<div class="text-bg-base bg-surface-gray-2 p-2 rounded-md">
			The site will go in an <strong>inactive</strong> state. It won't be accessible and background jobs won't run. 
			<br><br>
			<div class="text-red-600">You will still be charged for it.</div>
			</div>
		`,
		primaryAction: {
			label: 'Deactivate',
			variant: 'solid',
			theme: 'red',
			onClick({ hide }) {
				return site.deactivate.submit().then(hide)
			},
		},
	})
}

function onActivateSite() {
	return confirmDialog({
		title: 'Activate Site',
		message: `
			Are you sure you want to activate this site?
			<br><br>
			<strong>Note: Use this as last resort if site is broken and inaccessible</strong>
		`,
		primaryAction: {
			label: 'Activate',
			variant: 'solid',
			onClick({ hide }) {
				return site.activate.submit().then(hide)
			},
		},
	})
}

function onDropSite() {
	const ArchiveSiteDialog = defineAsyncComponent(
		() => import('./site/ArchiveSiteDialog.vue'),
	)

	return renderDialog(
		h(ArchiveSiteDialog, {
			site: site,
			modelValue: true,
		}),
	)
}

function onMigrateSite() {
	return confirmDialog({
		title: 'Migrate Site',
		message: `
            <span class="rounded-sm bg-surface-gray-2 p-0.5 font-mono text-sm font-semibold">bench migrate</span>
            command will be executed on your site. Are you sure you want to run this
            command? We recommend that you take a database backup before continuing.
        `,
		fields: [
			{
				label: 'Skip patches if they fail during migration (Not recommended)',
				fieldname: 'skipFailingPatches',
				type: 'checkbox',
			},
			{
				label: 'Please type the site name to confirm.',
				fieldname: 'confirmSiteName',
			},
		],
		primaryAction: {
			label: 'Migrate',
			variant: 'solid',
			theme: 'red',
			onClick: ({ hide, values }) => {
				if (values.confirmSiteName !== site.doc.name) {
					throw new Error('Site name does not match')
				}
				return site.migrate
					.submit({ skip_failing_patches: values.skipFailingPatches })
					.then(hide)
			},
		},
	})
}

function onSiteReset() {
	return confirmDialog({
		title: 'Reset Site',
		message: `
            All the data from your site will be lost. Are you sure you want to reset your database?
        `,
		fields: [
			{
				label: 'Please type the site name to confirm.',
				fieldname: 'confirmSiteName',
			},
		],
		primaryAction: {
			label: 'Reset',
			variant: 'solid',
			theme: 'red',
			onClick: ({ hide, values }) => {
				if (values.confirmSiteName !== site.doc.name) {
					throw new Error('Site name does not match.')
				}
				return site.reinstall.submit().then(hide)
			},
		},
	})
}

function onResetUserPasswords() {
	// Before version 15, an agent without `clear_sessions` leaves them logged in. Remove this once all agents have it.
	const mayKeepSessions = ['Version 12', 'Version 13', 'Version 14'].includes(
		site.doc.version,
	)
	const sessions = mayKeepSessions
		? '<b>Anyone who is already logged in may stay logged in</b> until they log out or their session expires.'
		: 'Everyone will be logged out within a few minutes and will lose any unsaved work.'

	return confirmDialog({
		title: 'Reset All User Passwords',
		message: `
            Nobody will be able to log in to your site with their current password. That includes Administrator, and customers or anyone else with an account on your website.
            <ul class="mt-2 list-disc space-y-1 pl-5">
                <li>${sessions}</li>
                <li>To get back in, they need to click <b>Forgot password?</b> on the login page and choose a new password. We won't email them about this, so please tell them.</li>
                <li>The link to choose a new password comes by email, so check that your site can send email first. If it can't, click <b>Login As Administrator</b> here in the dashboard and set their passwords from the user list.</li>
                <li>Password reset emails they already have will stop working.</li>
                <li>Apps and scripts that log in with a username and password will stop working until you give them a new password.</li>
                <li>API secrets and two-factor login won't change. You can reset those with <b>Change encryption key</b>.</li>
                <li>If you restore an older backup, the old passwords come back, so you'll need to do this again.</li>
            </ul>
        `,
		fields: [
			{
				label: 'Please type the site name to confirm.',
				fieldname: 'confirmSiteName',
			},
		],
		primaryAction: {
			label: 'Reset passwords',
			variant: 'solid',
			theme: 'red',
			onClick: ({ hide, values }) => {
				if (values.confirmSiteName !== site.doc.name) {
					throw new Error('Site name does not match.')
				}
				return site.resetUserPasswords.submit().then(() => {
					hide()
					toast.success(
						'Passwords reset. Let your users know they need to choose a new one.',
					)
				})
			},
		},
	})
}

function onRequireTwoFactorLogin() {
	const administratorIsSkipped = [
		'Version 12',
		'Version 13',
		'Version 14',
	].includes(site.doc.version)
	const administrator = administratorIsSkipped
		? "Administrator won't be asked for a code on this version of Frappe."
		: 'Administrator also needs a code, but often has no working email address. You can always click <b>Login As Administrator</b> here in the dashboard instead.'

	return confirmDialog({
		title: 'Require Two-Factor Login',
		message: `
            To log in to your site, people will need a code from an authenticator app as well as their password. A stolen password is then not enough.
            <ul class="mt-2 list-disc space-y-1 pl-5">
                <li>The first time they log in, your site emails them the steps to set up the app. Check the email addresses in your user list first, because people with a wrong address can't log in.</li>
                <li>Anyone who set up an app for this site before needs to set it up again.</li>
                <li>${administrator}</li>
                <li>People who are already logged in are asked for a code the next time they log in.</li>
                <li>API keys and social login keep working without a code.</li>
                <li>You can turn this off in <b>System Settings</b> on your site.</li>
            </ul>
        `,
		fields: [
			{
				label: 'Who needs a code?',
				fieldname: 'who',
				type: 'select',
				options: [
					{ label: 'Only System Managers', value: 'system-managers' },
					{
						label: 'Everyone who logs in, including website users',
						value: 'everyone',
					},
				],
				default: 'system-managers',
			},
			{
				label: 'Please type the site name to confirm.',
				fieldname: 'confirmSiteName',
			},
		],
		primaryAction: {
			label: 'Turn on',
			variant: 'solid',
			theme: 'red',
			onClick: ({ hide, values }) => {
				if (values.confirmSiteName !== site.doc.name) {
					throw new Error('Site name does not match.')
				}
				return site.requireTwoFactorLogin
					.submit({ everyone: values.who === 'everyone' })
					.then(() => {
						hide()
						toast.success(
							'Two-factor login is on. It can take a minute before your site asks for codes.',
						)
					})
			},
		},
	})
}

function onRotateDatabasePassword() {
	return confirmDialog({
		title: 'Change Database Password',
		message: `
            This sets a new password for your site's database user. Before you continue, note what this affects:
            <ul class="mt-2 list-disc space-y-1 pl-5">
                <li>Your site can't reach its database until the new password is in its site config. This usually takes under two minutes. Anything your site is working on at that time, such as sending emails or importing data, can fail.</li>
                <li>Anything that connects with the site's own database login is disconnected, and stops working until you update it. This includes external tools, scripts, and database access set up before database users were introduced. Users you added in <b>Manage database users</b> are not affected.</li>
                <li>Site updates, backups, and table restores running at that time can fail. Wait for them to finish first.</li>
                <li>You can still restore backups taken before this. Your site keeps the new password after a restore.</li>
                <li>If your site reads from a replica, those reads can fail until the replica catches up.</li>
            </ul>
        `,
		fields: [
			{
				label: 'Please type the site name to confirm.',
				fieldname: 'confirmSiteName',
			},
		],
		primaryAction: {
			label: 'Change',
			variant: 'solid',
			theme: 'red',
			onClick: ({ hide, values }) => {
				if (values.confirmSiteName !== site.doc.name) {
					throw new Error('Site name does not match.')
				}
				return site.rotateDatabasePassword.submit().then(() => {
					hide()
					toast.success('Database password change started.')
				})
			},
		},
	})
}

function onCancelTransfer() {
	return confirmDialog({
		title: 'Cancel Transfer Request',
		message:
			'Cancel the request to transfer this site? The link in the email to the receiving team will stop working. You can send a new request afterwards.',
		primaryAction: {
			label: 'Cancel request',
			variant: 'solid',
			theme: 'red',
			onClick: ({ hide }) => {
				return site.cancelTransferRequest.submit().then(() => {
					hide()
					toast.success('Transfer request cancelled')
				})
			},
		},
	})
}

function onTransferSite() {
	return confirmDialog({
		title: 'Transfer Site Ownership',
		fields: [
			{
				label: 'Enter email address of the team for transfer of site ownership',
				fieldname: 'email',
			},
			{
				label: 'Reason for transfer',
				fieldname: 'reason',
				type: 'textarea',
			},
		],
		primaryAction: {
			label: 'Transfer',
			variant: 'solid',
			onClick: ({ hide, values }) => {
				return site.sendTransferRequest
					.submit({ team_mail_id: values.email, reason: values.reason || '' })
					.then(() => {
						hide()
						toast.success(
							`Transfer request sent to ${values.email}. You can cancel it from Actions until it's accepted.`,
						)
					})
			},
		},
	})
}

function onClearCache() {
	return confirmDialog({
		title: 'Clear Cache',
		message: `<span class="rounded-sm bg-surface-gray-2 p-0.5 font-mono text-sm font-semibold">bench clear-cache</span> and
            <span class="rounded-sm bg-surface-gray-2 p-0.5 font-mono text-sm font-semibold">bench clear-website-cache</span> commands
            will be executed on your site. Are you sure you want to run these commands?`,
		primaryAction: {
			label: 'Clear Cache',
			variant: 'solid',
			onClick: ({ hide }) => {
				return site.clearSiteCache.submit().then(hide)
			},
		},
	})
}

function onScheduleBackup() {
	router.push({
		name: 'Site Detail Backups',
		params: { name: site.doc.name },
	})
}
</script>
