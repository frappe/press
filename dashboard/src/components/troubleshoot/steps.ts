// Shows a tool call as its name in words and its arguments as code: Get Document(doctype="Site", …)
export interface StepView {
	label: string
	args: string
}

const ACRONYMS: Record<string, string> = {
	cpu: 'CPU',
	sql: 'SQL',
	mariadb: 'MariaDB',
	nginx: 'NGINX',
	github: 'GitHub',
}

export function stepView(name: string, detail?: string): StepView {
	return { label: titleCase(name), args: `(${callArguments(detail)})` }
}

function titleCase(name: string): string {
	return name
		.split('_')
		.filter(Boolean)
		.map(
			(word) => ACRONYMS[word] ?? word.charAt(0).toUpperCase() + word.slice(1),
		)
		.join(' ')
}

// The model sends a tool's arguments as JSON; show them as name="value" pairs
function callArguments(detail?: string): string {
	if (!detail) return ''
	try {
		const args = JSON.parse(detail)
		if (!args || typeof args !== 'object' || Array.isArray(args)) return detail
		return Object.entries(args)
			.map(([name, value]) => `${name}=${JSON.stringify(value)}`)
			.join(', ')
	} catch {
		return detail
	}
}
