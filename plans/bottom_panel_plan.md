# Plan: Antigravity-Style Bottom Panel for HostelCode Controls

## Goal Description
Move the three HostelCode control sections (**Mounted Project Folder**, **File Names & Edits**, **Remote MCP `127.0.0.1:8766`**) from the right sidebar into an Antigravity IDE-style **Bottom Panel** below the center code editor (`ui/index.html`), matching the `Problems | Output | Debug Console | Terminal | Ports` tab strip shown in the reference screenshots—while keeping the **Right Panel** intact for upcoming use.

Following the **Ponytail** discipline (`SKILL.md`): zero backend changes are required (`server.py` and `hostelcode_app.py` remain untouched), and all existing DOM IDs, API calls, and helpers in `ui/index.html` are reused directly.

---

## User Review Required

> [!IMPORTANT]
> **Two quick defaults to confirm before implementation:**
> 1. **Default Active Bottom Tab**: Should **`Remote MCP 127.0.0.1:8766`** or **`Mounted Project Folder`** be selected on startup? (Plan defaults to **`Remote MCP 127.0.0.1:8766`** so the URL and PIN are immediately visible at launch.)
> 2. **Right Panel Temporary State**: While keeping `.right-pane` and `#resizerRight` intact for your upcoming features, should it display a clean minimal placeholder (e.g., subtle `Panel` header + collapse button) so it looks intentional until populated?

---

## Proposed Changes

### Layout Structure Overview

```
+-----------------------------------------------------------------------------------+
| [HC] HostelCode · FreeCode    [● Live] [◧][⬓][◨] [Theme] [Quit]                  |
+----------------+----------------------------------------+-------------------------+
| EXPLORER  4btn | [server.py x] [index.html x]           | RIGHT PANEL (Kept)      |
| v FreeCode     | server.py                              |                         |
|   > ui         |  1  import asyncio                     |  Reserved / ready for   |
|   py server.py |  2  ...                                |  upcoming features      |
|                |----------------------------------------|                         |
|                | Mounted Project Folder | File Names &  |                         |
|                | Edits (0) | [Remote MCP 127.0.0.1:8766]|  [⤢] [x]                |
|                |----------------------------------------|                         |
|                | URL: https://... [Copy]                |                         |
|                | PIN: A1B2C3      [Copy] [Rotate] [Chk] |                         |
+----------------+----------------------------------------+-------------------------+
```

---

### Frontend IDE Workbench & Bottom Panel

#### [MODIFY] `ui/index.html`
1. **Wrap Center Column (`.center-pane`)**:
   - Group `.editor-pane` (`flex: 1; min-height: 110px;`) and the new `.bottom-panel` inside a vertical flex container `<div class="center-pane">` between `#resizerLeft` and `#resizerRight`.
   - Add a `4px` horizontal drag handle (`#resizerBottom`) between `.editor-pane` and `.bottom-panel` to resize the bottom panel height dynamically (`min 120px`, capped against center height).

2. **Bottom Panel Header & Tabs (`.bottom-panel`)**:
   - Styled directly after the Antigravity bottom panel screenshot:
     - Left tab buttons (`data-bottom-tab`):
       - `Mounted Project Folder`
       - `File Names & Edits` (with `#backupCount` badge)
       - `Remote MCP` + `#portBadge` (`127.0.0.1:8766`)
     - Active tab uses the subtle rounded pill surface (`background: var(--bg-active)` / border) matching the `Ports` tab in the reference image.
     - Right action icons:
       - **Maximize / Restore** button (`toggleBottomMaximize()`) to expand `.bottom-panel` to full center height or restore.
       - **Close** (`×`) button (`toggleBottomPanel(false)`) to collapse the bottom panel, paired with a compact **Panel** toggle button in `.title-right` to reopen it anytime.

3. **Reuse Existing Controls Inside Bottom Tab Panes**:
   - Move the existing `#workspacePath`, `#btnPick`, `#backupsList`, `#backupCount`, `#mcpUrl`, `#loginPin`, `#portBadge`, and `#btnHealth` elements into the three `.bottom-pane` tab bodies—keeping every existing `id` and `onclick` handler intact so `refreshStatus()`, `refreshBackups()`, `undoBackup()`, `pickFolder()`, `rotatePin()`, `runHealthCheck()`, and `animatedCopy()` work without duplication.

4. **Preserve Right Panel (`#rightPane`)**:
   - Keep `<aside class="right-pane" id="rightPane">` and `#resizerRight` in the workbench with its responsive width (`clamp(280px, 20vw, 400px)`), displaying a minimal placeholder header/empty card ready for upcoming features.

5. **3 Titlebar Panel Toggle Buttons (`.title-right`)**:
   - Add the 3 Antigravity-style layout toggle icon buttons in `.title-right` (matching the screenshot: Left Sidebar, Bottom Panel, Right Sidebar):
     - **Toggle Left Explorer** (`data-panel="left"`): icon showing left sidebar split; toggles `#explorerPane` + `#resizerLeft`.
     - **Toggle Bottom Panel** (`data-panel="bottom"`): icon showing bottom split; toggles `#bottomPanel` + `#resizerBottom` (synced with the bottom panel's `×` close button).
     - **Toggle Right Panel** (`data-panel="right"`): icon showing right sidebar split; toggles `#rightPane` + `#resizerRight`.
   - Active (open) buttons show the subtle rounded pill background (`var(--bg-active)`) and filled panel region in the SVG; collapsed panels apply `display: none` via one shared `.is-collapsed` class and one shared `togglePanel(key, force)` helper.

---

## Verification Plan

### Automated Checks
- Verify Python files remain untouched/valid and check `ui/index.html` DOM ID integrity + JS syntax via `node --check`:
  ```powershell
  .\.venv\Scripts\python.exe -m py_compile server.py hostelcode_app.py
  # + DOM ID parity check and node --check on extracted <script>
  ```
- Verify live `/ui` endpoint serves HTTP 200 with `.bottom-panel`, the 3 bottom tabs, `#rightPane` preserved, and all existing control IDs present.

### Manual Verification
1. Open the app via `start_hostelcode.bat` on `1920x1080` maximized.
2. Confirm the bottom panel sits below the center code editor with the 3 tabs (`Mounted Project Folder`, `File Names & Edits`, `Remote MCP 127.0.0.1:8766`) plus Maximize and Close (`×`) buttons on the right.
3. Click each bottom tab, test `Switch Folder`, `Copy`, `Rotate`, `Check Tunnel`, and drag `#resizerBottom` vertically.
4. Confirm `#rightPane` remains present and resizable on the right side, and test all 3 titlebar layout buttons (Left Explorer, Bottom Panel, Right Panel) collapse/reopen their respective panels and sync with the bottom panel `×` button.
