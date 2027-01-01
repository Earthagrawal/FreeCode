import { raceTimeout, Sequencer } from '../workbench/src/vs/base/common/async.js';
import { Event } from '../workbench/src/vs/base/common/event.js';
import { win32 } from '../workbench/src/vs/base/common/path.js';
import { basename, dirname } from '../workbench/src/vs/base/common/resources.js';
import { URI } from '../workbench/src/vs/base/common/uri.js';
import { CommandsRegistry } from '../workbench/src/vs/platform/commands/common/commands.js';
import { IContextKeyService } from '../workbench/src/vs/platform/contextkey/common/contextkey.js';
import { IDialogService } from '../workbench/src/vs/platform/dialogs/common/dialogs.js';
import { FileType } from '../workbench/src/vs/platform/files/common/files.js';
import type { ServicesAccessor } from '../workbench/src/vs/platform/instantiation/common/instantiation.js';
import { TerminalLocation } from '../workbench/src/vs/platform/terminal/common/terminal.js';
import { IWorkspaceTrustManagementService, IWorkspaceTrustRequestService } from '../workbench/src/vs/platform/workspace/common/workspaceTrust.js';
import { ITerminalGroupService, ITerminalService, type ITerminalInstance } from '../workbench/src/vs/workbench/contrib/terminal/browser/terminal.js';
import { REMOTE_TERMINAL_CHANNEL_NAME, RemoteTerminalChannelEvent } from '../workbench/src/vs/workbench/contrib/terminal/common/remote/terminal.js';
import { IRemoteAgentService } from '../workbench/src/vs/workbench/services/remote/common/remoteAgentService.js';
import type { MountProvider } from './provider.js';
import { powerShellArgs, runSignals } from './powerShell.js';

// The extension selects the document. Only the local workbench maps it to disk
// and owns its terminal, independently of active terminals and project tasks.
export function connectCodeRunner(services: ServicesAccessor, provider: MountProvider, root: string, appDir?: string, powershell?: string) {
	const terminals = services.get(ITerminalService);
	const groups = services.get(ITerminalGroupService);
	const dialogs = services.get(IDialogService);
	const trust = services.get(IWorkspaceTrustManagementService);
	const requests = services.get(IWorkspaceTrustRequestService);
	const channel = services.get(IRemoteAgentService).getConnection()?.getChannel(REMOTE_TERMINAL_CHANNEL_NAME);
	const running = services.get(IContextKeyService).createKey('code-runner.codeRunning', false);
	const queue = new Sequencer();
	let generation = 0;
	let owned: { terminal: ITerminalInstance; exited: Promise<boolean> } | undefined;

	async function stop() {
		if (!owned) return;
		const { terminal, exited } = owned;
		// dispose() fires a synthetic exit before Windows has killed the PTY.
		// Keep the barrier on timeout so a retry cannot overlap that process.
		terminal.dispose();
		if (!await raceTimeout(exited, 10000)) throw new Error('Run Code is still waiting for the previous terminal to exit.');
		owned = undefined;
	}

	CommandsRegistry.registerCommand('_unigravity.stopRun', () => {
		++generation;
		return queue.queue(stop);
	});
	CommandsRegistry.registerCommand('_unigravity.runFile', (_, resource: URI, language: string, python: string, custom: string[] = []) => {
		const request = ++generation;
		return queue.queue(async () => {
			if (request !== generation) return;
			if (!channel) throw new Error('Run Code requires the local terminal server.');
			if (!appDir) throw new Error('Prepare the Node and Python bundle and rebuild the Code OSS server before using Run Code.');
			await trust.workspaceTrustInitialized;
			if (!trust.isWorkspaceTrusted() && !await requests.requestWorkspaceTrust({
				message: 'Run Code executes this workspace’s files on your computer.'
			})) return;
			if (request !== generation) return;
			if (!await window.unigravity.saveAll()) throw new Error('Run cancelled. Save all modified files first.');
			if ((await provider.stat(resource)).type !== FileType.File) throw new Error('Select a file in the mounted workspace.');
			const cwd = await provider.terminalCwd(dirname(resource));
			if (request !== generation) return;
			await stop();
			if (request !== generation || !trust.isWorkspaceTrusted()) return;
			if (window.unigravity.hasDirty()) throw new Error('Files changed while preparing Run Code. Save and run again.');
			const file = basename(resource);
			const node = win32.join(appDir, 'runtimes/node/node.exe');
			const helper = win32.join(appDir, 'workbench/.unigravity-server/out/run-file.mjs');
			const args = [language, win32.join(cwd, file), root, python, ...custom];
			const shell = language === 'custom' ? undefined : powershell;
			const id = crypto.randomUUID();
			const terminal = await terminals.createTerminal({
				location: TerminalLocation.Panel, skipContributedProfileCheck: true,
				config: {
					name: 'Run Code', cwd, isFeatureTerminal: true, isTransient: true,
					executable: shell ?? node,
					args: shell ? powerShellArgs(node, helper, args, id) : [helper, ...args],
					waitOnExitNewLine: true,
					waitOnExit: shell ? false : code => 'Exited with code ' + code + '. Press any key to close.'
				}
			});
			running.set(true);
			const missingTool = (message: string) => {
				if (request !== generation) return;
				const host = window.parent as Window & { chrome?: { webview?: { postMessage(value: string): void } } };
				const bridge = host.chrome?.webview;
				const selected = language === 'custom' ? custom[0] : language === 'python' ? python : undefined;
				void dialogs.prompt({
					type: 'warning', message,
					detail: selected && win32.isAbsolute(selected)
						? 'Check the selected path or choose another executable.\n' + selected
						: 'Install the tool on your PATH or extract it under ' + win32.join(appDir, 'runtimes') +
							'. The terminal shows the exact location. Restart Unigravity after changing PATH.',
					buttons: bridge ? [{ label: 'Open Runtimes Folder', run: () => bridge.postMessage('unigravity:runtimes') }] : [],
					cancelButton: 'OK'
				});
			};
			// A built-in program can finish long before its interactive shell exits.
			// Keep the PTY barrier below for Stop and subsequent runs.
			let missing: string | undefined;
			const diagnostic = terminal.onLineData(line => {
				if (/^Run Code: .+\.exe not found\.$/i.test(line)) missing = line;
				if (missing || (!shell && line.trim())) diagnostic.dispose();
			});
			const signals = shell ? terminal.onData(runSignals(id, event => {
				if (event === 'missing') {
					missingTool(missing ?? 'Run Code could not find the required executable.');
				} else {
					running.reset();
					diagnostic.dispose();
					signals?.dispose();
				}
			})) : undefined;
			Event.once(terminal.onExit)(code => {
				diagnostic.dispose();
				signals?.dispose();
				if (!shell && code === 127 && missing) missingTool(missing);
			});
			// Capture the PTY id before dispose clears it, even during startup.
			let closingId: number | undefined;
			Event.once(terminal.onWillDispose)(() => { closingId = terminal.persistentProcessId; });
			const hostExit = channel.listen<{ id: number }>(RemoteTerminalChannelEvent.OnProcessExitEvent);
			const exited = Event.toPromise(Event.any(
				Event.signal(Event.filter(hostExit, event => event.id === closingId)),
				// Early disposal can remove onExit listeners before a PTY even has an id.
				Event.signal(Event.filter(terminal.onDisposed, () => closingId === undefined)),
				Event.signal(Event.filter(terminal.onExit, result => closingId === undefined || result !== undefined))
			)).then(() => {
				running.reset();
				return true;
			});
			owned = { terminal, exited };
			terminals.setActiveInstance(terminal);
			await groups.showPanel(true);
		});
	});
}
