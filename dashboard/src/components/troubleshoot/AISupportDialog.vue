<template>
	<Dialog v-model="show" :options="{ size: 'md' }">
		<template #body>
			<div class="flex flex-col gap-5 p-6">
				<div
					class="flex size-10 items-center justify-center rounded-full bg-surface-gray-2"
				>
					<LucideSparkles class="size-5 text-ink-gray-8" />
				</div>

				<div class="flex flex-col gap-2">
					<h2 class="text-xl font-semibold text-ink-gray-9">
						Have you tried our AI support agent?
					</h2>
					<p class="text-base leading-6 text-ink-gray-7">
						Get answers in minutes instead of waiting on a ticket. The agent
						works with your sites, benches and servers directly, so it can tell
						you what's going wrong and what to do next.
					</p>
				</div>

				<div class="flex justify-end gap-2">
					<Button @click="goToSupport">Go to Support</Button>
					<Button variant="solid" @click="tryNow">
						<template #prefix><LucideSparkles class="size-4" /></template>
						Try now
					</Button>
				</div>
			</div>
		</template>
	</Dialog>
</template>

<script setup lang="ts">
import { Button, Dialog } from 'frappe-ui'
import { ref } from 'vue'
import { useRouter } from 'vue-router'

const props = defineProps<{ openSupport: () => void }>()

const router = useRouter()
const show = ref(true)

function tryNow() {
	show.value = false
	router.push({ name: 'Troubleshoot' })
}

function goToSupport() {
	show.value = false
	props.openSupport()
}
</script>
