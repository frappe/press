<template>
	<PerformanceReport
		title="Request Log Report"
		:site="name"
		:reportOptions="requestLogsOptions"
	>
		<LogHistogram
			:histogram="$resources.histogram.data"
			:loading="$resources.histogram.loading"
			:start="start"
			:end="end"
			:zoomed="zoomed"
			@zoom="zoom"
			@reset="setDay(date)"
		/>
	</PerformanceReport>
</template>

<script>
import dayjs from '../../../utils/dayjs'
import LogHistogram from './LogHistogram.vue'
import PerformanceReport from './PerformanceReport.vue'

export default {
	name: 'SiteRequestLogs',
	props: ['name'],
	components: {
		LogHistogram,
		PerformanceReport,
	},
	data() {
		const today = dayjs().format('YYYY-MM-DD')
		return {
			date: today,
			sort: 'CPU Time (Descending)',
			start: dayjs(today).startOf('day'),
			end: dayjs(today).endOf('day'),
			zoomed: false,
		}
	},
	resources: {
		logs() {
			return {
				url: 'press.api.analytics.request_logs',
				params: {
					site: this.name,
					timezone: dayjs.tz.guess(),
					sort: this.sort,
					date: this.date,
					start_time: this.start.toISOString(),
					end_time: this.end.toISOString(),
				},
				auto: true,
				initialData: [],
			}
		},
		histogram() {
			return {
				url: 'press.api.log_histogram.request_logs',
				params: {
					name: this.name,
					timezone: dayjs.tz.guess(),
					start: this.start.toISOString(),
					end: this.end.toISOString(),
				},
				auto: true,
				initialData: { labels: [], datasets: [] },
			}
		},
	},
	computed: {
		requestLogsOptions() {
			return {
				data: () =>
					(this.$resources.logs.data || []).map((log) => ({
						...log,
						time: dayjs(log.timestamp).format('HH:mm:ss z'),
						method: log.request.method,
						path: log.request.path,
						status: log.request.status_code,
						cpu_time: log.duration / 1000000,
					})),
				isLoading: () => this.$resources.logs.loading,
				updateFilters: (filters) => {
					if ('sort' in filters) this.sort = filters.sort
					if ('date' in filters) this.setDay(filters.date)
				},
				columns: [
					{ label: 'Time', fieldname: 'time', width: 1 },
					{ label: 'Method', fieldname: 'method', width: 0.5 },
					{ label: 'Path', fieldname: 'path', width: 2, class: 'font-mono' },
					{
						label: 'Status Code',
						fieldname: 'status',
						width: 0.5,
						align: 'right',
					},
					{
						label: 'CPU Time (seconds)',
						fieldname: 'cpu_time',
						width: 1,
						class: 'text-ink-gray-6',
						align: 'right',
						format: (value) => value.toFixed(2),
					},
				],
				filterControls: () => [
					{
						type: 'select',
						label: 'Sort',
						fieldname: 'sort',
						class: !this.$isMobile ? 'w-48' : '',
						options: [
							'Time (Ascending)',
							'Time (Descending)',
							'CPU Time (Descending)',
						],
						default: 'CPU Time (Descending)',
					},
					{
						type: 'date',
						label: 'Date',
						fieldname: 'date',
						class: !this.$isMobile ? 'w-48' : '',
						default: this.date,
					},
				],
			}
		},
	},
	methods: {
		setDay(date) {
			this.date = date
			this.start = dayjs(date).startOf('day')
			this.end = dayjs(date).endOf('day')
			this.zoomed = false
		},
		zoom({ start, end }) {
			this.start = start
			this.end = end
			this.zoomed = true
		},
	},
}
</script>
