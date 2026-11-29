# Implementation Plan: Gemini Web Right Panel + Multi-Folder Access Control

## Goal Description
1. **Gemini Web View in Right Panel**: Integrate a browser navbar (URL bar, Back, Forward, Reload, Go) with full web embedding of `https://gemini.google.com` (and future sites) in the right sidebar. Address `X-Frame-Options: DENY` via local secure streaming reverse proxy with domain whitelist and direct dedicated window fallback.
2. **Additional Mounted Folders & Granular Edit Permissions in Bottom Panel**:
   - In "Mounted Project Folder" bottom tab, add option to add/mount extra folders from the local system.
   - For each mounted folder: display folder path, remove button, and an **"Enable Editing"** toggle button.
   - **Default state**: OFF (grey button) -> **Read-only**. AI can search/read files, but create/edit operations are rejected.
   - **Enabled state**: ON (blue button) -> **Read + Write**. AI can edit/create files in this folder when asked.
   - Persistent in SQLite DB (`extra_folders` table).

---

## Technical Architecture & Security Flow

### 1. Multi-Folder Access & Edit Permission Matrix
```
Request Path -> Resolve to Mount Target:
  ├─ Is within Primary Workspace?
  │    └─ Read: Allowed (except blocked secrets)
  │    └─ Write: Allowed (standard workspace behavior)
  ├─ Is within an Additional Folder?
  │    ├─ Read: Allowed
  │    └─ Write: Check DB flag `writable == 1`
  │         ├─ 1 (Blue "Enable Editing" ON): Allowed (creates backup snapshot)
  │         └─ 0 (Grey "Enable Editing" OFF): REJECT with explicit permission error
  └─ Not in any mounted folder?
       └─ REJECT 403 (Access Denied outside mounted paths)
```

### 2. Database Schema Addition (`server.py`)
```sql
CREATE TABLE IF NOT EXISTS extra_folders (
    path TEXT PRIMARY KEY,
    writable INTEGER DEFAULT 0,
    created_at REAL NOT NULL
);
```

### 3. API Endpoints for Folder Management (`server.py`)
- `GET /api/extra-folders`: Return list `[{"path": "D:/other", "writable": false}]`
- `POST /api/extra-folders/add`: Native folder picker dialog, validates path (blocks root `C:\` and system folders), stores in DB.
- `POST /api/extra-folders/toggle-edit`: Toggles `writable` (0 <-> 1) for specific path.
- `DELETE /api/extra-folders`: Remove folder from extra mounts.

### 4. MCP Tools Update (`server.py`)
- `safe_resolve()` updated to `resolve_target_and_permission(rel_path, is_write=False)`:
  - Resolves path against primary workspace OR any extra mounted folder.
  - If `is_write=True` and target is inside an extra folder, verifies `writable == 1`.
  - Rejection message: `"Permission denied: Editing is disabled for folder '<path>'. User must turn on 'Enable Editing' in HostelCode."`
- `list_files`, `read_file`, `search_code`, `create_file`, `edit_file` updated seamlessly to support multi-mount resolution.

---

## Proposed Changes

### Component 1: Backend (`server.py`)
- **[MODIFY] Database Schema**: Add table `extra_folders` in `init_db()`.
- **[MODIFY] Safe Path Resolver**: Support multiple roots with read vs write permission enforcement.
- **[MODIFY] MCP Tools**: Support read across all mounts, enforce write gating on non-writable folders.
- **[MODIFY] Control APIs**: Add folder management endpoints (`/api/extra-folders`, `/api/extra-folders/add`, etc.).
- **[NEW] Web Proxy Handler**: Implement `/api/proxy` streaming proxy with domain whitelist (`gemini.google.com`, `accounts.google.com`, `google.com`) stripping `X-Frame-Options` and `frame-ancestors`.

### Component 2: Frontend (`ui/index.html`)
- **[MODIFY] Bottom Panel - Mounted Folder View**:
  - Add section "Additional Mounted Folders".
  - Add "+ Add Folder" button triggering `/api/extra-folders/add`.
  - List of folders: Path text, "Enable Editing" toggle button (Grey when OFF, Blue when ON), Remove button.
- **[MODIFY] Right Panel - Web View**:
  - Add web navbar (Back, Forward, Refresh, URL input bar, Go button, and "Open in Window" button).
  - Embedded iframe connected to `/api/proxy?url=...` with full container height and proper sandbox/referrer policies.

---

## Verification Plan

### Automated Tests
```powershell
.\.venv\Scripts\python.exe -m py_compile server.py hostelcode_app.py
# Python unit check:
# 1. Add extra folder via API
# 2. Verify read_file succeeds on extra folder
# 3. Verify edit_file fails with permission error when writable=0
# 4. Toggle writable=1, verify edit_file succeeds
# 5. Verify /api/proxy blocks unauthorized domains with 403
```

### Manual Verification
1. Click "+ Add Folder" in Bottom Panel -> pick directory.
2. Verify button shows grey "Enable Editing".
3. Verify clicking turns it blue.
4. In right panel, verify Gemini loads with navigation bar and URL input.
