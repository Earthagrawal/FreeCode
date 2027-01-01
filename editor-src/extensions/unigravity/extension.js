const vscode = require('vscode');
const path = require('node:path');

const port = Number(process.env.UNIGRAVITY_PORT || 8766);
const base = 'http://127.0.0.1:' + port;

async function request(route, options = {}) {
	const response = await fetch(base + route, { redirect: 'error', signal: AbortSignal.timeout(5000), ...options });
	const result = await response.json();
	if (!response.ok) {
		throw new Error(result.detail || response.statusText);
	}
	return result;
}

async function mountedFolder() {
	const state = await request('/health');
	if (state.app !== 'Unigravity' || !path.isAbsolute(state.workspace)) {
		throw new Error('Invalid Unigravity workspace response.');
	}
	return state.workspace;
}

function localFolder() {
	const folders = vscode.workspace.workspaceFolders;
	if (folders?.length === 1 && folders[0].uri.scheme === 'file') {
		return folders[0].uri.fsPath;
	}
}

function matches(folder, mounted) {
	return Boolean(folder && path.relative(folder, mounted) === '');
}

exports.activate = function (context) {
	const { window, commands, workspace } = vscode;
	const item = window.createStatusBarItem(vscode.StatusBarAlignment.Left, 100);
	item.command = 'unigravity.workspace';
	item.name = 'Unigravity Workspace';

	async function refresh() {
		try {
			const mounted = await mountedFolder();
			item.text = matches(localFolder(), mounted) ? '$(folder) V3 mounted' : '$(folder-opened) V3 mount differs';
			item.tooltip = 'MCP workspace: ' + mounted + '\nManage mounted folder';
		} catch {
			item.text = '$(warning) V3 offline';
			item.tooltip = 'Start V3 with start_workbench.bat';
		}
		item.show();
	}

	async function manage() {
		const mounted = await mountedFolder();
		const folder = localFolder();
		const open = 'Open mounted folder';
		const pick = 'Switch V3 mounted folder and open it';
		const use = 'Mount this folder for MCP';
		const dashboard = 'Open V3 dashboard';
		const choices = [open, pick, dashboard];
		if (folder && !matches(folder, mounted)) {
			choices.push(use);
		}
		const choice = await window.showQuickPick(choices, { title: 'MCP workspace: ' + mounted });
		if (choice === open || choice === pick) {
			if (choice === pick) {
				const answer = await window.showWarningMessage('Switch the MCP workspace?', {
					modal: true, detail: 'The folder you select will be available to connected MCP clients for reading and editing.'
				}, 'Choose folder');
				if (answer !== 'Choose folder') {
					return;
				}
				const result = await request('/api/pick-folder', { method: 'POST', signal: AbortSignal.timeout(120000) });
				if (result.status === 'cancelled') {
					return;
				}
			}
			const current = await mountedFolder();
			if (matches(localFolder(), current)) {
				await commands.executeCommand('workbench.view.explorer');
			} else {
				await commands.executeCommand('vscode.openFolder', vscode.Uri.file(current), { forceReuseWindow: true });
			}
		} else if (choice === dashboard) {
			await vscode.env.openExternal(vscode.Uri.parse(base + '/ui'));
		} else if (choice === use && folder) {
			const answer = await window.showWarningMessage('Change the MCP workspace to ' + folder + '?', {
				modal: true, detail: 'Connected MCP clients may read and edit files in this folder. This changes the mount for all windows.'
			}, 'Mount folder');
			if (answer !== 'Mount folder' || folder !== localFolder()) {
				return;
			}
			await request('/api/workspace', {
				method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path: folder })
			});
			if (!matches(folder, await mountedFolder())) {
				throw new Error('The active mount differs. Check MCP_WORKSPACE_DIR or reopen the mounted folder.');
			}
		}
	}

	context.subscriptions.push(item, commands.registerCommand(item.command, async () => {
		try {
			await manage();
		} catch (error) {
			window.showErrorMessage('Unigravity: ' + error.message);
		}
		await refresh();
	}), workspace.onDidChangeWorkspaceFolders(refresh), window.onDidChangeWindowState(state => {
		if (state.focused) {
			void refresh();
		}
	}));
	void refresh();
};
