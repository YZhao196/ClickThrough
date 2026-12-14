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
const { spawn, spawnSync } = require('node:child_process');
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
// The per-launch credential the backend prints after READY (F-01). It is used
// once, to authorise the first navigation; the backend then sets a same-site
// cookie that every later request carries.
let readyToken = null;

function argValue(flag) {
  const index = process.argv.indexOf(flag);
  return index >= 0 ? process.argv[index + 1] : null;
}

// The interpreter that runs the bundled engine. Installed, that is the one this
// build ships at `resources/python/` — an embeddable Python with `playwright`
// and `anthropic` already in it, so the machine needs neither an interpreter
// nor pip nor a network install. `npm run dist` stages it (see
// `scripts/bundle-python.mjs`). Resolution is, in order: an explicit
// `CLICKTHROUGH_PYTHON`, the interpreter bundled into `resources/python/` (only
// where one was shipped), the project's `.venv` from a checkout, then whatever
// `python` the PATH offers — so from a checkout `npm start` resolves exactly
// what it always did, and the extras, which install per interpreter, land on
// the one this ran.
function pythonExecutable() {
  const override = process.env.CLICKTHROUGH_PYTHON;
  if (override) return path.resolve(override);

  const onWindows = process.platform === 'win32';
  const candidates = [];
  // Bundled first, and only for a packaged build: from a checkout there is no
  // `resources/`, and a machine that happens to have one is not ours to prefer.
  if (app.isPackaged) {
    candidates.push(path.join(process.resourcesPath, 'python', onWindows ? 'python.exe' : 'python3'));
  }
  candidates.push(
    path.join(engineRoot(), '.venv', onWindows ? 'Scripts/python.exe' : 'bin/python')
  );
  candidates.push(onWindows ? 'python.exe' : 'python3', 'python');
  for (const candidate of candidates) {
    if (candidate.includes(path.sep) && !fs.existsSync(candidate)) continue;
    // Existing is not the same as working. A checkout's `.venv` can survive a
    // Python uninstall as a launcher pointing at a path that no longer exists —
    // the file is there, the interpreter is not — and choosing it turns a
    // working machine into "the backend exited before it was listening". Probe
    // the candidate before trusting it.
    const probe = spawnSync(
      candidate,
      ['-c', 'import sys; print(sys.version)'],
      { encoding: 'utf8', timeout: 5000 }
    );
    if (probe.status === 0) return candidate;
  }
  return 'python';
}

// The one part of the browser extra the installer deliberately does not carry:
// Playwright's Chromium, about 150 MB, which lives in a per-user directory that
// survives reinstalls. Whether it is there is asked of the interpreter that will
// actually drive it, by doing what a run does first — launching it. A path check
// alone would pass while the headless shell was missing, and the headless shell
// is the half a headless run uses.
const BROWSER_PROBE = [
  'import json, sys',
  'out = {"ok": False, "why": "the probe produced nothing"}',
  'try:',
  '    from playwright.sync_api import sync_playwright',
  'except Exception as exc:',
  '    out["why"] = "the playwright package is not importable here: %s: %s" % (type(exc).__name__, exc)',
  'else:',
  '    try:',
  '        p = sync_playwright().start()',
  '        try:',
  '            b = p.chromium.launch(headless=True)',
  '            out = {"ok": True, "version": b.version}',
  '            b.close()',
  '        except Exception as exc:',
  '            out = {"ok": False, "why": str(exc).splitlines()[0][:300]}',
  '        finally:',
  '            p.stop()',
  '    except Exception as exc:',
  '        out = {"ok": False, "why": str(exc).splitlines()[0][:300]}',
  'sys.stdout.write(json.dumps(out))',
].join('\n');

// Why the browser is unusable here, or null if it is fine. Nothing above this
// needs a browser — the shell and the pages render without one — so the
// absence is found here, at launch, rather than deep inside a run's traceback.
function missingBrowser() {
  const probe = spawnSync(pythonExecutable(), ['-c', BROWSER_PROBE], {
    encoding: 'utf8',
    timeout: 120_000,
    env: { ...process.env, PYTHONUNBUFFERED: '1' },
  });
  if (probe.error) return `could not check for a browser: ${probe.error.message}`;
  let parsed = null;
  try {
    parsed = JSON.parse((probe.stdout || '').trim());
  } catch {
    /* not our JSON below */
  }
  if (!parsed) {
    const seen = (probe.stderr || probe.stdout || '').trim().split('\n').slice(-3).join(' ').trim();
    return `could not check for a browser: ${seen || `the probe exited with ${probe.status}`}`;
  }
  return parsed.ok ? null : parsed.why || 'the browser is not installed';
}

function startBackend() {
  const root = engineRoot();
  // A working directory that may not exist yet (the per-user directory on a
  // first launch) is not a reason to fail; create it.
  fs.mkdirSync(backendCwd(), { recursive: true });
  const args = ['-m', 'clickthrough', 'serve', '--port', '0', '--runs', runsRoot()];
  const frontend = app.isPackaged
    ? path.join(process.resourcesPath, 'frontend-v1.2')
    : path.join(root, 'Frontend v1.2');
  const child = spawn(pythonExecutable(), args, {
    cwd: backendCwd(),
    env: {
      ...process.env,
      PYTHONPATH: root,
      PYTHONUNBUFFERED: '1',
      CLICKTHROUGH_FRONTEND_DIR: frontend,
    },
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
        // `READY <url> <token>`: the URL is the first whitespace-delimited
        // field, the token the rest. The token is the launch credential.
        const rest = line.slice(READY_PREFIX.length).trim();
        const [url, token] = rest.split(/\s+/, 2);
        resolve({ child, url, token: token || null });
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
// `command` is the exact line that fixes it, shown verbatim so it can be copied
// rather than reconstructed, and `stage` is what the smoke report categorises
// the failure as.
function showFailure(message, { stage = 'backend', command = '', hint = '' } = {}) {
  const detail = backendOutput.slice(-40).join('\n') || (command ? '' : '(no output)');
  if (SMOKE) {
    report({
      ok: false,
      stage,
      message,
      command,
      python: pythonExecutable(),
      output: detail,
    });
    app.exit(1);
    return;
  }
  const tail =
    hint ||
    'If it lacks the optional extras, install them: <code>pip install playwright anthropic</code>.';
  dialog.showErrorBox(
    'ClickThrough could not start',
    `${message}${command ? `\n\n${command}` : ''}\n\n${detail}`
  );
  const win = new BrowserWindow({
    width: 720,
    height: 460,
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
          (command
            ? `<pre style="background:#161616;color:#f4f4f4;padding:16px;border-radius:6px;` +
              `overflow:auto;font-size:13px">${escapeHtml(command)}</pre>`
            : '') +
          `<pre style="background:#f4f4f4;padding:16px;border-radius:6px;overflow:auto;` +
          `max-height:200px;font-size:12px">${escapeHtml(detail)}</pre>` +
          `<p style="color:#525252">The interpreter used was <code>${escapeHtml(pythonExecutable())}</code>. ${tail}</p>` +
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
      // macOS puts About, Services, Hide and Quit in the application menu, and
      // expects the menu bar to begin with it rather than with File.
      ...(process.platform === 'darwin' ? [{ role: 'appMenu' }] : []),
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
  if (!window || !readyUrl) return;
  const base = readyUrl.replace(/\/$/, '') + route;
  if (readyToken) {
    const sep = base.includes('?') ? '&' : '?';
    window.loadURL(`${base}${sep}token=${encodeURIComponent(readyToken)}`);
    return;
  }
  window.loadURL(base);
}

function loopbackOrigin(url) {
  try {
    const parsed = new URL(url);
    const loopback =
      parsed.hostname === '127.0.0.1' ||
      parsed.hostname === 'localhost' ||
      parsed.hostname === '::1' ||
      parsed.hostname === '[::1]';
    if (!loopback) return null;
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
    return parsed.origin;
  } catch {
    return null;
  }
}

function openExternal(url) {
  try {
    const parsed = new URL(url);
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
      shell.openExternal(url);
    }
  } catch {
    // A malformed URL is not something to hand to the operating system.
  }
}

function createWindow() {
  window = new BrowserWindow({
    width: 1280,
    height: 860,
    minWidth: 900,
    minHeight: 600,
    title: 'ClickThrough',
    icon: path.join(__dirname, 'build', 'icon.png'),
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

  const appOrigin = loopbackOrigin(readyUrl);
  window.webContents.setWindowOpenHandler(({ url }) => {
    if (loopbackOrigin(url) === appOrigin) return { action: 'allow' };
    openExternal(url);
    return { action: 'deny' };
  });
  window.webContents.on('will-navigate', (event, url) => {
    if (loopbackOrigin(url) === appOrigin) return;
    event.preventDefault();
    openExternal(url);
  });
  window.webContents.on('will-redirect', (event, url) => {
    if (loopbackOrigin(url) === appOrigin) return;
    event.preventDefault();
    openExternal(url);
  });

  window.on('closed', () => {
    window = null;
  });

  // The first navigation carries the launch token so the backend sets its
  // same-site cookie; every later navigation is same-origin and carries it.
  const first = readyToken
    ? `${readyUrl}${readyUrl.includes('?') ? '&' : '?'}token=${encodeURIComponent(readyToken)}`
    : readyUrl;
  return window.loadURL(first);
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
  //
  // A hidden window does not always paint, and `capturePage()` then returns an
  // empty image. The DOM still answers, so a check that only read `document`
  // would pass while the screenshot it promises was zero bytes — which is what
  // the packaged build did. Show the window off-screen for the capture, retry
  // once, and fail rather than report success with no pixels.
  let image = null;
  for (let attempt = 0; attempt < 3 && image === null; attempt += 1) {
    try {
      const shot = await win.webContents.capturePage();
      if (!shot.isEmpty()) image = shot;
    } catch {
      // Electron 45 raises "Current display surface not available for
      // capture" for a window that has not painted yet. Show it and retry;
      // if every attempt fails, report failure rather than a blank success.
    }
    if (image === null) {
      win.showInactive();
      await new Promise((resolve) => setTimeout(resolve, 750));
    }
  }
  if (image === null) {
    report({
      ok: false,
      stage: 'capture',
      message: 'the window did not paint, so the smoke screenshot is empty',
      python: pythonExecutable(),
      url: readyUrl,
      screenshot: SMOKE_OUT,
      screenshotBytes: 0,
    });
    app.exit(1);
    return;
  }
  fs.mkdirSync(path.dirname(SMOKE_OUT), { recursive: true });
  fs.writeFileSync(SMOKE_OUT, image.toPNG());
  if (fs.statSync(SMOKE_OUT).size === 0) {
    report({
      ok: false,
      stage: 'capture',
      message: 'the window did not paint, so the smoke screenshot is empty',
      python: pythonExecutable(),
      url: readyUrl,
      screenshot: SMOKE_OUT,
      screenshotBytes: 0,
    });
    app.exit(1);
    return;
  }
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
    readyToken = started.token;
  } catch (error) {
    showFailure(error.message);
    return;
  }

  // Installed, the interpreter and its extras are ours to guarantee and the
  // browser is not: it is a per-user download the installer deliberately leaves
  // out. Say so here, in a window, with the one command that fetches it —
  // rather than letting the first run die inside Playwright. From a checkout
  // this is skipped, so `npm start` behaves exactly as it always did.
  if (app.isPackaged) {
    const why = missingBrowser();
    if (why) {
      showFailure(
        'the Chromium browser that Playwright drives is not installed yet, so a ' +
          'run has nothing to drive. It is a one-time download, kept outside ' +
          'this application, and installing it once fixes every future run.',
        {
          stage: 'browser',
          command: `"${pythonExecutable()}" -m playwright install chromium`,
          hint:
            'That command uses this application\'s own interpreter, so it needs ' +
            'nothing installed on the machine. Playwright keeps the browser in a ' +
            `per-user directory, so a reinstall does not repeat it. (${escapeHtml(why)})`,
        }
      );
      return;
    }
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
