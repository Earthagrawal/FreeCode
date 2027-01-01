  const workbenchFrame = document.getElementById('workbenchFrame');
  const mountWarning = document.getElementById('mountWarning');
  let editorWorkspace = '';
  let statusRequest = 0;

  function workbench() {
    return workbenchFrame.contentWindow?.unigravity;
  }

  function workbenchSidebar(visible) {
    const button = document.getElementById('btnToggleLeft');
    button.classList.toggle('active', visible);
    button.setAttribute('aria-pressed', String(visible));
  }

  async function callWorkbench(method, ...args) {
    const editor = workbench();
    if (!editor) return showToast('The editor is still loading.');
    try {
      await editor[method](...args);
    } catch (error) {
      showToast(error.message || 'Editor command failed.');
    }
  }

  function syncWorkspace(path, reopen = false) {
    if (!editorWorkspace) editorWorkspace = path;
    const changed = editorWorkspace !== path;
    mountWarning.hidden = !(changed && workbench()?.hasDirty());
    if ((!changed && !reopen) || !mountWarning.hidden) return;
    editorWorkspace = path;
    workbenchFrame.contentWindow.location.replace(workbenchFrame.src);
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, c => ({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[c]));
  }

  let modalOpen = false;
  let _modalResolve = null;

  async function showConfirmModal({ title, message, confirmText = 'Confirm', danger = false }) {
    if (_modalResolve) _modalResolve(false);
    modalOpen = true;
    await syncWebDockVisibility();
    document.getElementById('confirmModalTitle').textContent = title;
    document.getElementById('confirmModalMsg').textContent = message;
    const okBtn = document.getElementById('confirmModalOk');
    okBtn.textContent = confirmText;
    okBtn.className = danger ? 'modal-confirm-danger' : 'primary';
    document.getElementById('confirmModal').classList.add('open');
    document.getElementById('confirmModalCancel').focus();
    return new Promise(resolve => { _modalResolve = resolve; });
  }

  function resolveConfirmModal(result) {
    document.getElementById('confirmModal').classList.remove('open');
    modalOpen = false;
    const res = _modalResolve;
    _modalResolve = null;
    syncWebDockVisibility();
    setTimeout(() => syncWebDockBounds(true), 40);
    if (res) res(result);
  }

  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && modalOpen) resolveConfirmModal(false);
  });

  function showToast(msg) {
    const el = document.getElementById('toast');
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(window._toastTimer);
    window._toastTimer = setTimeout(() => el.classList.remove('show'), 2500);
  }

  function toggleTheme() {
    const isDark = document.documentElement.classList.toggle('dark');
    const theme = isDark ? 'dark' : 'light';
    localStorage.setItem('unigravity-theme', theme);
    for (const id of ['paneWs', 'paneEdits', 'paneMcp']) panelNodes.get(id).classList.toggle('dark', isDark);
    if (workbench()) callWorkbench('setTheme', theme);
  }
  if (localStorage.getItem('unigravity-theme') === 'light') {
    document.documentElement.classList.remove('dark');
  }

  function fmtTime(ts) {
    if (!ts) return '';
    return new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }

  async function writeClipboard(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      const el = document.createElement('textarea');
      el.value = text;
      el.style.position = 'fixed';
      el.style.opacity = '0';
      document.body.appendChild(el);
      el.select();
      const ok = document.execCommand('copy');
      el.remove();
      return ok;
    }
  }

  async function animatedCopy(btn, sourceId, toastMsg) {
    const val = panelNodes.get(sourceId).textContent.trim();
    if (!val || val.startsWith('Waiting') || val.startsWith('Launch') || val === '------') {
      showToast('Nothing to copy yet.');
      return;
    }
    if (!(await writeClipboard(val))) {
      showToast('Copy failed — select manually.');
      return;
    }
    btn.classList.add('is-copied');
    showToast(toastMsg);
    clearTimeout(btn._copyTimer);
    btn._copyTimer = setTimeout(() => btn.classList.remove('is-copied'), 1600);
  }

  async function copyMemoryPrompt(button) {
    const copied = await writeClipboard(button.previousElementSibling.textContent);
    button.textContent = copied ? 'Copied' : 'Select text';
    clearTimeout(button._copyTimer);
    button._copyTimer = setTimeout(() => button.textContent = 'Copy', 1600);
  }

  function showMemoryTip(milestone) {
    const tip = document.getElementById('memoryTip');
    if (!milestone || document.hidden || !tip.hidden) return;
    tip.hidden = false;
    fetch(`/api/memory/tips/${milestone}/seen`, { method: 'POST' }).catch(() => {});
  }

  function escapeJs(s) {
    return String(s).replace(/\\/g, '\\\\').replace(/'/g, "\\'");
  }


  const setupSlides = [
    ['Connect Tailscale', 'Tailscale gives your AI an HTTPS address for this PC. Sign in with your browser, check the device and account, then click Connect.', 'Open Tailscale sign-in', 'signin'],
    ['Enable HTTPS', 'Use the same Tailscale account. Turn on MagicDNS, then find HTTPS Certificates and choose Enable HTTPS. If you see Disable HTTPS, leave it on and continue.', 'Open DNS settings ↗', 'dns'],
    ['Enable Funnel', 'Funnel makes your MCP endpoint public. Scroll down the right sidebar, expand Funnel (Beta) and select Add Funnel to policy. Review who gets access before approving. Already enabled? Continue.', 'Open access controls ↗', 'funnel'],
    ['Verify connection', 'Keep Unigravity open. DNS can take a minute or two to update. Check Tunnel will retry a stopped tunnel without closing the editor.', 'Check Tunnel'],
    ['Connect your AI', 'In Gemini, open Settings → Connected Apps → Custom apps. In ChatGPT or another compatible client, add a remote MCP server. Paste the URL, then enter the PIN only on the Unigravity approval page. Never paste it into chat.', 'Finish']
  ];
  const setupEl = name => document.getElementById('setup' + name);
  const setupCard = setupEl('');
  const setupKey = 'unigravity-tunnel-setup';
  let savedSetup = {};
  try {
    savedSetup = JSON.parse(localStorage.getItem(setupKey)) || {};
  } catch { /* Ignore invalid preferences. */ }
  let setupIndex = Number.isInteger(savedSetup.step) && setupSlides[savedSetup.step] ? savedSetup.step : 0;
  let setupData, setupBusy = false, setupError = '';

  setupSlides.forEach(([title], index) => {
    const dot = document.createElement('button');
    dot.setAttribute('aria-label', title);
    dot.onclick = () => goSetup(index);
    setupEl('Dots').append(dot);
  });

  function saveSetup(state) {
    localStorage.setItem(setupKey, JSON.stringify({step: setupIndex, state}));
  }

  function dismissSetup(state) {
    setupCard.hidden = true;
    saveSetup(state);
  }

  function openSetup() {
    setupCard.hidden = false;
    goSetup(setupIndex);
    refreshStatus();
  }

  function goSetup(index) {
    setupIndex = index;
    saveSetup('opened');
    setupError = '';
    setupEl('Step').textContent = 'Tunnel setup · ' + (index + 1) + ' of 5';
    setupEl('Title').textContent = setupSlides[index][0];
    setupEl('Text').textContent = setupSlides[index][1];
    setupEl('Prev').disabled = index === 0;
    setupEl('Next').disabled = index === 4;
    Array.from(setupEl('Dots').children).forEach((dot, i) =>
      dot.setAttribute('aria-current', i === index ? 'step' : 'false'));
    if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
      setupEl('Body').animate([{opacity: .5}, {opacity: 1}], 150);
    }
    renderSetup();
  }

  function updateSetup(data) {
    const first = !setupData;
    if (data.tunnel_live || setupData?.setup_state !== data.setup_state) setupError = '';
    setupData = data;
    if (first && data.setup_state && !savedSetup.state && setupCard.hidden) {
      if (data.had_tunnel || data.public_url || data.tunnel_live) saveSetup('configured');
      else {
        setupCard.hidden = false;
        goSetup(0);
        return;
      }
    }
    renderSetup();
  }

  function renderSetup() {
    if (setupCard.hidden) return;
    const state = setupData?.setup_state;
    const live = Boolean(state === 'running' && setupData.tunnel_live && setupData.public_url);
    const access = live && setupIndex === 4;
    const action = setupEl('Action');
    const status = setupEl('Status');
    setupEl('Access').hidden = !access;
    setupEl('Url').textContent = access ? setupData.public_url : '';
    setupEl('Pin').textContent = access ? setupData.login_pin : '';
    let label = setupSlides[setupIndex][2];
    let note = '';
    if (setupIndex === 0 && state !== 'signin') {
      label = state === 'stopped' ? 'Retry Tailscale' : 'Continue';
      note = state === 'starting' ? 'Waiting for Tailscale. If the browser already opened, connect there.' :
        state === 'stopped' ? 'Tunnel stopped. If you already signed in, continue with HTTPS.' : 'No sign-in pending.';
    }
    if (setupIndex >= 3) {
      if (live) {
        note = 'Connected · MCP endpoint verified';
        if (!access) label = 'Connect your AI →';
      } else {
        label = 'Check Tunnel';
        note = state === 'signin' ? 'Complete sign-in in step 1 first.' :
          state === 'stopped' ? 'Tunnel stopped. Check HTTPS and Funnel, then retry.' :
          'Waiting for a verified connection…';
      }
    }
    const unavailable = !state || state === 'offline' || state === 'missing';
    if (unavailable) note = !setupData || state === 'offline' ? 'Waiting for the local server…' :
      state === 'missing' ? 'Keep unigravity-tunnel.exe beside Unigravity.exe.' : 'Start Unigravity.exe with the tunnel enabled.';
    status.classList.toggle('live', live && setupIndex >= 3 && !setupBusy && !setupError);
    status.textContent = setupBusy ? 'Connecting…' : setupError || note;
    action.textContent = label;
    action.disabled = setupBusy || unavailable;
  }

  async function setupActionClick() {
    const index = setupIndex;
    const state = setupData.setup_state;
    if (index >= 3 && state === 'running' && setupData.tunnel_live && setupData.public_url) {
      return index === 4 ? dismissSetup('finished') : goSetup(4);
    }
    if (!index && !['signin', 'stopped'].includes(state)) return goSetup(1);
    setupBusy = true;
    setupError = '';
    renderSetup();
    try {
      if (index >= 3 && state !== 'stopped') {
        const ok = await runHealthCheck();
        if (!ok && setupIndex === index && setupData.setup_state === 'running' && !setupData.tunnel_live) {
          setupError = 'Not reachable yet. Check sign-in, HTTPS and Funnel, then retry in a minute or two.';
        }
      } else {
        const action = setupSlides[index][3];
        const retry = state === 'stopped' && (index === 0 || index >= 3);
        const res = await fetch('/api/tunnel/' + (retry ? 'retry' : action), {method: 'POST'});
        if (!res.ok || !(await res.json()).ok) throw new Error();
        await refreshStatus();
      }
    } catch {
      if (setupIndex === index) setupError = 'Could not start this step. Check Unigravity and your default browser, then retry.';
    } finally {
      setupBusy = false;
      renderSetup();
    }
  }

  /* Right Panel Status, Backups, Controls */
  async function refreshStatus() {
    const request = ++statusRequest;
    const badge = document.getElementById('statusBadge');
    const txt = document.getElementById('statusText');
    try {
      const res = await fetch('/api/status');
      if (!res.ok) throw new Error();
      const data = await res.json();
      if (request !== statusRequest) return;

      syncWorkspace(data.workspace);
      updateSetup(data);
      if (setupCard.hidden) showMemoryTip(data.memory_tip);
      const parts = data.workspace.replace(/\\/g, '/').split('/').filter(Boolean);
      document.getElementById('titleWsChip').textContent = parts.at(-1) || data.workspace;
      panelNodes.get('workspacePath').textContent = data.workspace;
      panelNodes.get('loginPin').textContent = data.login_pin;
      panelNodes.get('portBadge').textContent = `127.0.0.1:${data.port}`;
      panelNodes.get('mcpUrl').textContent = data.public_url || 'Waiting for tunnel. Open Tailscale sign-in from the tray if needed.';

      if (data.tunnel_live) {
        badge.setAttribute('data-variant', 'success');
        txt.textContent = 'Live & Reachable';
      } else if (data.public_url) {
        badge.setAttribute('data-variant', 'warning');
        txt.textContent = 'Local Ready · Check Tunnel';
      } else {
        badge.setAttribute('data-variant', 'info');
        txt.textContent = 'Local MCP Running';
      }
    } catch {
      if (request !== statusRequest) return;
      if (setupData) updateSetup({setup_state: 'offline'});
      badge.setAttribute('data-variant', 'error');
      txt.textContent = 'Server Offline';
    }
  }

  let lastBackupsSig = '';
  async function refreshBackups() {
    try {
      const res = await fetch('/api/backups');
      if (!res.ok) return;
      const items = await res.json();
      const sig = JSON.stringify(items);
      if (sig === lastBackupsSig) return;
      lastBackupsSig = sig;
      panelNodes.get('backupCount').textContent = `${items.length} edit${items.length === 1 ? '' : 's'}`;
      const list = panelNodes.get('backupsList');
      if (!items.length) {
        list.innerHTML = '<div class="empty-edits">No saved edits for this workspace yet.</div>';
        return;
      }
      list.innerHTML = items.map(b => `
        <div class="edit-row">
          <div class="edit-main">
            <div class="edit-file" data-path="${escapeHtml(b.file_path)}" onclick="window.parent.callWorkbench('openFile', this.dataset.path)" title="Open ${escapeHtml(b.file_path)}">${escapeHtml(b.file_path)}</div>
            <div class="edit-sub">#${b.id} &middot; ${escapeHtml(b.action)} &middot; ${fmtTime(b.created_at)}${b.legacy ? ' · Original folder unknown' : ''}</div>
          </div>
          <button class="danger-ghost" data-path="${escapeHtml(b.file_path)}" onclick="window.parent.undoBackup(${b.id}, this.dataset.path)">Undo</button>
        </div>
      `).join('');
    } catch {}
  }

  async function undoBackup(id, path) {
    if (workbench()?.hasDirty() || !mountWarning.hidden) {
      return showToast('Save or close modified tabs before undoing edits.');
    }
    const workspace = editorWorkspace;
    if (!workspace || !await showConfirmModal({
      title: 'Undo file edit?',
      message: `Restore ${path} in the current workspace (${workspace})? This may overwrite or remove the file.`,
      confirmText: 'Undo edit',
      danger: true,
    })) return;
    if (workspace !== editorWorkspace || !mountWarning.hidden || workbench()?.hasDirty()) {
      return showToast('The workspace changed. Check the file before undoing.');
    }
    const res = await fetch(`/api/undo/${id}`, { method: 'POST' });
    const data = await res.json();
    if (res.ok) {
      showToast(data.detail || `Reverted #${id}`);
      await refreshBackups();
      await callWorkbench('refresh');
    } else {
      showToast(data.detail || 'Undo failed');
    }
  }

  async function pickFolder() {
    const btn = panelNodes.get('btnPick');
    if (btn.disabled || modalOpen) return false;
    const ok = await showConfirmModal({
      title: 'Switch workspace?',
      message: 'The selected folder will open in the editor. Connected MCP clients can read and edit its files and read trusted terminal output, including secrets. Terminal actions require local approval.',
      confirmText: 'Choose folder',
    });
    if (!ok) return false;

    btn.disabled = true;
    btn.textContent = 'Choosing...';
    const previous = editorWorkspace;
    try {
      const editor = workbench();
      if (editor?.hasDirty() && (!await editor.saveAll() || editor.hasDirty())) {
        showToast('Save incomplete. The current folder is still open.');
        return false;
      }
      await pendingWeb;
      const res = await fetch('/api/pick-folder', { method: 'POST' });
      const data = await res.json();
      if (data.status === 'cancelled') return false;
      if (!res.ok || !data.workspace) {
        showToast(data.detail || 'Folder picker failed.');
        return false;
      }
      // An environment override may pin the MCP mount to a different path.
      await Promise.all([refreshStatus(), refreshWebPanel(true)]);
      if (editorWorkspace !== data.workspace || !mountWarning.hidden) {
        showToast('The active mount differs from the selected folder.');
        return false;
      }
      if (previous === editorWorkspace && !workbench()?.hasDirty()) {
        syncWorkspace(editorWorkspace, true);
      }
      return true;
    } catch {
      showToast('Folder picker failed.');
      return false;
    } finally {
      btn.disabled = false;
      btn.textContent = 'Switch Folder';
    }
  }

  async function rotatePin() {
    const res = await fetch('/api/pin/rotate', { method: 'POST' });
    const data = await res.json();
    if (res.ok) {
      showToast(`New PIN: ${data.login_pin}`);
      refreshStatus();
    }
  }

  async function runHealthCheck() {
    const btn = panelNodes.get('btnHealth');
    btn.disabled = true;
    btn.textContent = 'Checking...';
    try {
      const res = await fetch('/api/health-check', { method: 'POST' });
      const data = await res.json();
      showToast(data.message || (data.ok ? 'Tunnel is Live!' : 'Tunnel check failed'));
      await refreshStatus();
      return res.ok && data.ok;
    } catch {
      showToast('Health check error');
    } finally {
      btn.disabled = false;
      btn.textContent = 'Check Tunnel';
    }
  }

  async function closeEntireApp() {
    const ok = await showConfirmModal({
      title: 'Quit Unigravity',
      message: 'Stop the local MCP server, terminate the Tailscale tunnel, and close all windows?',
      confirmText: 'Quit Unigravity',
      danger: true,
    });
    if (ok) await saveThenQuit();
  }

  let quitPending = false;
  async function saveThenQuit() {
    if (quitPending) return;
    quitPending = true;
    try {
      const editor = workbench();
      if (editor?.hasDirty() && (!await editor.saveAll() || editor.hasDirty())) {
        throw new Error('Save cancelled or incomplete.');
      }
      // Prevent another edit between Save All and the native close callback.
      workbenchFrame.inert = true;
      await pendingWeb;
      if (window.chrome?.webview) {
        window.chrome.webview.postMessage('unigravity:saved');
        return;
      }
      const response = await fetch('/api/shutdown', { method: 'POST' });
      if (!response.ok) throw new Error('Shutdown request failed.');
    } catch (error) {
      quitPending = false;
      workbenchFrame.inert = false;
      showToast('Quit cancelled. ' + error.message);
      return;
    }
    const btn = document.getElementById('btnCloseApp');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span>Closing...</span>'; }
    showToast('Shutting down Unigravity entirely...');

    const badge = document.getElementById('statusBadge');
    if (badge) {
      badge.setAttribute('data-variant', 'error');
      document.getElementById('statusText').textContent = 'Shut Down';
    }

    setTimeout(() => {
      window.close();
      document.body.innerHTML = `
        <div style="min-height: 100vh; display: grid; place-items: center; background: #141416; color: #e4e4e7; font-family: 'Inter', sans-serif; text-align: center; padding: 20px;">
          <div style="background: #18181b; border: 1px solid #2a2a2e; border-radius: 12px; padding: 34px 30px; max-width: 420px;">
            <h2 style="font-size: 18px; font-weight: 700; margin-bottom: 8px;">Unigravity is Shut Down</h2>
            <p style="font-size: 13px; color: #9ca3af; line-height: 1.6; margin-bottom: 18px;">The server and Tailscale tunnel have been terminated. You can close this window.</p>
            <div style="font-family: 'JetBrains Mono', monospace; font-size: 11px; padding: 8px 12px; background: #141416; border: 1px solid #2a2a2e; border-radius: 7px; color: #9ca3af;">
              Restart via <code>Start Unigravity.bat (option 1)</code>
            </div>
          </div>
        </div>`;
    }, 800);
  }

  // Keep references while the actual controls live inside the workbench iframe.
  const panelStorage = document.getElementById('panelStorage');
  const panelNodes = new Map(Array.from(panelStorage.querySelectorAll('[id]'), el => [el.id, el]));
  function mountPanel(id, container) {
    const pane = panelNodes.get(id);
    const root = container.attachShadow({ mode: 'open' });
    const style = document.querySelector('link[href^="/ui/styles.css"]').cloneNode();
    pane.classList.toggle('dark', document.documentElement.classList.contains('dark'));
    root.append(style, pane);
    return () => {
      if (pane.parentNode === root) panelStorage.append(pane);
    };
  }

  function workbenchPanel(visible) {
    const button = document.getElementById('btnToggleBottom');
    button.classList.toggle('active', visible);
    button.setAttribute('aria-pressed', String(visible));
  }

  function toggleLayoutSection(section, forceState) {
    if (section === 'left') {
      callWorkbench('toggleSidebar');
    } else if (section === 'bottom') {
      callWorkbench('togglePanel');
    } else if (section === 'right') {
      const pane = document.getElementById('rightPane');
      const resizer = document.getElementById('resizerRight');
      const btn = document.getElementById('btnToggleRight');
      const willCollapse = typeof forceState === 'boolean' ? !forceState : !pane.classList.contains('is-collapsed');
      pane.classList.toggle('is-collapsed', willCollapse);
      resizer.classList.toggle('is-collapsed', willCollapse);
      btn.classList.toggle('active', !willCollapse);
      syncWebDockVisibility();
      if (!willCollapse) setTimeout(syncWebDockBounds, 40);
    }
  }

  /* Additional Mounted Folders (Read-only default, per-folder Enable Editing) */
  let lastExtraSig = '';
  async function refreshExtraFolders() {
    try {
      const res = await fetch('/api/extra-folders');
      if (!res.ok) return;
      const data = await res.json();
      const folders = data.folders || [];
      const sig = JSON.stringify(folders);
      if (sig === lastExtraSig) return;
      lastExtraSig = sig;
      const list = panelNodes.get('extraFoldersList');
      if (!folders.length) {
        list.innerHTML = '<div class="panel-meta">No additional folders added.</div>';
        return;
      }
      list.innerHTML = folders.map(f => `
        <div class="extra-folder-row">
          <span class="extra-folder-path" title="${escapeHtml(f.path)} (${escapeHtml(f.alias)})">${escapeHtml(f.path)}</span>
          <button class="edit-toggle-btn ${f.writable ? 'is-on' : ''}" onclick="window.parent.toggleExtraEdit('${escapeJs(f.path)}')" title="${f.writable ? 'Editable: AI can read & write' : 'Read-only: AI can only read'}">
            Enable Editing
          </button>
          <button class="icon-only" onclick="window.parent.removeExtraFolder('${escapeJs(f.path)}')" title="Remove folder" style="color:var(--text-muted);">&times;</button>
        </div>
      `).join('');
    } catch {}
  }

  async function addExtraFolder() {
    const btn = panelNodes.get('btnAddExtraFolder');
    btn.disabled = true;
    btn.textContent = 'Choosing...';
    try {
      const res = await fetch('/api/extra-folders/add', { method: 'POST' });
      const data = await res.json();
      if (res.ok) {
        lastExtraSig = '';
        await refreshExtraFolders();
        if (data.status === 'ok') showToast('Additional folder mounted (Read-only)');
      } else {
        showToast(data.detail || 'Could not add folder.');
      }
    } catch {
      showToast('Folder picker failed.');
    } finally {
      btn.disabled = false;
      btn.textContent = '+ Add Folder';
    }
  }

  async function toggleExtraEdit(folderPath) {
    const res = await fetch('/api/extra-folders/toggle-edit', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: folderPath }),
    });
    const data = await res.json();
    if (res.ok) {
      lastExtraSig = '';
      await refreshExtraFolders();
      showToast(data.writable ? 'Editing enabled for folder' : 'Folder set to read-only');
    } else {
      showToast(data.detail || 'Toggle failed');
    }
  }

  async function removeExtraFolder(folderPath) {
    const res = await fetch('/api/extra-folders/remove', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: folderPath }),
    });
    if (res.ok) {
      lastExtraSig = '';
      await refreshExtraFolders();
      showToast('Folder removed');
    }
  }

  /* Companion Web Browser Panel (Docked Native Window + Tab Limit + Settings) */
  let webPanelState = null;
  let webSettingsOpen = false;
  let lastBoundsSig = '';
  let lastWebStateSig = '';
  let webRequest = 0;
  let pendingWeb = Promise.resolve();

  function domCaptureState() {
    if (webPanelState?.mode === 'embedded' && webPanelState.capture_available) return webPanelState.capturing;
  }

  function toggleDomCapture() {
    const enabled = domCaptureState();
    if (enabled === undefined) return showToast('DOM capture requires an open project and the embedded browser.');
    return changeWebPanel('settings', { capture_chats: !enabled });
  }

  function applyWebState(state, force = false) {
    const sig = JSON.stringify(state);
    if (!force && sig === lastWebStateSig) return;
    if (state.generation !== webPanelState?.generation || state.active_tab_id !== webPanelState?.active_tab_id) {
      document.getElementById('webUrlInput').blur();
    }
    lastWebStateSig = sig;
    const previousCapture = domCaptureState();
    webPanelState = state;
    if (previousCapture !== domCaptureState()) workbench()?.updateDomCapture?.();
    renderWebPanel();
  }

  async function refreshWebPanel(force = false) {
    const request = ++webRequest;
    try {
      const res = await fetch('/api/web-panel/state');
      if (!res.ok) return;
      const st = await res.json();
      if (request === webRequest) applyWebState(st, force);
    } catch {}
  }

  function renderWebPanel() {
    if (!webPanelState) return;
    const { tabs, active_tab_id, settings, running, docked, os, mode } = webPanelState;
    const activeTab = tabs.find(t => t.id === active_tab_id) || tabs[0];
    document.getElementById('webBack').disabled = !webPanelState.can_back;
    document.getElementById('webForward').disabled = !webPanelState.can_forward;
    document.getElementById('webReload').disabled = !activeTab;
    const bookmark = document.getElementById('webBookmark');
    const saved = webPanelState.bookmarks.includes(activeTab?.url);
    bookmark.disabled = !activeTab;
    bookmark.setAttribute('aria-pressed', String(saved));
    bookmark.title = saved ? 'Remove bookmark' : 'Bookmark page';
    bookmark.setAttribute('aria-label', bookmark.title);
    const list = document.getElementById('webBookmarks');
    list.textContent = webPanelState.bookmarks.length ? '' : 'No bookmarks yet';
    for (const url of webPanelState.bookmarks) {
      const link = document.createElement('button');
      link.textContent = link.title = url;
      link.onclick = () => changeWebPanel('navigate', { url });
      list.append(link);
    }
    if (document.activeElement !== document.getElementById('webUrlInput')) {
      document.getElementById('webUrlInput').value = activeTab?.url || '';
    }

    const tabsHtml = tabs.map(t => `
      <div class="web-tab ${t.id === active_tab_id ? 'active' : ''}" onclick="activateWebTab('${escapeJs(t.id)}')" title="${escapeHtml(t.url)}">
        <span class="web-tab-title">${escapeHtml(t.title)}</span>
        <span class="web-tab-close" onclick="closeWebTab('${escapeJs(t.id)}', event)">&times;</span>
      </div>
    `).join('') + (tabs.length < settings.max_tabs
      ? `<button class="icon-only" onclick="openNewWebTab()" title="New Tab" style="width:24px;height:24px;font-size:15px;margin-bottom:2px;">+</button>`
      : '');

    const actionsHtml = `
      <div style="display:flex;align-items:center;gap:2px;margin-left:auto;padding-bottom:3px;flex-shrink:0;">
        <button class="icon-only ${webSettingsOpen ? 'active' : ''}" id="btnWebSettings" onclick="toggleWebSettings()" title="Web Panel Settings">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <circle cx="12" cy="12" r="3"></circle>
            <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"></path>
          </svg>
        </button>
        <button class="icon-only" onclick="toggleLayoutSection('right', false)" title="Hide Side Panel">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
            <line x1="18" y1="6" x2="6" y2="18"></line>
            <line x1="6" y1="6" x2="18" y2="18"></line>
          </svg>
        </button>
      </div>`;

    const tabsBar = document.getElementById('webTabsBar');
    tabsBar.innerHTML = `<div style="display:flex;align-items:flex-end;gap:2px;min-width:0;overflow-x:auto;">${tabsHtml}</div>${actionsHtml}`;

    tabsBar.querySelector('.web-tab.active')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    document.getElementById('settingMaxTabs').value = settings.max_tabs;
    document.getElementById('captureChats').checked = webPanelState.capturing;
    document.getElementById('captureChatsRow').hidden = mode !== 'embedded';

    const card = document.getElementById('webLaunchCard');
    const title = document.getElementById('webStatusTitle');
    const desc = document.getElementById('webStatusDesc');
    const btn = document.getElementById('btnLaunchWeb');
    if (!activeTab) {
      card.style.opacity = '1';
      title.textContent = 'No open tabs';
      desc.textContent = '';
      btn.textContent = 'New Tab';
    } else if (mode === 'embedded') {
      card.style.opacity = '0.6';
      title.textContent = 'Loading Embedded WebView2...';
      desc.textContent = 'The selected tab opens in this panel.';
      btn.textContent = 'Reload Panel';
      setTimeout(() => syncWebDockBounds(true), 60);
    } else if (running) {
      card.style.opacity = '1';
      title.textContent = docked ? 'Companion Browser Docked' : 'Companion Browser Running';
      desc.textContent = `Active (${os}): ${activeTab ? activeTab.url : ''}. Install pywebview for true native embedding.`;
      btn.textContent = 'Focus / Re-Dock';
    } else {
      card.style.opacity = '1';
      title.textContent = 'Web Panel';
      desc.textContent = `Run via Unigravity launcher with pywebview for true embedded browsing inside this panel.`;
      btn.textContent = 'Open Tab';
    }
  }

  async function toggleWebSettings(force) {
    webSettingsOpen = typeof force === 'boolean' ? force : !webSettingsOpen;
    document.getElementById('webSettingsPane').classList.toggle('open', webSettingsOpen);
    document.getElementById('webDockHost').style.display = webSettingsOpen ? 'none' : 'grid';
    const settingsBtn = document.getElementById('btnWebSettings');
    if (settingsBtn) settingsBtn.classList.toggle('active', webSettingsOpen);
    await syncWebDockVisibility();
    if (!webSettingsOpen) setTimeout(syncWebDockBounds, 50);
  }

  function changeWebPanel(action, body = {}) {
    const generation = webPanelState?.generation;
    pendingWeb = pendingWeb.then(async () => {
      if (!generation || generation !== webPanelState?.generation) return;
      if (['navigate', 'tabs/open', 'tabs/activate', 'launch'].includes(action) ||
          (action === 'toolbar' && body.command !== 'bookmark')) {
        if (webSettingsOpen) await toggleWebSettings(false);
        await syncWebDockBounds(true);
      }
      const res = await fetch('/api/web-panel/' + action, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...body, generation }),
      });
      const data = await res.json();
      if (generation !== webPanelState?.generation) return;
      if (res.status === 409) return refreshWebPanel(true);
      if (!res.ok) return showToast(data.detail || 'Browser action failed');
      ++webRequest;
      applyWebState(data.state, true);
      if (action === 'settings' && body.max_tabs) showToast(`Settings saved (Max tabs: ${data.settings.max_tabs})`);
      if (action === 'close-browser') showToast('Companion browser closed');
      if (data.state.running) setTimeout(() => syncWebDockBounds(true), 350);
    }).catch(() => showToast('Browser action failed'));
    return pendingWeb;
  }

  function saveWebSettings() {
    const max_tabs = parseInt(document.getElementById('settingMaxTabs').value, 10) || 5;
    return changeWebPanel('settings', { max_tabs });
  }

  function webToolbar(command) {
    const input = document.getElementById('webUrlInput');
    const active = webPanelState.tabs.find(t => t.id === webPanelState.active_tab_id);
    if (command === 'reload' && input.value.trim() && input.value.trim() !== active?.url) {
      return navigateWebUrl();
    }
    input.blur();
    return changeWebPanel('toolbar', { command });
  }

  function navigateWebUrl() {
    const input = document.getElementById('webUrlInput');
    const url = input.value.trim();
    if (!url) return;
    input.blur();
    return changeWebPanel('navigate', { url });
  }

  function openNewWebTab() {
    return changeWebPanel('tabs/open');
  }

  function activateWebTab(id) {
    return changeWebPanel('tabs/activate', { id });
  }

  function closeWebTab(id, ev) {
    ev.stopPropagation();
    return changeWebPanel('tabs/close', { id });
  }

  function launchWebPanel() {
    return changeWebPanel('launch');
  }

  function closeWebBrowser() {
    return changeWebPanel('close-browser');
  }

  function isRightDockVisible() {
    const pane = document.getElementById('rightPane');
    return pane && !pane.classList.contains('is-collapsed') && !webSettingsOpen && !modalOpen && !document.hidden;
  }

  async function syncWebDockVisibility() {
    if (!webPanelState || !webPanelState.running) return;
    try {
      await fetch('/api/web-panel/visibility', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ visible: isRightDockVisible() }),
      });
    } catch {}
  }

  let boundsInFlight = false;
  let boundsPending = false;
  let boundsForcePending = false;

  async function syncWebDockBounds(force = false) {
    if (!isRightDockVisible()) return;
    const host = document.getElementById('webDockHost');
    if (!host) return;
    const rect = host.getBoundingClientRect();
    if (rect.width < 120 || rect.height < 120) return;

    const dpr = window.devicePixelRatio || 1;
    const borderX = Math.max(0, (window.outerWidth - window.innerWidth) / 2);
    const topChrome = Math.max(0, window.outerHeight - window.innerHeight - borderX);
    const payload = {
      x: Math.round((window.screenX + borderX + rect.left) * dpr),
      y: Math.round((window.screenY + topChrome + rect.top) * dpr),
      w: Math.round(rect.width * dpr),
      h: Math.round(rect.height * dpr),
      vx: Math.round(rect.left * dpr),
      vy: Math.round(rect.top * dpr),
      iw: Math.round(window.innerWidth * dpr),
      ih: Math.round(window.innerHeight * dpr),
    };
    const sig = `${payload.x},${payload.y},${payload.w},${payload.h}`;
    if (!force && sig === lastBoundsSig) return;
    if (!force && (!webPanelState || !webPanelState.running)) return;

    if (boundsInFlight) {
      boundsPending = true;
      boundsForcePending = boundsForcePending || force;
      return;
    }

    lastBoundsSig = sig;
    boundsInFlight = true;
    try {
      await fetch('/api/web-panel/bounds', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
    } catch {} finally {
      boundsInFlight = false;
      if (boundsPending) {
        const nextForce = boundsForcePending;
        boundsPending = false;
        boundsForcePending = false;
        syncWebDockBounds(nextForce);
      }
    }
  }

  // Capture the pointer so a drag crossing the editor iframe keeps resizing V3.
  function bindResizer(handleId, paneId) {
    const handle = document.getElementById(handleId);
    const pane = document.getElementById(paneId);
    handle.addEventListener('pointerdown', event => {
      if (!event.isPrimary || event.button !== 0) return;
      event.preventDefault();
      handle.setPointerCapture(event.pointerId);
      handle.classList.add('dragging');
      const rect = pane.getBoundingClientRect();
      const move = e => {
        if (e.pointerId !== event.pointerId) return;
        const max = Math.min(640, window.innerWidth - 440);
        pane.style.width = `${Math.max(280, Math.min(max, rect.width + event.clientX - e.clientX))}px`;
      };
      handle.addEventListener('pointermove', move);
      handle.addEventListener('lostpointercapture', () => {
        handle.removeEventListener('pointermove', move);
        handle.classList.remove('dragging');
        syncWebDockBounds(true);
      }, { once: true });
    });
  }
  bindResizer('resizerRight', 'rightPane');

  if (window.ResizeObserver) {
    new ResizeObserver(() => syncWebDockBounds()).observe(document.getElementById('webDockHost'));
  }
  window.addEventListener('resize', () => syncWebDockBounds());
  document.addEventListener('visibilitychange', () => syncWebDockVisibility());

  async function tick() {
    await Promise.all([refreshStatus(), refreshBackups(), refreshExtraFolders(), refreshWebPanel()]);
    syncWebDockBounds();
  }

  // Start Code OSS only after its dashboard callbacks are available.
  const emptyLaunch = new URLSearchParams(location.search).has('empty');
  workbenchFrame.src = workbenchFrame.dataset.src + (emptyLaunch ? '?empty' : '');
  if (emptyLaunch) {
    history.replaceState(null, '', location.pathname);
    workbenchFrame.addEventListener('load', () => {
      workbenchFrame.contentWindow.history.replaceState(null, '', workbenchFrame.dataset.src);
    }, { once: true });
  }
  tick();
  setInterval(tick, 3000);
  setInterval(() => {
    if (!document.hidden && webPanelState && (webPanelState.mode === 'embedded' || webPanelState.running)) {
      refreshWebPanel();
    }
  }, 800);
