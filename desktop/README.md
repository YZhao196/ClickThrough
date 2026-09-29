# The desktop shell

ClickThrough runs as a desktop application. This directory is the Electron
process that owns the window; everything the application actually *does* —
driving a browser at your application, calling a model, judging the result —
happens in the Python backend beside it.

```bash
npm install
```

```bash
npm start
```

## Why the split is where it is

Electron supplies a window and a process. It cannot do the work: the
application's job is to drive a real Chromium at somebody else's application and
call a model, and Electron's own Chromium is not addressable that way. So this
process starts `python -m clickthrough serve`, waits for it to print the address
it is listening on, and loads that address in a window.

Two consequences worth stating rather than discovering:

- **The pages are the same HTML the server renders.** That is not a shortcut —
  every Electron application is a web page in a native window. What you get
  here over a browser tab is that it launches like an application, has a menu,
  keeps the backend's lifetime tied to its own, and never asks you to remember a
  port.
- **Python must be present, with its extras.** The shell looks for the
  project's `.venv` first, because an extra installs per interpreter and the
  `python` on your PATH may well not have one. If it cannot start the backend it
  says so in a window, with the interpreter it tried and the backend's own
  output — a desktop app that opens nothing and explains nothing is the worst
  failure it has.

## Checking it, without a person watching

```bash
npm run smoke
```

That starts the backend, opens the window, waits for the page, captures it to
`smoke.png`, prints the title and the navigation it found, and exits non-zero if
any of that failed. It is the only way to test a desktop shell unattended, and it
is what to run before believing a change here works.

## Security posture

The window loads one URL: the loopback address the backend printed. Node
integration is off, context isolation and the sandbox are on, and a link to
anywhere other than loopback is handed to the system browser rather than opened
in the window. The backend itself has no authentication and binds `127.0.0.1` —
correct for a tool you run yourself, and wrong the moment it is put anywhere
shared (`SHIP.md` §2.4).

## Building an installer

```bash
npm run dist
```

`electron-builder` produces NSIS on Windows, dmg/zip on macOS, AppImage/deb on
Linux. The engine's source is bundled into `resources/`; **Python is not**, so
the machine still needs an interpreter with the `playwright` and `anthropic`
extras. Resolution order is `CLICKTHROUGH_PYTHON`, then a `resources/python/`
drop-in (unused today), then a checkout's `.venv`, then PATH.

Runs go to the OS user-data directory — `%APPDATA%/ClickThrough/runs` on
Windows — and never into the install directory, so upgrading cannot wipe
somebody's traces. `CLICKTHROUGH_RUNS` overrides it.

Not done: code-signing, auto-update, icons, and a bundled interpreter. The
unpacked build has been run and smoke-tested; the installer has not been
installed.
