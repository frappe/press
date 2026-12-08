import { call } from 'frappe-ui'
import { computed, reactive } from 'vue'
import dayjs from '@/utils/dayjs'

interface UsageState {
	percentUsed: number
	resetsOn: string
	loaded: boolean
}

// How much of this month's Troubleshoot limit the team has used
export const usage = reactive<UsageState>({
	percentUsed: 0,
	resetsOn: '',
	loaded: false,
})

export const limitReached = computed(
	() => usage.loaded && usage.percentUsed >= 100,
)

export const resetsOn = computed(() => dayjs(usage.resetsOn).format('D MMMM'))

export async function loadUsage() {
	const result = await call('press.api.troubleshoot.get_usage')
	Object.assign(usage, {
		percentUsed: result.percent_used,
		resetsOn: result.resets_on,
		loaded: true,
	})
}
