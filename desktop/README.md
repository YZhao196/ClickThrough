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
CPython plus `playwright` and `anthropic`, pinned in
`scripts/bundle-python.mjs` (the official embeddable distribution on Windows,
python-build-standalone on macOS). Once the extras are in, the bundler removes
pip and the interpreter's interactive parts — IDLE, pydoc's topic data, Tk
bindings, the ensurepip bootstrap, headers — so the shipped tree holds the
extras and their dependencies, and nothing that can install into it. **The
installed machine needs no Python, no pip and no network install.** Resolution order is `CLICKTHROUGH_PYTHON`, then the
bundled `resources/python/`, then a checkout's `.venv`, then PATH — so from a
checkout nothing changed, and the extras, which install per interpreter, land on
the one it actually ran.

`electron-builder` is pinned at **27.0.0-alpha.17**, the line whose dependency
tree clears every npm advisory (26.18.1 still pulls vulnerable `tar`, `glob`,
and `minimatch`). An `overrides` entry pins `tar` to 8.1.4 for node-gyp.
`npm audit` reports zero vulnerabilities. The pin is exact because 27 is still an
alpha; the signed build, installer, install, and uninstall are verified on it,
and it should move to 27 stable when that ships.

### macOS

The same command on a Mac builds `dist/ClickThrough-<version>-arm64.dmg` and a
`.zip`:

```bash
npm run dist
```

`bundle:python` stages the interpreter from python-build-standalone's
relocatable CPython 3.14.6 — aarch64 on Apple Silicon, x86_64 on an Intel Mac —
plus the same pinned extras, and `electron-builder` copies it to
`Contents/Resources/python/`, where `main.js` finds `bin/python3`. The source
differs from Windows because macOS has no official embeddable distribution:
python-build-standalone's libraries sit on an rpath beside the binary, so the
prefix can be copied into the app and still launch. There is no `._pth` rewrite,
and pip is already in the tarball.

**A dmg can only be built on macOS.** `electron-builder` refuses the target
everywhere else (`Build for macOS is supported only on macOS`), so the installer
is built on a Mac or by the `macOS installer` workflow, which runs `npm run dist`
on `macos-latest` (arm64) and uploads the dmg and zip as artifacts:

```bash
gh workflow run macos-installer.yml
```

An Intel build is the same command on an Intel Mac; the workflow builds arm64
only.

**The build is signed ad-hoc, not with a Developer ID**, so the dmg is not
notarized and a first launch needs right-click → Open. Supplying `CSC_LINK` (a
.p12) or `CSC_NAME` (a keychain identity) makes `electron-builder` sign with it
instead; notarization is not configured.

Two things are deliberately outside the installer:

- **Chromium**, which Playwright keeps in a per-user directory
  (`%LOCALAPPDATA%/ms-playwright` on Windows,
  `~/Library/Caches/ms-playwright` on macOS) so a reinstall does not repeat the
  ~150 MB. When it is absent the app says so in a window, with the one command
  that fetches it using its own bundled interpreter.
- **Auto-update** is not configured.

### Signing the installer

Since June 2023 a public code-signing certificate's private key must live in
hardware, so new certificates are not `.pfx` files. The CA's token or
cloud-signing client (Certum SimplySign Desktop, SSL.com eSigner CKA, or a USB
token) installs the certificate into the Windows certificate store, and
electron-builder selects it from there:

```powershell
$env:CSC_SUBJECT_NAME = "Y2 Studios"   # issued-to; or $env:CSC_SHA1 = "<thumbprint>"
npm run dist
```

With either variable set, every executable is signed — the bundled `python.exe`
included — and the NSIS installer is signed last. Unset, the build is unsigned
as before. `CSC_TIMESTAMP_SERVER` overrides the RFC 3161 timestamp server, and
`CSC_PUBLISHER_NAME` overrides the publisher name written for updates — in v27
it must be a full distinguished name (`CN=…, O=…, C=…`). Signing waits for the
token PIN or the cloud client's one-time code, so it needs a person at the
machine; it is not a headless build.

Routes that sell to an individual in Australia: **Certum Standard Code Signing
in the Cloud** (SimplySign, about €139–209/year depending on format) and
**SSL.com IV/OV** ($129/year, plus eSigner cloud signing at about $180/year).
Microsoft's **Azure Artifact Signing** (~$120/year) is cheaper, but individual
accounts are limited to the US and Canada, and organisations need three years
of verifiable tax history. SignPath's free signing and Certum's €49 Open Source
tier are for open-source projects, which this project is not. None removes the
SmartScreen warning on day one: a signature names the publisher, and reputation
builds over the first weeks of clean installs.

To exercise the signing path without buying a certificate, create a self-signed
development certificate in your own store:

```powershell
$cert = New-SelfSignedCertificate -Type CodeSigningCert `
  -Subject "CN=Y2 Studios Development" `
  -CertStoreLocation Cert:\CurrentUser\My `
  -NotAfter (Get-Date).AddYears(1)
$env:CSC_SHA1 = $cert.Thumbprint
npm run dist
```

The exe and installer are signed and timestamped, but `Get-AuthenticodeSignature`
reports `UnknownError`: the chain ends in a root no other machine trusts, so
SmartScreen still warns. Remove it with
`Remove-Item Cert:\CurrentUser\My\<thumbprint>`.

```powershell
Get-AuthenticodeSignature "dist\ClickThrough Setup 0.3.3.exe" | Format-List Status, SignerCertificate
```

`Status` should be `Valid`, and the subject should name the publisher.

## Updates

The app checks for a newer release once per page load — the server caches the
answer for six hours — and shows a dismissible download link. It never installs
anything itself. The default source is the GitHub repository's releases and
tags, which requires the repository to be public. With a private repository,
set `CLICKTHROUGH_UPDATE_URL` to a public JSON manifest
(`{"latest": "0.3.3", "url": "https://…"}`). `CLICKTHROUGH_NO_UPDATE_CHECK=1`
disables the check.

Runs go to the OS user-data directory — `%APPDATA%/ClickThrough/runs` on
Windows — and never into the install directory, so upgrading cannot wipe
somebody's traces. `CLICKTHROUGH_RUNS` overrides it.

**The installer has been installed and smoke-tested.** A silent install to a
temporary directory, from the installed copy, reported `ok: true` and named
`resources\python\python.exe` as the interpreter — the bundled one, not the
machine's — then uninstalled cleanly.

> Windows 11 24H2 and later needs `electron-builder` 26.17 or newer; this build
> pins 27.0.0-alpha.17. Version 25.1.8 ships
> an NSIS template whose per-user install path reads a `SHGetKnownFolderPath`
> result with a fixed-size buffer, and the overread crashes the installer with
> `0xc0000005` in `System.dll` before it extracts anything — as an assisted,
> per-user installer (`oneClick: false`, `perMachine: false`) does, which is
> what this one is. 26.17.0 replaces the read with a bounded `lstrcpynW`. The
> symptom is an installer that exits 1603 or aborts silently and installs
> nothing; it is the packaging, not the application.
