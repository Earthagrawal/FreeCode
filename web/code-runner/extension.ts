// Code Runner, Copyright (c) 2017 Jun Han. MIT, see LICENSE. Adapted for V3.
import * as vscode from "vscode";
import { CodeManager } from "./codeManager";

export function activate(context: vscode.ExtensionContext) {

    const codeManager = new CodeManager(context.workspaceState);

    const run = vscode.commands.registerCommand("code-runner.run", (fileUri: vscode.Uri) => {
        return codeManager.run(undefined, fileUri);
    });

    const runCustomCommand = vscode.commands.registerCommand("code-runner.runCustomCommand", () => {
        return codeManager.runCustomCommand();
    });

    const runByLanguage = vscode.commands.registerCommand("code-runner.runByLanguage", () => {
        return codeManager.runByLanguage();
    });

    const stop = vscode.commands.registerCommand("code-runner.stop", () => {
        return codeManager.stop();
    });

    context.subscriptions.push(run);
    context.subscriptions.push(runCustomCommand);
    context.subscriptions.push(runByLanguage);
    context.subscriptions.push(stop);
    context.subscriptions.push(vscode.commands.registerCommand("code-runner.setRuntime", () => codeManager.setRuntime()));
    context.subscriptions.push(vscode.commands.registerCommand("code-runner.pythonInterpreter",
        () => context.workspaceState.get<string>("pythonPath", "auto")));
    context.subscriptions.push(vscode.commands.registerCommand("code-runner.selectPythonInterpreter",
        async () => {
            await codeManager.selectPythonInterpreter();
            if (vscode.workspace.isTrusted && vscode.workspace.notebookDocuments.length) {
                await vscode.commands.executeCommand("unigravity.refreshKernels");
            }
        }));
}

export function deactivate() {
}
