<template>
	<div class="flex min-h-full">
		<ChatHistory @new="startOver" @open="open" />

		<div class="flex min-w-0 flex-1 flex-col">
			<Header class="sticky top-0 z-10 bg-surface-white">
				<Breadcrumbs
					:items="[{ label: 'Troubleshoot', route: '/troubleshoot' }]"
				/>
				<Button
					v-if="!conversation.isEmpty"
					class="md:hidden"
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
					You're in the team
					<template v-if="teamContext.title">
						<span class="font-medium">{{ teamContext.title }}</span>,
					</template>
					owned by <span class="font-medium">{{ teamContext.owner }}</span>.
					Troubleshoot sees and acts on this team's data only.
				</span>
			</div>

			<div v-if="!consent.loaded" class="flex-1" />
			<ConsentNotice v-else-if="!consent.agreed" />
			<div
				v-else-if="conversation.isEmpty"
				class="flex flex-1 items-center justify-center px-4 py-10"
			>
				<div class="flex w-full flex-col gap-6" :class="columnWidth">
					<div class="flex flex-col items-center gap-2 text-center">
						<h1 class="text-2xl font-semibold text-ink-gray-9">
							What's going wrong?
						</h1>
						<p class="text-base text-ink-gray-6">
							Describe the problem, and pick the site, bench or server it's on.
							Troubleshoot checks its metrics, logs and recent changes.
						</p>
					</div>
					<ChatComposer
						ref="composer"
						v-model:resource="conversation.resource"
						:allow-database="conversation.allowDatabase"
						@update:allow-database="setAllowDatabase"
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
				<div
					class="mx-auto flex w-full flex-1 flex-col gap-8 px-4 py-8"
					:class="columnWidth"
				>
					<ChatMessage
						v-for="message in conversation.messages"
						:key="message.id"
						:conversation="conversation.name"
						:message
						:layout="tweaks.layout"
						@retry="conversation.retry()"
					/>
				</div>

				<div class="sticky bottom-0 bg-surface-white px-4 pb-3 pt-2">
					<div class="mx-auto flex w-full flex-col gap-2" :class="columnWidth">
						<ChatComposer
							ref="composer"
							v-model:resource="conversation.resource"
							resource-locked
							:allow-database="conversation.allowDatabase"
							@update:allow-database="setAllowDatabase"
							placeholder="Ask a follow-up"
							:busy="conversation.isReplying || limitReached"
							@send="(text) => history.send(text)"
						/>
						<UsageMeter />
						<DataNotice />
					</div>
				</div>
			</template>
		</div>

		<TweakPanel v-if="isDev" v-model="tweaks" />
	</div>
</template>

<script setup lang="ts">
import { Breadcrumbs, Button } from 'frappe-ui'
import { computed, nextTick, ref, watch } from 'vue'
import { toast } from 'vue-sonner'
import Header from '@/components/Header.vue'
import ChatComposer from '@/components/troubleshoot/ChatComposer.vue'
import ChatHistory from '@/components/troubleshoot/ChatHistory.vue'
import ChatMessage from '@/components/troubleshoot/ChatMessage.vue'
import ConsentNotice from '@/components/troubleshoot/ConsentNotice.vue'
import { consent, loadConsent } from '@/components/troubleshoot/consent'
import type { Conversation } from '@/components/troubleshoot/conversation'
import DataNotice from '@/components/troubleshoot/DataNotice.vue'
import { history } from '@/components/troubleshoot/history'
import TweakPanel from '@/components/troubleshoot/TweakPanel.vue'
import type { Tweaks } from '@/components/troubleshoot/tweaks'
import UsageMeter from '@/components/troubleshoot/UsageMeter.vue'
import { limitReached, loadUsage } from '@/components/troubleshoot/usage'
import { getTeam } from '@/data/team'

const isDev = import.meta.env.DEV
loadConsent()
loadUsage()
const suggestions = [
	'My site has been slow since this morning',
	'Pages fail with 504 Gateway Timeout',
	'The site shows 502 Bad Gateway',
	'Background jobs are stuck in the queue',
]

const conversation = computed(() => history.active)
// Staff can switch into any team, so name the one Troubleshoot works in
const teamContext = computed(() => {
	const team = getTeam()?.doc
	if (!team?.is_desk_user) return null
	// A team's name is a random ID; its owner's email says whose data this is
	return { title: team.team_title, owner: team.user || team.name }
})
const composer = ref<InstanceType<typeof ChatComposer>>()
const tweaks = ref<Tweaks>({
	layout: 'bubbles',
	width: 'narrow',
	preview: 'live',
})
const columnWidth = computed(() =>
	tweaks.value.width === 'narrow' ? 'max-w-2xl' : 'max-w-4xl',
)

watch(() => tweaks.value.preview, showPreview)
watch(
	() => [conversation.value.id, conversation.value.messages.length],
	scrollToBottom,
	{ flush: 'post' },
)

function startOver() {
	history.start()
	nextTick(() => composer.value?.focus())
}

async function setAllowDatabase(allow: boolean) {
	try {
		await conversation.value.setAllowDatabase(allow)
	} catch (error: any) {
		toast.error(error?.messages?.join('\n') || error?.message)
	}
}

function open(past: Conversation) {
	history.open(past)
}

async function showPreview(preview: Tweaks['preview']) {
	if (preview === 'live') return history.clear()
	const { sampleConversations, samplePast } = await import(
		'@/components/troubleshoot/sampleConversation'
	)
	history.replace(samplePast(), sampleConversations[preview])
}

function scrollToBottom() {
	const container = document.getElementById('scrollContainer')
	container?.scrollTo({ top: container.scrollHeight, behavior: 'smooth' })
}
</script>
