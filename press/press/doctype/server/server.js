// Copyright (c) 2019, Frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on('Server', {
	onload: (frm) => {
		frm.set_query('proxy_server', () => {
			return {
				filters: {
					status: 'Active',
					is_server_setup: 1,
					exclude_from_auto_selection: 0,
				},
			}
		})
	},
	refresh: function (frm) {
		press.add_console_button(frm)
		frm.add_web_link(
			`/dashboard/servers/${frm.doc.name}`,
			__('Visit Dashboard'),
		)
		frm.add_custom_button(
			__('Transfer to Team'),
			() => press.new_team_change(frm.doc.team, 'Specific Resources', frm.doc),
			__('Actions'),
		)

		const ping_actions = [
			[__('Ping Agent'), 'ping_agent', false, frm.doc.is_server_setup],
			[
				__('Ping Agent (Job)'),
				'ping_agent_job',
				false,
				frm.doc.is_server_setup,
			],
			[__('Ping Ansible'), 'ping_ansible', true, !frm.doc.is_server_prepared],
			[
				__('Ping Ansible Unprepared'),
				'ping_ansible_unprepared',
				true,
				!frm.doc.is_server_prepared,
			],
		]

		for (const [label, method, confirm, condition] of ping_actions) {
			if (!condition || typeof condition === 'undefined') {
				continue
			}

			async function callback() {
				if (confirm && !(await frappe_confirm(label))) {
					return
				}

				const res = await frm.call(method)
				if (res.message && method == 'ping_agent_job') {
					frappe.msgprint(
						`Agent Job <a href="/app/agent-job/${res?.message}">${res?.message}</a> created.`,
					)
				} else if (res.message) {
					frappe.msgprint(res.message)
				} else {
					frm.refresh()
				}
			}

			frm.add_custom_button(label, callback, __('Ping'))
		}

		;[
			[
				__('Update Agent'),
				'update_agent',
				true,
				frm.doc.is_server_setup,
				__('Agent'),
			],
			[
				__('Update Agent Ansible'),
				'update_agent_ansible',
				true,
				frm.doc.is_server_setup,
				__('Agent'),
			],
			[
				__('Restore Truncated Configs'),
				'restore_truncated_configs_ansible',
				true,
				frm.doc.is_server_setup,
				__('Actions'),
			],
			[
				__('Copy SSH Command'),
				() =>
					frm
						.call('get_ssh_command')
						.then((r) => frappe.utils.copy_to_clipboard(r.message)),
				false,
			],
			[__('Get Static IP'), 'get_static_ip', false, undefined, __('Network')],
			[
				__('Add public IP'),
				() => {
					const dialog = new frappe.ui.Dialog({
						title: __('Add Public IP'),
						fields: [
							{
								fieldtype: 'Check',
								fieldname: 'auto_assign',
								label: __('Assign New Primary IP'),
								default: 1,
								onchange() {
									const auto_assign = dialog.get_value('auto_assign')
									dialog.set_df_property('primary_ip', 'hidden', auto_assign)
									dialog.set_df_property('primary_ip', 'reqd', !auto_assign)
									dialog.refresh()
								},
							},
							{
								fieldtype: 'Data',
								fieldname: 'primary_ip',
								label: __('Primary IP'),
								description: __('Existing detached Hetzner Primary IP'),
								hidden: 1,
							},
						],
					})

					dialog.set_primary_action(__('Add Public IP'), (values) => {
						if (!values.auto_assign && !values.primary_ip) {
							frappe.msgprint(__('Please enter a Primary IP.'))
							return
						}

						frm.call(
							'add_hetzner_public_ip',
							{
								primary_ip: values.auto_assign ? null : values.primary_ip,
							},
							() => {
								dialog.hide()
								frm.reload_doc()
							},
						)
					})

					dialog.show()
				},
				false,
				frm.doc.is_server_setup &&
					frm.doc.provider === 'Hetzner' &&
					!frm.doc.ip,
				__('Network'),
			],
			[
				__('Update DNS Record'),
				'create_dns_record',
				true,
				undefined,
				__('Network'),
			],
			[
				__('Setup PySpy'),
				'setup_pyspy',
				false,
				frm.doc.is_server_setup && !frm.doc.is_pyspy_setup,
				__('Setup'),
			],
			[
				__('Setup Agent Volume'),
				'setup_agent_volume',
				true,
				frm.doc.is_server_setup && !frm.doc.has_data_volume,
				__('Setup'),
			],
			[
				__('Prepare Server'),
				'prepare_server',
				true,
				!frm.doc.is_server_prepared,
				__('Setup'),
			],
			[
				__('Setup Server'),
				'setup_server',
				true,
				!frm.doc.is_server_setup,
				__('Setup'),
			],
			[
				__('Setup Unified Server'),
				'setup_unified_server',
				true,
				// Only before setup: on a server in use, the play moves the agent without waiting for agent jobs
				frm.doc.is_unified_server && !frm.doc.is_server_setup,
				__('Setup'),
			],
			[
				__('Add to Proxy'),
				'add_upstream_to_proxy',
				true,
				frm.doc.is_server_setup && !frm.doc.is_upstream_setup,
				__('Network'),
			],
			[
				__('Setup Replication'),
				'setup_replication',
				true,
				frm.doc.is_server_setup &&
					!frm.doc.is_primary &&
					!frm.doc.is_replication_setup,
				__('Setup'),
			],
			[
				__('Setup Rename'),
				'rename_server',
				true,
				frm.doc.is_server_setup &&
					frm.doc.is_server_prepared &&
					!frm.doc.is_server_renamed,
				__('Setup'),
			],
			[
				__('Fetch Keys'),
				'fetch_keys',
				false,
				frm.doc.is_server_setup &&
					(!frm.doc.frappe_public_key || !frm.doc.root_public_key),
				__('Setup'),
			],
			[
				__('Update TLS Certificate'),
				'update_tls_certificate',
				true,
				undefined,
				__('Network'),
			],
			[
				__('Auto Scale Workers'),
				'auto_scale_workers',
				true,
				frm.doc.status == 'Active' &&
					frm.doc.is_primary &&
					frm.doc.is_server_setup,
			],
			[
				__('Cleanup Unused Files'),
				'cleanup_unused_files',
				true,
				frm.doc.status == 'Active' && frm.doc.is_server_setup,
			],
			[
				__('Force Cleanup Unused Files'),
				'force_cleanup_unused_files',
				true,
				frm.doc.status == 'Active' && frm.doc.is_server_setup,
			],
			[__('Create Image'), 'create_image', true, frm.doc.status == 'Active'],
			[__('Archive'), 'archive', true, frm.doc.status !== 'Archived'],
			[
				__('Agent Setup Proxy IP'),
				'agent_set_proxy_ip',
				false,
				frm.doc.is_server_setup,
				__('Agent'),
			],
			[
				__('Setup Agent Sentry'),
				'setup_agent_sentry',
				false,
				frm.doc.is_server_setup,
				__('Agent'),
			],
			[
				__('Start Active Benches'),
				'start_active_benches',
				true,
				frm.doc.is_server_setup,
			],
			[
				__('Show Agent Password'),
				'show_agent_password',
				false,
				frm.doc.is_server_setup,
				__('Agent'),
			],
			[
				__('Show Agent Version'),
				'show_agent_version',
				false,
				frm.doc.is_server_setup,
				__('Agent'),
			],
			[
				__('Setup Standalone'),
				'setup_standalone',
				false,
				frm.doc.is_server_setup &&
					frm.doc.is_standalone &&
					!frm.doc.is_standalone_setup,
				__('Setup'),
			],
			[
				__('Fetch Security Updates'),
				'fetch_security_updates',
				false,
				frm.doc.is_server_setup,
			],
			[
				__('Configure SSH logging'),
				'configure_ssh_logging',
				false,
				frm.doc.is_server_setup,
				__('Setup'),
			],
			[
				__('Reset Usage for all sites'),
				'reset_sites_usage',
				true,
				frm.doc.is_server_setup,
			],
			[
				__('Reboot with serial console'),
				'reboot_with_serial_console',
				true,
				frm.doc.provider === 'AWS EC2',
			],
			[
				__('Enable Public Bench and Site Creation'),
				'enable_for_new_benches_and_sites',
				true,
				frm.doc.virtual_machine,
			],
			[
				__('Disable Public Bench and Site Creation'),
				'disable_for_new_benches_and_sites',
				true,
				frm.doc.virtual_machine,
			],
			[
				__('Mount Volumes'),
				'mount_volumes',
				true,
				frm.doc.virtual_machine && frm.doc.mounts,
			],
			[
				__('Collect ARM Images'),
				'collect_arm_images',
				true,
				frm.doc.virtual_machine &&
					frm.doc.status === 'Active' &&
					frm.doc.platform === 'x86_64',
			],
			[__('Scale Up'), 'scale_up', true, !frm.doc.scaled_up],
			[__('Scale Down'), 'scale_down', true, frm.doc.scaled_up],
			[
				__('Install Wazuh Agent'),
				'install_wazuh_agent',
				true,
				frm.doc.is_server_setup,
				__('Setup'),
			],
			[
				__('Install Build Server Egress Probe'),
				'install_build_server_egress_probe',
				true,
				frm.doc.is_server_setup,
				__('Setup'),
			],
			[
				__('Uninstall Wazuh Agent'),
				'uninstall_wazuh_agent',
				true,
				frm.doc.is_server_setup && frm.doc.is_wazuh_agent_installed,
				__('Setup'),
			],
			[
				__('Setup Fail2ban'),
				'setup_fail2ban',
				true,
				frm.doc.is_server_setup,
				__('Setup'),
			],
			[
				__('Remove Fail2ban'),
				'remove_fail2ban',
				true,
				frm.doc.is_server_setup,
				__('Setup'),
			],
			[
				__('Setup IP Blocklist'),
				'setup_ip_blocklist',
				true,
				frm.doc.is_server_setup,
				__('Setup'),
			],
			[
				__('Remove IP Blocklist'),
				'remove_ip_blocklist',
				true,
				frm.doc.is_server_setup,
				__('Setup'),
			],
			[
				__('Setup Auditd'),
				'setup_auditd',
				true,
				frm.doc.is_server_setup,
				__('Setup'),
			],
			[
				__('Set Additional Config'),
				'set_additional_config',
				true,
				frm.doc.is_server_setup,
				__('Setup'),
			],
			[
				__('Setup Wildcard Hosts'),
				'setup_wildcard_hosts',
				true,
				frm.doc.is_server_setup && frm.doc.is_standalone_setup,
				__('Network'),
			],
			[
				__('Install NAT iptables'),
				'install_nat_iptables',
				true,
				frm.doc.is_server_setup && frm.doc.nat_server,
				__('Network'),
			],
			[
				__('Remove NAT iptables'),
				'remove_nat_iptables',
				true,
				frm.doc.is_server_setup && !frm.doc.nat_server,
				__('Network'),
			],
			[
				__('Migrate to Cgroup V2'),
				'migrate_to_cgroup_v2',
				true,
				frm.doc.is_server_setup,
				__('Setup'),
			],
		].forEach(([label, method, confirm, condition, group]) => {
			if (typeof condition === 'undefined' || condition) {
				frm.add_custom_button(
					label,
					() => {
						if (confirm) {
							frappe.confirm(
								`Are you sure you want to ${label.toLowerCase()}?`,
								() => {
									if (typeof method === 'function') {
										method()
										return
									}
									frm.call(method).then((r) => {
										if (r.message) {
											frappe.msgprint(r.message)
										} else {
											frm.refresh()
										}
									})
								},
							)
						} else {
							if (typeof method === 'function') {
								method()
								return
							}
							frm.call(method).then((r) => {
								if (r.message) {
									frappe.msgprint(r.message)
								} else {
									frm.refresh()
								}
							})
						}
					},
					__(group || 'Actions'),
				)
			}
		})

		if (frm.doc.is_server_setup) {
			if (frm.doc.is_primary) {
				frm.add_custom_button(
					'Setup Secondary Server',
					() => {
						frappe.prompt(
							[
								{
									fieldtype: 'Link',
									fieldname: 'server_plan',
									label: __('Server Plan'),
									options: 'Server Plan',
									reqd: 1,
								},
							],
							({ server_plan }) => {
								frm
									.call('setup_secondary_server', {
										server_plan: server_plan,
									})
									.then((r) => {
										frm.refresh()
									})
							},
						)
					},
					__('Actions'),
				)
			}

			frm.add_custom_button(
				__('Increase Swap'),
				() => {
					const dialog = new frappe.ui.Dialog({
						title: __('Increase Swap'),
						fields: [
							{
								fieldtype: 'Int',
								label: __('Swap Size (GB)'),
								description: __('Add additional swap'),
								fieldname: 'swap_size',
								default: 4,
							},
						],
					})

					dialog.set_primary_action(__('Increase Swap'), (args) => {
						frm.call('increase_swap', args).then(() => {
							dialog.hide()
							frm.refresh()
						})
					})
					dialog.show()
				},
				__('Actions'),
			)
			frm.add_custom_button(
				__('Reset Swap'),
				() => {
					const dialog = new frappe.ui.Dialog({
						title: __('Swap Size'),
						fields: [
							{
								fieldtype: 'Int',
								label: __('Swap Size (GB)'),
								description: __(
									'This will reset swap space to specified size. 0 or empty to remove all.',
								),
								fieldname: 'swap_size',
								default: 1,
							},
						],
					})

					dialog.set_primary_action(__('Reset Swap'), (args) => {
						frm.call('reset_swap', args).then(() => {
							dialog.hide()
							frm.refresh()
						})
					})
					dialog.show()
				},
				__('Actions'),
			)
			if (!frm.doc.has_data_volume) {
				frm.add_custom_button(
					__('Reset Agent Volume'),
					() => {
						const dialog = new frappe.ui.Dialog({
							title: __('Reset Agent Volume'),
							fields: [
								{
									fieldtype: 'Float',
									label: __('Size (GB)'),
									description: __(
										'New size of the agent volume. To grow it, the agent keeps running. To shrink it, the agent stops for a few seconds.',
									),
									fieldname: 'size',
									default: 5,
									reqd: 1,
								},
							],
						})

						dialog.set_primary_action(__('Reset Agent Volume'), (args) => {
							frm.call('reset_agent_volume', args).then(() => {
								dialog.hide()
								frm.refresh()
							})
						})
						dialog.show()
					},
					__('Actions'),
				)
			}

			frm.add_custom_button(
				__('Snapshot Both Servers'),
				() => {
					const dialog = new frappe.ui.Dialog({
						title: __('Snapshot Both Servers'),
						fields: [
							{
								fieldtype: 'Check',
								label: 'Consistent Snapshot',
								description:
									'This will stop the running services during snapshot creation.',
								fieldname: 'consistent',
								default: 1,
							},
						],
					})

					dialog.set_primary_action(__('Submit'), (args) => {
						frm.call('create_snapshot', args).then(() => {
							dialog.hide()
							frm.refresh()
						})
					})
					dialog.show()
				},
				__('Actions'),
			)
		}
	},

	hostname: function (frm) {
		press.set_hostname_abbreviation(frm)
	},
})

async function frappe_confirm(label) {
	return new Promise((r) => {
		frappe.confirm(
			`Are you sure you want to ${label.toLowerCase()}?`,
			() => r(true),
			() => r(false),
		)
	})
}
