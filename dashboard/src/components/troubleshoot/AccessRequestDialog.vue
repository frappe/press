<template>
	<Dialog v-model="open" :options="{ size: 'lg' }">
		<template #body>
			<div class="flex flex-col gap-5 p-6">
				<div class="flex items-start gap-3">
					<div
						class="flex size-9 shrink-0 items-center justify-center rounded-full bg-surface-blue-2"
					>
						<LucideShieldQuestion class="size-5 text-ink-blue-3" />
					</div>
					<div class="flex flex-col gap-1">
						<h2 class="text-lg font-semibold text-ink-gray-9">
							Troubleshoot asks to read more
						</h2>
						<p class="text-p-base text-ink-gray-6">
							To go on with its answer, Troubleshoot would like to:
						</p>
					</div>
				</div>

				<ul class="flex flex-col gap-3">
					<li
						v-for="item in items"
						:key="item.key"
						class="flex flex-col gap-2 rounded-lg border border-outline-gray-2 p-3"
					>
						<label
							v-for="line in item.lines"
							:key="line.access"
							class="flex cursor-pointer items-start gap-3"
						>
							<input
								v-model="line.allowed"
								type="checkbox"
								class="mt-0.5 size-4 shrink-0 rounded-sm border-outline-gray-4 bg-surface-white text-ink-gray-9 focus:ring-0 focus:ring-offset-0"
							/>
							<span class="flex min-w-0 flex-col gap-0.5">
								<span class="text-base leading-6 text-ink-gray-9">
									{{ line.verb }}
									<span class="break-all font-medium">{{ item.title }}</span>
								</span>
								<span class="text-p-sm text-ink-gray-5">{{ line.covers }}</span>
							</span>
						</label>
						<p
							v-if="item.reason"
							class="ml-7 flex items-start gap-1.5 text-p-sm text-ink-gray-7"
						>
							<LucideMessageCircleQuestion
								class="mt-0.5 size-3.5 shrink-0 text-ink-gray-5"
							/>
							<span>{{ item.reason }}</span>
						</p>
					</li>
				</ul>

				<p class="text-p-sm text-ink-gray-5">
					Troubleshoot only reads, and only in this chat. You can change this
					later under Access, next to the chat box. If you don't answer, it goes
					on without it in 2 minutes.
				</p>

				<div class="flex items-center justify-end gap-2">
					<Button :disabled="saving" @click="decide(false)">Not now</Button>
					<Button
						variant="solid"
						:loading="saving"
						:disabled="!anyAllowed"
						@click="decide(true)"
					>
						{{ allLines.every((line) => line.allowed) ? 'Allow' : 'Allow selected' }}
					</Button>
				</div>
			</div>
		</template>
	</Dialog>
</template>

<script setup lang="ts">
import { Button, Dialog } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { toast } from 'vue-sonner'
import { benchCovers, COVERS, loadResources, titleOf } from './access'
import type { AccessRequestRow, Conversation, Grant } from './conversation'

interface Line {
	access: 'database' | 'bench'
	verb: string
	covers: string
	allowed: boolean
}

const props = defineProps<{ conversation: Conversation }>()
const open = defineModel<boolean>({ default: false })
const saving = ref(false)
const items = ref<
	{
		key: string
		row: AccessRequestRow
		title: string
		reason?: string
		lines: Line[]
	}[]
>([])

loadResources()

// Each request opens with every asked line ticked, so Allow grants what was asked
// Each poll parses the request again; rebuilding then would tick again what the user cleared
watch(
	() => JSON.stringify(props.conversation.accessRequest),
	() => {
		items.value = (props.conversation.accessRequest ?? []).map((row) => ({
			key: `${row.resource_type}:${row.resource}`,
			row,
			title: titleOf(row.resource_type, row.resource),
			reason: row.reason,
			lines: lines(row),
		}))
	},
	{ immediate: true },
)

function lines(row: AccessRequestRow): Line[] {
	const out: Line[] = []
	if (row.database) {
		out.push({
			access: 'database',
			verb: 'Query the database of',
			covers: COVERS.database,
			allowed: true,
		})
	}
	if (row.bench) {
		const site = row.resource_type === 'Site'
		out.push({
			access: 'bench',
			verb: site
				? 'Read the logs and bench of'
				: 'Read the benches in the bench group',
			covers: benchCovers(row.resource_type),
			allowed: true,
		})
	}
	return out
}

const allLines = computed(() => items.value.flatMap((item) => item.lines))
const anyAllowed = computed(() => allLines.value.some((line) => line.allowed))

async function decide(allow: boolean) {
	const granted: Grant[] = allow
		? items.value
				.map((item) => ({
					resource_type: item.row.resource_type,
					resource: item.row.resource,
					database: item.lines.some(
						(l) => l.access === 'database' && l.allowed,
					),
					bench: item.lines.some((l) => l.access === 'bench' && l.allowed),
				}))
				.filter((grant) => grant.database || grant.bench)
		: []
	saving.value = true
	try {
		await props.conversation.answerAccessRequest(granted)
		open.value = false
	} catch (error: any) {
		toast.error(error?.messages?.join('\n') || error?.message)
	} finally {
		saving.value = false
	}
}
</script>
