# Changelog

All notable changes to ClickThrough are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- A **Download replay** action on every run: a zip with a self-contained
  slideshow, the serialised trace, and the browser recording. Where a recording
  exists, **Download GIF** converts it with `ffmpeg`.

## 0.2.0 - 2026-12-07

### Added

- Drag, hover, key presses, right-click, and double-click for the computer-use
  probe, in both the Chromium and page-model substrates, with safety and scope
  coverage.
- GitHub Actions CI running the suite on Linux and Windows with Python 3.11 and
  3.13, plus a wheel smoke test that checks the licence and description.
- The package is licensed under PolyForm Small Business 1.0.0, free for
  individuals and companies under 100 people and $1M revenue.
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
