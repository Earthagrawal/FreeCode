import * as vscode from 'vscode';
import { spawn } from 'node:child_process';
import { existsSync } from 'node:fs';
import { basename, dirname, isAbsolute, join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { jupyterCellOutputToCellOutput } from '../../workbench/extensions/ipynb/src/deserializers.ts';
import { projectInterpreters } from '../interpreters.mjs';
import { createEnvironment, createTerminal } from './environments.cjs';

const { commands, notebooks, window, workspace } = vscode;
const notebookType = 'jupyter-notebook';
const bundled = resolve(__dirname, '../../../../runtimes/python/python.exe');
const bundledItem = { label: 'Python · Bundled', description: bundled };

async function location(uri) {
	if (!workspace.isTrusted) throw new Error('Trust this workspace to use Python.');
	if (!existsSync(bundled)) throw new Error('Prepare the bundled Python runtime before using notebooks.');
	return commands.executeCommand('_unigravity.pythonWorkspace', uri);
}

async function interpreters({ root, cwd }) {
	const available = new Map();
	for (const python of projectInterpreters(cwd, root)) {
		available.set(python.toLowerCase(), { label: 'Python · ' + basename(dirname(dirname(python))), description: python });
	}
	available.set(bundled.toLowerCase(), bundledItem);
	const selected = await commands.executeCommand('code-runner.pythonInterpreter');
	if (selected && isAbsolute(selected) && basename(selected).toLowerCase() === 'python.exe'
		&& !available.has(selected.toLowerCase()) && existsSync(selected)) {
		available.set(selected.toLowerCase(), { label: 'Python · Selected Interpreter', description: selected });
	}
	return [...available.values()];
}

// Each notebook has its own interpreter state and a single ordered cell queue.
class Session {
	tail = Promise.resolve();
	generation = 0;
	closed = false;

	constructor(controller, python) {
		this.controller = controller;
		this.python = python;
	}

	enqueue(cells) {
		const generation = this.generation;
		for (const cell of cells) {
			const task = this.controller.createNotebookCellExecution(cell);
			this.tail = this.tail.then(async () => {
				if (this.closed || generation !== this.generation || cell.index < 0) return task.end(undefined);
				task.start(Date.now());
				let success;
				try {
					const { cwd } = await location(cell.notebook.uri);
					if (this.closed || generation !== this.generation || !workspace.isTrusted) return;
					if (!this.child) this.start(cwd);
					success = await this.execute(task, cwd);
				} catch (error) {
					if (!this.closed) {
						this.close();
						success = false;
						window.showErrorMessage(error.message);
					}
				} finally {
					if (!success && generation === this.generation) ++this.generation;
					task.end(success, Date.now());
				}
			});
		}
		return this.tail;
	}

	start(cwd) {
		const child = this.child = spawn(this.python, ['-E', '-u', join(__dirname, 'kernel.py')],
			{ cwd, windowsHide: true, stdio: 'pipe' });
		this.lines = createInterface({ input: child.stdout, crlfDelay: Infinity })[Symbol.asyncIterator]();
		child.on('error', error => { this.failure = error.message; });
		child.stdin.on('error', error => { this.failure = error.message; });
		child.stderr.on('data', data => { this.failure = data.toString().slice(-1000); });
	}

	send(message) {
		if (this.child?.stdin.writable) this.child.stdin.write(JSON.stringify(message) + '\n');
	}

	async execute(task, cwd) {
		this.send({ type: 'execute', code: task.cell.document.getText() });
		let clearPending = false;
		for (;;) {
			const line = await this.lines.next();
			if (this.closed) return;
			if (line.done) throw new Error(this.failure || 'Python kernel stopped.');
			const { type, content, success, count, message } = JSON.parse(line.value);
			switch (type) {
				case 'missing':
					this.close();
					if (workspace.isTrusted) {
						createTerminal(cwd, { label: 'Notebook', description: this.python }, message);
						window.showWarningMessage(message);
					}
					return false;
				case 'fatal': throw new Error(message);
				case 'done':
					if (count) task.executionOrder = count;
					return success;
				case 'execute_input':
					// Keep saved outputs intact if the selected kernel cannot start.
					await task.clearOutput();
					task.executionOrder = content.execution_count;
					continue;
				case 'input_request': {
					this.input = new vscode.CancellationTokenSource();
					const value = await window.showInputBox({ prompt: content.prompt, password: content.password,
						ignoreFocusOut: true }, this.input.token);
					const cancelled = this.input.token.isCancellationRequested;
					this.input.dispose();
					this.input = undefined;
					if (cancelled) continue;
					if (value === undefined) this.interrupt();
					else this.send({ type: 'input', value });
					continue;
				}
				case 'clear_output':
					clearPending = content.wait;
					if (!clearPending) await task.clearOutput();
					continue;
			}
			if (clearPending) {
				clearPending = false;
				await task.clearOutput();
			}
			const output = jupyterCellOutputToCellOutput({ ...content, output_type: type });
			if (type === 'update_display_data' && content.transient?.display_id) {
				for (const cell of task.cell.notebook.getCells()) {
					for (const previous of cell.outputs) {
						if (previous.metadata?.transient?.display_id === content.transient.display_id) {
							await task.replaceOutputItems(output.items, previous);
						}
					}
				}
			} else {
				await task.appendOutput(output);
			}
		}
	}

	interrupt() {
		++this.generation;
		this.input?.cancel();
		this.send({ type: 'interrupt' });
	}

	close() {
		this.closed = true;
		this.input?.cancel();
		// EOF also shuts down the kernel if the extension host goes away.
		this.child?.stdin.end();
	}
}

export function activate(context) {
	const controllers = new Map();
	const sessions = new Map();
	function close(document) {
		sessions.get(document)?.close();
		sessions.delete(document);
	}

	function register({ label, description: python }) {
		const id = python === bundled ? 'bundled' : python.toLowerCase();
		if (controllers.has(id)) return;
		const controller = notebooks.createNotebookController(id, notebookType, label);
		controller.supportedLanguages = ['python'];
		controller.supportsExecutionOrder = true;
		controller.description = python;
		controller.executeHandler = (cells, document) => {
			let session = sessions.get(document);
			if (!session || session.closed || session.controller !== controller) {
				close(document);
				session = new Session(controller, python);
				sessions.set(document, session);
			}
			return session.enqueue(cells);
		};
		controller.interruptHandler = document => sessions.get(document)?.interrupt();
		controller.onDidChangeSelectedNotebooks(({ notebook, selected }) => {
			if (!selected && sessions.get(notebook)?.controller === controller) close(notebook);
		});
		controllers.set(id, controller);
		context.subscriptions.push(controller);
	}

	async function discover(document) {
		if (document.notebookType !== notebookType || !workspace.isTrusted) return;
		const paths = await location(document.uri);
		for (const interpreter of await interpreters(paths)) register(interpreter);
	}
	async function refresh() {
		for (const [id, controller] of controllers) {
			if (id !== 'bundled' && !existsSync(controller.description)) {
				for (const [doc, session] of sessions) if (session.controller === controller) close(doc);
				controller.dispose();
				controllers.delete(id);
			}
		}
		await Promise.all(workspace.notebookDocuments.map(discover));
	}
	const background = document => discover(document).catch(error => console.warn(error.message));
	register(bundledItem);
	context.subscriptions.push(
		workspace.onDidGrantWorkspaceTrust(() => workspace.notebookDocuments.forEach(background)),
		workspace.onDidOpenNotebookDocument(background),
		workspace.onDidCloseNotebookDocument(close),
		{ dispose() { for (const document of sessions.keys()) close(document); } },
		commands.registerCommand('unigravity.refreshKernels', refresh),
		commands.registerCommand('unigravity.restartKernel', () => {
			const document = window.activeNotebookEditor?.notebook;
			if (document) close(document); // Start a fresh kernel on the next cell.
		}),
		commands.registerCommand('unigravity.createEnvironment', async () => {
			const { root } = await location();
			if (await createEnvironment(root, bundled)) await refresh();
		}),
		commands.registerCommand('unigravity.pythonTerminal', async () => {
			const file = window.activeTextEditor?.document.uri;
			const paths = await location(window.activeNotebookEditor?.notebook.uri ?? (file?.scheme === 'unigravity' ? file : undefined));
			const item = await window.showQuickPick(await interpreters(paths), { title: 'Select Python Interpreter for Terminal' });
			if (item && workspace.isTrusted) createTerminal(paths.cwd, item);
		})
	);
	for (const document of workspace.notebookDocuments) background(document);
}
