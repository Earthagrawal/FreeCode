// The shell owns the interactive prompt. The existing helper still resolves
// the tools and starts each program with its original argv and inherited PTY.
export function powerShellArgs(node: string, helper: string, args: string[], id: string) {
	// Keep paths out of PowerShell syntax and Code OSS variable substitution.
	const bytes = new TextEncoder().encode(JSON.stringify({ node, helper, args }));
	let binary = '';
	for (const byte of bytes) binary += String.fromCharCode(byte);
	const script = [
		'& {',
		`$run = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('${btoa(binary)}')) | ConvertFrom-Json;`,
		'$argv = $run.args;',
		`try { & $run.node $run.helper --powershell ${id} @argv } finally {`,
		'if ([Console]::CursorLeft) { [Console]::WriteLine() };',
		`[Console]::Write([char]27 + ']633;P;RunCode=${id}:done' + [char]7)`,
		'} }'
	].join(' ');
	return ['-NoLogo', '-NoProfile', '-NoExit', '-Command', script];
}

// ConPTY can split an OSC property across reads. Only accept this run's ID.
export function runSignals(id: string, notify: (event: 'missing' | 'done') => void) {
	const prefix = '\x1b]633;P;RunCode=' + id + ':';
	let tail = '';
	return (data: string) => {
		const text = tail + data;
		const last = text.lastIndexOf('\x07');
		tail = text.slice(Math.max(last + 1, text.length - prefix.length - 7));
		if (last < 0) return;
		for (const part of text.slice(0, last).split('\x07')) {
			const start = part.lastIndexOf(prefix);
			if (start < 0) continue;
			const event = part.slice(start + prefix.length);
			if (event === 'done' || event === 'missing') notify(event);
		}
	};
}
