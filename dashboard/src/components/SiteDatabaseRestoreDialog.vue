<template>
	<Dialog
		v-model="showRestoreDialog"
		:disableOutsideClickToClose="true"
		:options="{ title: 'Restore' }"
	>
		<template v-slot:body-content>
			<div class="space-y-4">
				<p class="text-base">Restore your site using a previous backup.</p>
				<p class="text-sm text-ink-gray-6">
					Each file can be up to 5 GB. For larger files, use the
					<a
						class="underline"
						href="https://docs.frappe.io/cloud/sites/migrate-an-existing-site#migrate-using-fc-restore-cli"
						target="_blank"
						>FC Restore CLI</a
					>.
				</p>
				<div
					class="flex items-center rounded border border-outline-gray-1 bg-surface-gray-2 p-4 text-sm text-ink-gray-6"
				>
					<lucide-alert-triangle class="mr-4 inline-block h-6 w-6" />
					<div>
						This will overwrite all <b>data</b> & <b>apps</b> in your site with
						those from the backup
					</div>
				</div>
				<BackupFilesUploader
					ref="backupFilesUploader"
					v-model:backupFiles="selectedFiles"
					:site="this.site"
					:disableUploadButton="this.uploadingFiles"
					:onError="
						(errorMessage) => {
							this.errorMessageFromUploader = errorMessage;
							this.uploadingFiles = false;
						}
					"
					@uploadComplete="(files) => startRestore(files)"
					@abortUpload="(e) => failureHandler(e)"
				/>
				<FormControl
					label="Backup encryption key"
					type="password"
					autocomplete="new-password"
					description="Only for an encrypted backup. Copy it with Get Backup Encryption Key on the Download Backups page of the site the backup was taken from."
					v-model="backupEncryptionKey"
				/>
			</div>
			<div class="mt-3">
				<!-- Skip Failing Checkbox -->
				<input
					id="skip-failing"
					type="checkbox"
					class="h-4 w-4 rounded border-outline-gray-2 text-blue-600 focus:ring-blue-500"
					v-model="skipFailingPatches"
				/>
				<label for="skip-failing" class="ml-2 text-sm text-ink-gray-9">
					Skip failing patches (if any patch fails)
				</label>
			</div>
			<ErrorMessage
				class="mt-2"
				:message="$resources.restoreBackup.error || errorMessageFromUploader"
			/>
		</template>
		<template v-slot:actions>
			<Button
				class="w-full"
				variant="solid"
				theme="red"
				:loading="$resources.restoreBackup.loading || uploadingFiles"
				@click="() => startUploadFiles()"
			>
				{{
					uploadingFiles
						? 'Uploading Files...'
						: $resources.restoreBackup.loading
							? 'Triggering Restore...'
							: 'Upload & Restore'
				}}
			</Button>
		</template>
	</Dialog>
</template>
<script>
import { Button } from 'frappe-ui';
import BackupFilesUploader from './BackupFilesUploader.vue';
import { toast } from 'vue-sonner';

export default {
	name: 'SiteDatabaseRestoreDialog',
	props: {
		site: {
			type: String,
			required: true,
		},
	},
	components: {
		BackupFilesUploader,
		Button,
	},
	data() {
		return {
			showRestoreDialog: true,
			selectedFiles: {
				database: null,
				public: null,
				private: null,
				config: null,
			},
			skipFailingPatches: false,
			backupEncryptionKey: '',
			errorMessageFromUploader: '',
			uploadingFiles: false,
		};
	},
	methods: {
		async startUploadFiles() {
			this.errorMessageFromUploader = '';
			this.uploadingFiles = true;
			const success = await this.$refs.backupFilesUploader.uploadFiles();
			if (!success) {
				this.uploadingFiles = false;
			}
			if (this.$refs.backupFilesUploader.isAllFilesUploaded()) {
				this.startRestore(this.selectedFiles);
			}
		},
		startRestore(files) {
			this.uploadingFiles = false;
			if (files) {
				this.selectedFiles = files;
			}
			this.$resources.restoreBackup.submit({
				name: this.site,
				files: this.selectedFiles,
				skip_failing_patches: this.skipFailingPatches,
				backup_encryption_key: this.backupEncryptionKey || null,
			});
		},
		failureHandler(e) {
			if (e) return;
			this.uploadingFiles = false;
			this.errorMessageFromUploader =
				'Failed to upload files. Please try again.';
			this.showRestoreDialog = false;
			toast.error(this.errorMessageFromUploader);
		},
	},
	resources: {
		restoreBackup() {
			return {
				url: 'press.api.site.restore',
				onSuccess() {
					this.selectedFiles = {};
					this.$router.push({
						name: 'Site Jobs',
						params: { name: this.site },
					});
					this.showRestoreDialog = false;
					this.$toast.success('Restoration triggered successfully.');
				},
			};
		},
	},
	computed: {
		filesUploaded() {
			return this.selectedFiles.database;
		},
	},
};
</script>
