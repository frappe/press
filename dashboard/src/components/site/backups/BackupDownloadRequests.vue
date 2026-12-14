<template>
	<section v-if="items.length" class="mb-6" aria-label="Prepared downloads">
		<div class="mb-3 flex flex-wrap items-baseline gap-x-2 gap-y-1">
			<h3 class="text-base font-semibold text-ink-gray-9">
				Prepared downloads
			</h3>
			<span class="text-sm text-ink-gray-5">
				Kept for {{ ARCHIVE_LIFETIME_DAYS }} days after they are ready
			</span>
		</div>

		<div class="-mx-1 flex snap-x gap-3 overflow-x-auto px-1 pb-2">
			<article
				v-for="item in items"
				:key="item.name"
				class="flex w-72 shrink-0 snap-start flex-col rounded-lg border border-outline-gray-2 bg-surface-white p-4 shadow-sm transition-shadow hover:shadow"
			>
				<header class="flex items-center gap-2.5">
					<div
						class="grid size-8 shrink-0 place-items-center rounded-md"
						:class="item.tone.icon"
					>
						<LucideFolderLock
							v-if="item.file_type === 'Private'"
							class="size-4"
						/>
						<LucideFolderOpen v-else class="size-4" />
					</div>
					<div
						class="min-w-0 flex-1 truncate text-base font-medium text-ink-gray-9"
					>
						{{ item.file_type }}
						files
					</div>
					<Badge :label="item.label" :theme="item.tone.badge" />
				</header>
				<p class="mt-2 truncate text-sm text-ink-gray-5">
					Backup of {{ date(item.backup_on, 'D MMM YYYY, h:mm A') }}
				</p>

				<div class="mt-3 flex-1 space-y-2">
					<template v-if="item.status === 'Ready'">
						<div class="flex items-center justify-between text-sm">
							<span class="font-medium text-ink-gray-8">{{ item.size }}</span>
							<Tooltip :text="`Deleted on ${date(item.expires_on, 'lll')}`">
								<span class="flex items-center gap-1" :class="item.tone.text">
									<LucideClock class="size-3.5" />
									{{ item.timeLeft }}
								</span>
							</Tooltip>
						</div>
						<div class="h-1.5 overflow-hidden rounded-full bg-surface-gray-2">
							<div
								class="h-full rounded-full transition-[width] duration-700"
								:class="item.tone.bar"
								:style="{ width: `${item.lifeLeft}%` }"
							/>
						</div>
					</template>

					<template v-else-if="item.status === 'Failed'">
						<p class="text-sm text-ink-red-4">
							We couldn't prepare this archive.
						</p>
						<p class="text-sm text-ink-gray-5">
							Try again. If it keeps failing, contact support.
						</p>
					</template>

					<template v-else>
						<p class="text-sm text-ink-gray-6">{{ item.hint }}</p>
						<div class="h-1.5 overflow-hidden rounded-full bg-surface-gray-2">
							<div
								class="indeterminate h-full w-2/5 rounded-full"
								:class="item.tone.bar"
							/>
						</div>
					</template>
				</div>

				<footer class="mt-4">
					<Button
						v-if="item.status === 'Ready'"
						class="w-full"
						variant="solid"
						:loading="downloading === item.name"
						@click="download(item)"
					>
						<template #prefix><LucideDownload class="size-4" /></template>
						Download
					</Button>
					<Button
						v-else-if="item.status === 'Failed'"
						class="w-full"
						:loading="retrying === item.name"
						@click="retry(item)"
					>
						<template #prefix><LucideRotateCw class="size-4" /></template>
						Try again
					</Button>
					<div
						v-else
						class="flex h-7 items-center justify-center gap-1.5 rounded bg-surface-gray-1 text-sm text-ink-gray-5"
					>
						<LucideMail class="size-3.5" />
						We'll email you when it's ready
					</div>
				</footer>
			</article>
		</div>
	</section>
</template>

<script setup>
import { Button, Tooltip } from 'frappe-ui'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { toast } from 'vue-sonner'
import dayjs, { dayjsLocal } from '../../../utils/dayjs'
import { bytes, date } from '../../../utils/format'
import { getToastErrorMessage } from '../../../utils/toast'
import { useSocketEvent } from '../../../utils/useSocketEvent'
import {
	ARCHIVE_LIFETIME_DAYS,
	getBackupDownloadRequests,
} from './backupDownloadRequests'

const props = defineProps({
	// The Site document resource
	site: { type: Object, required: true },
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
}
const EXPIRING_HOURS = 12
const LIFETIME_SECONDS = ARCHIVE_LIFETIME_DAYS * 24 * 3600

const requests = getBackupDownloadRequests(props.site.name)
const now = ref(dayjs())
const downloading = ref(null)
const retrying = ref(null)

const items = computed(() =>
	(requests.data || []).map((request) => ({
		...request,
		...describe(request),
	})),
)

function describe(request) {
	if (request.status !== 'Ready') {
		return {
			label: request.status,
			tone: TONES[request.status] || TONES.Pending,
			hint:
				request.status === 'Pending'
					? 'Waiting for the server to start'
					: `Putting the archive together, started ${dayjsLocal(request.creation).from(now.value)}`,
		}
	}
	const secondsLeft = Math.max(
		0,
		dayjsLocal(request.expires_on).diff(now.value, 'second'),
	)
	const expiring = secondsLeft < EXPIRING_HOURS * 3600
	return {
		label: expiring ? 'Expiring soon' : 'Ready',
		tone: expiring ? TONES.Expiring : TONES.Ready,
		size: bytes(Number(request.file_size) || 0),
		timeLeft: secondsLeft
			? `Expires in ${formatTimeLeft(secondsLeft)}`
			: 'Expired',
		lifeLeft: Math.min(100, (secondsLeft / LIFETIME_SECONDS) * 100),
	}
}

function formatTimeLeft(seconds) {
	const days = Math.floor(seconds / 86400)
	const hours = Math.floor((seconds % 86400) / 3600)
	const minutes = Math.floor((seconds % 3600) / 60)
	if (days) return `${days}d ${hours}h`
	if (hours) return `${hours}h ${minutes}m`
	return `${Math.max(minutes, 1)}m`
}

function download(item) {
	downloading.value = item.name
	props.site.getBackupDownloadRequestLink.submit(
		{ request: item.name },
		{
			onSuccess(r) {
				if (r.message) window.open(r.message)
			},
			onError(e) {
				toast.error(getToastErrorMessage(e))
			},
			onFinally() {
				downloading.value = null
			},
		},
	)
}

function retry(item) {
	retrying.value = item.name
	props.site.requestBackupDownload.submit(
		{ backup: item.site_backup, file_type: item.file_type },
		{
			onSuccess() {
				requests.reload()
			},
			onError(e) {
				toast.error(getToastErrorMessage(e))
			},
			onFinally() {
				retrying.value = null
			},
		},
	)
}

// Toast when an archive becomes ready while the page is open
watch(
	() => requests.data,
	(current, previous) => {
		const before = new Map((previous || []).map((r) => [r.name, r.status]))
		for (const request of current || []) {
			const was = before.get(request.name)
			if (request.status === 'Ready' && was && was !== 'Ready') {
				toast.success(`${request.file_type} files download is ready`)
			}
		}
	},
)

useSocketEvent('backup_download_request_update', (message) => {
	if (message?.site === props.site.name) requests.reload()
})

// Ticks the countdowns, and polls in case a realtime update is missed
let timer
onMounted(() => {
	requests.reload()
	timer = setInterval(() => {
		now.value = dayjs()
		const active = (requests.data || []).some((r) =>
			['Pending', 'Preparing'].includes(r.status),
		)
		if (active) requests.reload()
	}, 30 * 1000)
})
onUnmounted(() => clearInterval(timer))
</script>

<style scoped>
.indeterminate {
	animation: indeterminate 1.4s ease-in-out infinite;
}

@keyframes indeterminate {
	from {
		transform: translateX(-100%);
	}
	to {
		transform: translateX(250%);
	}
}

@media (prefers-reduced-motion: reduce) {
	.indeterminate {
		animation: none;
		width: 100%;
		opacity: 0.4;
	}
}
</style>
