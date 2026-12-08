# Frontend v1.2 — the design-system rebuild

The desktop front end for ClickThrough, built on the **YZ Design System ·
Programs · Desktop** (`D:\Onedrive\OneDrive - Deakin University\YZ Design
System\Programs\Desktop`). It is the interface the app serves by default:

```bash
python -m clickthrough serve --runs runs
```

The same files also run as a static snapshot for design work. This is a desktop
application interface: a window with a rail, toolbar, view, and inspector — the
projects dashboard and the run review screen. Mobile is not a target.

## Open it

```bash
python "Frontend v1.2/serve.py" 8770
```

The bundled server implements byte ranges, which the browser needs to seek the
replay video. Plain `python -m http.server` plays from the start but every
timeline click resets the video to zero.

Then open <http://127.0.0.1:8770/index.html>. Opening `index.html` directly also
works: the data is a script, not a fetch.

- `index.html` — projects, the applications run against, and every run.
- `new.html` — start a run: folder, goal, optional start command, agents,
  watch, and dry run. It posts to the engine's existing `/new` endpoint, so the
  folder becomes the project.
- `run.html?scenario=invite_and_upgrade` — one run: overview, findings, a
  playback player (video, action-marked timeline, screenshot gallery), and an
  attacks tab for the adversarial scenario.
- `settings.html` — the settings screen: provider, model, effort, base URL,
  API key, and browser status, with save and forget-key, plus the theme switch.
  Served by the engine, it reads and writes the stored configuration.
- `license.html` — About: version, the PolyForm licence and its Required
  Notice, third-party notices, and what leaves the machine during a run.
- `screenshots/` — desktop captures of projects, findings, playback, attacks,
  settings, and the light theme.

## What is real, and what is not

The data in `js/data.js` is exported from actual trace stores:

| Scenario | Store | What it shows |
|---|---|---|
| `invite_and_upgrade` | `runs/verification/browser/suite` | 30-step Chromium run, 5 ranked findings |
| `adversarial_access_control` | `runs-live-ollama` | 1-step live attack run, scope and replay-validated finding |
| `clean_two_factor` | `runs-live-ollama` | 2-step live run that reached the goal |
| `explore-create-a-workspace` | `runs-live-ollama` | 40-step live computer-use run with real mouse coordinates and a 5:19 recording |

Regenerate it with:

```bash
python "Frontend v1.2/tools/export_data.py"
```

Served by the engine, the page is live: `/js/data.js` is built from the trace
store on each request, and screenshots and video come from `/artifact`. Findings
live under each project — selecting a project lists its findings and runs in the
inspector, and the rail has no global Findings place.

An empty store shows an explicit empty state instead of a phantom project, and
`run.html` with no scenario (or one that has not been written yet) says so and
waits for the first trace rather than showing the first demo run.

Both the Projects and run pages poll the data script every three seconds, so a
project or run recorded while a page is open appears without a reload.

The interface also offers a newer release: it fetches `/update.json` once per
page load and shows a dismissible download notice when the configured source
reports a version newer than this one.

The playback player uses the run's WebM, with a marker per action positioned by
its recorded video offset; clicking a marker or gallery frame seeks the video.
For a computer-use run it also draws the agent's pointer at the recorded
coordinate, so the replay shows where the AI actually moved and clicked. The
scripted Chromium run acted by element reference and has no pointer path; the
player says so rather than inventing one. **Download replay** and **GIF** call
the engine's replay routes. The legacy server-rendered interface is preserved in
`Frontend v1` and served with `--frontend v1`.

## The design system

`assets/css/tokens.css` and `ui.css` are copied verbatim from the desktop
program system; load order is tokens first, then components, as the system
requires. `assets/css/app.css` adds the product's data views and uses only the
system's tokens — its dark palette, Inter, hairline rules, window shell, and one
easing curve. The Settings screen's theme switch swaps the system's light
palette through `data-theme`.
