// Stage the interpreter that ships inside the installer.
//
// The installer has to make the application work on a machine with no Python,
// no pip and neither extra, so this script builds a self-contained interpreter
// tree at `desktop/python-dist/` and `electron-builder` copies it to
// `resources/python/` in the package. Three things make that tree work, and
// each is a step below:
//
//   1. The official *embeddable* distribution is the interpreter — a ~12 MB
//      zip with no installer, which is what a build machine can unpack into a
//      directory and ship. It is deliberately minimal: no pip, and an *isolated*
//      interpreter.
//   2. `python3XX._pth` is the trap. The embeddable interpreter ignores
//      `PYTHONPATH` and only imports `site` (and therefore anything installed
//      into `site-packages`) if that file says so. Left as shipped, `pip
//      install` succeeds and every import of the result still fails, silently.
//      The rewrite below enables `site`, adds `Lib\site-packages`, and adds `..`
//      so the engine beside the interpreter is importable — the embeddable
//      interpreter cannot be told that through the environment at all.
//   3. `get-pip.py`, then the two extras, installed *here at build time* rather
//      than on the user's first run. Everything resolves to a wheel, so no
//      compiler is needed in the embeddable distribution.
//
// The Chromium browser is deliberately *not* here — it is the ~150 MB part and
// Playwright keeps it in a per-user directory that survives reinstalls. The
// shell reports its absence in the window instead (`main.js`), with the command
// to fetch it.

import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

// Pinned so the bundle is reproducible and matches what the engine was tested
// against. The Playwright version also fixes which browser revision the app
// looks for at run time (`chromium-1243` here), so the two must move together.
const PYTHON_VERSION = '3.14.6';
const PACKAGES = ['playwright==1.63.0', 'anthropic==1.9.0'];

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DESKTOP = path.resolve(HERE, '..');
const OUT = path.join(DESKTOP, 'python-dist');
const MARKER = path.join(OUT, '.bundle.json');
const FORCE = process.argv.includes('--force');

function log(message) {
  console.log(`[bundle-python] ${message}`);
}

function run(command, args, options = {}) {
  const result = spawnSync(command, args, {
    stdio: 'inherit',
    ...options,
  });
  if (result.error) throw result.error;
  if (result.status !== 0) {
    throw new Error(`${command} exited with code ${result.status}`);
  }
}

function interpreterName() {
  return process.platform === 'win32' ? 'python.exe' : 'python3';
}

async function download(url, destination) {
  log(`downloading ${url}`);
  const response = await fetch(url);
  if (!response.ok) {
    throw new Error(`GET ${url} -> ${response.status} ${response.statusText}`);
  }
  const bytes = Buffer.from(await response.arrayBuffer());
  fs.writeFileSync(destination, bytes);
  log(`  ${(bytes.length / 1_048_576).toFixed(1)} MB`);
}

function dirSize(root) {
  let total = 0;
  const stack = [root];
  while (stack.length) {
    const current = stack.pop();
    let entries;
    try {
      entries = fs.readdirSync(current, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      const full = path.join(current, entry.name);
      if (entry.isDirectory()) stack.push(full);
      else if (entry.isFile()) {
        try {
          total += fs.statSync(full).size;
        } catch {
          /* a file that vanished mid-walk is not worth failing the build over */
        }
      }
    }
  }
  return total;
}

// The embeddable interpreter reads exactly one configuration file, and this is
// the line that decides whether the packages installed moments ago are visible
// at all. `..` is `resources/` in the packaged app, which is where the engine's
// source lands.
function fixPth(pythonDir) {
  const entries = fs
    .readdirSync(pythonDir)
    .filter((name) => /^python\d+\._pth$/.test(name));
  if (entries.length !== 1) {
    throw new Error(`expected one python*._pth, found ${entries.length}`);
  }
  const pth = path.join(pythonDir, entries[0]);
  const contents = [
    entries[0].replace('._pth', '.zip'),
    '.',
    '..',
    'Lib\\site-packages',
    'import site',
    '',
  ].join('\n');
  fs.writeFileSync(pth, contents);
  log(`wrote ${entries[0]} (site + site-packages + the engine beside it)`);
}

function extract(zip, destination) {
  if (process.platform !== 'win32') {
    throw new Error('extraction is implemented for Windows only');
  }
  // PowerShell rather than a zip dependency: the build machine is Windows (the
  // embeddable distribution is), and `Expand-Archive` is already there.
  const escaped = (p) => p.replace(/'/g, "''");
  run('powershell.exe', [
    '-NoProfile',
    '-NonInteractive',
    '-Command',
    `Expand-Archive -LiteralPath '${escaped(zip)}' -DestinationPath '${escaped(destination)}' -Force`,
  ]);
}

function alreadyBuilt() {
  if (FORCE || !fs.existsSync(MARKER) || !fs.existsSync(OUT)) return false;
  try {
    const marker = JSON.parse(fs.readFileSync(MARKER, 'utf8'));
    return (
      marker.python === PYTHON_VERSION &&
      JSON.stringify(marker.packages) === JSON.stringify(PACKAGES)
    );
  } catch {
    return false;
  }
}

async function main() {
  if (process.platform !== 'win32') {
    // Only Windows has an embeddable distribution, and only Windows has been
    // built here. The other targets keep the behaviour they had: the machine
    // supplies the interpreter.
    log(`no bundled interpreter on ${process.platform}; the installer will need Python on the machine`);
    return;
  }
  if (alreadyBuilt()) {
    log(`python ${PYTHON_VERSION} already staged at ${OUT} (--force to rebuild)`);
    return;
  }

  fs.rmSync(OUT, { recursive: true, force: true });
  fs.mkdirSync(OUT, { recursive: true });

  const zip = path.join(OUT, 'python-embed.zip');
  await download(
    `https://www.python.org/ftp/python/${PYTHON_VERSION}/python-${PYTHON_VERSION}-embed-amd64.zip`,
    zip
  );
  extract(zip, OUT);
  fs.unlinkSync(zip);

  const pythonExe = path.join(OUT, interpreterName());
  if (!fs.existsSync(pythonExe)) {
    throw new Error(`the distribution unpacked without ${interpreterName()}`);
  }

  // Before pip: without this the interpreter cannot see anything pip installs.
  fixPth(OUT);

  const getPip = path.join(OUT, 'get-pip.py');
  await download('https://bootstrap.pypa.io/get-pip.py', getPip);
  log('installing pip');
  run(pythonExe, [getPip, '--no-warn-script-location']);
  fs.unlinkSync(getPip);

  log(`installing ${PACKAGES.join(' ')}`);
  run(pythonExe, ['-m', 'pip', 'install', '--no-warn-script-location', ...PACKAGES]);

  // Prove it now, while the failure is a build error rather than a user's
  // first run: the interpreter must import both extras with no environment
  // help. (The engine itself is beside the interpreter only once
  // `electron-builder` has copied both into `resources/`, so it is checked by
  // the installed smoke run rather than here.)
  log('verifying the staged interpreter');
  run(pythonExe, [
    '-c',
    'import playwright, anthropic, sys; print("python", sys.version.split()[0], "ok")',
  ]);

  fs.writeFileSync(
    MARKER,
    JSON.stringify(
      { python: PYTHON_VERSION, packages: PACKAGES, built: new Date().toISOString() },
      null,
      2
    ) + '\n'
  );
  const mb = (dirSize(OUT) / 1_048_576).toFixed(1);
  log(`staged ${mb} MB at ${OUT}`);
}

main().catch((error) => {
  console.error(`[bundle-python] ${error.message}`);
  process.exit(1);
});
