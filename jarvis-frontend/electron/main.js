import { app, BrowserWindow, ipcMain, screen, shell } from 'electron';
import path from 'path';
import { fileURLToPath } from 'url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const isDev = !app.isPackaged;
// DevTools are opt-in (JARVIS_DEVTOOLS=1). They used to open for the notch and
// the sidecar on every dev start: two 800x600 windows on top of the HUD.
const WANT_DEVTOOLS = isDev && process.env.JARVIS_DEVTOOLS === '1';

// The backend the HUD talks to, and — in a packaged build — the backend that
// SERVES the HUD. Overridable for a non-default port.
const API_ORIGIN = process.env.JARVIS_API_ORIGIN || 'http://127.0.0.1:8000';

// ── Window references ─────────────────────────────────────────────────────
let hudWindow = null;
let notchWindow = null;
let sidecarWindow = null;

// ── Shared preload path ───────────────────────────────────────────────────
const PRELOAD = path.join(__dirname, 'preload.js');
const ICON    = path.join(__dirname, '..', 'build', 'icon.ico');

/**
 * Resolve the URL for a given hash route.
 *   dev  → http://localhost:5173/#/route         (Vite)
 *   prod → http://127.0.0.1:8000/hud/#/route     (served by the backend)
 *
 * The packaged build is deliberately NOT loaded off disk with `file://`. A
 * `file://` document has origin `null`, which the backend's four-entry CORS list
 * refuses — and widening that list is how an unauthenticated local API stops
 * being defensible. Serving the bundle from the API's own origin makes the
 * renderer same-origin with everything it calls, and leaves no `file://`
 * document in the process at all.
 */
function routeUrl(route) {
  return isDev
    ? `http://localhost:5173/#/${route}`
    : `${API_ORIGIN}/hud/#/${route}`;
}

function loadRoute(win, route) {
  win.loadURL(routeUrl(route));
}

/**
 * Wait for the backend to answer before opening any window.
 *
 * In a packaged build the backend serves the HUD itself, so opening a window
 * first means a blank frameless rectangle with no way to tell what went wrong —
 * and the notch is `skipTaskbar`, so it cannot even be closed from the taskbar.
 * Better to wait, then say so.
 */
async function waitForBackend({ attempts = 60, delayMs = 500 } = {}) {
  for (let i = 0; i < attempts; i += 1) {
    try {
      const res = await fetch(`${API_ORIGIN}/health`, { method: 'GET' });
      if (res.ok) return true;
    } catch {
      // not up yet — the whole point of the loop
    }
    await new Promise((r) => setTimeout(r, delayMs));
  }
  return false;
}

/**
 * Keep retrying /health with exponential backoff (capped at 5 s) for as long as
 * the splash is open. The first bounded stretch is ~60 s, after which it keeps
 * going quietly in the background. Resolves false only if the splash is closed.
 */
async function waitForBackendBackoff() {
  let delayMs = 500;
  for (;;) {
    if (!splashWindow || splashWindow.isDestroyed()) return false;
    try {
      const res = await fetch(`${API_ORIGIN}/health`, { method: 'GET' });
      if (res.ok) return true;
    } catch {
      // still offline
    }
    await new Promise((r) => setTimeout(r, delayMs));
    delayMs = Math.min(Math.round(delayMs * 1.5), 5000);
  }
}

// ═══════════════════════════════════════════════════════════════════════════
// 0. THE SPLASH — "core offline" placeholder while the backend boots
// ═══════════════════════════════════════════════════════════════════════════
const SPLASH_HTML = `<!doctype html><html><head><meta charset="utf-8">
<style>
  html,body{margin:0;height:100%;background:#05080d;color:#7fdcff;
    font-family:Consolas,'Courier New',monospace;overflow:hidden;
    -webkit-app-region:drag;user-select:none}
  .box{height:100%;box-sizing:border-box;border:1px solid #12384a;display:flex;
    flex-direction:column;align-items:center;justify-content:center;gap:10px}
  .t{letter-spacing:.35em;font-size:15px}
  .s{font-size:11px;color:#4a7a8c;letter-spacing:.15em}
  .d{width:8px;height:8px;border-radius:50%;background:#ff6b4a;
    animation:p 1.2s ease-in-out infinite}
  @keyframes p{0%,100%{opacity:.25}50%{opacity:1}}
</style></head><body><div class="box"><div class="d"></div>
<div class="t">J.A.R.V.I.S.</div><div class="s">CORE OFFLINE - WAITING FOR BACKEND</div>
</div></body></html>`;

let splashWindow = null;

function createSplashWindow() {
  splashWindow = new BrowserWindow({
    width: 360,
    height: 140,
    frame: false,
    resizable: false,
    backgroundColor: '#05080d',
    alwaysOnTop: true,
    skipTaskbar: false,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
    icon: ICON,
    show: false,
  });
  splashWindow.once('ready-to-show', () => splashWindow?.show());
  splashWindow.loadURL(
    `data:text/html;charset=utf-8,${encodeURIComponent(SPLASH_HTML)}`,
  );
  splashWindow.on('closed', () => { splashWindow = null; });
}

function closeSplash() {
  if (splashWindow && !splashWindow.isDestroyed()) splashWindow.close();
}

// ═══════════════════════════════════════════════════════════════════════════
// 0.5 THE FULL HUD — the whole dashboard, in an ordinary maximised window
// ═══════════════════════════════════════════════════════════════════════════
// Until 2026-11-15 the shell created ONLY the notch and the sidecar. The full
// HUD (the default hash route) existed solely in a browser tab, so on the desk
// it was never on screen: the face-login overlay, the boot sequence and every
// widget had nowhere to appear. It is a normal framed window on purpose — it
// can be minimised, restored and closed like anything else, and it has a
// taskbar entry. The notch stays on top of it; the sidecar sits behind it and
// is what remains when the HUD is minimised.
function createHudWindow() {
  if (hudWindow && !hudWindow.isDestroyed()) return hudWindow;
  const { width, height } = screen.getPrimaryDisplay().workAreaSize;

  hudWindow = new BrowserWindow({
    width: Math.min(1600, width),
    height: Math.min(900, height),
    title: 'J.A.R.V.I.S.',
    backgroundColor: '#02060b',
    autoHideMenuBar: true,
    webPreferences: {
      preload: PRELOAD,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
    icon: ICON,
    show: false,
  });

  hudWindow.once('ready-to-show', () => {
    hudWindow.maximize();
    hudWindow.show();
  });
  hudWindow.on('page-title-updated', (event) => event.preventDefault());

  loadRoute(hudWindow, '');
  hudWindow.on('closed', () => { hudWindow = null; });
  return hudWindow;
}

/** Bring the full HUD to the front, creating it if it was closed. */
function showHud() {
  const win = createHudWindow();
  if (win.isMinimized()) win.restore();
  if (win.isVisible()) win.focus();
  // a window still loading shows itself from ready-to-show
}

/** The notch's expand button: front the HUD, or tuck it away if it is in front. */
function toggleHud() {
  if (hudWindow && !hudWindow.isDestroyed() && hudWindow.isVisible()
      && !hudWindow.isMinimized() && hudWindow.isFocused()) {
    hudWindow.minimize();
    return;
  }
  showHud();
}

// ═══════════════════════════════════════════════════════════════════════════
// 1. THE NOTCH — small pill, top-center, always on top
// ═══════════════════════════════════════════════════════════════════════════
function createNotchWindow() {
  const { width: screenW } = screen.getPrimaryDisplay().workAreaSize;
  const notchW = 340;
  const notchH = 72;

  notchWindow = new BrowserWindow({
    width: notchW,
    height: notchH,
    x: Math.round((screenW - notchW) / 2),
    y: 0,                        // Snap to very top edge
    frame: false,
    transparent: true,
    backgroundColor: '#00000000',
    resizable: false,
    movable: true,
    alwaysOnTop: true,
    skipTaskbar: true,
    hasShadow: false,
    webPreferences: {
      preload: PRELOAD,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
    icon: ICON,
    show: false,
  });

  notchWindow.once('ready-to-show', () => {
    notchWindow.show();
    if (WANT_DEVTOOLS) notchWindow.webContents.openDevTools({ mode: 'detach' });
  });

  loadRoute(notchWindow, 'notch');

  notchWindow.on('closed', () => { notchWindow = null; });
}

// ═══════════════════════════════════════════════════════════════════════════
// 2. THE SIDECAR — tall slim panel, docked to the right edge
// ═══════════════════════════════════════════════════════════════════════════
function createSidecarWindow() {
  const { width: screenW, height: screenH } = screen.getPrimaryDisplay().workAreaSize;
  const sideW = 370;
  const sideH = Math.min(820, screenH - 40);

  sidecarWindow = new BrowserWindow({
    width: sideW,
    height: sideH,
    x: screenW - sideW,          // Dock to right edge
    y: Math.round((screenH - sideH) / 2),
    frame: false,
    transparent: true,
    backgroundColor: '#00000000',
    resizable: true,
    movable: true,
    alwaysOnTop: false,
    skipTaskbar: false,
    hasShadow: false,
    webPreferences: {
      preload: PRELOAD,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
    icon: ICON,
    show: false,
  });

  sidecarWindow.once('ready-to-show', () => {
    sidecarWindow.show();
    if (WANT_DEVTOOLS) sidecarWindow.webContents.openDevTools({ mode: 'detach' });
  });

  loadRoute(sidecarWindow, 'sidecar');

  sidecarWindow.on('closed', () => { sidecarWindow = null; });
}

// ═══════════════════════════════════════════════════════════════════════════
// IPC — window controls scoped by sender
// ═══════════════════════════════════════════════════════════════════════════
function windowFromEvent(event) {
  return BrowserWindow.fromWebContents(event.sender);
}

ipcMain.on('window:minimize', (event) => {
  windowFromEvent(event)?.minimize();
});

ipcMain.on('window:maximize', (event) => {
  const win = windowFromEvent(event);
  if (!win) return;
  win.isMaximized() ? win.unmaximize() : win.maximize();
});

ipcMain.on('window:close', (event) => {
  windowFromEvent(event)?.close();
});

// The full HUD, from any window: the notch's expand button, and the notch
// itself the moment a login starts.
ipcMain.on('hud:show', () => showHud());
ipcMain.on('hud:toggle', () => toggleHud());

// Cross-window relay: one window can send a message to the other.
// Usage from renderer: jarvisAPI.sendToOther('event-name', payload)
ipcMain.on('ipc:relay', (event, channel, ...args) => {
  const sender = windowFromEvent(event);
  // Notch <-> sidecar as before; the full HUD's messages go to the notch.
  const target = sender === notchWindow ? sidecarWindow : notchWindow;
  if (target && !target.isDestroyed()) {
    target.webContents.send(channel, ...args);
  }
});

// ═══════════════════════════════════════════════════════════════════════════
// Navigation lockdown — the shell-level twin of the browser-tool findings
// ═══════════════════════════════════════════════════════════════════════════
// The HUD renders URLs that arrive over the WebSocket, which means URLs the
// MODEL chose, which since the tool layer means URLs an injected page can
// influence. `BrowserWidget` gates its own iframe, but a top-level navigation
// or a `window.open` bypasses that widget entirely — and inside a shell,
// `file:///…/.env` is a readable document.
//
// So the rule lives here too, once, for every window and every future one:
// the renderer may navigate only within the origin it was loaded from.
// Anything else is refused, and an ordinary web link is handed to the user's
// real browser instead — where it is a tab, not part of this process.
const ALLOWED_ORIGINS = new Set([API_ORIGIN, 'http://localhost:5173']);

function isAllowedOrigin(rawUrl) {
  try {
    return ALLOWED_ORIGINS.has(new URL(rawUrl).origin);
  } catch {
    return false;
  }
}

app.on('web-contents-created', (_event, contents) => {
  contents.on('will-navigate', (event, url) => {
    if (!isAllowedOrigin(url)) {
      event.preventDefault();
      console.warn(`[SHELL] blocked navigation to ${url}`);
    }
  });

  contents.setWindowOpenHandler(({ url }) => {
    // Never a second Electron window. An http(s) link goes to the real browser;
    // anything else (file:, data:, javascript:) is dropped without ceremony.
    if (/^https?:$/.test(safeProtocol(url))) shell.openExternal(url);
    else console.warn(`[SHELL] refused to open ${url}`);
    return { action: 'deny' };
  });

  contents.on('will-attach-webview', (event) => {
    event.preventDefault();  // no <webview> tags, ever
  });
});

function safeProtocol(rawUrl) {
  try {
    return new URL(rawUrl).protocol;
  } catch {
    return '';
  }
}

// ═══════════════════════════════════════════════════════════════════════════
// App lifecycle
// ═══════════════════════════════════════════════════════════════════════════

// One JARVIS per desktop. Both windows are frameless and the notch is
// `skipTaskbar`, so a second instance is two overlapping notches with no
// taskbar entry to tell them apart or close one from.
if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    for (const win of [notchWindow, sidecarWindow]) {
      if (win && !win.isDestroyed()) { win.show(); win.focus(); }
    }
    showHud();
  });

  // The HUD first so it is underneath; the notch is always-on-top regardless.
  const createAllWindows = () => {
    createHudWindow();
    createNotchWindow();
    createSidecarWindow();
  };

  app.whenReady().then(async () => {
    // A packaged build is served BY the backend, so there is nothing to show
    // until it answers. A window opened early is a blank frameless rectangle
    // the user cannot close, so a small "core offline" splash stands in until
    // /health answers. The splash is closable; closing it quits the app.
    // Dev is unchanged: the page comes from Vite, not from the backend, so a
    // frontend-only session (mock WebSocket) must open without waiting for one.
    if (isDev || await waitForBackend({ attempts: 6, delayMs: 300 })) {
      createAllWindows();
      return;
    }
    createSplashWindow();
    const up = await waitForBackendBackoff();
    if (!up) return;                      // splash was closed by the user
    createAllWindows();                   // real windows first, so closing the
    closeSplash();                        // splash never trips window-all-closed
  });

  app.on('window-all-closed', () => {
    if (process.platform !== 'darwin') app.quit();
  });

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createAllWindows();
  });
}
