<template>
	<div class="flex min-h-full">
		<!-- Staff reading a customer's chat would see their own chats beside it -->
		<ChatHistory v-if="!conversation.readOnly" @new="startOver" @open="open" />

		<div class="flex min-w-0 flex-1 flex-col">
			<Header class="sticky top-0 z-10 bg-surface-white">
				<div class="flex items-center gap-2">
					<Breadcrumbs
						:items="[{ label: 'Troubleshoot', route: '/troubleshoot' }]"
					/>
					<Badge label="Beta" theme="blue" />
				</div>
				<Button
					v-if="!conversation.isEmpty"
					:class="{ 'md:hidden': !conversation.readOnly }"
					@click="startOver"
				>
					<template #prefix><LucideSquarePen class="size-4" /></template>
					New chat
				</Button>
			</Header>

			<div
				v-if="teamContext"
				class="mx-4 mt-3 flex items-center gap-2 rounded-md bg-surface-blue-2 p-2 text-p-sm text-ink-gray-8"
			>
				<LucideInfo class="size-4 shrink-0 text-ink-blue-3" />
				<span>
					You're in the team owned by
					<span class="font-medium">{{ teamContext.owner }}</span>. Troubleshoot
					sees and acts on this team's data only.
				</span>
			</div>

			<!-- Staff reading a customer's chat agree to nothing: the notice is the customer's -->
			<div v-if="!consent.loaded && !conversation.readOnly" class="flex-1" />
			<ConsentNotice v-else-if="!consent.agreed && !conversation.readOnly" />
			<div
				v-else-if="conversation.isEmpty"
				class="flex flex-1 items-center justify-center px-4 py-10"
			>
				<div class="flex w-full max-w-2xl flex-col gap-6">
					<div class="flex flex-col items-center gap-2 text-center">
						<h1 class="text-2xl font-semibold text-ink-gray-9">
							What's going wrong?
						</h1>
						<p class="text-base leading-[1.6] text-ink-gray-6">
							Describe the problem, and pick the site, bench or server it's on.
							Troubleshoot checks its metrics, logs and recent changes.
						</p>
					</div>
					<ChatComposer
						ref="composer"
						v-model:resource="conversation.resource"
						:allow-database="conversation.allowDatabase"
						:allow-bench="conversation.allowBench"
						@update:allow-database="setAllowDatabase"
						@update:allow-bench="setAllowBench"
						:grants="conversation.grants.length"
						@open-access="accessListOpen = true"
						placeholder="My site has been slow since 11am…"
						:busy="limitReached"
						@send="(text) => history.send(text)"
					/>
					<UsageMeter />
					<DataNotice />
					<div class="flex flex-wrap justify-center gap-2">
						<Button
							v-for="suggestion in suggestions"
							:key="suggestion"
							variant="outline"
							@click="composer?.fill(suggestion)"
						>
							{{ suggestion }}
						</Button>
					</div>
				</div>
			</div>

			<template v-else>
				<!-- Same column as the composer below, so both share their edges -->
				<div class="flex-1 px-4 py-8">
					<div
						ref="column"
						class="mx-auto flex w-full max-w-2xl flex-col gap-8"
					>
						<ChatMessage
							v-for="message in conversation.messages"
							:key="message.id"
							:conversation="conversation.name"
							:read-only="conversation.readOnly"
							:message
							:access-request="conversation.accessRequest"
							@retry="conversation.retry()"
							@review-access="accessRequestOpen = true"
						/>
						<FollowUps
							v-if="
								conversation.lastAnswer?.follow_ups?.length &&
								!limitReached &&
								!conversation.readOnly
							"
							:replies="conversation.lastAnswer.follow_ups"
							@pick="send"
						/>
						<!-- After the last answer, so it never covers what the user reads -->
						<FeedbackCard
							v-if="!conversation.readOnly"
							:conversation="conversation"
						/>
					</div>
				</div>

				<div class="sticky bottom-0 bg-surface-white px-4 pb-3 pt-2">
					<!-- Shown once the user scrolls up, when the chat stops following new messages -->
					<Transition
						enter-active-class="transition duration-150 ease-out"
						enter-from-class="translate-y-1 opacity-0"
						leave-active-class="transition duration-100 ease-in"
						leave-to-class="translate-y-1 opacity-0"
					>
						<div
							v-if="!following"
							class="absolute -top-12 left-1/2 -translate-x-1/2"
						>
							<Tooltip text="Jump to the latest message">
								<Button
									variant="outline"
									class="!rounded-full bg-surface-white shadow-sm"
									label="Jump to the latest message"
									@click="follow('smooth')"
								>
									<template #icon><LucideArrowDown class="size-4" /></template>
								</Button>
							</Tooltip>
						</div>
					</Transition>
					<!-- Where the chat box would be, so staff see it wherever they scroll -->
					<div
						v-if="conversation.readOnly"
						class="mx-auto flex w-full max-w-2xl items-center gap-2 rounded-md bg-surface-amber-2 p-2 text-p-sm text-ink-gray-8"
					>
						<LucideEye class="size-4 shrink-0 text-ink-amber-3" />
						<span>
							You're reading
							<span class="font-medium">{{ conversation.owner }}</span>'s chat
							as Frappe Cloud staff. It's read-only, and this view is logged.
						</span>
					</div>
					<div v-else class="mx-auto flex w-full max-w-2xl flex-col gap-3">
						<ChatComposer
							ref="composer"
							v-model:resource="conversation.resource"
							resource-locked
							:allow-database="conversation.allowDatabase"
							:allow-bench="conversation.allowBench"
							:context="conversation.context"
							@update:allow-database="setAllowDatabase"
							@update:allow-bench="setAllowBench"
							:grants="conversation.grants.length"
							@open-access="accessListOpen = true"
							placeholder="Ask a follow-up"
							:busy="conversation.isBusy || limitReached"
							:stoppable="conversation.canStop"
							:stopping="conversation.stopping"
							@send="send"
							@stop="conversation.stop()"
						/>
						<UsageMeter />
						<DataNotice />
					</div>
				</div>
			</template>
		</div>
		<!-- Troubleshoot's own request, and the chat's whole access list the user opens -->
		<AccessRequestDialog
			v-if="!conversation.readOnly"
			v-model="accessRequestOpen"
			:conversation="conversation"
		/>
		<AccessListDialog v-model="accessListOpen" :conversation="conversation" />
	</div>
</template>

<script setup lang="ts">
import { Badge, Breadcrumbs, Button, Tooltip } from 'frappe-ui'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { toast } from 'vue-sonner'
import Header from '@/components/Header.vue'
import AccessListDialog from '@/components/troubleshoot/AccessListDialog.vue'
import AccessRequestDialog from '@/components/troubleshoot/AccessRequestDialog.vue'
import ChatComposer from '@/components/troubleshoot/ChatComposer.vue'
import ChatHistory from '@/components/troubleshoot/ChatHistory.vue'
import ChatMessage from '@/components/troubleshoot/ChatMessage.vue'
import ConsentNotice from '@/components/troubleshoot/ConsentNotice.vue'
import { consent, loadConsent } from '@/components/troubleshoot/consent'
import type { Conversation } from '@/components/troubleshoot/conversation'
import DataNotice from '@/components/troubleshoot/DataNotice.vue'
import FeedbackCard from '@/components/troubleshoot/FeedbackCard.vue'
import FollowUps from '@/components/troubleshoot/FollowUps.vue'
import { history } from '@/components/troubleshoot/history'
import { pickSuggestions } from '@/components/troubleshoot/suggestions'
import UsageMeter from '@/components/troubleshoot/UsageMeter.vue'
import { limitReached, loadUsage } from '@/components/troubleshoot/usage'
import { getTeam } from '@/data/team'
import { confirmDialog } from '@/utils/components'

loadConsent()
loadUsage()
// Troubleshoot may be off for the team; the page says so through the consent notice
history.load().catch(() => {})
// Each new chat gets a fresh pick, so the page shows more of what Troubleshoot can do
const suggestions = computed(() => history.active && pickSuggestions())

const conversation = computed(() => history.active)
// Staff can switch into any team, so name the one Troubleshoot works in
const teamContext = computed(() => {
	const team = getTeam()?.doc
	if (!team?.is_desk_user) return null
	// A team's name is a random ID; its owner's email says whose data this is
	return { owner: team.user || team.name }
})
const composer = ref<InstanceType<typeof ChatComposer>>()
const accessListOpen = ref(false)
const accessRequestOpen = ref(false)
// A request opens its dialog when it comes, and when the page opens on it. Polls bring fresh
// copies of the same request, so it's compared by content; closing leaves Review in the progress
watch(
	() => JSON.stringify(conversation.value.accessRequest),
	(request, before) => {
		// A request answered here, in another tab, or by the wait running out closes its dialog
		if (request === 'null') accessRequestOpen.value = false
		else if (request !== before && !conversation.value.readOnly)
			accessRequestOpen.value = true
	},
	{ immediate: true },
)
const route = useRoute()
const router = useRouter()
const routed = computed(() => route.params.conversation as string | undefined)

// The URL says which chat is open; without a conversation it's a new chat
watch(
	routed,
	async (name) => {
		if (!name) {
			if (history.active.name) history.start()
			return
		}
		try {
			await history.openByName(name)
		} catch (error: any) {
			toast.error(error?.messages?.join('\n') || error?.message)
			router.replace({ name: 'Troubleshoot' })
		}
	},
	{ immediate: true },
)

// A new chat gets its id with its first question, and the URL follows without a new history entry
watch(
	() => conversation.value.name,
	(name) => {
		if (name && name !== routed.value) {
			router.replace({ name: 'Troubleshoot', params: { conversation: name } })
		}
	},
)

// Opening a chat shows its end once its messages load
let jumpOnLoad = true
watch(
	() => conversation.value.id,
	() => {
		jumpOnLoad = true
	},
)
watch(
	() => [conversation.value.id, conversation.value.messages.length],
	() => {
		if (!jumpOnLoad || !conversation.value.messages.length) return
		jumpOnLoad = false
		follow('auto')
	},
	{ flush: 'post' },
)

function send(text: string) {
	history.send(text)
	nextTick(() => follow('smooth'))
}

// The chat follows new activity until the user scrolls up, and again once they're back at the end
const following = ref(true)
let lastTop = 0
function follow(behavior: ScrollBehavior) {
	following.value = true
	scrollToBottom(behavior)
}
function onScroll() {
	const container = document.getElementById('scrollContainer')
	if (!container) return
	const top = container.scrollTop
	if (container.scrollHeight - top - container.clientHeight < 80) {
		following.value = true
	} else if (top < lastTop) {
		following.value = false
	}
	lastTop = top
}
const column = ref<HTMLElement>()
// A growing answer moves the end without a scroll event
const resizes = new ResizeObserver(() => {
	if (following.value) scrollToBottom('auto')
})
watch(column, (element, previous) => {
	if (previous) resizes.unobserve(previous)
	if (element) resizes.observe(element)
})
onMounted(() =>
	document
		.getElementById('scrollContainer')
		?.addEventListener('scroll', onScroll, { passive: true }),
)
onBeforeUnmount(() => {
	resizes.disconnect()
	document
		.getElementById('scrollContainer')
		?.removeEventListener('scroll', onScroll)
})

// Back on this tab, show what other tabs asked and answered meanwhile
function onVisible() {
	if (document.visibilityState !== 'visible') return
	history.load().catch(() => {})
	conversation.value.refresh().catch(() => {})
}
onMounted(() => document.addEventListener('visibilitychange', onVisible))
onBeforeUnmount(() =>
	document.removeEventListener('visibilitychange', onVisible),
)

async function startOver() {
	if (routed.value) await router.push({ name: 'Troubleshoot' })
	else history.start()
	nextTick(() => composer.value?.focus())
}

async function setAllowDatabase(allow: boolean) {
	await showError(() => conversation.value.setAllowDatabase(allow))
}

async function setAllowBench(allow: boolean) {
	if (allow) return showError(() => conversation.value.setAllowBench(true))
	// Most diagnoses read bench code or logs, so turning it off asks first; closing keeps it on
	confirmDialog({
		title: 'Turn off Bench Access?',
		message:
			"Troubleshoot reads your bench code, log files, processes and disk usage to find what's wrong. Without them it can miss the cause, or give a less accurate diagnosis. Keep it on if your question might need them, such as errors, slow pages or failed jobs.",
		primaryAction: {
			label: 'Turn off Bench Access',
			theme: 'red',
			variant: 'solid',
			onClick: async ({ hide }: { hide: () => void }) => {
				await showError(() => conversation.value.setAllowBench(false))
				hide()
			},
		},
	})
}

async function showError(action: () => Promise<void>) {
	try {
		await action()
	} catch (error: any) {
		toast.error(error?.messages?.join('\n') || error?.message)
	}
}

function open(past: Conversation) {
	// A chat of this visit has no id until the server answers its first question
	if (!past.name) return history.open(past)
	router.push({ name: 'Troubleshoot', params: { conversation: past.name } })
}

function scrollToBottom(behavior: ScrollBehavior) {
	const container = document.getElementById('scrollContainer')
	container?.scrollTo({ top: container.scrollHeight, behavior })
}
</script>
