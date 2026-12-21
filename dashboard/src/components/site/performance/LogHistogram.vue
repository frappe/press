<template>
	<div class="mb-4 rounded border">
		<div class="flex items-center justify-between px-3 pt-2">
			<span class="text-sm text-ink-gray-6">
				Requests from {{ formatTime(start) }} to {{ formatTime(end) }}. Drag on
				the chart to zoom in.
			</span>
			<Button v-if="zoomed" label="Reset zoom" @click="$emit('reset')" />
		</div>
		<BarChart
			:key="histogram"
			:data="histogram"
			unit="requests"
			:chartTheme="statusColors"
			:loading="loading"
			:showCard="false"
			class="h-60 p-2"
			@datazoom="zoom"
		/>
	</div>
</template>

<script>
import dayjs from '../../../utils/dayjs'
import { theme } from '../../../utils/theme'
import BarChart from '../../charts/BarChart.vue'

/** Request counts by status class over time. A drag emits the picked window. */
export default {
	name: 'LogHistogram',
	props: ['histogram', 'loading', 'start', 'end', 'zoomed'],
	emits: ['zoom', 'reset'],
	components: {
		BarChart,
	},
	data() {
		return {
			statusColors: [
				theme.colors.green[500],
				theme.colors.yellow[500],
				theme.colors.red[500],
			],
		}
	},
	methods: {
		zoom({ startDate, endDate }) {
			// The chart fires several events during one drag
			clearTimeout(this._zoomTimeout)
			this._zoomTimeout = setTimeout(() => {
				// A label is the start of its bucket, so add one bucket to the end
				const [first, second] = this.histogram.labels
				const bucketWidth = second ? dayjs(second).diff(dayjs(first)) : 0
				this.$emit('zoom', {
					start: dayjs(startDate),
					end: dayjs(endDate).add(bucketWidth, 'millisecond'),
				})
			}, 500)
		},
		formatTime(time) {
			return time.format('D MMM HH:mm:ss')
		},
	},
}
</script>
