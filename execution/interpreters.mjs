import { existsSync, realpathSync } from 'node:fs';
import { dirname, isAbsolute, join, relative, sep } from 'node:path';

// Run Code and the notebook picker share the same nearest-environment order.
export function* projectInterpreters(cwd, root) {
	for (let dir = cwd; ; dir = dirname(dir)) {
		const path = relative(root, dir);
		if (isAbsolute(path) || path.split(sep)[0] === '..') return;
		for (const name of ['.venv', 'venv']) {
			const python = join(dir, name, 'Scripts', 'python.exe');
			if (existsSync(python) && !relative(python, realpathSync.native(python))) yield python;
		}
		if (!path || dirname(dir) === dir) return;
	}
}
