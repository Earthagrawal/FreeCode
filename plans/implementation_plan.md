# Implementation Plan: Antigravity-Style 3-Pane IDE Interface for HostelCode

## Goal Description
Redesign the HostelCode dashboard (`ui/index.html`) and add supporting localhost-only file APIs (`server.py`) so the application mirrors the familiar **Antigravity IDE** 3-pane workspace:
- **Left Sidebar**: Polished Antigravity-style **Explorer** with the **4 header actions** (New File, New Folder, Refresh Explorer, Collapse All Folders) and a collapsible file/folder tree with file-type icons.
- **Center Pane**: Antigravity-style **Code Pane** featuring open file tabs, file breadcrumb, line-numbered syntax-highlighted code display, and an Antigravity-inspired state stating "FreeCode" when no file is open.
- **Right Sidebar**: Replaces Antigravity's AI chat pane with HostelCode's control stack in exact order:
  1. **Quit Button** in the top-right header bar.
  2. **Mounted Folder** card at the top (workspace path, `Switch Folder`, compact safety badges). keep it minimal.
  3. **File Names & Edits** card directly below it (list of AI-edited/created files from `/api/backups` with 1-click `Undo`, plus click-to-open in the center pane).
  4. **Minimal Remote MCP** card pinned at the bottom (only core essentials: status indicator, Permanent MCP URL + Copy, Login PIN + Copy/Rotate).
  5. **Live AI Activity** card is **removed**.

---

## User Review Required

> [!IMPORTANT]
> **Center Code Pane Mode & Explorer Visibility** 
> 1. **Code Pane (View vs. Edit)**: Currently planned as a fast, syntax-highlighted **Code Viewer** (read-only) with live refresh when the remote AI edits a file. user wants to be be able to type edits directly in the center pane and it should be saved just like it is automatic in antigravity/vscode without the user pressing save.
> 2. **Ignored Folders in Explorer**: Folders like `.venv`, `__pycache__`, `node_modules`, `build`, `dist` can either be **shown dimmed** (just like in your Antigravity screenshot).
Secret files (`.env*`, `*.key`, `*.pem`, `hostelcode.db*`, `tsnet-state`) will remain blocked from reading/writing for AI , But humans will be able to see it if they double click on it ( it should open in the center pane as a new tab) and edit it if they want to and save it like it is automatic in antigravity/vscode without the user pressing save.
> 3. **Window Size**: `hostelcode_app.py` currently launches Edge/Chrome `--app` at `1080x760`. I propose widening the default window. most screens are: `1920x1080`, ratio 9:16. so all three IDE panes have comfortable room. the larger the better. More dynamic the better. the width and height can be changed by the user by dragging the edges of the window.

---

## Proposed Changes

### Layout Structure Overview

```
+-----------------------------------------------------------------------------------+
| [HC] HostelCode  ·  FreeCode        [● Live & Reachable]   [Theme]   [Quit App]   |
+----------------+----------------------------------------+-------------------------+
| EXPLORER  [+f][+d][↻][-] | [server.py x] [index.html x] | MOUNTED FOLDER          |
| v FreeCode               | server.py                    | D:\...\FreeCode [Switch]|
|   > .venv                |  1  import asyncio           | [Blocks .env*] [.key]   |
|   > ui                   |  2  import base64            +-------------------------+
|   py hostelcode_app.py   |  3  ...                      | FILE EDITS & UNDO  (3)  |
|   py server.py           |                              |  server.py       [Undo] |
|   md readme.md           |  (or centered empty state    |  ui/index.html   [Undo] |
|                          |   when no tabs are open)     |                         |
|                          |                              +-------------------------+
|                          |                              | REMOTE MCP              |
|                          |                              | URL: https://... [Copy] |
|                          |                              | PIN: A1B2C3 [Copy][Rot] |
+----------------+----------------------------------------+-------------------------+
```

---

### Backend Localhost Workspace APIs

#### [MODIFY] `server.py`
Add localhost-only (`require_localhost`) endpoints so the Explorer and Center Code Pane can browse, inspect, and create files safely using `safe_resolve()` and `is_secret_or_blocked()`:

1. `GET /api/tree`:
   - Query param: `path` (default `"."`).
   - Returns sorted children (directories first, then files, case-insensitive) with `{ name, path, type: "dir" | "file", size, dimmed, blocked }`.
   - Marks `IGNORED_DIRS` (`node_modules`, `.venv`, `__pycache__`, `.pip-cache`, `build`, `dist`, `.git`) as `dimmed: true` (or hides `tsnet-state` / blocked secrets) and skips protected files (`.env*`, `*.key`, `*.pem`, `hostelcode.db*`).
2. `GET /api/file`:
   - Query param: `path` (relative file path).
   - Validates via `safe_resolve(path)`.
   - Caps preview size (e.g., 1 MB) and detects binary content (`\x00` bytes or non-UTF-8) returning `{ path, name, language, binary: true/false, too_large: true/false, content, size }`.
3. `POST /api/file/create`:
   - JSON body `{ path }`.
   - Validates via `safe_resolve(path)`, prevents overwriting an existing file, creates parent directories if needed, and creates an empty file (supporting Explorer's **New File** action).
4. `POST /api/folder/create`:
   - JSON body `{ path }`.
   - Validates via `safe_resolve(path, allow_dir=True)` and creates the directory with `mkdir(parents=True, exist_ok=False)` (supporting Explorer's **New Folder** action).

---

### Desktop Launcher Window Sizing

#### [MODIFY] `hostelcode_app.py`
- Update `--window-size=1080,760` in `open_dashboard()` to `--window-size=1920,1080` so the 3-column IDE interface renders cleanly without horizontal cramping on launch.

---

### Antigravity-Style 3-Pane UI

#### [MODIFY] `ui/index.html`
Refactor the layout, styles, and client-side state into a full-viewport (`100vh`) 3-pane IDE shell while preserving dark/light theme support (defaulting to Antigravity-inspired dark palette):

1. **Top Bar (`38px` height)**:
   - Left: Minimal HostelCode brand badge + active workspace name.
   - Right: Tunnel status badge + subtle `Check` trigger + Theme toggle + prominent **Quit App** button in the top-right corner.

2. **Left Sidebar — Antigravity Explorer (`250px` default width, draggable resize handle)**:
   - Header bar: `EXPLORER` label + the **4 icon buttons**:
     - **New File** (`+` document icon): opens an inline tree input in the currently selected folder (or workspace root) to create a file immediately.
     - **New Folder** (`+` folder icon): opens an inline tree input to create a folder immediately.
     - **Refresh Explorer** (circular arrow icon): reloads expanded folders from `/api/tree`.
     - **Collapse Folders in Explorer** (overlapping squares with `-` icon): collapses all expanded folders back to root.
   - Root folder row (`v <FolderName>`) + recursive lazy-loaded tree nodes with chevron arrows, folder icons, and crisp language-colored file icons (`.py`, `.go`, `.html`, `.js`, `.ts`, `.json`, `.md`, `.ps1`, `.bat`, `.txt`, `.db`, etc.).
   - Active file highlight and hover clarity.

3. **Center Pane — Antigravity Code View (`flex: 1`)**:
   - **Editor Tab Bar**: Displays opened files as tabs with file icon, name, and close (`×`) button; clicking a tab switches the active view.
   - **Breadcrumb Strip**: Shows relative path (e.g., `ui > index.html`).
   - **Empty State**: Centered minimalist emblem + `HostelCode IDE` title + clean quick-hint shortcuts (styled directly after Antigravity's centered empty screen).
   - **Code Viewport**: Monospace line-numbered code display with offline-safe lightweight client-side syntax highlighting (keywords, strings, comments, numbers, tags/attributes) and automatic refresh if the currently open file is modified or reverted via Undo.

4. **Right Sidebar — HostelCode Control Stack (`350px` default width, draggable resize handle)**:
   - **Top — Mounted Folder Box**:
     - Header with `Mounted Folder` title + `Switch Folder` primary button.
     - Current directory path + compact security shield chips (`Blocks .env*`, `Blocks *.key/.pem`, `Blocks tsnet-state`).
   - **Middle — File Names & Edits Box** (`flex: 1`, scrollable):
     - Header with `File Edits & Undo` + snapshot count pill.
     - Rows showing edited/created file names, action badge (`edit` / `create`), timestamp, and 1-click `Undo` button.
     - Clicking any row's filename opens that file directly in the Center Code Pane.
   - **Bottom — Minimal Remote MCP Box**:
     - Compact card containing **only** the core essentials:
       - Tunnel status pill + compact `Check` button
       - Permanent `.ts.net/mcp` URL + animated `Copy` button
       - Login PIN + animated `Copy` button + `Rotate` button
   - **Removed**: The entire `Live AI Activity` panel, filter tabs, and `/api/activity` polling are removed from the UI.

---

## Verification Plan

### Automated Checks
- Verify Python syntax and imports on modified backend files:
  ```powershell
  .\.venv\Scripts\python.exe -m py_compile server.py hostelcode_app.py
  ```
- Start `server.py` locally and verify endpoints via `Invoke-RestMethod` / `curl`:
  - `GET /ui` returns HTTP 200 with the updated HTML.
  - `GET /api/tree?path=.` returns workspace entries and hides blocked secret files (`.env*`, `hostelcode.db`, `tsnet-state`).
  - `GET /api/file?path=readme.md` returns file content; `GET /api/file?path=hostelcode.db` is rejected (`400`/`403`) by `safe_resolve`.
  - `POST /api/file/create` and `POST /api/folder/create` create a test file/folder inside a temporary subfolder and clean up afterward.

### Manual Verification
- Launch `HostelCode` (`hostelcode_app.py` or `server.py` + `http://127.0.0.1:8766/ui`) and confirm:
  1. Left Explorer shows the 4 action icons (New File, New Folder, Refresh, Collapse All), expandable folders, and file icons.
  2. Center Pane displays the Antigravity-style empty state initially, opens files in tabs with line numbers and syntax highlighting when clicked, and handles binary files gracefully.
  3. Right Pane shows **Quit** in top-right, **Mounted Folder** at top, **File Names & Edits** (with Undo) directly below it, and **Minimal Remote MCP** (URL + PIN + status) at the bottom, with **Live Activity** completely removed.
  4. Resizing the window and dragging pane dividers works smoothly without clipping.
