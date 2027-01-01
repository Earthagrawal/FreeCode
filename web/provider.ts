import { Emitter, Event } from '../workbench/src/vs/base/common/event.js';
import { toDisposable } from '../workbench/src/vs/base/common/lifecycle.js';
import { URI } from '../workbench/src/vs/base/common/uri.js';
import {
	createFileSystemProviderError, FileSystemProviderErrorCode as Code, FileChangeType as Change,
	FileSystemProviderCapabilities as Cap, FileType, type IStat, type IFileChange,
	type IFileSystemProviderWithFileReadWriteCapability, type IFileWriteOptions,
	type IFileDeleteOptions, type IFileOverwriteOptions
} from '../workbench/src/vs/platform/files/common/files.js';

export interface Mount { id: string; name: string; path: string; caseSensitive: boolean; selected: boolean; generation: string; client: string }
const headers = { 'X-Unigravity': 'workbench' };
const errors: Record<number, Code> = {
	403: Code.NoPermissions, 404: Code.FileNotFound, 409: Code.FileExists,
	410: Code.Unavailable, 413: Code.FileTooLarge, 422: Code.FileNotADirectory
};

export async function currentMount(): Promise<Mount> {
	const response = await fetch('/api/workbench/mount', { headers, cache: 'no-store' });
	if (!response.ok) throw new Error('Unable to open V3 workspace (' + response.status + ')');
	return response.json();
}

type Snapshot = { uri: URI; stat?: IStat | null; children?: Map<string, FileType>; refs: number };

export class MountProvider implements IFileSystemProviderWithFileReadWriteCapability {
	readonly root: URI;
	readonly capabilities: Cap;
	readonly onDidChangeCapabilities = Event.None;
	private readonly changes = new Emitter<readonly IFileChange[]>();
	readonly onDidChangeFile = this.changes.event;
	private readonly observed = new Map<string, Snapshot>();
	private polling?: Promise<void>;
	private writes = 0;
	get busy() { return this.writes !== 0; }

	constructor(private readonly mount: Mount) {
		this.root = URI.from({ scheme: 'unigravity', authority: mount.id, path: '/' + mount.name });
		this.capabilities = Cap.FileReadWrite | (mount.caseSensitive ? Cap.PathCaseSensitive : 0);
	}

	private path(uri: URI): string {
		const root = this.root.path;
		if (uri.scheme !== this.root.scheme || uri.authority !== this.root.authority ||
			(uri.path !== root && !uri.path.startsWith(root + '/'))) {
			throw createFileSystemProviderError('Outside the V3 mount', Code.FileNotFound);
		}
		return uri.path.slice(root.length + 1) || '.';
	}

	async terminalCwd(folder: URI = this.root): Promise<string> {
		const relative = this.path(folder);
		// The existing stat endpoint rejects stale mount IDs and linked paths.
		const stat = await this.stat(folder);
		if (stat.type !== FileType.Directory) throw new Error('Select an existing workspace folder.');
		if (relative === '.') return this.mount.path;
		return URI.joinPath(URI.file(this.mount.path), relative).fsPath;
	}

	private isParent(uri: URI) {
		return uri.authority === this.root.authority && (uri.path === '/' || uri.path === '');
	}

	private async request(operation: string, path: string, options: Record<string, string> = {}, body?: BodyInit) {
		const query = new URLSearchParams({ mount: this.mount.id, path, ...options });
		const response = await fetch('/api/workbench/fs/' + operation + '?' + query, { method: 'POST', headers, body });
		if (!response.ok) {
			const reason = await response.json().catch(() => ({}));
			throw createFileSystemProviderError(String(reason.detail || response.statusText), errors[response.status] ?? Code.Unknown);
		}
		return response;
	}

	async stat(uri: URI): Promise<IStat> {
		if (this.isParent(uri)) return { type: FileType.Directory, ctime: 0, mtime: 0, size: 0 };
		const key = this.path(uri);
		const result = await (await this.request('stat', key)).json();
		const observed = this.observed.get(key);
		if (observed && observed.stat === undefined) observed.stat = result;
		return result;
	}

	private async entries(key: string): Promise<[string, FileType][]> {
		return (await this.request('readdir', key)).json();
	}

	async readdir(uri: URI, maxChildren?: number): Promise<[string, FileType][]> {
		if (this.isParent(uri)) return [[this.mount.name, FileType.Directory]];
		const key = this.path(uri);
		const children = await this.entries(key);
		if (maxChildren !== undefined && children.length > maxChildren) {
			throw createFileSystemProviderError('Too many entries', Code.FileTooLarge);
		}
		const item = this.observe(uri);
		item.children = new Map(children);
		// Only keep a bounded set of recently expanded folders in the polling loop.
		if (this.observed.size > 256) {
			for (const [name, entry] of this.observed) {
				if (entry.refs === 0 && entry !== item) { this.observed.delete(name); break; }
			}
		}
		return children;
	}

	async readFile(uri: URI) {
		return new Uint8Array(await (await this.request('read', this.path(uri))).arrayBuffer());
	}

	private async mutate(operation: string, uri: URI, options: Record<string, string>, body?: BodyInit) {
		this.writes++;
		try {
			await this.request(operation, this.path(uri), options, body);
		} finally { this.writes--; }
	}

	async writeFile(uri: URI, content: Uint8Array, options: IFileWriteOptions) {
		await this.mutate('write', uri, { create: String(options.create), overwrite: String(options.overwrite) },
			new Uint8Array(content));
		this.changes.fire([{ type: options.overwrite ? Change.UPDATED : Change.ADDED, resource: uri }]);
	}

	async mkdir(uri: URI) {
		await this.mutate('mkdir', uri, {});
		this.changes.fire([{ type: Change.ADDED, resource: uri }]);
	}

	async rename(from: URI, to: URI, options: IFileOverwriteOptions) {
		await this.mutate('rename', from, { to: this.path(to), overwrite: String(options.overwrite) });
		this.changes.fire([{ type: Change.DELETED, resource: from }, { type: Change.ADDED, resource: to }]);
	}

	async delete(uri: URI, options: IFileDeleteOptions) {
		await this.mutate('delete', uri, { recursive: String(options.recursive) });
		this.changes.fire([{ type: Change.DELETED, resource: uri }]);
	}

	private observe(uri: URI): Snapshot {
		const key = this.path(uri);
		let entry = this.observed.get(key);
		if (!entry) {
			entry = { uri, refs: 0 };
			this.observed.set(key, entry);
		}
		return entry;
	}

	watch(uri: URI) {
		if (this.isParent(uri)) return toDisposable(() => {});
		const item = this.observe(uri);
		item.refs++;
		return toDisposable(() => {
			if (--item.refs === 0 && !item.children) this.observed.delete(this.path(uri));
		});
	}

	poll() {
		return this.polling ??= this.update().finally(() => { this.polling = undefined; });
	}

	private async update() {
		const tracked = [...this.observed];
		const changes: IFileChange[] = [];
		for (let start = 0; start < tracked.length; start += 4096) {
			const batch = tracked.slice(start, start + 4096);
			const response = await this.request('poll', '.', {}, JSON.stringify(batch.map(([name]) => name)));
			const stats: (IStat | null)[] = await response.json();
			for (const [i, [key, item]] of batch.entries()) {
				const before = item.stat;
				const after = stats[i];
				if (before?.mtime === after?.mtime && before?.size === after?.size && before?.type === after?.type && before !== undefined) continue;
				if (after?.type === FileType.Directory && item.children) {
					const next = new Map(await this.entries(key));
					for (const name of item.children.keys()) {
						if (!next.has(name)) changes.push({ type: Change.DELETED, resource: URI.joinPath(item.uri, name) });
					}
					for (const [name, type] of next) {
						if (item.children.get(name) !== type) changes.push({ type: Change.ADDED, resource: URI.joinPath(item.uri, name) });
					}
					item.children = next;
				} else if (before !== undefined && (after || before)) {
					changes.push({ type: !after ? Change.DELETED : before ? Change.UPDATED : Change.ADDED, resource: item.uri });
				}
				item.stat = after;
			}
		}
		if (changes.length) this.changes.fire(changes);
	}
}
