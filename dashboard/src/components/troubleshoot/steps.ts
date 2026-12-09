// Shows a tool call as code: list_documents(doctype="Site", …)
export interface StepView {
	label: string
	args: string
}

export function stepView(name: string, detail?: string): StepView {
	return { label: name, args: `(${callArguments(detail)})` }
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
