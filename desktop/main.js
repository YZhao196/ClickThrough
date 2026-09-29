// The desktop shell. Design §2.1, §8.
//
// Electron owns the window and the process; Python does the work. The split is
// deliberate rather than a compromise: the application's job is to drive a real
// Chromium and call a model, and Electron's own Chromium cannot be pointed at
// somebody else's application — that needs a browser under programmatic
// control, which the Python side already has. So this process starts that
// backend, waits until it says it is listening, and puts the window on it.
//
// What that buys over a browser tab: it launches like an application, it has a
// menu and a single window, and the port is an implementation detail nobody has
// to remember. What it is *not* is a different interface — the pages are the
// same HTML the server renders, which is what every Electron application is.
//
// Nothing here is trusted from the page: node integration is off, context
// isolation is on, and the only URL loaded is the loopback address the backend
// printed.

const { app, BrowserWindow, Menu, shell, dialog } = require('electron');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');

// The application's own name decides where Electron puts per-user data, so it
// is set before anything asks for that path. A packaged build must never write
// into its install directory: an upgrade replaces it wholesale.
app.setName('ClickThrough');

// Where the engine's source lives. From a checkout that is the repository root
// beside this file; installed, it is Electron's resources directory, where
// `electron-builder` copied `clickthrough/` and `fixtures/` (see the
// `extraResources` block in package.json). This is the PYTHONPATH, and keeping
// the two package directories at the top level of it is what makes every
// `Path(__file__).parent.parent / ...` in the engine resolve inside the bundle.
function engineRoot() {
  if (app.isPackaged) return process.resourcesPath;
  return process.env.CLICKTHROUGH_ROOT
    ? path.resolve(process.env.CLICKTHROUGH_ROOT)
    : path.resolve(__dirname, '..');
}

// The trace store: runs, screenshots, video. It must outlive an install, so it
// never lives under the install directory. Packaged, it is the per-user
// application-data directory; from a checkout it stays beside the source,
// exactly as it always has, so `npm start` is unchanged. Either way
// `CLICKTHROUGH_RUNS` overrides it, and the credentials file is not our
// business here — the engine keeps it at `~/.clickthrough/credentials.json`,
// already outside any install.
function runsRoot() {
  const override = process.env.CLICKTHROUGH_RUNS;
  if (override) return path.resolve(override);
  if (app.isPackaged) return path.join(app.getPath('userData'), 'runs');
  return path.join(engineRoot(), 'runs');
}

// Where a working directory for the backend can be written. Packaged, the
// resources directory may be read-only, so the per-user directory is used;
// from a checkout the backend keeps running where it always did.
function backendCwd() {
  return app.isPackaged ? app.getPath('userData') : engineRoot();
}

// A smoke artifact must be writable even when the app itself is not: installed,
// this file is inside an asar archive. The override still wins.
function smokeDir() {
  return app.isPackaged ? app.getPath('userData') : __dirname;
}

const READY_PREFIX = 'READY ';
const START_TIMEOUT_MS = 90_000;
const SMOKE = process.argv.includes('--smoke');
const SMOKE_OUT = argValue('--out') || path.join(smokeDir(), 'smoke.png');
const SMOKE_OUT_REPORT = path.join(smokeDir(), 'smoke.json');

// A smoke run that hangs is worse than one that fails: it is indistinguishable
// from a window that opened and is waiting for a person. The deadline makes the
// difference between "it works" and "it never said".
const SMOKE_DEADLINE_MS = 60_000;

let backend = null;
let window = null;
let backendOutput = [];
let readyUrl = null;

function argValue(flag) {
  const index = process.argv.indexOf(flag);
  return index >= 0 ? process.argv[index + 1] : null;
}

// The interpreter that runs the bundled engine. This build ships the engine's
// *source* (in resources/) but not an interpreter: Python must be present on
// the machine, with the `playwright` and `anthropic` extras. That is the
// trade-off taken knowingly — a bundled interpreter plus those extras and a
// Playwright browser is a second, platform-specific download measured in
// hundreds of megabytes, and the engine itself is stdlib-only, so requiring an
// interpreter keeps the installer small and honest. Resolution is, in order: an
// explicit `CLICKTHROUGH_PYTHON`, a runtime bundled at `resources/python/` if a
// future build ships one, the project's `.venv` from a checkout, then whatever
// `python` the PATH offers. The extras install per interpreter, so which one
// this lands on is the difference between an app that works and one that says
// nothing useful.
function pythonExecutable() {
  const override = process.env.CLICKTHROUGH_PYTHON;
  if (override) return path.resolve(override);

  const candidates = [];
  if (app.isPackaged) {
    candidates.push(
      path.join(process.resourcesPath, 'python', process.platform === 'win32' ? 'python.exe' : 'python3')
    );
  } else {
    candidates.push(
      path.join(
        engineRoot(),
        '.venv',
        process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python'
      )
    );
  }
  candidates.push(process.platform === 'win32' ? 'python.exe' : 'python3', 'python');
  for (const candidate of candidates) {
    if (candidate.includes(path.sep) && !fs.existsSync(candidate)) continue;
    return candidate;
  }
  return 'python';
}

function startBackend() {
  const root = engineRoot();
  // A working directory that may not exist yet (the per-user directory on a
  // first launch) is not a reason to fail; create it.
  fs.mkdirSync(backendCwd(), { recursive: true });
  const args = ['-m', 'clickthrough', 'serve', '--port', '0', '--runs', runsRoot()];
  const child = spawn(pythonExecutable(), args, {
    cwd: backendCwd(),
    env: { ...process.env, PYTHONPATH: root, PYTHONUNBUFFERED: '1' },
    stdio: ['ignore', 'pipe', 'pipe'],
  });

  return new Promise((resolve, reject) => {
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      reject(new Error(`the backend did not report a URL within ${START_TIMEOUT_MS / 1000}s`));
    }, START_TIMEOUT_MS);

    const toLines = (stream) =>
      readline.createInterface({ input: stream }).on('line', (line) => {
        backendOutput.push(line);
        if (backendOutput.length > 400) backendOutput.shift();
        if (!line.startsWith(READY_PREFIX)) return;
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        resolve({ child, url: line.slice(READY_PREFIX.length).trim() });
      });

    toLines(child.stdout);
    toLines(child.stderr);

    child.on('error', (error) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      reject(new Error(`could not run ${pythonExecutable()}: ${error.message}`));
    });
    child.on('exit', (code) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      reject(new Error(`the backend exited with code ${code} before it was listening`));
    });
  });
}

// A window that says what went wrong, because the alternative is an app that
// opens nothing and explains nothing — the worst failure a desktop app has.
function showFailure(message) {
  const detail = backendOutput.slice(-40).join('\n') || '(no output)';
  if (SMOKE) {
    report({ ok: false, stage: 'backend', message, python: pythonExecutable(), output: detail });
    app.exit(1);
    return;
  }
  dialog.showErrorBox('ClickThrough could not start', `${message}\n\n${detail}`);
  const win = new BrowserWindow({
    width: 720,
    height: 420,
    title: 'ClickThrough could not start',
    backgroundColor: '#ffffff',
  });
  win.loadURL(
    'data:text/html;charset=utf-8,' +
      encodeURIComponent(
        `<!doctype html><meta charset="utf-8"><title>ClickThrough</title>` +
          `<body style="font:16px/1.6 system-ui;padding:40px;color:#161616">` +
          `<h1 style="margin:0 0 12px">ClickThrough could not start</h1>` +
          `<p style="color:#525252">${escapeHtml(message)}</p>` +
          `<pre style="background:#f4f4f4;padding:16px;border-radius:6px;overflow:auto;` +
          `max-height:220px;font-size:12px">${escapeHtml(detail)}</pre>` +
          `<p style="color:#525252">The interpreter used was <code>${escapeHtml(pythonExecutable())}</code>. ` +
          `If it lacks the optional extras, install them: <code>pip install playwright anthropic</code>.</p>` +
          `</body>`
      )
  );
}

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]
  );
}

function buildMenu() {
  Menu.setApplicationMenu(
    Menu.buildFromTemplate([
      {
        label: 'File',
        submenu: [{ role: 'quit' }],
      },
      {
        label: 'Go',
        submenu: [
          { label: 'Runs', click: () => navigate('/') },
          { label: 'New run', click: () => navigate('/new') },
          { label: 'Watch', click: () => navigate('/watch') },
          { label: 'Setup', click: () => navigate('/setup') },
        ],
      },
      {
        label: 'View',
        submenu: [
          { role: 'reload' },
          { role: 'forceReload' },
          { type: 'separator' },
          { role: 'resetZoom' },
          { role: 'zoomIn' },
          { role: 'zoomOut' },
          { type: 'separator' },
          { role: 'togglefullscreen' },
          { role: 'toggleDevTools' },
        ],
      },
      {
        label: 'Help',
        submenu: [
          {
            label: 'Open the guide',
            click: () => shell.openExternal('https://github.com/YZhao196/ClickThrough'),
          },
        ],
      },
    ])
  );
}

function navigate(route) {
  if (window && readyUrl) window.loadURL(readyUrl.replace(/\/$/, '') + route);
}

function createWindow() {
  window = new BrowserWindow({
    width: 1280,
    height: 860,
    minWidth: 900,
    minHeight: 600,
    title: 'ClickThrough',
    backgroundColor: '#ffffff',
    // Kept true so a window that is not on screen still paints: the smoke run
    // below captures the page without ever showing it.
    paintWhenInitiallyHidden: true,
    webPreferences: {
      nodeIntegration: false,
      contextIsolation: true,
      sandbox: true,
      // The page is a local application, not a document being browsed. A new
      // window from it should be the system browser's business, not ours.
      webSecurity: true,
    },
  });

  window.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\/(127\.0\.0\.1|localhost)\b/.test(url)) return { action: 'allow' };
    shell.openExternal(url);
    return { action: 'deny' };
  });

  window.on('closed', () => {
    window = null;
  });

  return window.loadURL(readyUrl);
}

// Electron on Windows is a GUI-subsystem binary: it has no console attached, so
// `console.log` from here goes nowhere when it is launched from a shell. The
// smoke run therefore reports through a file, which is the only channel that
// survives on every platform, and still writes to stdout for the ones where it
// does arrive.
function report(result) {
  const text = JSON.stringify(result, null, 2);
  try {
    fs.mkdirSync(path.dirname(SMOKE_OUT_REPORT), { recursive: true });
    fs.writeFileSync(SMOKE_OUT_REPORT, text);
  } catch (error) {
    /* the screenshot is the more important artifact; stdout may still work */
  }
  console.log(text);
}

async function smoke(win) {
  // A real end-to-end check of everything this file is responsible for: the
  // backend started, the URL was parsed, the page loaded, and it rendered
  // something. It is the only way to test a desktop shell without a person
  // looking at it, and it is what `npm run smoke` does.
  const image = await win.webContents.capturePage();
  fs.mkdirSync(path.dirname(SMOKE_OUT), { recursive: true });
  fs.writeFileSync(SMOKE_OUT, image.toPNG());
  const title = await win.webContents.executeJavaScript('document.title');
  const nav = await win.webContents.executeJavaScript(
    "Array.from(document.querySelectorAll('nav a')).map(a => a.textContent).join(', ')"
  );
  const heading = await win.webContents.executeJavaScript(
    "const h = document.querySelector('h1'); h ? h.textContent : ''"
  );
  report({
    ok: true,
    argv: process.argv.slice(1),
    python: pythonExecutable(),
    url: readyUrl,
    title,
    heading,
    nav,
    screenshot: SMOKE_OUT,
    screenshotBytes: fs.statSync(SMOKE_OUT).size,
  });
}

app.on('window-all-closed', () => {
  // A single-window application: closing the window is quitting, on every
  // platform. Leaving the backend running behind a closed window would leave a
  // port bound and a process the user cannot see.
  app.quit();
});

app.on('before-quit', () => {
  if (backend && !backend.killed) backend.kill();
});

app.whenReady().then(async () => {
  app.setName('ClickThrough');
  try {
    const started = await startBackend();
    backend = started.child;
    readyUrl = started.url;
  } catch (error) {
    showFailure(error.message);
    return;
  }

  if (!SMOKE) buildMenu();
  // `createWindow` returns the load promise, not the window; the window itself
  // is the module-level reference. Passing the promise's resolved value to
  // `capturePage` is what the first smoke run did, and it reported
  // "undefined" — which is the whole reason the run reports what it saw.
  const loaded = createWindow();

  if (SMOKE) {
    const deadline = setTimeout(() => {
      report({
        ok: false,
        stage: 'deadline',
        message: `the window did not finish loading within ${SMOKE_DEADLINE_MS / 1000}s`,
        url: readyUrl,
        python: pythonExecutable(),
        output: backendOutput.slice(-40).join('\n'),
      });
      app.exit(1);
    }, SMOKE_DEADLINE_MS);

    try {
      await loaded;
      // A short settle: the pages poll and hydrate, and capturing before the
      // first paint writes a blank PNG that looks like a rendering bug.
      await new Promise((resolve) => setTimeout(resolve, 800));
      await smoke(window);
      clearTimeout(deadline);
      app.exit(0);
    } catch (error) {
      clearTimeout(deadline);
      report({
        ok: false,
        stage: 'page',
        message: error.message,
        url: readyUrl,
        python: pythonExecutable(),
        output: backendOutput.slice(-40).join('\n'),
      });
      app.exit(1);
    }
  }
});
