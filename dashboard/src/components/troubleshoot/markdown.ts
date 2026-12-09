// cspell:ignore linkify
import MarkdownIt from 'markdown-it'

// `html` stays off, so raw HTML in a reply is escaped, not rendered
const markdown = new MarkdownIt({ linkify: true, breaks: true })

export function renderMarkdown(text: string) {
	return markdown.render(text)
}
