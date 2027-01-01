<div align="center">
  <img src="icons/unigravity.png" width="104" alt="Unigravity logo">
  <h1>Unigravity</h1>
  <strong>Code on your own PC with the AI you already use in your browser.</strong>
  <p>Give a compatible assistant access to your project files and carry your progress between chats.<br>No separate Claude Code or Codex subscription required.</p>
  <p>
    <a href="https://github.com/Earthagrawal/FreeCode/releases"><strong>Windows releases</strong></a> ·
    <a href="#install-unigravity">Install</a> ·
    <a href="#set-up-the-tunnel">Set up the tunnel</a> ·
    <a href="#connect-your-ai">Connect your AI</a> ·
    <a href="#build-from-source">Build from source</a>
  </p>
  <p><kbd>Windows x64</kbd> &nbsp; <kbd>Code OSS</kbd> &nbsp; <kbd>MCP</kbd> &nbsp; <kbd>Project memory</kbd></p>
</div>

## Why I built Unigravity

My Jio plan gave me Google AI Pro. I could use the Gemini model I wanted in my browser, but I couldn't get that same model in Antigravity since I was using a promotional subscription). Fair enough. But my code was sitting in a private folder on my laptop, one window away.

A lot of people in my college hostel had the same Jio benefit. We were still talking about paying for Claude Code or Codex. **Why buy a second subscription just to let the first assistant work on our code?**

I built Unigravity to close that gap. I used Gemini on the web to work directly on my local files, then ran the code in Unigravity’s terminal. That’s how I worked on my college project and my entry for [AccioJob’s India AI Open](https://acciojob.com/aiopen) in December.

The next problem came when I switched assistants. The files were there, but the reasoning behind yesterday’s changes was buried in another chat. So I gave each project its own memory.

- **Use access you already have:** Any free tier or bundled plan can work if it supports custom remote MCP connections. Your provider’s usage limits still apply.
- **Work on Local folder:** Ask the assistant to find and edit the relevant files, review its changes in the editor, and run them locally.
- **Pick up where you left off:** Saved a decision with one assistant? ask another to check it against the code.

## Try a handoff

Yesterday you traced a startup bug with one assistant. Today you want a second opinion. Keep the same project selected and try these prompts across two chats.

If you enable chat saving, connected assistants can also search saved ChatGPT, Gemini, and Claude conversations for that project.

**1 · Explore the code in your first chat**

> Trace what happens when the app starts. Show me the entry point and the first three functions it calls. Cite file paths and flag anything you’re unsure about. Leave the files unchanged.

**2 · Save the useful parts before you leave**

> Use `decision_and_task_memory` to save our findings, open questions, and the next thing to verify. Keep confirmed behavior separate from guesses.

**3 · Open a fresh chat, even with a different assistant**

> Use `resume_session` to read the project summary. Check the first open question against the current files and tell me what you found.

The summary belongs to the project. You can use it across sessions without saving entire conversations.

## Installing Unigravity

1. Open [GitHub Releases](https://github.com/Earthagrawal/FreeCode/releases). Under **Assets**, choose **`Unigravity_Windows.zip`**. GitHub’s **Source code (zip)** contains the developer files. If the Windows ZIP isn't listed yet, [build from source](#build-from-source).
2. Right-click the downloaded ZIP → **Extract All**. Choose a short, writable folder such as `C:\Unigravity`. Keep the extracted files and folders together.
3. Open the extracted folder and double-click **`Unigravity.exe`**. Leave it running. If a Tailscale page opens in your browser, keep that tab open for step 1.
4. In the bottom panel, open **Mounted Project → Switch Folder**. For your first connection, try a small project without passwords, API keys, or private data.

**Just want the local editor?** Open `Start Unigravity.bat` and choose **2** for standalone Electron. You can skip the tunnel guide.

## Set up the tunnel

**Local MCP Running** means the server is ready on your PC. MCP stands for Model Context Protocol. A web assistant also needs an address it can reach. Unigravity uses Tailscale Funnel to give it an HTTPS address ending in `/mcp`. The Tailscale connection is built in.

> [!IMPORTANT]
> Funnel makes the endpoint reachable over the internet. An authorized assistant can read, create, and edit files in the selected project. Only approve clients you trust. Keep your Login PIN out of chats and screenshots.

### 1. Sign in and connect your device

If the browser opened automatically, sign in to Tailscale there. Otherwise, click **↑** beside the Windows clock, right-click the **UG** icon, and select **Open Tailscale sign-in**.

<img src="docs/setup/tray.png" width="460" alt="Windows tray with the Unigravity menu open. Open Tailscale sign-in is the second item.">

Sign in or create a Tailscale account. You can use Google. On **Connect device**, check that the device and account are yours, then click **Connect**. The screen below is waiting for your approval.

<img src="docs/setup/connect.png" width="490" alt="Tailscale Connect device prompt with the blue Connect button awaiting approval">

Use the same account for the next two steps. If someone else manages your Tailscale network, ask them to review the settings with you.

### 2. Enable HTTPS

Open [Tailscale DNS settings](https://console.tailscale.com/admin/dns). You should see **DNS** selected on the left. Scroll down past **Tailnet DNS name**. You’ll get the address to copy from Unigravity in step 4.

<img src="docs/setup/dns.png" width="880" alt="Tailscale DNS page showing the start of the page above the certificate settings">

Check that **MagicDNS** is on. Under **HTTPS Certificates**, click **Enable HTTPS** and confirm if prompted.

**Already see “Disable HTTPS…” like the screenshot below?** HTTPS is enabled. Leave it on and continue.

<img src="docs/setup/https.png" width="550" alt="HTTPS Certificates after setup. The Disable HTTPS button means HTTPS is already enabled.">

### 3. Allow Tailscale Funnel

1. Open [Tailscale Access Controls](https://console.tailscale.com/admin/acls/file). The screenshot shows the **JSON editor** before you scroll. You can leave the JSON alone.
2. Scroll down **inside the panel on the right** and expand **Funnel (Beta)** or **Funnel**.
3. Select **Add Funnel to policy** and review any confirmation. If Funnel is already allowed for your device, skip this step.

<img src="docs/setup/funnel.png" width="940" alt="Access controls JSON editor with the separately scrollable Docs panel on the far right. Scroll down there to find Funnel.">

After scrolling, look for **Funnel (Beta)** between **Tailscale SSH** and **GitOps**. This screenshot shows the expanded section. Leave the SSH settings unchanged.

<img src="docs/setup/funnel-panel.png" width="360" alt="Expanded Funnel Beta section below Tailscale SSH in the right sidebar">

On a shared network, review who will get Funnel access before approving. The default policy can allow all members to use it. [Tailscale Funnel guide](https://tailscale.com/docs/features/tailscale-funnel)

### 4. Restart and check the tunnel

1. Save your work. Right-click the **UG** tray icon → **Quit Unigravity**, then reopen **`Unigravity.exe`**.
2. At the bottom of the editor, find the row of tabs containing **Terminal**. Open **Remote MCP** and click **Check Tunnel**.
3. Look for **Permanent MCP URL**. It should look something like `https://your-device.your-network.ts.net/mcp`.
4. Give the new address a minute or two to become reachable. If it still says **Waiting for tunnel**, click **Check Tunnel** again.

<details>
<summary>Still waiting for a URL?</summary>

- Check that you opened `Unigravity.exe` or chose option **1** in the launcher. Option **2** starts the local editor without Funnel.
- Check your browser for a pending **Connect** prompt. You can reopen it from the [tray menu](#1-sign-in-and-connect-your-device).
- Confirm that HTTPS and Funnel are enabled on the same Tailscale network you joined. After changing either setting, quit and reopen Unigravity.
- If you have a URL but your assistant can’t reach it yet, allow more time for DNS to update. Keep the app open.

</details>

## Connect your AI

**For Gemini on the web**

1. In **Remote MCP**, click **Copy** beside **Permanent MCP URL**. Copy the full address including `/mcp`.
2. Open [Gemini](https://gemini.google.com/) on your computer. Go to **Settings → Connected Apps**. On some accounts, open **Personal Intelligence** first.
3. Under **Custom apps**, paste the URL into the setup field or choose **Add a custom app**. Follow the connection prompts.
4. When the Unigravity authorization page opens, copy the **Login PIN** from **Remote MCP**, enter it on that page, and choose **Approve Access**.

**Missing Custom apps?** Check [Google’s eligibility requirements](https://support.google.com/gemini/answer/17209137). Availability depends on your region, account, and settings. You can also use another client that supports remote MCP and OAuth. Add the same URL in its MCP settings and authorize it separately.

**Test the connection** with a question you can verify in the editor.

> Use Unigravity to list the top-level files in my project. Which file would you open first to understand how it starts? Don’t change anything.

Compare the answer with **Explorer**. Once the files match, you’re ready to work. Keep Unigravity running while you chat.

**Run your code** with **Run Code** or open the terminal with <kbd>Ctrl</kbd> + <kbd>&#96;</kbd>. The Windows bundle includes Python with pip and IPykernel, JavaScript with Node.js and npm, TypeScript, C/C++ with MinGW, and Go.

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
