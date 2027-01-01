// Invoked by the dedicated Code Runner PTY with the portable Node executable.
import { spawnSync } from 'node:child_process';
import { existsSync, lstatSync, realpathSync, statSync } from 'node:fs';
import { basename, delimiter, dirname, isAbsolute, join, parse, relative, sep } from 'node:path';
import { pathToFileURL } from 'node:url';
import { projectInterpreters } from './interpreters.mjs';

const runtimes = dirname(dirname(process.execPath));

function tsxLoader() {
	// The release ships the same tsx package as the Code OSS workspace.
	// Resolve it from the app, leaving project imports relative to the source.
	const code = basename(import.meta.dirname) === 'execution'
		? join(import.meta.dirname, '../workbench') : join(import.meta.dirname, '../..');
	for (const folder of ['.unigravity-server', 'extensions/copilot']) {
		const loader = join(code, folder, 'node_modules/tsx/dist/loader.mjs');
		if (existsSync(loader)) return pathToFileURL(loader).href;
	}
	throw new Error('The TypeScript runner (tsx) is missing from the workbench installation.');
}

// The launcher prepends portable tool directories to the PTY's PATH. Only
// search absolute entries, never a same-named executable in the project cwd.
export function findTool(command, path = process.env.PATH ?? '') {
	const file = /\.exe$/i.test(command) ? command : command + '.exe';
	const installed = candidate => statSync(candidate, { throwIfNoEntry: false })?.isFile();
	if (isAbsolute(file)) {
		if (installed(file)) return file;
	} else {
		if (basename(file) !== file) throw new Error('Enter an executable name or an absolute path.');
		for (const entry of path.split(delimiter)) {
			const folder = entry.trim().replace(/^"|"$/g, '');
			if (!isAbsolute(folder)) continue;
			const candidate = join(folder, file);
			if (installed(candidate)) return candidate;
		}
	}
	const folders = { 'gcc.exe': 'mingw', 'g++.exe': 'mingw', 'rustc.exe': 'rust',
		'go.exe': 'go', 'javac.exe': 'java', 'java.exe': 'java' };
	const target = join(runtimes, folders[file] ?? '', 'bin', basename(file));
	const error = new Error('Run Code: ' + basename(file) + ' not found.\n' +
		(isAbsolute(file) ? 'Check the selected executable path: ' + file :
			'Install the tool on PATH or extract it so the executable is at:\n' + target + '\nRestart Unigravity after changing PATH.'));
	error.code = 'MISSING_TOOL';
	throw error;
}

function pythonInterpreter(choice, cwd, workspace) {
	if (choice === 'auto') {
		for (const python of projectInterpreters(cwd, workspace)) return python;
	} else if (choice !== 'bundled') {
		if (!isAbsolute(choice) || basename(choice).toLowerCase() !== 'python.exe') {
			throw new Error('Select an absolute path to python.exe.');
		}
		return choice;
	}
	return join(runtimes, 'python', 'python.exe');
}

// Only the display string is PowerShell syntax. Never evaluate this string.
function displayArg(arg) {
	return /^[\w./:-]+$/.test(arg) ? arg : "'" + arg.replace(/['\u2018-\u201b]/g, "'$&") + "'";
}

function signal(id, event) {
	process.stdout.write(`\x1b]633;P;RunCode=${id}:${event}\x07`);
}

export function runFile([language, file, root, python = 'auto', ...custom], spawn = spawnSync, tool = findTool, shellId) {
	const workspace = realpathSync.native(root);
	const source = realpathSync.native(file);
	const path = relative(workspace, source);
	if (!path || isAbsolute(path) || path.split(sep)[0] === '..') {
		throw new Error('Select a file inside the mounted folder.');
	}
	const cwd = dirname(source);
	const run = (command, ...args) => {
		if (shellId) console.log(`PS ${cwd}> & ${[command, ...args].map(displayArg).join(' ')}`);
		const result = spawn(command, args, { cwd, shell: false, stdio: 'inherit' });
		if (result.error) throw result.error;
		return result.status ?? 1;
	};
	switch (language) {
		case 'custom': {
			const [command, ...args] = custom;
			if (!command) throw new Error('Choose a runtime for this file.');
			return run(tool(command), ...args, source);
		}
		case 'python': return run(tool(pythonInterpreter(python, cwd, workspace)), '-u', source);
		case 'javascript': return run(process.execPath, source);
		case 'javascriptreact':
		case 'typescriptreact':
		case 'typescript': return run(process.execPath, '--import', tsxLoader(), source);
	}

	const stem = parse(source).name;
	const output = join(cwd, stem + (language === 'java' ? '.class' : '.exe'));
	const before = lstatSync(output, { bigint: true, throwIfNoEntry: false });
	if (before?.isSymbolicLink() || !relative(output, source)) throw new Error('Unsafe compiler output: ' + output);
	let status;
	switch (language) {
		case 'c': status = run(tool('gcc'), '-x', 'c', source, '-o', output); break;
		case 'cpp': {
			const compiler = tool('g++');
			// Portable MinGW's adjacent .exe must also run outside its DLL search path.
			const portable = compiler === join(runtimes, 'mingw/bin/g++.exe');
			status = run(compiler, ...(portable ? ['-static'] : []), '-x', 'c++', source, '-o', output);
			break;
		}
		case 'rust': {
			// System rustc chooses its own linker (often MSVC on Windows).
			const rustc = tool('rustc');
			const linker = rustc === join(runtimes, 'rust/bin/rustc.exe') && process.env.CARGO_TARGET_X86_64_PC_WINDOWS_GNU_LINKER;
			status = run(rustc, '--edition=2021', '--crate-name', 'unigravity_run',
				...(linker ? ['-C', 'linker=' + linker] : []), source, '-o', output);
			break;
		}
		case 'go': status = run(tool('go'), 'build', '-o', output, source); break;
		case 'java': {
			const javac = tool('javac');
			const java = tool('java');
			status = run(javac, '-encoding', 'UTF-8', source);
			if (status !== 0) return status;
			// javac can succeed without producing this class, e.g. after renaming it.
			if (lstatSync(output, { bigint: true, throwIfNoEntry: false })?.mtimeNs === before?.mtimeNs) {
				throw new Error('Expected a default-package class named ' + stem + '. Use Tasks for Java projects.');
			}
			return run(java, '-cp', cwd, stem);
		}
		default: throw new Error('Unsupported language: ' + language);
	}
	return status === 0 ? run(output) : status;
}

if (import.meta.main) {
	const args = process.argv.slice(2);
	const shellId = args[0] === '--powershell' ? args.splice(0, 2)[1] : undefined;
	try {
		if (!existsSync(join(runtimes, 'bundle.json'))) throw new Error('Missing Unigravity runtime bundle.');
		process.exitCode = runFile(args, spawnSync, findTool, shellId);
	} catch (error) {
		console.error(error.message);
		process.exitCode = error.code === 'MISSING_TOOL' ? 127 : 1;
		if (shellId && error.code === 'MISSING_TOOL') signal(shellId, 'missing');
	}
}
