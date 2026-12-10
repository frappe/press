// cspell:ignore linkify noopener noreferrer
import MarkdownIt from 'markdown-it'

// `html` stays off, so raw HTML in a reply is escaped, not rendered
const markdown = new MarkdownIt({ linkify: true, breaks: true })

// An image loads with no click, so text injected into a log could send data to its address
markdown.disable('image')

// A link opens in a new tab, so the chat or the consent notice stays open
markdown.renderer.rules.link_open = (tokens, index, options, _env, self) => {
	tokens[index].attrSet('target', '_blank')
	tokens[index].attrSet('rel', 'noopener noreferrer')
	return self.renderToken(tokens, index, options)
}

export function renderMarkdown(text: string) {
	return markdown.render(text)
}
