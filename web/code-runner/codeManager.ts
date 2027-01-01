// Adapted from Code Runner src/codeManager.ts, Copyright (c) 2017 Jun Han.
// MIT, see LICENSE. Only whole files are run. The workbench owns the PTY.
import * as vscode from "vscode";

const executorMap = ["c", "cpp", "python", "rust", "go", "java", "javascript", "typescript", "javascriptreact", "typescriptreact"];
const byExtension = "executorMapByFileExtension";
type Runners = Record<string, string | string[]>;
const interpreter = "pythonPath";

function extensionOf(document: vscode.TextDocument) {
    return document.uri.path.match(/\.[^./]+$/)?.[0].toLowerCase();
}

function runtimeArgs(value: string | string[]): string[] | undefined {
    // Keep paths with spaces intact. For simple commands such as "dart run"
    // the extra words are literal arguments. No shell parsing or expansion.
    let args: string[];
    if (typeof value === "string") {
        const input = value.trim().replace(/^"([^"]+\.exe)"$/i, "$1");
        args = /^[a-z]:[\\/]/i.test(input) ? [input] : input.split(/\s+/);
    } else {
        args = value;
    }
    if (!Array.isArray(args) || !args.length || !args.every(arg => typeof arg === "string")) return;
    if (!/^(?:[\w+.-]+|[a-z]:[\\/][^"<>|?*\r\n]+\.exe)$/i.test(args[0]) || /\.(cmd|bat|ps1)$/i.test(args[0])) return;
    return args;
}

export class CodeManager {
    private request = 0;

    constructor(private readonly state: vscode.Memento) {}

    public async run(languageId?: string, fileUri?: vscode.Uri) {
        const request = ++this.request;
        const editor = vscode.window.activeTextEditor;
        let document = editor?.document;
        if (fileUri && fileUri.toString() !== document?.uri.toString()) {
            document = await vscode.workspace.openTextDocument(fileUri);
        }
        if (!document || document.uri.scheme !== "unigravity") {
            return vscode.window.showInformationMessage("Open a saved file in the mounted workspace first.");
        }
        const ext = extensionOf(document);
        const runners = vscode.workspace.getConfiguration("code-runner").get<Runners>(byExtension, {});
        const runner = !languageId && ext ? runners[ext] : undefined;
        let executor = languageId ?? document.languageId;
        let custom: string[] = [];
        if (runner !== undefined || !executorMap.includes(executor)) {
            const selected = runner ?? await this.chooseRuntime(ext);
            if (selected === undefined) return;
            const args = runtimeArgs(selected);
            if (!args) {
                return vscode.window.showErrorMessage("Choose an executable using Run Code: Set Runtime for File Type.");
            }
            custom = args;
            executor = "custom";
        }
        if (request !== this.request) return;
        return vscode.commands.executeCommand("_unigravity.runFile", document.uri, executor,
            this.state.get<string>(interpreter, "auto"), custom);
    }

    public async setRuntime() {
        const document = vscode.window.activeTextEditor?.document;
        const ext = document && extensionOf(document);
        if (!ext) return vscode.window.showInformationMessage("Open a file with a filename extension first.");
        await this.chooseRuntime(ext);
    }

    private async chooseRuntime(ext: string | undefined) {
        const config = vscode.workspace.getConfiguration("code-runner");
        const current = { ...config.get<Runners>(byExtension, {}) };
        const previous = ext && current[ext];
        const input = await vscode.window.showInputBox({
            title: ext ? "Choose a runtime for " + ext + " files" : "Choose a runtime for this file",
            prompt: "The file path is added automatically." + (previous ? " Clear to restore the default." : ""),
            value: typeof previous === "string" ? previous : "",
            placeHolder: "ruby, dart run, or C:\\Program Files\\Ruby\\bin\\ruby.exe",
            validateInput: value => (previous && !value.trim()) || runtimeArgs(value)
                ? undefined : "Use an executable name or the full path to an .exe file."
        });
        if (input === undefined) return;
        const command = input.trim();
        if (ext) {
            if (command) current[ext] = command;
            else delete current[ext];
            await config.update(byExtension, current, vscode.ConfigurationTarget.Global);
        }
        return command || undefined;
    }

    public runCustomCommand() {
        // Custom project commands belong to the native workspace task picker.
        return vscode.commands.executeCommand("workbench.action.tasks.runTask");
    }

    public async runByLanguage() {
        const other = "Other executable…";
        const languageId = await vscode.window.showQuickPick([...executorMap, other], { placeHolder: "Type or select language to run" });
        if (languageId !== undefined) {
            return this.run(languageId === other ? "custom" : languageId);
        }
    }

    public stop() {
        ++this.request;
        return vscode.commands.executeCommand("_unigravity.stopRun");
    }

    public async selectPythonInterpreter() {
        const current = this.state.get<string>(interpreter, "auto");
        const choice = await vscode.window.showQuickPick([
            { label: "Auto Detect", description: "Nearest .venv or venv, then bundled Python", value: "auto" },
            { label: "Bundled Python", value: "bundled" },
            { label: "Enter interpreter path...", value: "manual" }
        ], { placeHolder: "Workspace Python interpreter (current: " + current + ")" });
        if (!choice) return;
        let value = choice.value;
        if (value === "manual") {
            const path = await vscode.window.showInputBox({
                prompt: "Absolute path to python.exe",
                value: current.endsWith(".exe") ? current : "",
                validateInput: input => /^[a-z]:[\\/](?:[^"<>|?*]+[\\/])?python\.exe$/i.test(input.trim())
                    ? undefined : "Enter the full path to python.exe without quotes."
            });
            if (!path) return;
            value = path.trim();
        }
        await this.state.update(interpreter, value);
    }
}
