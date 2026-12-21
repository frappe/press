import frappe

KEY = "disable_render_safe_exec"


def execute():
	# Private bench owners can set this key in bench config. Site.update_config blocks it on public benches
	frappe.db.delete("Site Config Key Blacklist", {"key": KEY})
	remove_duplicate_config_rows()


def remove_duplicate_config_rows():
	"""Each dashboard config save doubled the blacklisted rows of a group. Keep one row of the key."""
	rows = frappe.get_all(
		"Common Site Config",
		filters={"parenttype": "Release Group", "key": KEY},
		fields=["name", "parent"],
		order_by="parent asc, idx desc",
	)
	if duplicates := duplicate_row_names(rows):
		frappe.db.delete("Common Site Config", {"name": ("in", duplicates)})


def duplicate_row_names(rows: list[dict]) -> list[str]:
	# The last row by idx wins in common_site_config, so keep that one
	seen = set()
	duplicates = []
	for row in rows:
		if row["parent"] in seen:
			duplicates.append(row["name"])
		seen.add(row["parent"])
	return duplicates
