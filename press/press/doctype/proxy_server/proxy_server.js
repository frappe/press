// Copyright (c) 2020, Frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on('Proxy Server', {
	refresh: function (frm) {
		press.add_console_button(frm)
		;[
			[
				__('Ping Agent'),
				'ping_agent',
				false,
				frm.doc.is_server_setup,
				__('Ping'),
			],
			[__('Ping Ansible'), 'ping_ansible', true, undefined, __('Ping')],
			[
				__('Ping Ansible Unprepared'),
				'ping_ansible_unprepared',
				true,
				undefined,
				__('Ping'),
			],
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
				__('Install Wazuh Agent'),
				'install_wazuh_agent',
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
				__('Prepare Server'),
				'prepare_server',
				true,
				!frm.doc.is_server_setup,
				__('Setup'),
			],
			[
				__('Setup Server'),
				'setup_server',
				true,
				!frm.doc.is_server_setup,
				__('Setup'),
			],
			[__('Get Static IP'), 'get_static_ip', false, undefined, __('Network')],
			[
				__('Setup SSH Proxy'),
				'setup_ssh_proxy',
				true,
				frm.doc.ssh_certificate_authority && !frm.doc.is_ssh_proxy_setup,
				__('Setup'),
			],
			[
				__('Renew SSH Host Certificate'),
				'renew_ssh_host_certificate',
				true,
				frm.doc.ssh_certificate_authority && frm.doc.is_ssh_proxy_setup,
				__('Setup'),
			],
			[
				__('Setup ProxySQL'),
				'setup_proxysql',
				true,
				!frm.doc.is_proxysql_setup,
				__('Setup'),
			],
			[
				__('Setup ProxySQL Monitor'),
				'setup_proxysql_monitor',
				true,
				frm.doc.is_proxysql_setup,
				__('Setup'),
			],
			[
				__('Show Agent Password'),
				'show_agent_password',
				false,
				frm.doc.is_server_setup,
				__('Agent'),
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
				__('Reload NGINX'),
				'reload_nginx',
				true,
				frm.doc.is_server_setup,
				__('Network'),
			],
			[__('Create Image'), 'create_image', true, frm.doc.status == 'Active'],
			[
				__('Setup Replication'),
				'setup_replication',
				true,
				frm.doc.is_server_setup &&
					!frm.doc.is_primary &&
					!frm.doc.is_replication_setup,
				__('Replication'),
			],
			[
				__('Execute Pre Failover Tasks'),
				'pre_failover_tasks',
				true,
				frm.doc.is_server_setup && !frm.doc.is_primary,
				__('Replication'),
			],
			[
				__('Trigger Failover'),
				'trigger_failover',
				true,
				frm.doc.is_server_setup &&
					!frm.doc.is_primary &&
					frm.doc.is_replication_setup,
				__('Replication'),
			],
			[__('Archive'), 'archive', true, frm.doc.status !== 'Archived'],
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
				__('Setup Wireguard'),
				'setup_wireguard',
				true,
				undefined,
				__('Network'),
			],
			[
				__('Reload Wireguard'),
				'reload_wireguard',
				true,
				undefined,
				__('Network'),
			],
			[
				__('Reboot with serial console'),
				'reboot_with_serial_console',
				true,
				frm.doc.virtual_machine,
			],
			[
				__('Setup User SSH Certificate'),
				'setup_user_ssh_certificate',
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
								() =>
									frm.call(method).then((r) => {
										if (r.message) {
											frappe.msgprint(r.message)
										} else {
											frm.refresh()
										}
									}),
							)
						} else {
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
			frm.add_custom_button(
				__('Update Memory Limits'),
				() => {
					let process_options = ['', 'nginx', 'filebeat']
					frm.doc.is_proxysql_setup && process_options.push('proxysql')
					frm.doc.is_ssh_proxy_setup && process_options.push('ssh')

					const dialog = new frappe.ui.Dialog({
						title: 'Set Memory Limits',
						fields: [
							{
								fieldname: 'process_table',
								fieldtype: 'Table',
								label: 'Processes',
								reqd: 1,
								description: 'Use -1 for unsetting limits',
								in_place_edit: true,
								data: [],
								fields: [
									{
										fieldname: 'process',
										fieldtype: 'Select',
										label: 'Process',
										in_list_view: 1,
										columns: 4,
										options: process_options.join('\n'),
										reqd: 1,
									},
									{
										fieldname: 'memory_high',
										fieldtype: 'Int',
										label: 'Memory High (MB)',
										in_list_view: 1,
										reqd: 1,
										columns: 3,
									},
									{
										fieldname: 'memory_max',
										fieldtype: 'Int',
										label: 'Memory Max (MB)',
										in_list_view: 1,
										reqd: 1,
										columns: 5,
									},
								],
							},
						],
						primary_action_label: 'Update',
						primary_action(values) {
							frm
								.call('set_memory_limits', { limits: values.process_table })
								.then((r) => {
									frappe.show_alert(r.message)
									dialog.hide()
								})
						},
					})
					dialog.show()

					frm.call('get_memory_limits').then((r) => {
						if (r.message) {
							r.message.forEach((limit) => {
								dialog.fields_dict.process_table.df.data.push({
									process: limit.process,
									memory_high: limit.memory_high,
									memory_max: limit.memory_max,
								})
							})
						}
						dialog.fields_dict.process_table.grid.refresh()
					})
				},
				__('Actions'),
			)
		}
	},

	hostname: function (frm) {
		press.set_hostname_abbreviation(frm)
	},
})
