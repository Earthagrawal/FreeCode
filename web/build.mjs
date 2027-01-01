// Browser-only entry points from Code OSS build/next/index.ts. No desktop
// lifecycle scripts, Electron setup, native add-ons or network access.
import { cp, mkdir, readFile, writeFile, glob } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { join, basename } from 'node:path';

const root = join(import.meta.dirname, '..');
const code = join(root, 'workbench');
const src = join(code, 'src');
const dest = join(root, 'ui', 'workbench');
const modules = join(code, 'node_modules');
const direct = join(import.meta.dirname, 'node_modules');
const require = createRequire(import.meta.url);
const json = async file => JSON.parse((await readFile(file, 'utf8')).replace(/^\uFEFF/, ''));
const deps = await json(join(import.meta.dirname, 'package.json'));
function dependency(name) {
	const paths = [join(direct, name), join(modules, name)];
	if (name === 'esbuild') {
		for (const version of [deps.dependencies.esbuild, '0.27.2']) {
			paths.push(join(modules, '.pnpm', 'esbuild@' + version, 'node_modules', 'esbuild'));
		}
	}
	const found = paths.find(path => existsSync(join(path, 'package.json')));
	if (!found) throw new Error('Missing ' + name + '. Run npm.cmd install --prefix web --ignore-scripts --no-audit --no-fund then retry.');
	return found;
}

const esbuild = require(dependency('esbuild'));
const product = await json(join(code, 'product.json'));
product.version = (await json(join(code, 'package.json'))).version;
product.urlProtocol = 'unigravity-app'; // Keep application links distinct from workspace URIs.
delete product.extensionsGallery;
delete product.commit; // Use Code OSS's DOM-based built-in extension scanner.
const main = 'vs/workbench/workbench.web.main.internal';
const workers = [
	'vs/editor/common/services/editorWebWorkerMain',
	'vs/workbench/api/worker/extensionHostWorkerMain',
	'vs/workbench/contrib/notebook/common/services/notebookWebWorkerMain',
	'vs/workbench/services/languageDetection/browser/languageDetectionWebWorkerMain',
	'vs/workbench/services/search/worker/localFileSearchMain',
	'vs/workbench/contrib/output/common/outputLinkComputerMain',
	'vs/workbench/contrib/mediaPreview/browser/imageEncoderWorkerMain',
	'vs/workbench/services/textMate/browser/backgroundTokenization/worker/textMateTokenizationWorker.workerMain',
	...['linux', 'darwin', 'win'].map(os => 'vs/workbench/services/keybinding/browser/keyboardLayouts/layout.contribution.' + os)
];
console.log('Bundling the Code OSS web workbench, editor and workers…');
await esbuild.build({
	absWorkingDir: code,
	entryPoints: [
		{ in: join(import.meta.dirname, 'main.ts'), out: main },
		...workers.map(out => ({ in: join(src, out + '.ts'), out }))
	],
	outdir: join(dest, 'out'),
	bundle: true, minifyWhitespace: true, platform: 'neutral', format: 'esm', target: 'es2024',
	packages: 'external', treeShaking: true,
	tsconfigRaw: { compilerOptions: { experimentalDecorators: true, useDefineForClassFields: false } },
	loader: { '.ttf': 'file', '.svg': 'file', '.png': 'file', '.sh': 'file' },
	assetNames: 'media/[name]-[hash]',
	banner: { js: '/*! Code - OSS | Copyright (c) Microsoft Corporation | MIT License, see LICENSE.txt */' },
	logLevel: 'warning', logOverride: { 'unsupported-require-call': 'silent' },
	plugins: [{
		name: 'v3-product',
		setup(build) {
			build.onLoad({ filter: /[\\/]platform[\\/]product[\\/]common[\\/]product\.ts$/ }, async ({path}) => {
				const source = await readFile(path, 'utf8');
				const contents = source.replace('{ /*BUILD->INSERT_PRODUCT_CONFIGURATION*/ }', () => JSON.stringify(product));
				return { loader: 'ts', contents };
			});
		}
	}]
});

async function copy(from, to) {
	await mkdir(join(to, '..'), { recursive: true });
	await cp(from, to, { recursive: true, dereference: true,
		filter: path => !['node_modules', '.git', 'test', 'tests'].includes(basename(path)) && !path.endsWith('.map') });
}

console.log('Copying browser resources and language grammars…');
const resources = [
	'vs/editor/common/languages/{highlights,injections}/*.scm',
	'vs/workbench/browser/media/code-icon.svg',
	'vs/workbench/browser/parts/editor/media/letterpress*.svg',
	'vs/workbench/services/extensions/worker/webWorkerExtensionHostIframe.html',
	'vs/workbench/contrib/webview/browser/pre/*.{js,html}',
	'vs/platform/accessibilitySignal/browser/media/*.mp3',
	'vs/workbench/contrib/welcomeGettingStarted/common/media/**/*.{svg,png}',
	'vs/workbench/contrib/{extensions,welcomeOnboarding}/browser/media/*.{svg,png}',
	'vs/workbench/services/extensionManagement/common/media/*.{svg,png}'
];
for await (const file of glob(resources, { cwd: src })) {
	await copy(join(src, file), join(dest, 'out', file));
}

const runtime = {
	// Code OSS loads these UMD scripts lazily via importAMDNodeModule.
	'@xterm/xterm': ['lib/xterm.js'],
	'@xterm/addon-clipboard': ['lib/addon-clipboard.js'],
	'@xterm/addon-image': ['lib/addon-image.js'],
	'@xterm/addon-ligatures': ['lib/addon-ligatures.js'],
	'@xterm/addon-progress': ['lib/addon-progress.js'],
	'@xterm/addon-search': ['lib/addon-search.js'],
	'@xterm/addon-serialize': ['lib/addon-serialize.js'],
	'@xterm/addon-unicode11': ['lib/addon-unicode11.js'],
	'@xterm/addon-webgl': ['lib/addon-webgl.js'],
	'vscode-textmate': ['release/main.js'],
	'vscode-oniguruma': ['release/main.js', 'release/onig.wasm'],
	'@vscode/iconv-lite-umd': ['lib'],
	'jschardet': ['dist/jschardet.min.js'],
	'@vscode/tree-sitter-wasm': ['wasm'],
	'@vscode/vscode-languagedetection': ['dist/lib', 'model']
};
for (const [pkg, files] of Object.entries(runtime)) {
	const folder = dependency(pkg);
	for await (const license of glob('LICENSE*', { cwd: folder })) files.push(license);
	for (const file of files) await copy(join(folder, file), join(dest, 'node_modules', pkg, file));
}

// Use the upstream browser builds for these built-ins only. Keep the client
// and language server paths relative to the extension, as Code OSS expects.
const browserExtensions = new Map([
	['ipynb', ['dist/browser']],
	['emmet', ['dist/browser']],
	['html-language-features', ['client/dist/browser', 'server/dist/browser']],
	['css-language-features', ['client/dist/browser', 'server/dist/browser']],
	['typescript-language-features', ['dist/browser']]
]);
const extensions = [];
const names = [
	'theme-defaults', 'theme-seti', 'theme-modern-icons', 'python', 'cpp', 'rust', 'notebook-renderers',
	'javascript', 'typescript-basics', 'json', 'html', 'css', 'scss', 'less',
	'markdown-basics', 'xml', 'yaml', 'ini', 'diff', 'java', 'go', 'csharp', 'ruby',
	'php', 'powershell', 'bat', 'shellscript', 'make', 'docker', 'sql', 'lua', 'swift', 'perl',
	...browserExtensions.keys()
];
for (const extensionPath of names) {
	const folder = join(code, 'extensions', extensionPath);
	const packageJSON = await json(join(folder, 'package.json'));
	const outputs = browserExtensions.get(extensionPath);
	if (outputs) {
		console.log('Bundling Code OSS ' + extensionPath + '…');
		execFileSync(process.execPath, ['esbuild.browser.mts'], { cwd: folder, stdio: 'inherit' });
		for (const output of outputs) {
			await copy(join(folder, output), join(dest, 'extensions', extensionPath, output));
		}
	} else if (packageJSON.main || packageJSON.browser) {
		throw Error('Expected a declarative extension: ' + extensionPath);
	}
	if ((outputs || extensionPath === 'notebook-renderers') && packageJSON.icon) {
		await copy(join(folder, packageJSON.icon), join(dest, 'extensions', extensionPath, packageJSON.icon));
	}
	if (extensionPath === 'ipynb' || extensionPath === 'notebook-renderers') {
		const out = extensionPath === 'ipynb' ? 'notebook-out' : 'renderer-out';
		execFileSync(process.execPath, ['esbuild.notebook.mts'], { cwd: folder, stdio: 'inherit' });
		await copy(join(folder, out), join(dest, 'extensions', extensionPath, out));
	}
	const nls = join(folder, 'package.nls.json');
	extensions.push({ extensionPath, packageJSON, packageNLS: existsSync(nls) ? await json(nls) : undefined });
	for await (const file of glob(['*.json', '*.jsonc', '*.plist', 'LICENSE*', 'ThirdPartyNotices*',
		'icons', 'fileicons', 'themes', 'syntaxes', 'snippets', 'language-configuration', 'fonts', 'resources'], { cwd: folder })) {
		await copy(join(folder, file), join(dest, 'extensions', extensionPath, file));
	}
}
// Import just the upstream notebook renderer, without a second Markdown editor.
const markdown = join(code, 'extensions', 'markdown-language-features');
const { name, publisher, version, license, engines, contributes } = await json(join(markdown, 'package.json'));
execFileSync(process.execPath, ['esbuild.notebook.mts'], { cwd: markdown, stdio: 'inherit' });
await copy(join(markdown, 'notebook-out'), join(dest, 'extensions', name, 'notebook-out'));
extensions.push({ extensionPath: name, packageJSON: {
	name, publisher, version, license, engines, contributes: { notebookRenderer: contributes.notebookRenderer }
} });
// Code Runner's V3 fork uses the existing browser extension host and vscode API.
const runner = join(import.meta.dirname, 'code-runner');
const runnerDest = join(dest, 'extensions', 'code-runner');
for (const file of ['package.json', 'LICENSE']) await copy(join(runner, file), join(runnerDest, file));
await esbuild.build({
	entryPoints: [join(runner, 'extension.ts')], outfile: join(runnerDest, 'extension.js'),
	bundle: true, format: 'cjs', platform: 'browser', target: 'es2024', external: ['vscode'],
	banner: { js: '/*! Code Runner | Copyright (c) 2017 Jun Han | MIT License, see LICENSE */' }
});
extensions.push({ extensionPath: 'code-runner', packageJSON: await json(join(runner, 'package.json')) });
await writeFile(join(dest, 'extensions.json'), JSON.stringify(extensions));
for (const file of ['LICENSE.txt', 'ThirdPartyNotices.txt']) await copy(join(code, file), join(dest, file));
await copy(join(import.meta.dirname, 'index.html'), join(dest, 'index.html'));
await import('../execution/build.mjs');
console.log('Editor ready. Start V3 with Start Unigravity.bat (option 1)');
