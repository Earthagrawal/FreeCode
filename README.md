<div align="center">
  <img src="icons/unigravity.png" width="112" alt="Unigravity logo">
  <h1>Unigravity</h1>
  <strong>Switch AI assistants without losing the thread of your project.</strong>
  <p>A Windows code editor that gives your AI chats a shared view of your files, decisions, and unfinished work.</p>
  <p>
    <a href="#quick-start">Quick start</a> ·
    <a href="#connect-your-ai">Connect your AI</a> ·
    <a href="#try-a-handoff">Try a handoff</a> ·
    <a href="#build-from-source">Build from source</a>
  </p>
  <p><kbd>Windows x64</kbd> &nbsp; <kbd>Code OSS</kbd> &nbsp; <kbd>MCP</kbd> &nbsp; <kbd>Project memory</kbd></p>
</div>

---

You traced a bug with one assistant yesterday. Today you want a second opinion. **Open the same folder and ask where you left off.** Unigravity lets the next assistant read the saved decisions, check the current code, and pick up the next task.

Unigravity runs on your PC. It connects compatible AI clients to the selected project through the [Model Context Protocol (MCP)](unigravity/server/project_tools.py). You choose the folder, work in the editor, and run the code locally.

## Quick start

Get `Unigravity_Windows.zip` from the repository’s **Releases** page when available, or [build it yourself](#build-from-source). Extract the whole ZIP to a short, writable path such as `C:\Unigravity`. Keep the folders beside the executable.

| I want to… | Open | What starts |
| --- | --- | --- |
| Work with an AI assistant | **`Unigravity.exe`** | Desktop editor, dashboard, and Tailscale tunnel |
| Code locally without a public tunnel | **`Start Unigravity.bat`** → **2** | Standalone Code OSS editor in Electron |

**Ready to run code?** Press <kbd>Ctrl</kbd> + <kbd>&#96;</kbd> for the integrated terminal, or use **Run Code**. The Windows bundle includes Python with pip and IPykernel, JavaScript with Node.js and npm, TypeScript, C/C++ with MinGW, and Go.

## Connect your AI

1. Open **Unigravity.exe** and use **Switch Folder** to select a project. Start with a folder you’re comfortable sharing.
2. Sign in to Tailscale when prompted. If the browser stays closed, right-click the Unigravity tray icon and select **Open Tailscale sign-in**.
3. In the dashboard, select **Check Tunnel**. Copy the **Permanent MCP URL** ending in `/mcp` into a remote MCP connection in your AI client. Connector availability depends on the client and account.
4. Enter the **Login PIN** in the authorization window and approve access. Keep Unigravity running while you work.

<details>
<summary><strong>First connection stuck on “Waiting for tunnel”?</strong></summary>

Check that your Tailscale network has HTTPS certificates enabled in [DNS settings](https://login.tailscale.com/admin/dns) and allows Funnel for this device in [Access controls](https://login.tailscale.com/admin/acls/file). Ask your network administrator if you don’t manage these settings.

Quit Unigravity from the tray, reopen it, and select **Check Tunnel** again. The release also includes [START_HERE.txt](packaging/START_HERE.txt).

</details>

> [!IMPORTANT]
> The tunnel makes your MCP endpoint reachable over the internet. An authorized assistant can read, create, and edit project files. Keep the PIN private and approve only clients you trust. If you enable chat saving, connected assistants can also search saved ChatGPT, Gemini, and Claude conversations for that project.

## Try a handoff

Try these prompts with two connected conversations. Keep the same project selected throughout.

**1 · Explore the code in your first chat**

> Trace what happens when the app starts. Show me the entry point and the first three functions it calls. Cite file paths and flag anything you’re unsure about. Leave the files unchanged.

**2 · Save the useful parts before you leave**

> Use `decision_and_task_memory` to save our findings, open questions, and the next thing to verify. Keep confirmed behavior separate from guesses.

**3 · Open a fresh chat, even with a different assistant**

> Use `resume_session` to read the project summary. Check the first open question against the current files and tell me what you found.

The summary belongs to the project. You can use it across sessions without saving entire conversations.

## Under the hood

| Capability | How it works | Source |
| --- | --- | --- |
| Project access | Browse the tree, search code, and read files. Edits check the file revision so stale changes can be caught. | [File tools](unigravity/tools.py) · [MCP bindings](unigravity/server/project_tools.py) |
| Project memory | Track goals, decisions, completed work, pending tasks, and file operations. Search previous records when you need the details. | [Memory](memory/) · [Session handling](unigravity/server/memory.py) |
| Desktop workspace | Work in the embedded editor beside the web panel, or launch the standalone Electron editor. | [Desktop](unigravity/shell/) · [Dashboard](ui/) · [Editor](web/) |
| Local execution | Run code with the bundled toolchains and use the integrated terminal. | [Runners](execution/) · [Runtimes](packaging/prepare_runtimes.py) |
| Remote connection | The Go tunnel provides the HTTPS endpoint. The local server handles authorization. | [Tunnel](tunnel/) · [OAuth](unigravity/server/oauth.py) |

## Build from source

Use a short checkout path such as `D:\UG` on Windows x64. The first build downloads dependencies and the pinned Code OSS source. Allow several GB of temporary disk space.

| Build tools | Versions and components |
| --- | --- |
| Python | 3.11.9 with pip |
| JavaScript | Node.js 24.23 with npm and pnpm 12.26 |
| Go and Git | Go 1.27 and Git |
| Visual Studio Build Tools | Desktop development with C++, matching x64 Spectre-mitigated libraries, and the Windows SDK |

With `python`, `node`, `npm`, `pnpm`, `go`, and `git` on your PATH, double-click **[Build Unigravity.bat](Build%20Unigravity.bat)** or run this from the repository root in PowerShell.

```powershell
& ".\Build Unigravity.bat"
```

The app is written to `Unigravity_Release\Unigravity.exe`. To create **both** the folder and `Unigravity_Windows.zip` in one build, use this command instead.

```powershell
& ".\Build Unigravity.bat" -Zip
```

Move previous release output aside before rebuilding. For distribution, use the ZIP generated by the build before launching the app or signing in.

### Customizing the editor

Put Code OSS changes in [`editor-src/`](editor-src/) at their upstream paths. The [restore script](packaging/restore_editor.py) downloads a pinned revision, verifies its checksum, and applies those files. The generated `workbench/` and `native-build/` directories are build outputs. Keep your edits in the source tree so they survive a clean rebuild.
