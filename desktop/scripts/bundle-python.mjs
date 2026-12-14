// Stage the interpreter that ships inside the installer.
//
// The installer has to make the application work on a machine with no Python,
// no pip and neither extra, so this script builds a self-contained interpreter
// tree at `desktop/python-dist/` and `electron-builder` copies it to
// `resources/python/` in the package. The source of the interpreter is the one
// platform difference:
//
//   1. On Windows it is the official *embeddable* distribution — a ~12 MB zip
//      with no installer, which a build machine can unpack into a directory and
//      ship. It is deliberately minimal: no pip, and an *isolated* interpreter.
//   2. On macOS it is python-build-standalone's `install_only` build, which is
//      a relocatable prefix: its libraries are on an rpath beside the binary,
//      so the app can carry it in `Contents/Resources` and still launch it.
//      macOS has no official distribution that can be copied and shipped.
//
// Two things make the Windows tree work, and each is a step below:
//
//   - `python3XX._pth` is the trap. The embeddable interpreter ignores
//     `PYTHONPATH` and only imports `site` (and therefore anything installed
//     into `site-packages`) if that file says so. Left as shipped, `pip
//     install` succeeds and every import of the result still fails, silently.
//     The rewrite below enables `site`, adds `Lib\site-packages`, and adds `..`
//     so the engine beside the interpreter is importable — the embeddable
//     interpreter cannot be told that through the environment at all.
//   - `get-pip.py`, then the two extras, installed *here at build time* rather
//     than on the user's first run. Everything resolves to a wheel, so no
//     compiler is needed in the embeddable distribution. The macOS build ships
//     pip already, so it does the same install without the bootstrap. On both,
//     pip itself is removed once the extras are in (`stripInterpreter`): the
//     application never runs it, and leaving it in would let something install
//     into the interpreter the bundle is signed around.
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
// macOS. Windows ships python.org's embeddable distribution, fetched by version
// alone. There is no macOS equivalent that can be unpacked into a directory and
// shipped, so this uses python-build-standalone — relocatable by design, with
// its own libraries on an rpath beside the binary. A release carries only the
// newest patch of each line, so the release that last built 3.14.6 is pinned;
// moving PYTHON_VERSION means finding the release that carries the new one.
const PYTHON_STANDALONE_RELEASE = '20260804';
const STANDALONE_ARCH = { arm64: 'aarch64', x64: 'x86_64' };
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

// The interpreter inside `resources/python/`, as `main.js` looks for it. The
// embeddable Windows distribution is flat; the standalone macOS one is a
// prefix, so its binary is under `bin/`.
function interpreterPath(root) {
  return process.platform === 'win32'
    ? path.join(root, 'python.exe')
    : path.join(root, 'bin', 'python3');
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

function extract(archive, destination) {
  if (process.platform === 'win32') {
    // PowerShell rather than a zip dependency: `Expand-Archive` is already
    // there.
    const escaped = (p) => p.replace(/'/g, "''");
    run('powershell.exe', [
      '-NoProfile',
      '-NonInteractive',
      '-Command',
      `Expand-Archive -LiteralPath '${escaped(archive)}' -DestinationPath '${escaped(destination)}' -Force`,
    ]);
    return;
  }
  // macOS ships bsdtar, which handles gzip and keeps the archive's modes and
  // its relative symlinks — both of which the interpreter needs.
  run('tar', ['-xzf', archive, '-C', destination]);
}

function alreadyBuilt() {
  if (FORCE || !fs.existsSync(MARKER) || !fs.existsSync(OUT)) return false;
  try {
    const marker = JSON.parse(fs.readFileSync(MARKER, 'utf8'));
    // A marker written before macOS was staged here names no platform or
    // release, and the only thing it could have been is Windows/amd64.
    return (
      marker.python === PYTHON_VERSION &&
      (marker.platform || 'win32') === process.platform &&
      (marker.arch || 'x64') === process.arch &&
      (marker.release || null) ===
        (process.platform === 'darwin' ? PYTHON_STANDALONE_RELEASE : null) &&
      JSON.stringify(marker.packages) === JSON.stringify(PACKAGES)
    );
  } catch {
    return false;
  }
}

function writeMarker() {
  fs.writeFileSync(
    MARKER,
    JSON.stringify(
      {
        python: PYTHON_VERSION,
        packages: PACKAGES,
        platform: process.platform,
        arch: process.arch,
        release: process.platform === 'darwin' ? PYTHON_STANDALONE_RELEASE : null,
        built: new Date().toISOString(),
      },
      null,
      2
    ) + '\n'
  );
}

function installPackages(pythonExe) {
  log(`installing ${PACKAGES.join(' ')}`);
  run(pythonExe, ['-m', 'pip', 'install', '--no-warn-script-location', ...PACKAGES]);
}

// Remove what the installed application never uses. pip is a build tool — the
// extras are already in the tree — and on macOS the rest is interactive
// furniture: IDLE, pydoc's topic data, Tk bindings, the ensurepip bootstrap,
// headers for compiling C extensions, and the pkg-config/man files. Removing
// pip also means nothing in the app can install into its own signed
// interpreter, which on macOS would break the signature seal.
function stripInterpreter(root) {
  const before = dirSize(root);
  const onWindows = process.platform === 'win32';
  const minor = PYTHON_VERSION.split('.').slice(0, 2).join('.');
  const sitePackages = onWindows
    ? path.join(root, 'Lib', 'site-packages')
    : path.join(root, 'lib', `python${minor}`, 'site-packages');

  for (const entry of fs.readdirSync(sitePackages)) {
    if (entry === 'pip' || /^pip-.*\.dist-info$/.test(entry)) {
      fs.rmSync(path.join(sitePackages, entry), { recursive: true, force: true });
    }
  }

  if (onWindows) {
    const scripts = path.join(root, 'Scripts');
    if (fs.existsSync(scripts)) {
      for (const entry of fs.readdirSync(scripts)) {
        if (/^pip3?(\.\d+)?\.exe$/.test(entry)) {
          fs.rmSync(path.join(scripts, entry), { force: true });
        }
      }
    }
  } else {
    const stdlib = path.join(root, 'lib', `python${minor}`);
    for (const entry of [
      'ensurepip',
      'idlelib',
      'pydoc_data',
      'tkinter',
      'turtledemo',
      'lib2to3',
      `config-${minor}-darwin`,
    ]) {
      fs.rmSync(path.join(stdlib, entry), { recursive: true, force: true });
    }
    for (const entry of ['include', 'share']) {
      fs.rmSync(path.join(root, entry), { recursive: true, force: true });
    }
    const bin = path.join(root, 'bin');
    for (const entry of fs.readdirSync(bin)) {
      if (
        /^(pip3?|idle3|pydoc3)(\.\d+)?$/.test(entry) ||
        /^python3?(\.\d+)?-config$/.test(entry)
      ) {
        fs.rmSync(path.join(bin, entry), { force: true });
      }
    }
  }

  const removed = (before - dirSize(root)) / 1_048_576;
  log(`stripped pip and unused interpreter files (${removed.toFixed(1)} MB)`);
}

// Prove it now, while the failure is a build error rather than a user's first
// run: the interpreter must import both extras with no environment help. (The
// engine itself is beside the interpreter only once `electron-builder` has
// copied both into `resources/`, so it is checked by the installed smoke run
// rather than here.)
function verifyInterpreter(pythonExe) {
  log('verifying the staged interpreter');
  run(pythonExe, [
    '-c',
    'import playwright, anthropic, sys; print("python", sys.version.split()[0], "ok")',
  ]);
}

async function stageWindows() {
  fs.rmSync(OUT, { recursive: true, force: true });
  fs.mkdirSync(OUT, { recursive: true });

  const zip = path.join(OUT, 'python-embed.zip');
  await download(
    `https://www.python.org/ftp/python/${PYTHON_VERSION}/python-${PYTHON_VERSION}-embed-amd64.zip`,
    zip
  );
  extract(zip, OUT);
  fs.unlinkSync(zip);

  const pythonExe = interpreterPath(OUT);
  if (!fs.existsSync(pythonExe)) {
    throw new Error(`the distribution unpacked without ${pythonExe}`);
  }

  // Before pip: without this the interpreter cannot see anything pip installs.
  fixPth(OUT);

  const getPip = path.join(OUT, 'get-pip.py');
  await download('https://bootstrap.pypa.io/get-pip.py', getPip);
  log('installing pip');
  run(pythonExe, [getPip, '--no-warn-script-location']);
  fs.unlinkSync(getPip);

  installPackages(pythonExe);
  stripInterpreter(OUT);
  verifyInterpreter(pythonExe);
  writeMarker();
  const mb = (dirSize(OUT) / 1_048_576).toFixed(1);
  log(`staged ${mb} MB at ${OUT}`);
}

async function stageMac() {
  const arch = STANDALONE_ARCH[process.arch];
  if (!arch) {
    throw new Error(`no standalone CPython is published for macOS ${process.arch}`);
  }

  fs.rmSync(OUT, { recursive: true, force: true });
  fs.mkdirSync(OUT, { recursive: true });

  const asset = `cpython-${PYTHON_VERSION}+${PYTHON_STANDALONE_RELEASE}-${arch}-apple-darwin-install_only.tar.gz`;
  const archive = path.join(OUT, 'python.tar.gz');
  await download(
    `https://github.com/astral-sh/python-build-standalone/releases/download/${PYTHON_STANDALONE_RELEASE}/${asset.replace('+', '%2B')}`,
    archive
  );
  extract(archive, OUT);
  fs.unlinkSync(archive);

  // The tarball holds one top-level `python/` prefix; the package wants its
  // contents at `resources/python/`, with the interpreter at `bin/python3`.
  const prefix = path.join(OUT, 'python');
  for (const entry of fs.readdirSync(prefix)) {
    fs.renameSync(path.join(prefix, entry), path.join(OUT, entry));
  }
  fs.rmdirSync(prefix);

  const pythonExe = interpreterPath(OUT);
  if (!fs.existsSync(pythonExe)) {
    throw new Error(`the distribution unpacked without ${pythonExe}`);
  }
  fs.chmodSync(pythonExe, 0o755);

  installPackages(pythonExe);
  stripInterpreter(OUT);
  verifyInterpreter(pythonExe);
  writeMarker();
  const mb = (dirSize(OUT) / 1_048_576).toFixed(1);
  log(`staged ${mb} MB at ${OUT}`);
}

async function main() {
  // Windows and macOS each get a bundled interpreter; the other targets keep
  // the behaviour they had, and the machine supplies the interpreter.
  const stage = { win32: stageWindows, darwin: stageMac }[process.platform];
  if (!stage) {
    log(`no bundled interpreter on ${process.platform}; the installer will need Python on the machine`);
    return;
  }
  if (alreadyBuilt()) {
    log(`python ${PYTHON_VERSION} already staged at ${OUT} (--force to rebuild)`);
    return;
  }
  await stage();
}

main().catch((error) => {
  console.error(`[bundle-python] ${error.message}`);
  process.exit(1);
});
