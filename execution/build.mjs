// Local Code OSS server subset from workbench/build/next/{index,resources}.ts.
// Keep the output below workbench so Node resolves its existing pnpm dependencies.
import { cp, mkdir, readFile, writeFile } from 'node:fs/promises';
import { createRequire, isBuiltin } from 'node:module';
import { join } from 'node:path';

const code = join(import.meta.dirname, '..', 'workbench');
const src = join(code, 'src');
const server = join(code, '.unigravity-server');
const outdir = join(server, 'out');
const esbuild = createRequire(join(code, 'extensions', 'package.json'))('esbuild');
const product = JSON.parse(await readFile(join(code, 'product.json'), 'utf8'));
delete product.commit;
delete product.extensionsGallery;
product.urlProtocol = 'unigravity-app';

console.log('Bundling Code OSS server, PTY host and extension host…');
await mkdir(join(server, 'extensions'), { recursive: true });
await mkdir(outdir, { recursive: true });
await cp(join(import.meta.dirname, 'run-file.mjs'), join(outdir, 'run-file.mjs'));
await cp(join(import.meta.dirname, 'interpreters.mjs'), join(outdir, 'interpreters.mjs'));
// Keep Python processes in the authenticated local workspace extension host.
const kernel = join(import.meta.dirname, 'python-kernel');
const kernelDest = join(server, 'extensions', 'python-kernel');
await mkdir(kernelDest, { recursive: true });
for (const file of ['package.json', 'kernel.py']) await cp(join(kernel, file), join(kernelDest, file));
await cp(join(code, 'LICENSE.txt'), join(kernelDest, 'LICENSE.txt'));
await esbuild.build({
	entryPoints: [join(kernel, 'extension.js')], outfile: join(kernelDest, 'extension.cjs'),
	bundle: true, platform: 'node', format: 'cjs', target: 'es2024', external: ['vscode'],
	banner: { js: '/*! Includes Code OSS ipynb | Copyright (c) Microsoft Corporation | MIT, see LICENSE.txt */' }
});
await writeFile(join(server, 'product.json'), JSON.stringify(product));
// The untranslated source retains inline English strings.
await writeFile(join(outdir, 'nls.messages.json'), '[]');
for (const name of ['package.json', 'LICENSE.txt', 'ThirdPartyNotices.txt']) {
	await cp(join(code, name), join(server, name));
}
for (const path of ['vs/workbench/contrib/terminal/common/scripts', 'vs/base/node/cpuUsage.sh', 'vs/base/node/ps.sh']) {
	await cp(join(src, path), join(outdir, path), { recursive: true });
}

// bootstrap-fork loads each child by its original relative path at runtime.
const entries = [
	'bootstrap-fork',
	'vs/platform/files/node/watcher/watcherMain',
	'vs/platform/terminal/node/ptyHostMain',
	'vs/workbench/api/node/extensionHostProcess',
	'server-main'
];
const { metafile } = await esbuild.build({
	metafile: true,
	absWorkingDir: code,
	entryPoints: entries.map(out => ({ in: join(src, out + '.ts'), out })),
	outdir, platform: 'node', format: 'esm', target: 'es2024',
	bundle: true, packages: 'external', treeShaking: true,
	tsconfigRaw: { compilerOptions: { experimentalDecorators: true, useDefineForClassFields: false } },
	loader: { '.ttf': 'file', '.svg': 'file', '.png': 'file', '.sh': 'file' },
	banner: { js: '/*! Code - OSS | Copyright (c) Microsoft Corporation | MIT License, see LICENSE.txt */' },
	logLevel: 'warning', logOverride: { 'unsupported-require-call': 'silent' },
	plugins: [{
		name: 'unigravity-local-server',
		setup(build) {
			build.onLoad({ filter: /[\\/]server-main\.ts$/ }, async ({ path }) => {
				// Only the launcher owns this pipe. Do not attach it to PTY children.
				const lifecycle = `if (process.env.UNIGRAVITY_SERVER_STDIN === '1') {
					delete process.env.UNIGRAVITY_SERVER_STDIN;
					process.stdin.once('end', () => process.exit(0));
					process.stdin.resume();
				}`;
				return { loader: 'ts', contents: lifecycle + '\n' + await readFile(path, 'utf8') };
			});
			build.onLoad({ filter: /[\\/]vs[\\/]base[\\/]node[\\/]id\.ts$/ }, async ({ path }) => {
				// The optional native Windows registry addon may not be built. Include its
				// import in Code OSS's existing SQM fallback, just like windowsVersion.ts.
				const source = await readFile(path, 'utf8');
				const contents = source.replace(/(const Registry = await import\('@vscode\/windows-registry'\);)\s*try \{/, 'try { $1');
				return { loader: 'ts', contents };
			});
		}
	}]
});

// Offline releases need the external packages, without pnpm's machine-local junctions.
const dependencies = new Set(['@vscode/native-watchdog']);
for (const output of Object.values(metafile.outputs)) {
	for (const { path, external } of output.imports) {
		if (!external || isBuiltin(path) || path.startsWith('.')) continue;
		dependencies.add(path.split('/').slice(0, path.startsWith('@') ? 2 : 1).join('/'));
	}
}
await writeFile(join(server, 'external-packages.json'), JSON.stringify([...dependencies].sort()));
