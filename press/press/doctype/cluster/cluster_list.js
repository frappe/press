frappe.listview_settings['Cluster'] = {
	onload(listview) {
		listview.page.add_inner_button(__('Create Derived Cluster'), () => {
			frappe.prompt(
				[
					{
						label: __('New Cluster Name'),
						fieldname: 'new_cluster_name',
						fieldtype: 'Data',
						reqd: 1,
					},
					{
						label: __('Derive From'),
						fieldname: 'source_cluster',
						fieldtype: 'Link',
						options: 'Cluster',
						reqd: 1,
					},
					{
						label: __('App Server Count'),
						fieldname: 'app_server_count',
						fieldtype: 'Int',
						description: __('App Server + Database Server pairs to create'),
						default: 2,
						reqd: 1,
					},
				],
				(values) => {
					frappe.db
						.insert({ doctype: 'Cluster Creation', ...values })
						.then((doc) =>
							frappe.set_route('Form', 'Cluster Creation', doc.name),
						)
				},
				__('Create Derived Cluster'),
				__('Create'),
			)
		})
	},
}
