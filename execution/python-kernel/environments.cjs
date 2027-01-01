const { window } = require('vscode');
const { existsSync } = require('node:fs');
const { mkdir } = require('node:fs/promises');
const { basename, delimiter, dirname, join } = require('node:path');

function runModule(name, cwd, python, ...args) {
	const terminal = window.createTerminal({
		name, cwd, shellPath: python, shellArgs: ['-I', '-m', ...args], isTransient: true
	});
	return new Promise(resolve => {
		const listener = window.onDidCloseTerminal(closed => {
			if (closed !== terminal) return;
			listener.dispose();
			resolve(closed.exitStatus?.code === 0);
		});
		terminal.show();
	});
}

async function createEnvironment(root, bundled) {
	const folder = join(root, '.venv');
	// venv accepts populated directories, so reserve a new directory first.
	try {
		await mkdir(folder);
	} catch (error) {
		if (error.code !== 'EEXIST') throw error;
		window.showWarningMessage('This workspace already contains .venv. Select an existing environment instead.');
		return;
	}
	if (await runModule('Create Python Environment', root, bundled, 'venv', folder)) {
		return join(folder, 'Scripts', 'python.exe');
	}
	window.showWarningMessage('Environment creation did not finish. Check .venv before retrying.');
}

function createTerminal(cwd, item, message) {
	const bin = dirname(item.description);
	const parent = dirname(bin);
	const venv = basename(bin).toLowerCase() === 'scripts' && existsSync(join(parent, 'pyvenv.cfg'));
	const paths = venv ? [bin] : [bin, join(bin, 'Scripts')];
	// The portable pip.cmd uses the current location of the bundled python.exe.
	if (!venv && existsSync(join(parent, 'bundle.json'))) paths.unshift(join(parent, 'bin'));
	window.createTerminal({
		name: item.label, cwd, message,
		env: { PATH: [...paths, process.env.PATH].join(delimiter), VIRTUAL_ENV: venv ? parent : null, PYTHONHOME: null }
	}).show();
}

module.exports = { createEnvironment, createTerminal };
