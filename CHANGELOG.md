# Changelog

All notable changes to ClickThrough are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Changed

- The interpreter inside the installer is trimmed once the extras are
  installed: pip, IDLE, pydoc's topic data, Tk bindings, the ensurepip bootstrap
  and the C headers are removed. That is about 12 MB on Windows and 11 MB on
  macOS, and it means nothing can install into the interpreter the bundle is
  signed around.

### Added

- A macOS installer. `npm run dist` on a Mac stages a relocatable CPython 3.14.6
  (arm64 or x64) from python-build-standalone with the same pinned extras and
  builds a dmg and zip, and the new `macOS installer` workflow does that on a
  GitHub runner. The build is ad-hoc signed — enough to launch, not enough to
  skip Gatekeeper — until a Developer ID is supplied.

## 0.3.3 - 2026-12-08

### Added

- Frontend v1.2 Settings now reads and writes the real model configuration:
  provider, model, effort, base URL, API key, and browser status, with save,
  forget-key, and inline error feedback.
- The installer and window carry a ClickThrough application icon.

### Fixed

- Same-origin form submissions are accepted again: the server's
  `Referrer-Policy: no-referrer` made Chromium send `Origin: null`, so the CSRF
  guard refused settings saves. It is now `same-origin`, which still sends no
  referrer to other sites.

## 0.3.2 - 2026-12-08

### Added

- Frontend v1.2 refreshes from the trace store every three seconds: a project
  or run recorded while a page is open appears without a reload, and an open
  run re-renders when its recorded data changes.
- Frontend v1.2 offers a newer release when one is published: it checks the
  GitHub repository (or a configured public manifest) once per page load and
  shows a dismissible download notice. The check is cached and silent when
  offline.

## 0.3.1 - 2026-12-08

### Added

- Frontend v1.2 can start a run from a native launcher (`new.html`), which posts
  to the engine's `/new` endpoint. An empty workspace and a run page with no
  scenario show explicit empty or waiting states instead of the first demo run.

## 0.3.0 - 2026-12-07

### Added

- A **Download replay** action on every run: a zip with a self-contained
  slideshow, the serialised trace, and the browser recording. Where a recording
  exists, **Download GIF** converts it with `ffmpeg`.
- **Frontend v1.2**, the Programs · Desktop interface, served by the app by
  default with live trace data: projects with their runs and findings, a video
  replay with the agent's pointer, and a settings screen. The previous
  server-rendered interface is preserved in `Frontend v1` and served with
  `--frontend v1`.
- Windows builds can be signed from a certificate in the Windows certificate
  store, selected with `CSC_SUBJECT_NAME` or `CSC_SHA1`; the app executable,
  bundled Python tree, uninstaller, and installer are all signed and
  timestamped.
- The installer ships `LICENSE.txt`, the About screen opens a licence and
  notices page, and the bundled Inter font ships with its OFL text. The README
  gains licence and data-flow sections, and the package metadata names Y2
  Studios and the PolyForm licence.

### Security

- The review server checks its own `Host` header on every request and requires
  same-origin `Origin`/`Referer` for state-changing requests, closing CSRF and
  DNS-rebinding paths to `/settings` and `/new`. Artifact refs are contained to
  the store, POST bodies are capped, and responses carry a CSP and frame
  protections.
- Grey-box target credentials no longer reach model prompts or traces: the
  model types placeholders, and the runner substitutes the values only at the
  keyboard and redacts them from evidence.
- The report no longer recommends pasting untrusted screen text into a coding
  agent as `CLAUDE.md`; it labels the excerpts as data.
- Electron opens external links only for http/https and blocks navigation
  outside the local interface.
- Electron is 45.6.1 and electron-builder is pinned at 27.0.0-alpha.17, whose
  dependency tree clears every npm advisory; `tar` is pinned to 8.1.4 for
  node-gyp. `npm audit` reports zero vulnerabilities.

## 0.2.0 - 2026-12-07

### Added

- Drag, hover, key presses, right-click, and double-click for the computer-use
  probe, in both the Chromium and page-model substrates, with safety and scope
  coverage.
- GitHub Actions CI running the suite on Linux and Windows with Python 3.11 and
  3.13, plus a wheel smoke test that checks the licence and description.
- The package is licensed under PolyForm Small Business 1.0.0, free for
  individuals and companies with fewer than 100 people and less than USD
  1,000,000 (2019) revenue in the prior tax year, CPI-adjusted.
- Package metadata now carries the licence expression, authors, project URLs,
  keywords, and fuller classifiers; the README gained product screenshots.

### Fixed

- The optional-model tests now ask whether the Anthropic SDK is installed rather
  than whether the configured provider can run, so a saved Ollama or OpenAI
  provider no longer turns skips into errors.
- The browser hit test reports an element's own label rather than its subtree's,
  so a drag is not refused because a destructive word appears elsewhere on the
  page.

## 0.1.0 - 2026-11-13

### Added

- Folder-and-goal exploration: start an application from its folder, state a
  goal, and let an agent that was told nothing about the application navigate.
- The deterministic analyzer, episode segmentation, and the fact/judgment seam.
- The code-aware reviewer and the ranked findings report.
- The adversarial run type with attestation, scope enforcement, attempt
  tracking, and replay validation.
- The review UI, calibration loop, retention controls, and desktop application.
- Provider support for Anthropic's Messages API and OpenAI-compatible endpoints.

[Unreleased]: https://github.com/YZhao196/ClickThrough/commits/main
