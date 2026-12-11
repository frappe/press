<template>
	<Transition
		enter-active-class="transition duration-200 ease-out"
		enter-from-class="translate-y-2 opacity-0"
		leave-active-class="transition duration-150 ease-in"
		leave-to-class="translate-y-2 opacity-0"
		@after-enter="emit('grow')"
	>
		<section
			v-if="visible"
			class="rounded-lg border border-outline-gray-2 p-4"
			aria-label="Rate this chat"
		>
			<div class="flex items-center gap-3">
				<div
					class="flex size-8 shrink-0 items-center justify-center rounded-full"
					:class="stage === 'thanks' ? 'bg-surface-green-2' : 'bg-surface-amber-1'"
				>
					<LucideCheck
						v-if="stage === 'thanks'"
						class="size-4 text-ink-green-3"
					/>
					<LucideSparkles v-else class="size-4 text-ink-amber-3" />
				</div>
				<div class="min-w-0 flex-1">
					<p class="text-base font-medium text-ink-gray-9">{{ heading }}</p>
					<p v-if="subheading" class="mt-0.5 text-p-sm text-ink-gray-5">
						{{ subheading }}
					</p>
				</div>
				<button
					type="button"
					class="-m-1 rounded p-1 text-ink-gray-4 transition-colors hover:bg-surface-gray-2 hover:text-ink-gray-8"
					aria-label="Close"
					@click="close"
				>
					<LucideX class="size-4" />
				</button>
			</div>

			<template v-if="stage !== 'thanks'">
				<div class="mt-3 flex items-center gap-0.5" @mouseleave="hovered = 0">
					<button
						v-for="star in 5"
						:key="star"
						type="button"
						class="rounded-md p-1 transition-transform duration-100 hover:scale-110 focus-visible:outline focus-visible:outline-2 focus-visible:outline-outline-gray-4 active:scale-95"
						:aria-label="`${star} ${star === 1 ? 'star' : 'stars'}`"
						:aria-pressed="star === conversation.feedback.rating"
						@mouseenter="hovered = star"
						@focus="hovered = star"
						@blur="hovered = 0"
						@click="rate(star)"
					>
						<LucideStar
							class="size-6 transition-colors duration-100"
							:class="
								star <= shown
									? 'fill-current text-ink-amber-3'
									: 'text-ink-gray-3'
							"
						/>
					</button>
					<span class="ml-2 text-sm font-medium text-ink-gray-6">
						{{ LABELS[shown] }}
					</span>
				</div>

				<div v-if="stage === 'more'" class="mt-3 flex flex-col gap-2">
					<FormControl
						v-model="text"
						type="textarea"
						:rows="3"
						:maxlength="2000"
						placeholder="What helped, or what was missing? (optional)"
					/>
					<div class="flex justify-end">
						<Button variant="solid" :loading="saving" @click="save">
							Save
						</Button>
					</div>
				</div>
			</template>
		</section>
	</Transition>
</template>

<script setup lang="ts">
import { Button, FormControl } from 'frappe-ui'
import { computed, nextTick, ref, watch } from 'vue'
import { toast } from 'vue-sonner'
import type { Conversation } from './conversation'

const props = defineProps<{ conversation: Conversation }>()
// The card and its note box open below the fold when the card ends the chat
const emit = defineEmits<{ grow: [] }>()

const LABELS = ['', 'Poor', 'Fair', 'Good', 'Very good', 'Excellent']
const THANKS_MS = 2500

// ask: stars only; more: the optional note; thanks: a moment, then done
const stage = ref<'ask' | 'more' | 'thanks' | 'done'>('ask')
const hovered = ref(0)
const text = ref('')
const saving = ref(false)

const feedback = computed(() => props.conversation.feedback)
const shown = computed(() => hovered.value || feedback.value.rating || 0)

// A chat rated on an earlier visit doesn't ask again; one rated here stays for the note
const visible = computed(
	() =>
		feedback.value.requested &&
		!feedback.value.dismissed &&
		!props.conversation.isReplying &&
		stage.value !== 'done' &&
		(stage.value !== 'ask' || feedback.value.rating === null),
)

const heading = computed(() =>
	stage.value === 'thanks'
		? 'Thanks for the feedback'
		: 'How did Troubleshoot do?',
)
const subheading = computed(() =>
	stage.value === 'thanks'
		? 'It helps us make Troubleshoot better.'
		: stage.value === 'more'
			? 'Tell us more if you like.'
			: '',
)

watch(
	() => props.conversation.id,
	() => {
		stage.value = 'ask'
		text.value = props.conversation.feedback.text
	},
	{ immediate: true },
)

async function rate(stars: number) {
	stage.value = 'more'
	nextTick(() => emit('grow'))
	try {
		await props.conversation.rate(stars)
	} catch (error: any) {
		toast.error(error?.messages?.join('\n') || "Couldn't save your rating")
	}
}

async function save() {
	// The note is optional: Save with none just closes
	if (!text.value.trim()) return thank()
	saving.value = true
	try {
		await props.conversation.saveFeedback(text.value)
		thank()
	} catch (error: any) {
		toast.error(error?.messages?.join('\n') || "Couldn't save your feedback")
	} finally {
		saving.value = false
	}
}

function thank() {
	stage.value = 'thanks'
	setTimeout(() => (stage.value = 'done'), THANKS_MS)
}

function close() {
	// Closing after rating keeps the rating; closing before it says not to ask again
	if (stage.value === 'ask' && feedback.value.rating === null) {
		props.conversation.dismissFeedback().catch(() => {})
	}
	stage.value = 'done'
}
</script>
