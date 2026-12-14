<template>
	<article
		class="@container overflow-hidden rounded-lg border border-outline-gray-2 bg-surface-white shadow-sm"
	>
		<header
			class="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-outline-gray-2 px-4 py-3"
		>
			<div
				class="grid size-8 shrink-0 place-items-center rounded-md"
				:class="tone.icon"
			>
				<LucideArchive class="size-4" />
			</div>
			<div class="min-w-[12rem] flex-1">
				<div class="flex items-center gap-2">
					<span class="truncate text-base font-medium text-ink-gray-9">
						Backup of {{ date(request.backup_on, 'D MMM YYYY, h:mm A') }}
					</span>
					<Badge :label="label" :theme="tone.badge" />
				</div>
				<p class="mt-0.5 truncate text-sm text-ink-gray-5">{{ caption }}</p>
			</div>

			<div
				v-if="request.status === 'Ready'"
				class="flex w-full items-center gap-3 @xl:w-auto"
			>
				<Tooltip :text="`Deleted on ${date(request.expires_on, 'lll')}`">
					<span
						class="flex items-center gap-1 whitespace-nowrap text-sm"
						:class="tone.text"
					>
						<LucideClock class="size-3.5" />
						{{ timeLeft }}
					</span>
				</Tooltip>
				<div
					class="h-1.5 flex-1 overflow-hidden rounded-full bg-surface-gray-2 @xl:w-28 @xl:flex-none"
				>
					<div
						class="h-full rounded-full transition-[width] duration-700"
						:class="tone.bar"
						:style="{ width: `${lifeLeft}%` }"
					/>
				</div>
			</div>
			<Button
				v-else-if="['Failed', 'Expired'].includes(request.status)"
				:loading="retrying"
				@click="retry"
			>
				<template #prefix><LucideRotateCw class="size-4" /></template>
				{{ request.status === 'Failed' ? 'Try again' : 'Prepare again' }}
			</Button>
		</header>

		<div class="grid grid-cols-2 gap-px bg-surface-gray-2 @2xl:grid-cols-4">
			<div
				v-for="file in files"
				:key="file.key"
				class="flex flex-col gap-3 bg-surface-white p-4"
			>
				<div class="flex items-start gap-2">
					<component
						:is="file.icon"
						class="mt-0.5 size-4 shrink-0 text-ink-gray-5"
					/>
					<div class="min-w-0">
						<div class="truncate text-sm font-medium text-ink-gray-8">
							{{ file.label }}
						</div>
						<div class="text-sm text-ink-gray-5">{{ file.size }}</div>
					</div>
				</div>

				<div class="mt-auto">
					<Button
						v-if="file.state === 'download'"
						class="w-full"
						:loading="downloading === file.key"
						@click="download(file)"
					>
						<template #prefix><LucideDownload class="size-4" /></template>
						Download
					</Button>
					<!-- A status chip the size of the button, so the four sections line up -->
					<div
						v-else
						class="flex h-7 items-center justify-center gap-1.5 rounded text-sm"
						:class="STATE_STYLES[file.state]"
					>
						<LoadingIndicator
							v-if="file.state === 'preparing'"
							class="size-3.5"
						/>
						<component :is="STATE_ICONS[file.state]" v-else class="size-3.5" />
						{{ file.hint }}
					</div>
				</div>
			</div>
		</div>
	</article>
</template>

<script setup>
import { Button, LoadingIndicator, Tooltip } from 'frappe-ui'
import { computed, ref } from 'vue'
import { toast } from 'vue-sonner'
import { dayjsLocal } from '../../../utils/dayjs'
import { bytes, date } from '../../../utils/format'
import { getToastErrorMessage } from '../../../utils/toast'
import {
	ARCHIVE_LIFETIME_DAYS,
	reloadBackupDownloadRequests,
} from './backupDownloadRequests'

const props = defineProps({
	request: { type: Object, required: true },
	// The Site document resource
	site: { type: Object, required: true },
	// A dayjs that ticks, for the countdown
	now: { type: Object, required: true },
})

const TONES = {
	Pending: {
		badge: 'gray',
		icon: 'bg-surface-gray-2 text-ink-gray-6',
		bar: 'bg-gray-400',
	},
	Preparing: {
		badge: 'blue',
		icon: 'bg-surface-blue-2 text-ink-blue-3',
		bar: 'bg-blue-500',
	},
	Ready: {
		badge: 'green',
		icon: 'bg-surface-green-2 text-ink-green-3',
		bar: 'bg-green-500',
		text: 'text-ink-gray-6',
	},
	Expiring: {
		badge: 'orange',
		icon: 'bg-surface-amber-2 text-ink-amber-3',
		bar: 'bg-amber-500',
		text: 'text-ink-amber-3',
	},
	Failed: {
		badge: 'red',
		icon: 'bg-surface-red-2 text-ink-red-4',
		bar: 'bg-red-500',
	},
	Expired: {
		badge: 'gray',
		icon: 'bg-surface-gray-2 text-ink-gray-5',
		bar: 'bg-gray-400',
	},
}
// Public and private files are tars built per request, so they follow its status
const PREPARED_STATES = {
	Pending: { state: 'queued', hint: 'Queued' },
	Preparing: { state: 'preparing', hint: 'Preparing' },
	Ready: { state: 'download' },
	Failed: { state: 'failed', hint: "Couldn't prepare" },
	Expired: { state: 'expired', hint: 'Expired' },
}
const STATE_STYLES = {
	queued: 'bg-surface-gray-2 text-ink-gray-6',
	preparing: 'bg-surface-blue-1 text-ink-blue-3',
	failed: 'bg-surface-red-1 text-ink-red-4',
	expired: 'bg-surface-gray-1 text-ink-gray-5',
	missing: 'text-ink-gray-4',
}
const STATE_ICONS = {
	queued: LucideClock,
	failed: LucideCircleAlert,
	expired: LucideTimerOff,
	missing: LucideMinus,
}
const EXPIRING_HOURS = 12
const LIFETIME_SECONDS = ARCHIVE_LIFETIME_DAYS * 24 * 3600

const downloading = ref(null)
const retrying = ref(false)

const secondsLeft = computed(() =>
	Math.max(0, dayjsLocal(props.request.expires_on).diff(props.now, 'second')),
)
const expiring = computed(
	() =>
		props.request.status === 'Ready' &&
		secondsLeft.value < EXPIRING_HOURS * 3600,
)
const tone = computed(() =>
	expiring.value
		? TONES.Expiring
		: TONES[props.request.status] || TONES.Pending,
)
const label = computed(() =>
	expiring.value ? 'Expiring soon' : props.request.status,
)
const timeLeft = computed(() =>
	secondsLeft.value
		? `Expires in ${formatTimeLeft(secondsLeft.value)}`
		: 'Expired',
)
const lifeLeft = computed(() =>
	Math.min(100, (secondsLeft.value / LIFETIME_SECONDS) * 100),
)

const caption = computed(() => {
	const requested = dayjsLocal(props.request.creation).from(props.now)
	return {
		Pending: `Requested ${requested}. The database and site config can be downloaded now; the files are queued.`,
		Preparing: `Requested ${requested}. The database and site config can be downloaded now; we'll email you when the files are ready.`,
		Ready: `Files prepared ${dayjsLocal(props.request.ready_on).from(props.now)}`,
		Failed:
			"We couldn't prepare the files. Try again, or contact support if it keeps failing.",
		Expired: `Prepared files were deleted on ${date(props.request.expires_on, 'D MMM YYYY')}`,
	}[props.request.status]
})

const files = computed(() => [
	directFile(
		'database',
		'Database',
		LucideDatabase,
		props.request.has_database,
		props.request.database_size,
	),
	preparedFile(
		'public',
		'Public files',
		LucideFolderOpen,
		props.request.has_public,
		props.request.public_file_size,
	),
	preparedFile(
		'private',
		'Private files',
		LucideFolderLock,
		props.request.has_private,
		props.request.private_file_size,
	),
	directFile(
		'config',
		'Site config',
		LucideFileCog,
		props.request.has_config,
		props.request.config_file_size,
	),
])

// The database and config are plain backup files: they download straight away
function directFile(key, fileLabel, icon, available, size) {
	return {
		key,
		label: fileLabel,
		icon,
		size: formatSize(size),
		prepared: false,
		state: available ? 'download' : 'missing',
		hint: 'Not available',
	}
}

function preparedFile(key, fileLabel, icon, available, size) {
	const status = props.request.status
	const file = { key, label: fileLabel, icon, prepared: true }
	file.size = formatSize(size)
	// A Pending request has no paths yet, so it can't tell what the backup lacks
	if (!available && status !== 'Pending') {
		return { ...file, state: 'missing', hint: 'Not in this backup' }
	}
	return { ...file, ...PREPARED_STATES[status] }
}

function formatSize(size) {
	return Number(size) ? bytes(Number(size)) : '—'
}

function formatTimeLeft(seconds) {
	const days = Math.floor(seconds / 86400)
	const hours = Math.floor((seconds % 86400) / 3600)
	const minutes = Math.floor((seconds % 3600) / 60)
	if (days) return `${days}d ${hours}h`
	if (hours) return `${hours}h ${minutes}m`
	return `${Math.max(minutes, 1)}m`
}

function download(file) {
	downloading.value = file.key
	const options = {
		onSuccess(r) {
			if (r.message) window.open(r.message)
		},
		onError(e) {
			toast.error(getToastErrorMessage(e))
		},
		onFinally() {
			downloading.value = null
		},
	}
	if (file.prepared) {
		props.site.getBackupDownloadRequestLink.submit(
			{ request: props.request.name, archive: file.key },
			options,
		)
	} else {
		props.site.getBackupDownloadLink.submit(
			{ backup: props.request.site_backup, file: file.key },
			options,
		)
	}
}

function retry() {
	retrying.value = true
	props.site.requestBackupDownload.submit(
		{ backup: props.request.site_backup },
		{
			onSuccess() {
				reloadBackupDownloadRequests(props.site.name)
				toast.success('Preparing your backup files')
			},
			onError(e) {
				toast.error(getToastErrorMessage(e))
			},
			onFinally() {
				retrying.value = false
			},
		},
	)
}
</script>
