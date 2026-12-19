<template>
	<div class="flex items-center justify-between gap-1">
		<div>
			<h3 class="text-base font-medium">{{ props.actionLabel }}</h3>
			<p class="mt-1 text-p-base text-ink-gray-6">{{ props.description }}</p>
		</div>
		<Button
			v-if="releaseGroup?.doc"
			class="whitespace-nowrap"
			@click="getBenchActionHandler(props.actionLabel)"
		>
			<p
				:class="
					group === 'Dangerous Actions' ? 'text-red-600' : 'text-ink-gray-8'
				"
			>
				{{ props.buttonLabel }}
			</p>
		</Button>
	</div>
</template>

<script setup>
import { getCachedDocumentResource } from 'frappe-ui'
import { h } from 'vue'
import { toast } from 'vue-sonner'
import router from '../../router'
import { confirmDialog, renderDialog } from '../../utils/components'
import { getToastErrorMessage } from '../../utils/toast'
import SSHCertificateDialog from './SSHCertificateDialog.vue'

const props = defineProps({
	benchName: { type: String, required: true },
	actionLabel: { type: String, required: true },
	method: { type: String, required: true },
	description: { type: String, required: true },
	buttonLabel: { type: String, required: true },
	group: { type: String, required: false },
	linkedVersionUpgrade: { type: Boolean, required: false, default: false },
})

const releaseGroup = getCachedDocumentResource('Release Group', props.benchName)

function getBenchActionHandler(action) {
	const actionHandlers = {
		'Rename Bench': onRenameBench,
		'SSH Access': onSSHAccess,
		'Transfer Bench': onTransferBench,
		'Cancel transfer request': onCancelTransfer,
		'Drop Bench': onDropBench,
	}
	if (actionHandlers[action]) {
		actionHandlers[action].call(this)
	}
}

function onRenameBench() {
	confirmDialog({
		title: 'Rename Bench',
		fields: [
			{
				label: 'Enter new bench name',
				fieldname: 'newBenchName',
			},
		],
		onSuccess({ hide, values }) {
			if (values.newBenchName) {
				toast.promise(
					releaseGroup.setValue.submit(
						{
							title: values.newBenchName,
						},
						{
							onSuccess() {
								hide()
							},
						},
					),
					{
						loading: 'Renaming bench...',
						success: 'Bench renamed successfully',
						error: 'Failed to rename bench',
					},
				)
			} else {
				toast.error('Please enter a valid bench name')
			}
		},
	})
}

async function onSSHAccess() {
	const benches = await releaseGroup.deployedVersions
		.submit()
		.catch((error) => {
			toast.error(getToastErrorMessage(error))
		})
	if (!benches) return

	const bench = benches.find((row) => row.status === 'Active')
	if (!bench) {
		toast.error('This bench group has no active bench. Deploy it first.')
		return
	}
	renderDialog(
		h(SSHCertificateDialog, { bench: bench.name, releaseGroup: props.benchName }),
	)
}

function privateAppsWarning(apps) {
	if (!apps?.length) return ''
	const names = apps
		.map((app) => app.replace(/</g, '&lt;').replace(/>/g, '&gt;'))
		.join(', ')
	return `<div class="rounded-md bg-surface-amber-1 p-3 text-sm text-ink-amber-3">
		This bench uses apps from private repositories: <strong>${names}</strong>.
		After the transfer, the new owner must connect their own GitHub access to these
		repositories, or new deploys will fail.
	</div>`
}

function onCancelTransfer() {
	return confirmDialog({
		title: 'Cancel Transfer Request',
		message:
			'Cancel the request to transfer this bench? The link in the email to the receiving team will stop working. You can send a new request afterwards.',
		primaryAction: {
			label: 'Cancel request',
			variant: 'solid',
			theme: 'red',
			onClick: ({ hide }) => {
				return releaseGroup.cancelTransferRequest.submit().then(() => {
					hide()
					toast.success('Transfer request cancelled')
				})
			},
		},
	})
}

async function onTransferBench() {
	const privateApps = await releaseGroup.getPrivateApps.submit()
	confirmDialog({
		title: 'Transfer Bench Ownership',
		message: privateAppsWarning(privateApps),
		fields: [
			{
				label:
					'Enter email address of the team for transfer of bench ownership',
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
				if (!values.email) {
					throw new Error('Please enter a valid email address')
				}

				return releaseGroup.sendTransferRequest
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

function onDropBench() {
	let message = `Are you sure you want to drop the bench <b>${
		releaseGroup.doc.title || releaseGroup.name
	}</b>?`

	if (props.linkedVersionUpgrade) {
		message = `
			<div class="mb-4 p-3 bg-yellow-50 border-l-4 border-yellow-400 text-yellow-800">
				<p class="font-semibold">Warning</p>
				<p class="mt-1">This bench was created for upgrading your site's version and dropping this will cancel the site upgrade as well.</p>
			</div>
			${message}
		`
	}

	confirmDialog({
		title: 'Drop Bench',
		message: message,
		fields: [
			{
				label: 'Please type the bench name to confirm',
				fieldname: 'confirmBenchName',
			},
		],
		primaryAction: {
			label: 'Drop',
			theme: 'red',
			onClick: ({ hide, values }) => {
				if (releaseGroup.delete.loading) return
				if (values.confirmBenchName?.trim() !== releaseGroup.doc.title.trim()) {
					throw new Error('Bench name does not match')
				}
				toast.promise(
					releaseGroup.delete.submit(null, {
						onSuccess: () => {
							hide()
							router.push({ name: 'Release Group List' })
						},
					}),
					{
						loading: 'Dropping bench...',
						success: 'Bench dropped successfully',
						error: (error) =>
							error.messages.length
								? error.messages.join('\n')
								: 'Failed to drop bench',
					},
				)
			},
		},
	})
}
</script>
