import { win32 } from '../workbench/src/vs/base/common/path.js';
import { IDialogService } from '../workbench/src/vs/platform/dialogs/common/dialogs.js';
import type { ServicesAccessor } from '../workbench/src/vs/platform/instantiation/common/instantiation.js';
import { TerminalCapability, type ICommandDetectionCapability } from '../workbench/src/vs/platform/terminal/common/capabilities/capabilities.js';
import { TerminalLocation } from '../workbench/src/vs/platform/terminal/common/terminal.js';
import { IWorkspaceTrustManagementService } from '../workbench/src/vs/platform/workspace/common/workspaceTrust.js';
import { ITerminalGroupService, ITerminalService, type ITerminalInstance } from '../workbench/src/vs/workbench/contrib/terminal/browser/terminal.js';
import type { Mount } from './provider.js';

const delay = (ms: number) => new Promise(resolve => setTimeout(resolve, ms));
type Job = { id: string; name: string; args: { terminalId?: string; command?: string; cwd?: string; input?: string; enter?: boolean; offset?: number; limit?: number } };

function observe(t: ITerminalInstance) {
	const state = { terminalId: crypto.randomUUID(), text: '', end: 0, status: 'unknown', exitCode: null as number | null, exited: false };
	// OSC is out-of-band shell integration (command metadata, environment,
	// titles), not printed output. ConPTY may split a sequence between reads.
	let pending = '';
	t.onData(chunk => {
		const stream = pending + chunk;
		const visible = stream.replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g, '');
		pending = visible.match(/\x1b(?:\][^\x07\x1b]*\x1b?)?$/)?.[0].slice(-262144) ?? '';
		const data = visible.slice(0, visible.length - pending.length);
		state.end += data.length;
		state.text = (state.text + data).slice(-262144);
	});
	const listen = (d: ICommandDetectionCapability) => {
		d.onCommandExecuted(() => { state.status = 'running'; state.exitCode = null; });
		d.onCommandFinished(command => { state.status = 'finished'; state.exitCode = command.exitCode ?? null; });
	};
	t.capabilities.onDidAddCommandDetectionCapability(listen);
	const detection = t.capabilities.get(TerminalCapability.CommandDetection);
	if (detection) listen(detection);
	t.onExit(code => {
		state.exited = true;
		state.status = 'exited';
		state.exitCode = typeof code === 'number' ? code : null;
	});
	return state;
}

function page(s: ReturnType<typeof observe>, offset?: number, limit = 8192) {
	const earliestOffset = s.end - s.text.length;
	const start = Math.max(earliestOffset, offset ?? s.end - limit);
	if (start > s.end) throw new Error('Offset exceeds terminal history.');
	const output = s.text.slice(start - earliestOffset, start - earliestOffset + limit);
	return { terminalId: s.terminalId, status: s.status, exitCode: s.exitCode, output,
		offset: start, nextOffset: start + output.length, earliestOffset, endOffset: s.end,
		history: 'Terminal stream (excluding OSC metadata) since attachment, up to 262144 UTF-16 units.' };
}

export function connectTerminalTools(accessor: ServicesAccessor, mount: Mount) {
	const terminals = accessor.get(ITerminalService);
	const groups = accessor.get(ITerminalGroupService);
	const dialogs = accessor.get(IDialogService);
	const trust = accessor.get(IWorkspaceTrustManagementService);
	const sessions = new WeakMap<ITerminalInstance, ReturnType<typeof observe>>();
	function track(t: ITerminalInstance) {
		if (!sessions.has(t)) sessions.set(t, observe(t));
		return sessions.get(t)!;
	}
	terminals.onDidCreateInstance(track);
	terminals.instances.forEach(track);
	const abort = new AbortController();
	window.addEventListener('pagehide', () => abort.abort(), { once: true });
	async function request(action: string, id = '', result?: object) {
		const params = new URLSearchParams({ generation: mount.generation, client: mount.client, action, id });
		const response = await fetch('/api/workbench/terminal-request?' + params, {
			method: 'POST', mode: 'same-origin', signal: abort.signal,
			headers: { 'X-Unigravity': 'workbench', 'Content-Type': 'application/json' },
			body: JSON.stringify(result)
		});
		if (response.status === 409) abort.abort();
		if (!response.ok) throw new Error('Terminal request expired.');
		return response.json();
	}
	const inside = (cwd: string) => {
		const rel = win32.relative(mount.path, cwd);
		return !!cwd && !win32.isAbsolute(rel) && rel !== '..' && !rel.startsWith('..\\');
	};
	async function describe(t: ITerminalInstance) {
		if (t.isDisposed || t.shellLaunchConfig.attachPersistentProcess || t.shellLaunchConfig.hideFromUser) return;
		const initial = await t.getInitialCwd();
		const cwd = t.capabilities.get(TerminalCapability.CwdDetection)?.getCwd() || initial;
		if (!inside(initial) || !inside(cwd)) return;
		const { terminalId, status, exitCode } = track(t);
		return { terminalId, name: t.title, cwd, active: terminals.activeInstance === t, status, exitCode };
	}
	async function execute({ id, name, args }: Job) {
		if (!trust.isWorkspaceTrusted()) throw new Error('Trust the workspace locally first.');
		if (name === 'list_terminals') return { terminals: (await Promise.all(terminals.instances.map(describe))).filter(Boolean) };
		const run = name === 'run_command';
		let t = terminals.instances.find(item => track(item).terminalId === args.terminalId);
		const info = t && await describe(t);
		if ((!run || args.terminalId) && !info) throw new Error('Terminal unavailable in this workspace.');
		if (name === 'read_terminal_output') return page(track(t!), args.offset, args.limit);
		const cwd = args.cwd ?? info?.cwd ?? mount.path;
		if (info && win32.relative(cwd, info.cwd)) throw new Error('Omit terminalId to start in another directory.');
		const text = run ? args.command! : name === 'stop_command' ? '\x03' : args.input!;
		const enter = run || (name === 'send_terminal_input' && args.enter !== false);
		const approved = await dialogs.confirm({
			type: 'warning', message: 'Allow MCP terminal action: ' + name + '?',
			detail: [info ? info.name + ' (#' + t!.instanceId + ')' : 'New terminal', cwd,
				JSON.stringify(text) + (enter ? ' + Enter' : ''), 'Commands run with your local account permissions.'].join('\n'),
			primaryButton: 'Allow once'
		});
		if (!approved.confirmed) throw new Error('Denied locally.');
		await request('check', id);
		if (!trust.isWorkspaceTrusted()) throw new Error('Workspace no longer trusted.');
		t ??= await terminals.createTerminal({ location: TerminalLocation.Panel, config: { cwd, isTransient: true } });
		const s = track(t);
		const start = s.end;
		terminals.setActiveInstance(t);
		await groups.showPanel(true);
		await t.processReady;
		await request('check', id);
		const current = await describe(t);
		if (!trust.isWorkspaceTrusted() || !current || win32.relative(cwd, current.cwd) || s.exited) throw new Error('Terminal changed or closed.');
		const detection = t.capabilities.get(TerminalCapability.CommandDetection);
		if (run && (s.status === 'running' || t.hasChildProcesses || detection?.promptInputModel.prefix || detection?.promptInputModel.suffix)) {
			throw new Error('Terminal busy. Use a new terminal or send_terminal_input.');
		}
		if (run) { s.status = 'submitted'; s.exitCode = null; }
		await t.sendText(text, enter);
		await delay(run ? 650 : 150);
		return { ...page(s, Math.max(start, s.end - 8192)), sent: true };
	}
	async function poll() {
		while (!abort.signal.aborted) {
			try {
				const job: Job = await request('poll');
				if (job.id) {
					const result = await execute(job).catch(error => ({ error: String(error.message ?? error) }));
					await request('reply', job.id, result);
				}
			} catch { await delay(1500); }
		}
	}
	void poll();
}
