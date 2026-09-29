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
Linux. `dist` runs `bundle:python` first, which stages an interpreter at
`desktop/python-dist/` and electron-builder copies it to `resources/python/` —
the official embeddable CPython plus `playwright` and `anthropic`, pinned in
`scripts/bundle-python.mjs`. **The installed machine needs no Python, no pip and
no network install.** Resolution order is `CLICKTHROUGH_PYTHON`, then the
bundled `resources/python/`, then a checkout's `.venv`, then PATH — so from a
checkout nothing changed, and the extras, which install per interpreter, land on
the one it actually ran.

Two things are deliberately outside the installer:

- **Chromium**, which Playwright keeps in a per-user directory
  (`%LOCALAPPDATA%/ms-playwright`) so a reinstall does not repeat the ~150 MB.
  When it is absent the app says so in a window, with the one command that
  fetches it using its own bundled interpreter.
- **Code-signing, auto-update and an application icon.** Signing is the
  certificate only: set `CSC_LINK` (a `.pfx`, or a base64 of one) and
  `CSC_KEY_PASSWORD` before `npm run dist` and the build signs itself, bundled
  Python included. Verified with a throwaway self-signed certificate — worth
  doing once, because "it is only a certificate" is the kind of claim that
  turns out to need code when you test it.

Runs go to the OS user-data directory — `%APPDATA%/ClickThrough/runs` on
Windows — and never into the install directory, so upgrading cannot wipe
somebody's traces. `CLICKTHROUGH_RUNS` overrides it.

**The installer has been installed and smoke-tested.** A silent install to a
temporary directory, from the installed copy, reported `ok: true` and named
`resources\python\python.exe` as the interpreter — the bundled one, not the
machine's — then uninstalled cleanly.

> Windows 11 24H2 and later needs `electron-builder` 26.x. Version 25.1.8 ships
> an NSIS template whose per-user install path reads a `SHGetKnownFolderPath`
> result with a fixed-size buffer, and the overread crashes the installer with
> `0xc0000005` in `System.dll` before it extracts anything — as an assisted,
> per-user installer (`oneClick: false`, `perMachine: false`) does, which is
> what this one is. 26.17.0 replaces the read with a bounded `lstrcpynW`. The
> symptom is an installer that exits 1603 or aborts silently and installs
> nothing; it is the packaging, not the application.
