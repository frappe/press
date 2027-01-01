<template>
	<Dialog
		:options="{
			title: 'Restore from an existing site',
		}"
		v-model="showRestoreDialog"
	>
		<template #body-content>
			<div
				class="mb-6 flex items-center rounded border border-outline-gray-1 bg-surface-gray-2 p-4 text-sm text-ink-gray-6"
			>
				<lucide-alert-triangle class="mr-4 inline-block h-6 w-6" />
				<div>
					This will overwrite the current <b>data</b> & <b>apps</b> in your site
					with those from the backup
				</div>
			</div>
			<div class="space-y-4">
				<FormControl label="Site URL" v-model="siteURL" />
				<FormControl label="Email" v-model="email" />
				<FormControl label="Password" type="password" v-model="password" />
				<div class="flex text-base" v-if="$resources.getBackupLinks.data">
					<GreenCheckIcon class="mr-2 w-4" />
					Found latest backups from {{ fetchedBackupFileTimestamp }}
				</div>
				<Button
					v-else
					@click="$resources.getBackupLinks.submit()"
					:loading="$resources.getBackupLinks.loading"
				>
					Get Backups
				</Button>
				<FormControl
					label="Backup encryption key"
					type="password"
					autocomplete="new-password"
					description="Only for an encrypted backup. Copy it with Get Backup Encryption Key on the Download Backups page of the site the backup was taken from."
					v-model="backupEncryptionKey"
				/>
			</div>
			<div class="mt-3">
				<FormControl
					label="Skip failing patches (if any patch fails)"
					type="checkbox"
					v-model="skipFailingPatches"
				/>
			</div>
			<ErrorMessage
				class="mt-2"
				:message="
					$resources.restoreBackup.error || $resources.getBackupLinks.error
				"
			/>
		</template>
		<template #actions>
			<Button
				class="w-full"
				label="Restore"
				variant="solid"
				theme="red"
				:loading="$resources.restoreBackup.loading"
				:disabled="!$resources.getBackupLinks.data"
				@click="$resources.restoreBackup.submit"
			/>
		</template>
	</Dialog>
</template>
<script>
import { date } from '../../utils/format';
import { DashboardError } from '../../utils/error';

export default {
	name: 'SiteDatabaseRestoreDialog',
	props: {
		site: {
			type: String,
			required: true,
		},
	},
	data() {
		return {
			siteURL: '',
			email: '',
			password: '',
			selectedFiles: {
				database: null,
				public: null,
				private: null,
			},
			showRestoreDialog: true,
			skipFailingPatches: false,
			backupEncryptionKey: '',
		};
	},
	resources: {
		getBackupLinks() {
			return {
				url: 'press.api.site.get_backup_links',
				params: {
					url: this.siteURL,
					email: this.email,
					password: this.password,
				},
				validate() {
					if (!this.siteURL) {
						throw new DashboardError('Site URL is required');
					}
					if (!this.email) {
						throw new DashboardError('Email is required');
					}
					if (!this.password) {
						throw new DashboardError('Password is required');
					}
				},
				onSuccess(remoteFiles) {
					for (let file of remoteFiles) {
						this.selectedFiles[file.type] = file.remote_file;
					}
				},
			};
		},
		restoreBackup() {
			return {
				url: 'press.api.site.restore',
				params: {
					name: this.site,
					files: this.selectedFiles,
					skip_failing_patches: this.skipFailingPatches,
					backup_encryption_key: this.backupEncryptionKey || null,
				},
				validate() {
					if (!this.selectedFiles.database) {
						throw new DashboardError(
							'Something went wrong while fetching the backups from the site',
						);
					}
				},
				onSuccess() {
					this.siteURL = '';
					this.email = '';
					this.password = '';
					this.backupEncryptionKey = '';
					this.showRestoreDialog = false;

					this.$router.push({
						name: 'Site Jobs',
						params: { name: this.site },
					});
				},
			};
		},
	},
	computed: {
		fetchedBackupFileTimestamp() {
			if (!this.$resources.getBackupLinks.data) return '';

			let backup = this.$resources.getBackupLinks.data[0];
			let timestamp_string = backup.file_name
				.split('-')[0]
				.split('_')
				.join('T');

			return date(timestamp_string);
		},
	},
};
</script>
