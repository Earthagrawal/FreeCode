# FreeCode (HostelCode) — Local Codebase Bridge & IDE for Web AI

> **Frontier AI coding power for every student and solo developer at ₹0 extra cost.**  
> Turn free web AI chats (Google Gemini, ChatGPT Web) into a full-fledged local coding assistant without paying $20/month for Cursor, Claude Code, or cloud tunnels.

---

## The Problem & Motive

Millions of developers and students already have access to frontier web AI—such as Google Gemini (including Gemini Advanced via Jio's Google AI Pro bundle) or ChatGPT Web. However, these models live isolated in the browser cloud. They cannot inspect, edit, or test local code without:
- Expensive proprietary AI IDE subscriptions ($20+/month).
- Paid cloud reverse proxies or fragile ngrok setups that break on laptop reboot.
- Complex developer configurations.

**HostelCode solves this completely:** It bundles a **VS Code-inspired local desktop IDE**, an **MCP (Model Context Protocol) Streamable HTTP server**, an **OAuth 2.1 + PKCE authorization layer**, an **embedded Tailscale `tsnet` tunnel**, and an **embedded companion browser** into a single lightweight package.

---

## Key Features

- **Permanent $0 Tunnel URL:** Embedded Tailscale `tsnet` exposes your local MCP endpoint over a permanent, secure `https://<your-node>.<tailnet>.ts.net/mcp` URL. No separate Tailscale desktop app required.
- **Embedded Web Companion Browser:** Docked Chromium / Microsoft Edge browser panel directly alongside your editor. Full Google login session and cookies persist across sessions in an isolated profile.
- **Chrome-Style Tabs:** Open default Gemini chat plus up to 4 additional web tabs with one click.
- **Integrated Code Viewer & Editor:** Fast editor with line gutter, syntax highlighting, multi-tab support, `Ctrl+S` saving, and tab indentation.
- **Automatic Safety & Undo:** Every AI file creation or edit automatically saves a timestamped snapshot before writing. Instant 1-click restore/undo from the bottom panel.
- **Multi-Workspace Mounting:** Mount your primary project folder plus additional external directories (read-only by default, toggleable write access).
- **Hardened Security:**
  - OAuth 2.1 RFC 9728 / 8414 / 7591 dynamic registration with PKCE.
  - 6-digit rotating PIN authentication.
  - Automatic blocking of sensitive files (`.env*`, `*.key`, `*.pem`, `tsnet-state`).
  - Localhost guards blocking external access to UI and management APIs.

---

## Quick Start (Prebuilt Executable)

Download the prebuilt release from the [`HostelCode_Release/`](file:///d:/Coding/Projects/FreeCode/HostelCode_Release) folder:

1. Extract the release folder anywhere on your machine (e.g., `Desktop\HostelCode`).
2. Run `HostelCode.exe`.
3. **First-Time Setup (1 minute, once ever):**
   - A browser tab opens for free Tailscale sign-in -> Sign in with Google -> Click Connect.
   - In your [Tailscale DNS Admin](https://login.tailscale.com/admin/dns), enable **HTTPS Certificates**.
   - In [Tailscale ACLs](https://login.tailscale.com/admin/acls/file), add funnel attribute inside the main configuration:
     ```json
     "nodeAttrs": [
       { "target": ["autogroup:member"], "attr": ["funnel"] }
     ]
     ```
   - Restart `HostelCode.exe`.
4. **Connect to Gemini or ChatGPT:**
   - In the HostelCode dashboard, click **Copy URL** and **Copy PIN**.
   - In **Gemini** (`gemini.google.com` -> Settings / Customize -> Connected Apps / Tools -> Add Custom):
     - Paste your permanent `https://...ts.net/mcp` URL.
     - Enter your PIN in the approval popup.
   - In **ChatGPT** (Developer Mode / Custom Actions):
     - Paste your OpenAPI / MCP endpoint.

---

## Developer Setup (Run from Source)

### Prerequisites
- Python 3.11+
- Go 1.23+ (only if rebuilding `unigravity-tunnel.exe`)

### 1. Clone the Repository
```bash
git clone https://github.com/Earthagrawal/FreeCode.git
cd FreeCode
```

### 2. Set Up Virtual Environment & Dependencies
```bash
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Build the Embedded Tunnel (Optional if prebuilt exists)
```bash
go mod tidy
go build -o unigravity-tunnel.exe tunnel.go
```

### 4. Run the Application
Launch the unified desktop app:
```bash
python hostelcode_app.py
```
Or run the server standalone:
```bash
python server.py
```
Access the local IDE dashboard at `http://127.0.0.1:8766/ui`.

---

## Repository Structure

```
FreeCode/
├── .gitignore
├── requirements.txt
├── server.py                                  # FastAPI MCP + OAuth 2.1 + IDE APIs
├── web_panel.py                               # Native Windows child docking & companion browser manager
├── hostelcode_app.py                          # Unified desktop launcher & tray supervisor
├── tunnel.go                                  # Tailscale tsnet embedded reverse proxy
├── go.mod / go.sum                            # Go dependencies
├── HostelCode.spec                            # PyInstaller standalone spec
├── build_release.ps1                          # Release builder script
├── ui/
│   └── index.html                             # Single-file modern IDE interface
├── plans/                                     # Architecture & design documentation
│   ├── implementation_plan.md                 # Initial core architecture plan
│   ├── bottom_panel_plan.md                   # Bottom dock panel & backup audit plan
│   └── gemini_web_panel_plan.md               # Companion web browser panel plan
└── HostelCode_Release/                        # Standalone prebuilt release
    ├── START_HERE.txt                         # Zero-install quick start guide
    ├── unigravity-tunnel.exe                  # Compiled tsnet binary
    └── HostelCode.exe                         # Packaged standalone executable
```

---

## License

MIT License. Built for students, hackers, and developers everywhere.
