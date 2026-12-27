import { escapeHtml } from '../../utils/format'

const CUSTOM_DOMAINS_DOCS = 'https://docs.frappe.io/cloud/sites/custom-domains'

export function getPrimaryDomainBanner(site, domains) {
	if (site.host_name !== site.name) return null

	const customDomain = domains?.find(
		(row) =>
			row.domain !== site.name &&
			row.status === 'Active' &&
			!row.redirect_to_primary,
	)
	if (!customDomain) return null

	return {
		title: `Links in emails use the primary domain, <b>${escapeHtml(site.name)}</b>. Users who log in at <b>${escapeHtml(customDomain.domain)}</b> must log in again when they open these links. To use your custom domain, select <b>Set Primary</b> in its menu.`,
		dismissable: true,
		id: `${site.name}-primary-domain-hint`,
		type: 'gray',
		button: {
			label: 'Learn More',
			variant: 'outline',
			onClick: () => window.open(CUSTOM_DOMAINS_DOCS, '_blank'),
		},
	}
}
