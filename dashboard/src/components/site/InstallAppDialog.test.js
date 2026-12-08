import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('frappe-ui', () => ({ getCachedDocumentResource: vi.fn() }));
vi.mock('vue-sonner', () => ({ toast: { promise: vi.fn() } }));
vi.mock('../../utils/components', () => ({ renderDialog: vi.fn() }));
vi.mock('../../router', () => ({ default: {} }));
vi.mock('../../utils/toast', () => ({ getToastErrorMessage: vi.fn() }));
vi.mock('../ObjectList.vue', () => ({ default: {} }));

import InstallAppDialog from './InstallAppDialog.vue';

// Mirrors ObjectList's column filter (ObjectList.vue: `column.condition(this.context)`),
// using the real isMobile() from utils/device.ts with window.innerWidth stubbed.
function visibleColumns(innerWidth) {
	vi.stubGlobal('window', { innerWidth });
	const context = {
		site: 'test-site',
		$site: { doc: {}, installApp: { loading: false } },
	};
	const options = InstallAppDialog.computed.listOptions.call(context);
	return options.columns.filter(
		(column) => !column.condition || column.condition(context),
	);
}

afterEach(() => {
	vi.unstubAllGlobals();
});

describe('InstallAppDialog columns', () => {
	it('hides Repo and Branch below 640px and keeps the Install button', () => {
		const columns = visibleColumns(375);
		const labels = columns.map((column) => column.label);
		expect(labels).not.toContain('Repo');
		expect(labels).not.toContain('Branch');

		const installColumn = columns.find((column) => column.type === 'Button');
		expect(installColumn.Button({ row: {} }).label).toBe('Install');
	});

	it('shows Repo and Branch at 640px and wider', () => {
		for (const width of [640, 1024]) {
			const labels = visibleColumns(width).map((column) => column.label);
			expect(labels).toContain('Repo');
			expect(labels).toContain('Branch');
		}
	});
});
