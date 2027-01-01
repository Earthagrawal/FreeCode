import { connectTerminalTools } from './terminalTools.js';
// V3 embeds the Code OSS web entry point, including its original Explorer,
// editor groups, diff editor, text file models and command/keybinding services.
import { create, commands, URI } from '../workbench/src/vs/workbench/workbench.web.main.internal.js';
import { CommandsRegistry } from '../workbench/src/vs/platform/commands/common/commands.js';
import { dirname } from '../workbench/src/vs/base/common/resources.js';
import { IWorkspaceTrustManagementService } from '../workbench/src/vs/platform/workspace/common/workspaceTrust.js';
import { IConfigurationService, ConfigurationTarget } from '../workbench/src/vs/platform/configuration/common/configuration.js';
import { IEditorService } from '../workbench/src/vs/workbench/services/editor/common/editorService.js';
import { IStatusbarService, StatusbarAlignment } from '../workbench/src/vs/workbench/services/statusbar/browser/statusbar.js';
import { IWorkbenchLayoutService, Parts } from '../workbench/src/vs/workbench/services/layout/browser/layoutService.js';
import { IWorkingCopyService } from '../workbench/src/vs/workbench/services/workingCopy/common/workingCopyService.js';
import { ILifecycleService } from '../workbench/src/vs/workbench/services/lifecycle/common/lifecycle.js';
import { connectCodeRunner } from './runCode.js';
import { currentMount, MountProvider } from './provider.js';
import { Registry } from '../workbench/src/vs/platform/registry/common/platform.js';
import { SyncDescriptor } from '../workbench/src/vs/platform/instantiation/common/descriptors.js';
import { Extensions, IViewContainersRegistry, IViewsRegistry, ViewContainerLocation, WindowEnablement } from '../workbench/src/vs/workbench/common/views.js';
import { ViewPane } from '../workbench/src/vs/workbench/browser/parts/views/viewPane.js';
import { ViewPaneContainer } from '../workbench/src/vs/workbench/browser/parts/views/viewPaneContainer.js';

interface Dashboard extends Window {
	domCaptureState(): boolean | undefined;
	toggleDomCapture(): void;
	pickFolder(): Promise<boolean>;
	showToast(message: string): void;
	workbenchSidebar(visible: boolean): void;
	workbenchPanel(visible: boolean): void;
	mountPanel(id: string, container: HTMLElement): () => void;
}
const host = window.parent as Dashboard;

// Register alongside Terminal (order 3). Code OSS manages switching, resizing and overflow.
for (const [pane, label, order] of [
	['paneWs', 'Mounted Project', 4],
	['paneEdits', 'File Names & Edits', 5],
	['paneMcp', 'Remote MCP', 6]
] as const) {
	const id = 'unigravity.' + pane;
	const title = { value: label, original: label };
	const container = Registry.as<IViewContainersRegistry>(Extensions.ViewContainersRegistry).registerViewContainer({
		id, title, order, storageId: id, hideIfEmpty: true, windowEnablement: WindowEnablement.Editor,
		ctorDescriptor: new SyncDescriptor(ViewPaneContainer, [id, { mergeViewWithContainerWhenSingleView: true }])
	}, ViewContainerLocation.Panel);
	class DashboardView extends ViewPane {
		protected override renderBody(body: HTMLElement) {
			super.renderBody(body);
			const content = body.appendChild(document.createElement('div'));
			content.style.height = '100%';
			const release = host.mountPanel(pane, content);
			window.addEventListener('pagehide', release, { once: true });
			this._register({ dispose: () => {
				window.removeEventListener('pagehide', release);
				release();
			} });
		}
	}
	Registry.as<IViewsRegistry>(Extensions.ViewsRegistry).registerViews([{
		id, name: title, ctorDescriptor: new SyncDescriptor(DashboardView),
		windowEnablement: WindowEnablement.Editor
	}], container);
}
const theme = (mode: string) => mode === 'light' ? 'Light Modern' : 'Dark Modern';
const mount = await currentMount();
const empty = !mount.selected || new URLSearchParams(location.search).has('empty');
const provider = new MountProvider(mount);
// Use the built-in RemoteTerminalBackend. Keep the Explorer on the V3 provider.
async function terminalConnection(): Promise<{ port: number; token: string; appDir?: string; powershell?: string } | null> {
	try {
		const response = await fetch('/api/workbench/terminal-connection', {
			method: 'POST', headers: { 'X-Unigravity': 'workbench' }, cache: 'no-store', mode: 'same-origin'
		});
		if (response.ok) return await response.json();
	} catch {
		// The editor remains usable without the optional local server.
	}
	return null;
}
const terminal = await terminalConnection();
let dirty = () => provider.busy;

// The Node extension host cannot use a virtual URI's fsPath as a native cwd.
CommandsRegistry.registerCommand('_unigravity.pythonWorkspace', async (accessor, resource?: URI) => {
	const trust = accessor.get(IWorkspaceTrustManagementService);
	if (empty || !trust.isWorkspaceTrusted()) throw new Error('Open and trust a mounted folder to use Python.');
	const folder = resource && resource.scheme !== 'untitled' ? dirname(resource) : provider.root;
	return { root: mount.path, cwd: await provider.terminalCwd(folder) };
});

Object.assign(window, {
	unigravityPickFolder: async () => { await host.pickFolder(); }
});

CommandsRegistry.registerCommand('_unigravity.toggleDomCapture', () => host.toggleDomCapture());
CommandsRegistry.registerCommand('_unigravity.connect', accessor => {
	const captureEntry = (enabled: boolean | undefined) => {
		const text = enabled === undefined ? 'DOM Capture' : enabled ? 'DOM Capture: On' : 'DOM Capture: Off';
		return {
			name: 'DOM Capture', text, ariaLabel: text, command: '_unigravity.toggleDomCapture',
			tooltip: 'Toggle saving supported AI chats for this project. Connected AIs can search saved chats.'
		};
	};
	const capture = accessor.get(IStatusbarService).addEntry(captureEntry(host.domCaptureState()),
		'unigravity.domCapture', StatusbarAlignment.RIGHT, {
			location: { id: 'status.notifications', priority: Number.NEGATIVE_INFINITY },
			alignment: StatusbarAlignment.RIGHT
		});
	const workingCopies = accessor.get(IWorkingCopyService);
	const editors = accessor.get(IEditorService);
	const layout = accessor.get(IWorkbenchLayoutService);
	const config = accessor.get(IConfigurationService);
	dirty = () => workingCopies.hasDirty || provider.busy;
	accessor.get(ILifecycleService).onBeforeShutdown(event => event.veto(dirty(), 'unigravity.unsavedEdits'));
	connectCodeRunner(accessor, provider, mount.path, empty ? undefined : terminal?.appDir, terminal?.powershell);
	if (!empty) {
		// Only paths leave Code OSS. Never send unsaved content to the harness.
		const client = mount.client;
		if (terminal) connectTerminalTools(accessor, mount);
		let version = 0;
		const reportBuffers = (closed = false) => {
			const paths = workingCopies.dirtyWorkingCopies.map(copy => copy.resource)
				.filter(uri => uri.scheme === provider.root.scheme && uri.authority === mount.id)
				.map(uri => uri.path.slice(provider.root.path.length + 1));
			if (provider.busy) paths.push('*');
			const query = new URLSearchParams({ generation: mount.generation, client, version: String(++version) });
			void fetch('/api/workbench/buffers?' + query, {
				method: 'POST', headers: { 'X-Unigravity': 'workbench', 'Content-Type': 'application/json' },
				body: JSON.stringify(closed ? null : paths), keepalive: closed
			}).catch(() => {});
		};
		workingCopies.onDidChangeDirty(() => reportBuffers());
		reportBuffers();
		const heartbeat = setInterval(reportBuffers, 3000);
		window.addEventListener('pagehide', () => {
			clearInterval(heartbeat);
			reportBuffers(true);
		}, { once: true });
	}
	const syncLayout = () => {
		host.workbenchSidebar(layout.isVisible(Parts.SIDEBAR_PART));
		host.workbenchPanel(layout.isVisible(Parts.PANEL_PART));
	};
	layout.onDidChangePartVisibility(syncLayout);
	syncLayout();

	// Existing open text models need change notifications even if the
	// corresponding parent folder is collapsed in the Explorer.
	const watching = new Map<string, { dispose(): void }>();
	function observeEditors() {
		const open = new Set<string>();
		for (const editor of editors.editors) {
			const uri = editor.resource;
			if (uri?.scheme !== provider.root.scheme || uri.authority !== provider.root.authority) continue;
			const key = uri.toString();
			open.add(key);
			if (!watching.has(key)) watching.set(key, provider.watch(uri));
		}
		for (const [key, watcher] of watching) {
			if (!open.has(key)) { watcher.dispose(); watching.delete(key); }
		}
	}
	editors.onDidEditorsChange(observeEditors);
	observeEditors();

	window.unigravity = {
		updateDomCapture: () => capture.update(captureEntry(host.domCaptureState())),
		hasDirty: () => dirty(),
		async saveAll() {
			const result = await editors.saveAll({ includeUntitled: true });
			return result.success && !dirty();
		},
		toggleSidebar: () => commands.executeCommand('workbench.action.toggleSidebarVisibility'),
		togglePanel: () => commands.executeCommand('workbench.action.togglePanel'),
		async openFile(path: string) {
			if (empty) throw new Error('Open the mounted folder first.');
			const parts = path.replaceAll('\\', '/').split('/');
			if (parts.some(part => !part || part === '..' || part === '.') || parts[0] === '@extra') {
				throw new Error('Select a file in the primary workspace.');
			}
			await editors.openEditor({ resource: URI.joinPath(provider.root, ...parts), options: { pinned: true } });
		},
		async refresh() {
			await provider.poll();
			await commands.executeCommand('workbench.files.action.refreshFilesExplorer');
		},
		setTheme: (mode: string) => config.updateValue('workbench.colorTheme', theme(mode), ConfigurationTarget.MEMORY)
	};
	if (!empty) {
		setInterval(() => {
			if (!document.hidden) provider.poll().catch(error => console.warn('V3 file watch', error));
		}, 2500);
	}
});

declare global {
	interface Window {
		unigravity: {
			updateDomCapture(): void;
			hasDirty(): boolean;
			saveAll(): Promise<boolean>;
			toggleSidebar(): Promise<unknown>;
			togglePanel(): Promise<unknown>;
			openFile(path: string): Promise<void>;
			refresh(): Promise<void>;
			setTheme(mode: string): Promise<void>;
		};
	}
}

create(document.body, {
	webviewEndpoint: 'http://{{uuid}}.localhost:' + location.port + '/ui/workbench/out/vs/workbench/contrib/webview/browser/pre/',
	remoteAuthority: terminal ? '127.0.0.1:' + terminal.port : undefined,
	connectionToken: terminal ? Promise.resolve(terminal.token) : undefined,
	mountedFileSystem: {
		scheme: provider.root.scheme, provider,
		resolveTerminalCwd: terminal && !empty ? folder => provider.terminalCwd(folder) : undefined
	},
	workspaceProvider: {
		workspace: empty ? undefined : { folderUri: provider.root },
		trusted: false,
		async open(target) {
			if (!target || ('folderUri' in target && target.folderUri.toString() === provider.root.toString())) {
				if (dirty() && !await window.unigravity.saveAll()) {
					host.showToast('Save incomplete. The current folder is still open.');
					return false;
				}
			}
			if (!target) {
				const result = await fetch('/api/workbench/close?generation=' + mount.generation,
					{ method: 'POST', headers: { 'X-Unigravity': 'workbench' } });
				if (!result.ok) return false;
				location.replace('index.html');
			} else if (!empty && 'folderUri' in target && target.folderUri.toString() === provider.root.toString()) {
				location.replace('index.html');
			} else {
				await host.pickFolder();
			}
			return true;
		}
	},
	enableWorkspaceTrust: true,
	configurationDefaults: {
		...(terminal && !empty ? { 'terminal.integrated.cwd': mount.path } : {}),
		'terminal.integrated.commandsToSkipShell': ['code-runner.run', 'code-runner.stop', 'code-runner.runByLanguage', 'code-runner.runCustomCommand'],
		'files.autoSave': 'afterDelay',
		'window.menuBarVisibility': 'visible',
		'window.commandCenter': false,
		'workbench.startupEditor': 'none',
		'workbench.colorTheme': theme(host.document.documentElement.classList.contains('dark') ? 'dark' : 'light'),
		'workbench.iconTheme': 'vs-seti',
		'workbench.secondarySideBar.defaultVisibility': 'hidden',
		'emmet.triggerExpansionOnTab': true,
		'chat.disableAIFeatures': true,
		'telemetry.telemetryLevel': 'off',
		'explorer.confirmDelete': true,
		'files.enableTrash': false,
		'extensions.autoCheckUpdates': false,
		'extensions.autoUpdate': false,
		'security.workspace.trust.startupPrompt': 'once'
	}
});

await commands.executeCommand('_setContext', 'openFolderWorkspaceSupport', true);
await commands.executeCommand('_setContext', 'emptyWorkspaceSupport', true);
await commands.executeCommand('_unigravity.connect');
if (!terminal) host.showToast('Local terminal unavailable. Check the V3 launcher output.');
await commands.executeCommand('workbench.view.explorer');
