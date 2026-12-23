import frappe


def execute():
	"""Store the build scheduler defaults: a Single doctype does not apply its JSON defaults by itself"""
	frappe.reload_doc("press", "doctype", "press_settings")
	defaults = {
		"build_io_threshold": 0.8,
		"build_cpu_threshold": 0.85,
		"build_memory_threshold": 0.85,
		"build_ramp_window": 2,
		"build_speed_window": 24,
		"build_ramp_cost": 0.15,
		"build_affinity_window": 6,
	}
	for field, value in defaults.items():
		if not frappe.db.get_single_value("Press Settings", field):
			frappe.db.set_single_value("Press Settings", field, value)
