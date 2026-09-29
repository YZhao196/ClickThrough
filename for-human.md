# For a human: loose ends

**`SHIP.md` is the release checklist** — what blocks shipping, in the order I
would work through it. This file is the full account of what is done and what is
open; that one is only the part that stands in the way of a release.

The program runs. `python -m clickthrough demo` reports **14/14 checks passed,
9/9 planted defects found**, and `python -m clickthrough test` passes 438 tests.
(The fifteenth check — the real-browser one — is reported as `SKIP` with the
browser extra absent, and `15/15` with it installed.) Everything below is what is
*not* finished, what I decided on your behalf, and what I would want you to check
before trusting any number it produces.

## What the product is

**You point it at your program folder and state a goal; a model that has been
told nothing about those files tries to get there.**

```bash
python -m clickthrough explore --folder ~/code/myapp \
    --goal "create a workspace and invite a teammate" --start "npm run dev"
```

Your folder starts the application and, later and strictly downstream, says what
was *necessary*. It never reaches the agent doing the navigating — that wall is
the measurement, and there is a test whose whole job is to keep it.

**This is a correction to what I built first.** I had built the regression
harness — hand-authored fixture apps, a hand-authored route-to-file map, a probe
acting by element references that only exist because we generate the HTML — and
called it the product. It is not: there was no path from *your* app to a run at
all, and ref-based acting cannot work on an app that has no refs. The harness
remains, as the thing that proves the pipeline without pointing it at anyone's
product; `explore` is the product.

Three things about it that you should not have to discover yourself:

- **It acts by coordinate**, like real computer use: the model looks at a
  screenshot and clicks an x,y. Nothing is injected into your page and your code
  needs no test hooks — which is what "no knowledge of the program files"
  requires.
- **The probe is shown the goal and the screenshot. Nothing else.** No element
  names, no route table, no affordance list, no rendered text. A test asserts the
  prompt carries no markup and no control label. I found one leak here by
  writing that test: my own system prompt named example labels ("Get started"),
  which is a hint about what to look for, and it is gone.
- **`--watch` shows it happening** on your own screen, headless otherwise; either
  way every step's frame lands in the trace store, so `serve` gives a live view
  at `/watch` for anyone following from a browser tab.

## What is verified, and what is not

`verify` asserts 15 checks and they are worth reading as two lists:

- **Exercised against the real thing:** the deterministic spine, the reviewer,
  the report, the labelling loop, the real browser, repository retrieval, drift
  detection, severity configuration, and the folder-and-goal path itself
  (against `fixtures/demo_app`).
- **Implemented and tested, never met the real thing:** the three model layers,
  which run against a local server speaking the Messages API. §1b lists those,
  and it is the most important section in this file — **no comprehension number
  in this repository has ever been produced by a real model.**

Read §1 first. It is no longer the difference between "a working system" and "a
working system pointed at nothing" — that gap is closed — but between "exercised
against the real thing" and "implemented and never met it", and only the first
of those is evidence.

---

## How to use this document

### If you have ten minutes

Run these two. The first exercises the whole pipeline and prints a verdict per
planted defect; the second re-derives every claim below as an assertion.

```bash
python -m clickthrough demo
```

```bash
python -m clickthrough verify
```

Then run §6 item 0 — point `explore` at an application of yours and watch it.
It is the one thing nobody but you can do, and everything else here is machinery
in service of it.

Read §6 item 5 before quoting any number: there are two comprehension metrics,
they are different claims, and which one the product ships is your decision.

Add `--fast` to either command to skip the real-browser check, which is the
slow one. Without it, `demo` and `verify` drive the whole defect suite through
Chromium as well, which takes a couple of minutes and needs the optional extra:

```bash
pip install playwright && playwright install chromium
```

```bash
pip install anthropic && export ANTHROPIC_API_KEY=...
```

Nothing requires either. With them absent the browser check reports `SKIP`, the
model seams keep their stand-ins, and every other claim still holds.

### Check the claims rather than taking them

Nothing here is asserted without a way to falsify it. The quoted numbers
(438 tests, 14/14 checks, 9/9 defects, ECE 0.275 → 0.062) are all reproducible
from a clean checkout with no arguments:

```bash
python -m clickthrough test
```

`verify` and `test` cover overlapping ground on purpose: `verify` is the
readable report a human reads, `test` is the regression gate. If they ever
disagree, `test` is right and `verify` is wrong.

To see the product rather than its tests:

```bash
python -m clickthrough serve
```

That opens the review UI on `127.0.0.1:8765`. Open a scenario, confirm or
dismiss a finding, then `python -m clickthrough labels --tenant pilot-northwind`
to watch a UI verdict become calibration training data — the loop §7 says is the
reason the review UI is not optional.

### Sections, and what to do with each

| § | What it is | What to do with it |
|---|---|---|
| 1a | Seams that were empty and now have real machinery behind them | **Read first**, then check the `verify` checks it names |
| 1b | Seams implemented and tested, but never met the real thing | **The important one.** Read before trusting any model-produced number |
| 2 | Things that work but are thinner than the spec | Accept, or schedule |
| 3 | The missing validation study | This gates the product's actual claim |
| 4 | Decisions I made where the spec was silent or said "undefined" | Overrule anything you disagree with; each is one function or one dict |
| 5 | Small things | Low priority, except the auth note |
| 6 | Nine specific things to check | Do these before trusting a number. Item 0 first |
| 7 | What is genuinely finished and tested | Use this to calibrate how much to trust the rest |

### Conventions here

- **`§4.2` means a section of `2026-09-25-agentic-ux-tester-design.md`** — the
  spec, never this file. The code cites the spec the same way, so a reference
  works in both directions.
- **`path/file.py:function`** is where to change the thing.
- **"To finish it"** describes the shape of the work, not an estimate.
- **Items are not ordered by size.** §1a and §1b are ordered by what unblocks a
  real pilot, which is a different order.

### If you are picking this up fresh

Read `README.md` first for the architecture and the three claims most worth
checking. It maps every module to the spec section it implements. The short
version: every component is implemented and tested, and the three that need a
model are wired to the Claude API and exercised against a wire-protocol stub
rather than a model. So nothing is a placeholder and nothing model-produced is a
measurement — §1b is the list of what that leaves open.

Do not "clean up" the stand-ins before reading why each one is deliberate. The
scripted probe, the simulated page model, and the rules reviewer are all the
*default* path, and all three exist so the deterministic spine is verifiable
with no install and no network. Replacing them by default would trade a
guarantee for a convenience.

### What not to do

- **Do not treat the scripted probe's output as a measurement.** Its world
  knowledge is two hand-written tables in `vlm/scripted.py` — `_SURFACE` (28
  lines of concept-to-wording) and `_IMPLIED` (13 lines of "this goal implies
  that screen"). It is a test fixture, and it is still the *default*, because it
  needs nothing installed. `--policy claude` is the replacement, and the numbers
  will move when you use it — every figure in this repository so far is the
  stand-in's, so treat them as a description of the plumbing rather than as a
  baseline worth preserving.
- **Do not relax the honesty constraints to make a demo look better.** The
  report refuses to emit the word "user", every metric states its denominator,
  and infra failures are excluded from app metrics. Each of those is enforced
  and tested, and each exists because of a specific way the product gets
  discredited (§1.2, §2.2, §8.1).
- **Do not silently widen scope.** §12 lists what is out of v1 for stated
  reasons, not for lack of time.

---

## 1. The seams

The design's architecture is implemented end to end, including every
model-driven component. Every seam now has a real implementation behind it.

**Filled and verified is not the same as filled and proven**, and this section is
split on that line rather than on the older "empty or not" one. §1a is what has
been exercised against the real thing it claims to be. §1b is what has been
implemented and tested but never met the real thing — which, for the model
layers, is all of them.

### 1a. Filled and exercised

| # | Was | Now | How to check it |
|---|---|---|---|
| 1 | **No real browser.** `SimulatedBrowser` was the only substrate. | `runner/playwright_browser.py` implements the same `BrowserSession` protocol over real Chromium, driving `apps/webapp.py` — the declarative apps served as real HTML on loopback. Selected with `run --browser playwright`. | `python -m clickthrough verify` reports a `the defect suite survives a real browser` check. Read its evidence: it runs the whole suite through Chromium and counts the artifacts. |
| 4 | **No pixels.** `screenshot()` returned `None`. | Real PNGs per step, written to the store as `steps/NNNN.png`, carried into the reviewer's fixed inputs (§4.2) and shown in the report player on step select. | `verify` counts them. Or run the suite with `--browser playwright` and open a run's `steps/` directory. |
| 5 | **No video.** `video_offset` was always `None`. | Real `.webm` per run via Playwright's native capture; `Step.video_offset` stamped from the session clock. | Same check. The review UI's player seeks to the offset when you select a step. |
| 6 | **No repository retrieval.** `Scenario.repo_ref` was stored and never read; §4.2's first input was served by the declarative model. | `retrieval.py` maps a traversed screen to the files that implement it, in a scoped read-only checkout, and returns bounded excerpts. Findings cite real `path:line` references, and `verify_citations` refuses one that does not resolve. §15 q4's *mechanical* half is now answered too: include/exclude scope, a monorepo subpath, and partial-repo reporting. | `python -m clickthrough analyze --scenario invite_and_upgrade --repo-config fixtures/retrieval.json` and compare the `code:` lines with and without the flag — `team:t.invite` becomes `web/routes/team.tsx:23`. |
| 8 | **Infra faults were injection-only.** | Both halves of §15 q5 now detect a real fault. A substrate that claims pixels and produces none is classified infrastructure; and `drift.py` catches a *delta whose two batches were measured by different instruments* — a changed model version, a changed probe version, a changed calibration, or a changed substrate — naming the two engines rather than saying "something changed". | `verify` reports `a delta across a changed probe is detected and named`. |
| 10 | **Severity was constants in code.** | `severity.py` takes a configuration. The shipped defaults are byte-identical (asserted), and `CLICKTHROUGH_SEVERITY_CONFIG` points at a JSON file naming only the weights a tenant disagrees with. Every weight that entered a number is written into the finding's `breakdown`, so §8.1's provenance rule reaches severity too. | `verify` reports `severity weights are configuration, not constants`. |
| — | **There was no way to point it at your own app.** Every run was keyed on a fixture app. | `target.py` starts your application from its folder — running your `--start` command, reading the port out of its own output, waiting until it answers, stopping the process tree afterwards. `explore` drives it. | `python -m clickthrough explore --folder fixtures/demo_app --goal "create a workspace"` (needs both extras). |
| — | **Acting needed element references, which your app does not have.** | `BrowserSession.click_point` and `type_keys` are part of the seam; the adapter clicks a real coordinate and reads back what it hit as evidence, without injecting anything. The probe answers in image pixels, and the image's own dimensions are read from its header rather than assumed. | Eleven tests in `tests/test_explore.py`, including the one that asserts the probe is never told anything about the app. |
| — | **You could not watch a run.** | `explore --watch` runs it headed on your screen; headless otherwise, and unchanged either way — a watched run must not become a different measurement. Every step's frame is written as it is taken, so `/watch` in the review server follows a run in progress from any browser tab on the machine. | `python -m clickthrough serve`, then `/watch`. |
| — | **The folder started the app but did not judge it.** The other half of what the folder is for (§4.1). | `reviewer/folder.py` reads your source, retrieves the files the recorded URL paths name — bounded, and never the whole repo — and judges the traversal against it: the necessary route, the divergence point, the unnecessary steps, and an attributability call per finding. A citation it cannot resolve against your folder is discarded and counted rather than published (§4.5). | `python -m clickthrough review --folder <your app> --scenario explore-<goal>`. |
| — | **A deliberate safeguard came back as a bug.** §4.3's intent check needs the person to *declare* intent, and a folder-and-goal run had nowhere to put the declaration — so a confirmation dialog on a destructive action was reported as an unnecessary screen. That is the finding that makes an engineering reader dismiss the whole report. | `explore --sanctioned "/verify: confirming the email is deliberate"`, repeatable. The reasoning travels with the declaration and the reviewer classifies that screen as intentional-but-costly. The reviewer already knew how; it just had no way to be told. The launcher page offers it too — a `/path: reason` per line, validated the same way the flag is — because a feature reachable only from a terminal is one most people never use. | `explore --help`, or read `parse_sanctioned` in `runapp.py`. |
| — | **It would click anything.** An autonomous agent aimed at a real application, with nothing between a bad decision and a purchase or a deletion. `SHIP.md` §1.2 called this the one thing I would not ship without resolving. | `safety.py` refuses a click whose control reads as consequential, judged from the label **actually under the point**, read from the live page *before* the click — not from the model's description of what it thinks it is clicking. `--deny` adds labels, `--allow` permits one the goal needs, `--dry-run` clicks nothing and records what the probe would have done. A refusal is its own kind of event: never an application error, and **never a finding** — the analyzer is told, so the guard cannot manufacture evidence out of its own defence. Seventeen tests, including one that asserts the default guard does not change what the defect suite finds. **It is a deny-list, not a proof**, and says so: it cannot know that a control labelled "Continue" deletes an account. | `explore --dry-run` against a seeded copy is the mode to use before trusting it on anything real. |
| — | **A key had to be exported for every shell.** | BYOK: one key, entered once in the Setup page or with `python -m clickthrough model --set-key`, stored in `~/.clickthrough/credentials.json` — outside this project and never rendered back. **Protected at rest wherever the platform can**, through a store this package reaches with no dependency: DPAPI on Windows, the login keychain (`security`) on macOS, the keyring (`secret-tool`) on Linux — and plain text, named as plain text, where the tool is absent. The module reports which is in force and the settings page prints that sentence, so the claim cannot drift from the file. On macOS and Linux the file holds a reference and the key stays in the keychain. A test reads the file back and asserts the key is not in it. The Setup page shows `sk-ant-…4f2a` and whether the key in use came from the environment or the file, never the key itself, and a test fails if any module under `clickthrough/report/` so much as names the raw field. An `ANTHROPIC_API_KEY` in the environment still wins. **Never met the real thing:** the macOS and Linux paths run against a stub executable here, so the module's half is asserted and the keychain tools' own behaviour is not — see §2.6 of `SHIP.md`. | `python -m clickthrough model` shows what is in effect; the Setup page in `serve`. |
| — | **It was a website.** You had to remember a port and open a browser tab. | `desktop/` is an Electron shell: it starts the Python backend itself, waits for the address it prints, and puts the window on it — with a menu, one window, and the backend's lifetime tied to its own. `npm start --prefix desktop`. **What it is not** is a different interface: the pages are the HTML the server renders, which is what every Electron application is. Rewriting them in a renderer would have thrown away a hundred tested pages to buy nothing visible. | `npm run smoke --prefix desktop` starts it, captures the window, and exits non-zero if anything failed — that is how it was verified here, and it is how to check a change to the shell without a person watching. |
| — | **The interface looked like a document.** | It follows the **BuildNexus design system**. The tokens are vendored into `clickthrough/report/design/tokens.css` and inlined, so the report is still one self-contained file with no external assets, and the components are followed by semantics — Banner with a `warning` variant, Blankslate for empty states, Label for provenance — rendered by hand on those tokens. Text selection is off for the app chrome and deliberately **on** for anything whose purpose is to be taken elsewhere: code references, run ids, screen text, fields. | `serve`, then look at any report; or read the palette in `report/html.py`'s `:root`, where every name points at a token. |
| — | **The product's own flow could not produce the product's own artifact.** `explore` wrote its scenario to the store and `review` could read it, but `report` looked only in the regression registry — so the command line could not render a report for a folder-and-goal run, which is the flow the product exists for. Only the served UI could, and the report it produced never named the model that ran: `agent_model` is the probe's fixed identity, and the version that says `deepseek-flash` never reached the page (§7). | `report` resolves a scenario the way the UI always did, and the cohort line now names the model beside the probe and the substrate. `artifacts/report-explore-create-a-workspace.html` is the first one: a real traversal by a real model, rendered by the product, end to end on the command line — and **opened in a browser**, not merely string-matched: the vendored IBM Plex Sans loads, the tokens resolve, `user-select` is off on the chrome, and the cohort line reads `claude-computer-use (deepseek-flash) on chromium`. | `python -m clickthrough explore --folder <app> --goal "<goal>" --runs <store>`, then `review`, then `report --scenario <id> --runs <store>` |

Four things about the retrieval layer that you should not have to discover
yourself:

- **The checkout is a fixture.** `fixtures/northwind_repo` mirrors the defect
  suite's screens. Retrieving from it proves the mechanism — the guard, the
  scoping, the citation round trip — and proves nothing about a real codebase.
  Its README says so too, so the claim does not depend on this file being read.
- **§15 q4 is still open, and I only answered the part that could not wait.**
  Read-only scope is enforced (`RepoSource._safe_path` refuses absolute paths
  and anything that resolves outside the root) because a retriever that can be
  walked out of is a file-read primitive. SSO, monorepo layout, and partial
  repositories are untouched and are yours to decide.
- **The map is per-tenant configuration, not inference.** Which file implements
  which screen is app-specific knowledge a tenant supplies
  (`fixtures/retrieval.json`); guessing it is how a retrieval layer starts
  citing the wrong file. With no entry, it falls back to locating controls by
  searching for their refs, which is honest for a fixture and will not survive
  a real repository.
- **The two kinds of code reference are deliberately distinguishable.** With a
  checkout a finding cites `web/routes/team.tsx:23`; without one it cites
  `team:t.invite`, which is the fixture model. A report should not let a reader
  take the second for the first, and `verify_citations` will not let a reviewer
  claim the first without a checkout behind it.

Three things about the browser substrate that you should not have to discover
yourself:

- **The browser decides visibility; the fixture decides identity.** Above the
  fold, painted only after a card is acted on, covered by an overlay — all of
  that is now a real layout question answered by a real engine, which is what
  §4.2 says source alone cannot convey. Role, label, and accessible name still
  come from the fixture app, because that is the same ground truth the route
  table is built from and the two have to be describing the same nodes.
- **The pages are generated from the fixture model, so this is not a proof
  about your application.** It is a proof that the runner, the trace, the
  analyzer, and the reviewer survive a real engine, and that the evidence they
  attach is real. Pointing it at a customer app is a smaller job than it looks
  — the adapter drives any served page and takes the base URL — but it needs
  two things the fixture supplies by construction and a real app does not: a
  stable way to identify a control in the DOM (here, `data-ref`), and a
  route-to-file map for retrieval. Both are configuration-shaped work, and both
  are the reason this is a proof of the mechanism rather than of the product.
- **The probe can now be either.** `ScriptedPolicy` still reads a serialization
  of the real DOM and is still the default, because it needs nothing installed.
  `--policy claude` swaps in a probe that reads the screenshot instead, and
  refuses to run at all when the substrate has no pixels — falling back to text
  would hand it a cleaner rendering than a real agent gets and inflate the very
  rate it is meant to measure (§3).

### 1b. Implemented, tested, and never met the real thing

| # | Loose end | Why it matters | What would finish it |
|---|---|---|---|
| 2 | **The probe has never run against a model.** `vlm/anthropic.py` sends the screenshot and the on-screen affordances, and maps an index back to a node ref. It is exercised against a local server speaking the Messages API. | §3's measurement is *what a capable reasoner infers from the screen*. Every comprehension number in this repository was produced by the scripted stand-in, so they are measurements of the plumbing. The first live run moves them, and **that movement is the product** — do not read the current figures as a baseline to preserve. | Set `ANTHROPIC_API_KEY` and run `run --policy claude --browser playwright`. Expect different numbers and expect to tune the prompt before trusting them. |
| 3 | **The reviewer has never run against a model.** `reviewer/llm.py` adds attributability and reasoning to the rules reviewer's findings, may not originate one, and discards a citation it cannot resolve. | §4.4's attributability on genuinely ambiguous cases is where the rules reviewer is weakest — it states a fixed 0.7 because it has no basis for better. Whether a model does better is the open question, and nothing here answers it. | `analyze --reviewer claude --repo-config fixtures/retrieval.json`. |
| 7 | **The judge has never run against a model.** `judge/jev_api.py` asks atomic questions, batches them per step, always offers abstain, and constrains answers to the options by schema *and* by validation. | Every §13 figure — the 86%-at-1.00 saturation, the calibration curve — is about a model that is not wired in. `JevJudge` *simulates* the saturation, which makes the calibration layer necessary in a way I chose rather than observed. | `analyze --judge --engine claude`, then compare the ECE it produces against the stand-in's. |
| 9 | **Cost has been measured once, on a run that measured nothing.** `ModelClient` prices every call, accumulates dollars, and records cache reads and writes, so §4.5's comparison — the reviewer against the browser agent — is computable. A real run on 2026-09-29 priced 2 calls at $0.0632 before failing as infrastructure. | §4.5 makes the reviewer a cost centre comparable to the agent, and a deployment that cannot say what a run costs cannot make that trade. The accounting is now confirmed against a real endpoint rather than a stub — but only for a run that produced no finding, so the reviewer-side number is still fiction. | `clickthrough model` shows the configured price; `explore` prints the spend when it finishes; `analyze --reviewer claude -v` prints it per scenario. |
| 18 | **The folder-and-goal path works, and a hard goal produced a finding.** Clean paths first: `fixtures/demo_app` in 7 steps, `fixtures/spa_app` in 8, and `https://www.buildnexus.diy` in 3 — on a production site whose source the tool was never given, with no control named in any prompt. Then a goal the site may not serve — **"find out how much shipping costs"** — and a completed 40-step traversal that **never found it**: the agent cycled through Support (eight times), BuildKits (five), BuildBox, Community, the footer and a hamburger menu, and exhausted its budget. The site mentions shipping nowhere, so a customer asking that question has nowhere to go. | The product's central question, answered on clean paths and then exercised on one with no answer — which is the case a real engagement presents. **Five runs is not a study.** What the hard-goal run gives is a finding about one site, not a measurement of anything general. | Read any hard-goal trace: it shows exactly where an agent looked for an answer that was not there, which is the shape of output a report is built from. Then run it on an application whose owner does not know the answer either. It needs a **vision-capable** endpoint (`clickthrough model --check` first), and on a real engagement pass the application's own folder so `review --folder` can say whether the path taken was reasonable. |
| 20 | **An endpoint that half-implements the Messages API looked exactly like a broken harness, and then like a bad interface.** Two capabilities are needed and they fail separately: a structured JSON answer, and the image actually reaching the model. Endpoints that ignore `output_config.format` answer in prose; endpoints that accept an image block and drop it answer confidently about nothing. | The first empty run paid a step budget and real money to find. The second was worse in kind: it *completed*, recording `abandoned` — an application outcome — for what was a deployment fault. §9's false positive, arriving through the front door. | **Both closed.** Structured: worked around by stating the format in the prompt as well. Images: `check_endpoint` sends a solid teal image and four choices, so a blind model is wrong three times in four; `explore` runs both checks before starting the application. A text-only gateway is now refused with a reason instead of producing a report. Verified against the endpoint that found it: `structured yes, images NO`, nothing started. **What remains is not code** — a vision-capable endpoint. |
| 19 | **Whether to watch a run is a flag; whether runs should be isolated is not answered.** The browser gets a fresh context per run — no persisted profile, no cookies, no logged-in state carried between runs — which is the isolation that matters for not touching a real account. Running it in a container or a light VM was considered and deliberately not built. | Spec §2.3 chose containerised browsers over VMs, on the grounds that VMs are warranted only for desktop applications, which §12 puts out of v1. If you are pointing this at anything with real data behind it, that decision is worth revisiting, and it is yours rather than mine. | A container or VM per run is a deployment question, not a code one: the substrate already takes a base URL, so a run against a containerised app needs nothing changed here. |

**Why I wrote these at all, having earlier said I would not.** My previous note
here argued that a model layer which has never been run is scaffolding, and that
the honest move was to leave the stand-in and not write one. I changed my mind
about the *test*, not about the principle.

The thing that makes an unrun layer scaffolding is that nobody has asserted
anything about it. So each layer is exercised end to end against a local server
that implements the Messages API: the real SDK builds the real request, sends it
over real HTTP, and parses a real response. Request shape, authentication,
image encoding, the JSON schemas, response parsing, token and dollar accounting,
refusal handling, and every mapping between a model's answer and this system's
types are all covered, and a typo in a field name fails a test. That is a real
assertion about real code.

What it is not is an assertion about a **model**. The responder is a hand-written
function, so a comprehension rate measured against it measures that function —
which is precisely the criticism §3 makes of the scripted probe, and pointing
the same criticism at a stub instead of a script does not answer it. So these
four items stay open, and their status is "written and wired, unproven".

One deliberate deviation worth naming: the request helper does **not** enable
server-side refusal fallbacks by default, though the API guidance is to. In this
system a refusal is itself a measurement — a judgment must never appear in the
report under a model identity that did not produce it (§5, §9) — so the default
records the refusal and stops. `CLICKTHROUGH_FALLBACKS=1` turns them on for a
tenant who would rather have an answer from a substituted model than none.

---

## 2. Correct, but thinner than the design

| # | Loose end | Design ref | Note |
|---|---|---|---|
| 8 | ~~**Infra-fault detection is injection-only.**~~ **Addressed.** Both halves of §15 q5 now detect a real fault. | §2.2, §15 q5 | See §1a. A broken capture pipeline is classified infrastructure rather than becoming a screen with no evidence; and a delta whose two batches were measured by different instruments is caught by `drift.py` and refused a comparison. The capture guard remains coarse by construction (`playwright_browser._reject_reason` checks the PNG signature and a size floor): it catches an empty or truncated write, not a subtly wrong render, and it says so. |
| 9 | **The orchestrator is a sequential in-process loop.** No containers, no parallelism, one retry. | §2.2 | N=8 sequential runs is fine for the harness. "N parallel containers" is a for-loop here. |
| 10 | **Severity is a proposal — but no longer a hard-coded one.** The weights are still hand-set; they are now a file. | §8.2, §15 q2 | §15 q2 says this is the number customers will argue with most and leaves it undefined. I defined it (see §4 below) and then made it overridable without editing Python: `CLICKTHROUGH_SEVERITY_CONFIG` names a JSON file, keys it omits keep their defaults, and every weight that entered a number is written into the finding's `breakdown`. What remains a judgement is *what the defaults should be*, and that is still mine. |
| 11 | **There are now two comprehension metrics, and only one of them is §3's.** The deterministic proxy ("the agent acted and nothing changed on the page") works with nothing installed. The probe-reported abstention rate *is* §3's question and exists only when a model probe ran. | §3 | The report emits both, adjacent, labelled `(proxy)` and `(probe-reported)`, and never averages them — averaging would produce a figure that is neither claim. **Which one the product ships is your decision** (§6 item 5). Until a model runs, the probe-reported one is absent rather than zero, because an unanswerable question is not a rate of nought. |
| 12 | **Capability tiers are implemented but unused.** The `button_clicker` profile exists to demonstrate §9's priors-vs-capability confound; nothing reports tier comparisons. | §9 | This is deliberate: §9 demotes tiers to "secondary at most". The profile is a test fixture, not a feature. |
| 13 | **One taxonomy version.** `release()` exists; no v2 migration is exercised. | §6.3 rule 5 | The version is bound to a hash of the option wording, and judgments carry it, so a reworded option genuinely produces a new version. Untested past that. |
| 14 | **`SanctionedFriction.between_screens` is implemented and unused.** No scenario declares friction between two screens. | §4.3 | Only the `screen_ref` path is exercised. |
| 15 | **`hover_hidden` and `unlabelled_icon` are apps I added.** §11 names three defects; I built eight apps carrying eight defects (nine checks, counting the negative control). | §11 | More coverage is better, but it is my invention, not the design's. |
| 16 | **Multi-tenancy is plumbing only.** `tenant_id` threads through findings, labels, and calibration; there is no auth, SSO, or billing. Retrieval is now scoped per tenant (subpath, include/exclude) but is still authenticated by whoever owns the filesystem, not by us. | §12, §15 q4 | §12 defers auth to post-v1. SSO is the part of §15 q4 I deliberately did not attempt: there is no auth service here, and a fake one would be scaffolding. |

---

## 3. The validation study has a protocol and no results

| # | Loose end | Design ref |
|---|---|---|
| 17 | **§14 slice 6 — correlation against real participants — has not been run, and cannot be run from here.** The **design is written** (`STUDY.md`, answering §15 q6) and the **analysis is implemented** (`clickthrough/study.py`; `python -m clickthrough study --results <file>`). Both were written before any data exists, which is the difference between a pre-registration and a description of one: the statistic, the direction and the falsification test are now fixed in a file with a commit date on it, and cannot be chosen to suit the numbers afterwards. | §1.2, §11, §14 |

This is the gate on the product's actual claim, and it is the reason §1.2 is
still enforced rather than relaxed. The code enforces it structurally: the
report refuses to emit the word "user", every cohort figure is labelled as
describing agents, and the caveat banner names the limit. So the system cannot
currently make an unsupported claim — but that is the *absence* of a claim, not
evidence for one.

Until the study exists, treat every number as: "a comprehension probe did this",
never "a person would".

`STUDY.md` is a protocol rather than a result, and saying which it is matters:
it names the statistic that would carry the claim (Spearman over screens, with
the direction and the minimum effect fixed in advance), the falsification test
that is most likely to fail, the parity rules that stop the agent and the
participant being asked different questions, and the one number a statistician
should review before it runs. What it does not have is twenty-five people.

**There is now a second gate in front of this one, and it is cheaper to open.**
§14 slice 6 correlates agent behaviour against people. Before that is even
meaningful, the agent has to be one: every comprehension figure in this
repository was produced by the scripted stand-in, and the model-backed probe has
never met a model (§1b items 2, 3, 7). Correlation against participants would be
correlating *the stand-in* against people, which measures nothing anyone wants
to know. Set a key and run it first.

---

## 4. Decisions I made that the design left open

These are the places where I chose, and where you may want to overrule me. Each
is isolated so overriding it is a small change.

1. **Severity composition** (§15 q2, undefined by the design). Facts combine by
   probabilistic OR so severity saturates rather than accumulating; judgments
   enter at reduced weight, scaled by their calibrated confidence, and only
   above the floor. **You no longer have to edit code to overrule this** —
   `CLICKTHROUGH_SEVERITY_CONFIG` names a JSON file (`fixtures/severity.json` is
   a worked example), keys it omits keep their defaults, and the finding's
   `breakdown` names every weight that produced its number.
2. **Symptoms rank below causes.** A `FINDING_KIND_MULTIPLIER` demotes
   `comprehension_failure` to 0.55 and keeps root causes at 1.0. Without it a
   confused run's accumulated dead ends outrank the single mislabelled control
   that caused all of them — I hit exactly that inversion and fixed it. If you
   disagree, this is one line in your severity file:
   `{"finding_kind_multiplier": {"comprehension_failure": 1.0}}`.
3. **Fact weights** are hand-set, with weak signals (divergence 0.12, dwell
   0.04) deliberately demoted per §2.5. Same file, same override.
4. **Refusals are not papered over.** A model that declines a request is
   recorded as having declined it, rather than being silently re-asked of
   another model. This deviates from the API guidance, which enables server-side
   fallbacks by default, because a judgment appearing under a model identity
   that did not produce it would break the provenance the whole determinism seam
   rests on (§5, §9). `CLICKTHROUGH_FALLBACKS=1` if you disagree.
5. **The minimal action count** is `transitions + required inputs + required
   toggles + overlay dismissals`. Clearing an overlay that covers the route
   forward is counted as part of the journey, because it is the only path
   through. This is the denominator for efficiency and unnecessary clicks.
6. **`blocked_screens`** is a modelling primitive I introduced: a run that
   starts logged out cannot take the sign-in route, and without saying so,
   routing alone prefers the shorter impossible path. See the comment on
   `App.blocked_screens`.
7. **Overlays are two nodes** — a dialog plus a separate dismiss control — so
   that a probe which knows the "×" convention can clear it and one which does
   not, cannot. That makes the unlabelled-dismiss defect real rather than
   asserted.
8. **Stdlib only, with two optional extras.** Chosen so the thing runs anywhere
   with no install and so the deterministic spine is verifiable without a
   network. `playwright` and `anthropic` are the only dependencies, both are
   optional, neither is required, and the defaults are still the simulated page
   model and the scripted probe — a checkout with no extra behaves exactly as
   before. The model layer is built on the official SDK rather than raw HTTP,
   which is why it is an extra at all: the alternative was hand-rolling an HTTP
   client, and a hand-rolled client is one more thing to get subtly wrong.
9. **`necessary_actions` and `efficiency` are only computed over runs that
   reached the goal.** An abandoned run's action count measures when it gave up,
   not how efficiently it travelled.

---

## 5. Small things

- **~~The CLI prints `§` and `▲`/`▼`~~ — fixed.** Windows consoles default to
  cp1252, which cannot encode either, and it raised `UnicodeEncodeError`
  mid-report. `cli._make_output_encodable` now reconfigures the streams to UTF-8
  with `errors="replace"`. I chose to degrade unencodable characters rather than
  strip them, because the `§` references are how every module points at its
  justification in the spec.
- **Run ids are `{scenario}-{model}-{substrate}-{index}`.** Re-running the same
  scenario with the same model *on the same substrate* overwrites those traces.
  Fine for a harness; a pilot would want a batch discriminator so runs are
  versioned rather than replaced. **The substrate is in the id, and in the
  cohort** (`pipeline.analyze_scenario`), for the same reason the model is: a
  simulated page model and a real engine are different measurements, and
  averaging them into one figure describes neither. Adding a second substrate
  without this would have re-introduced, in a new place, the cohort-blending bug
  that was fixed for models.
- **The report is one self-contained HTML file.** No external assets and no
  network, verified by test. The *playback* evidence — step screenshots, screen
  text, video — is fetched from the review server by ref, so the standalone file
  shows the statistics and findings and the server is needed for the player.
  That was already true of screen text; screenshots follow the same path.
- **`.venv/`** holds the two optional extras so your global Python is
  untouched. The package itself is still stdlib-only, and an extra is installed
  *per interpreter* — so `--browser playwright` and `--policy claude` work under
  `.venv/Scripts/python.exe` and not under the `python` on your PATH. The error
  message names the local interpreter when it finds one, because otherwise the
  failure looks like the dependency is missing. `python -m clickthrough model`
  reports the same thing before you hit it.
  **This is a few hundred megabytes inside a OneDrive folder, so OneDrive will
  try to sync it.** Delete the directory if you would rather not pay that; the
  browser check then reports `SKIP`, the model seams keep their stand-ins, and
  everything else is unaffected. One line brings it back: `python -m venv .venv
  && .venv/Scripts/python -m pip install playwright anthropic && .venv/Scripts/python
  -m playwright install chromium`.
- **`ANTHROPIC_BASE_URL` is set to a non-Anthropic endpoint on this machine**
  (`api.deepseek.com/anthropic`). `clickthrough model` prints the base URL it
  would use, because a base URL pointing somewhere unexpected is exactly the
  kind of thing that silently changes what a run measured. Set it explicitly
  when you run the model layers for real.
- **`.claude/launch.json`** was added so the review UI can be started from the
  desktop app's preview. Delete it if you do not want it.
- **`serve` has no authentication and binds to 127.0.0.1.** It is a local review
  tool. The module says so; do not bind it to a public interface. The same goes
  for the fixture HTTP server the browser substrate starts: loopback only, and
  it exists for the duration of a run batch.
- **`ScriptedPolicy`'s world knowledge is a test fixture.** `_SURFACE` is 28
  lines and `_IMPLIED` is 13. Treating its output as evidence about model
  comprehension would be a category error, which is why §1.2 exists.

---

## 6. What I would want you to check

0. **Point `explore` at an application of yours and watch it.** This is the one
   thing here that nobody but you can do, and the only way any of it becomes a
   measurement rather than machinery. Start with a goal whose path you already
   know exists, and watch:

   ```bash
   python -m clickthrough explore --folder <your app> --goal "<a real goal>" \
       --start "<your start command>" --watch
   ```

   What I would want to know: does it find controls you consider obvious? Does it
   wander somewhere no person would? Does it declare `done` when it has not
   finished — the failure that matters most, because a false success is a missed
   defect rather than a false alarm. Then point it at a *clean* flow and see
   whether it still reports trouble, which is how the false-positive mode of §9
   shows itself.

1. **Open `artifacts/report-invite_and_upgrade.html`.** Is the statistics strip
   honest — do the denominators and provenance tags tell you where each number
   came from? Can you tell at a glance which markers are observed and which are
   inferred?
2. **Look at the severity ranking on `invite_and_upgrade`:** mislabelled control
   0.63, buried route forward 0.58, comprehension failure 0.48. Does that
   ordering match your intuition? This is §15 q2 and it is the number customers
   will argue with.
3. **Run `python -m clickthrough demo`** and read the check descriptions. Each
   states what it asserts and what it found. Tell me which ones are not
   actually testing what they claim.
4. **Sanity-check the `necessary_actions` denominator** on `invite_upgrade`
   (15). If it is wrong, every efficiency and unnecessary-click figure is
   wrong in the same direction.
5. **Decide which headline metric you are shipping.** There are now two, and
   they are different claims. The **comprehension-failure rate** is the
   deterministic proxy — "the agent acted and nothing changed on the page" — and
   it works today with nothing installed. The **model-abstention rate** is §3's
   actual question — "the probe reported that no control on this screen could
   plausibly advance the goal" — and it exists only when a model probe ran. The
   report emits both when both exist and never averages them. Which one the
   product *claims* is your call, and it changes what §1b item 2 is worth.
6. **Run the suite through the real browser and watch one run's video**
   (`python -m clickthrough run --scenario turn_off_email --browser playwright`,
   then `serve`). The whole point of §8.3's warning is that a stakeholder reads
   agent difficulty as human difficulty, and the video is where that misreading
   happens. Does the copy on that surface hold up when there is a real recording
   under it rather than a fallback?
7. **Point the model layer at a real key and tell me what moves.** This is the
   one thing in the file nobody but you can do, and it is the only way any
   comprehension number here becomes a measurement. I would want to know: does
   the probe find the buried and hover-hidden controls the fixture plants, or
   does it walk past them the way a person might? A model that fails on the
   *clean* baseline is finding defects that are not there, which is the failure
   mode §9's false-positive note describes and the one to watch for first.
8. **Tell me whether the browser substrate is pointing at the right thing.**
   It renders the fixture apps as real HTML, which proves the runner and the
   evidence survive a real engine but proves nothing about a customer's
   application. If the next milestone is a real app rather than a real model,
   that changes what §1a item 1 is worth doing first.

---

## 7. What is genuinely finished

For the avoidance of doubt, these are real, tested, and not stubs:

- The determinism seam, enforced as a type system (§5).
- The deterministic analyzer and episode segmentation, with the §11 stability
  property under reordered equal-timestamp events (§2.5, §3.1).
- The rules-based code-aware reviewer: buried route forward, unnamed control,
  mislabelled control, unreachable goal, unnecessary clicks and screens, with
  the §4.3 intent check and citation verification (§4).
- The judge layer's mandatory rules, enforced at construction so a forbidden
  question cannot be built (§6.3).
- Per-tenant calibration with slope and intercept; ECE 0.275 → 0.062 on held-out
  data, and already-calibrated input left untouched (§7).
- The labelling loop, closed end to end: a verdict in the UI becomes training
  data (§7, §8).
- The report: statistics strip, ranked findings, annotated playback, recurrence
  swimlane, all with observed/inferred visually distinct (§8).
- Infra-versus-app classification, with injected faults asserted not to reach
  application metrics and asserted to be persisted rather than vanishing (§2.2).
- The browser seam, with two substrates behind it: the simulated page model and
  real Chromium. The real one serves the fixture apps as HTML, drives them
  through `perceive → decide → act`, and produces real PNGs, a real `.webm`, and
  real console and network events. A §11 check runs the whole defect suite
  through it and finds all nine defects again, and twelve unit tests assert that
  the engine agrees with the model about what is above the fold, what is behind
  an overlay, and what is painted only after a card is acted on.
- Repository retrieval, scoped to the screens a run faced and bounded in both
  files and bytes. Findings cite real `path:line` references that resolve back
  to the control, and an unresolvable citation — or one claiming source with no
  checkout behind it — is a hard failure rather than a footnote (§4.5).
  Twenty tests cover the mechanism, the scoping, and the escape guards.
- Screenshot-pipeline health, so a capture that fails or produces something
  that is not a usable image is classified as infrastructure rather than
  silently becoming a screen with no evidence (§2.2, §15 q5). Three tests cover
  the total failure, the partial failure, and the guarantee that a broken
  pipeline reaches no application metric.
- Drift detection, so a deploy-regression delta whose two batches were measured
  by different instruments is caught and *refused a comparison* rather than
  shown and qualified. It names the two engines, covers model version, probe
  version, calibration profile and substrate, and treats an unrecorded field as
  unknown rather than as a change (§8.1, §15 q5). Eighteen tests.
- The retrieval access model: include/exclude scope enforced on read, a monorepo
  subpath that paths cannot climb out of, and incomplete retrieval reported
  rather than surfacing as a screen with no source (§4.2, §15 q4). Thirty tests.
- The three model seams, each conforming to the same protocol its stand-in
  satisfies, and each exercised end to end against a server implementing the
  Messages API: request shape, image encoding, JSON schemas, response parsing,
  token and dollar accounting, refusal handling, and every mapping back into
  this system's types (thirty-nine tests). The model *reviewer* structurally
  cannot originate a finding, and an unresolvable citation it produces is
  discarded and counted. What none of this establishes is how a model judges —
  see §1b.
- Severity as configuration, with the shipped defaults asserted equal to the
  constants they replaced, an override asserted to reach the arithmetic and to
  appear in the breakdown, and a malformed config refused rather than ignored
  (§8.2, §15 q2).
- The folder-and-goal path: `target.py` starts an application from its folder,
  reads the port out of the application's own output, waits until it answers and
  stops the process tree afterwards; the browser seam gained a coordinate click
  and a keyboard type; the probe answers in image pixels read from the
  screenshot's own header. Eleven tests in `tests/test_explore.py`, of which the
  load-bearing one asserts the agent is never told anything about the
  application — no markup, no control labels, no affordance list. Exercised
  against `fixtures/demo_app` (a small real app served over HTTP) with the model
  stubbed; see §1b item 18 for what that leaves open.
- The live view: `/watch` in the review server follows a run in progress, keyed
  on the runner's own commit order (step artifacts are written every step,
  `run.json` only at the end), so anyone on the machine can follow a run from a
  browser tab while it happens. It shows the probe's account of each step when
  there is one, and says plainly when the action is not yet written rather than
  inferring one.
- The contamination wall, checked on every step of every run, with a frozen
  observation field set, hidden controls asserted absent from the probe's view,
  and a rigged observation asserted to be rejected (§2.3). The wall now covers
  the screenshot as well: a PNG can carry text in its metadata, so the bytes are
  scanned for the same leaks the typed fields are, and a rigged capture is
  rejected.

---

## 8. The interface, as it stands

Added after the sections above, because the engine was finished before the
screens were and the document said so in the wrong order. This is the state of
the part a person actually touches.

**Eleven screens, in two sets.** `SCREENS.md` is the reasoning; this is what
exists. The projects list, one application, the launcher, and then a *run* as
five screens behind a tab strip — Overview, Findings, Playback, Swimlane,
Routes — because they were six sections of one document about seventeen thousand
pixels long, and a section a reader scrolls past is not a place they went. The
settings are five screens behind a second strip for the same reason: one page of
five sections asked a person to scroll past everything the tool can be told in
order to change the one thing they came for. Calibration is a tab in that strip
and a route of its own.

**Every screen that computes something says where it came from.** The analytics
are ranked worst screen first with every rate beside the count it was taken
over, and a screen with fewer than three steps is reported and marked unranked
rather than given a position — a rate over one step is not a rate, and ranking
it teaches a reader to ignore the ranking. The calibration screen withholds the
error below the floor for the same reason, which is how it was caught printing
"18%" over a single label.

**What is stored, and what is derived.** A project is derived from the runs and
cannot be created, renamed or deleted. A bundle is the one thing stored: a name
for runs somebody ticked, scoped to one application, with a stable id so
re-submitting a name edits rather than duplicates, and with a run that has left
the store listed as gone rather than silently dropped.

**The first-run flow.** Offered once, and only to somebody who has nothing to
look at, because a person with forty runs should not have their work hidden
behind a welcome screen. Reachable again from Settings → Commands, since
otherwise the only way back is deleting a file in the home directory.

**The bugs the interface work found, all fixed.** Two class names were doing
double duty and the bare selectors crossed them: `.np` is the 2px lane marker
*and* the legend's key for it, so the lane rule's `position:absolute` floated the
legend out of the legend and left a stray black bar near the top of the page;
`.structural` is a finding tag and a modifier on `.swim-ep` and `.swatch`, so the
tag's dashed border dressed episode bars and widened the legend's key. The
breadcrumb still said "All runs" where the nav said "Projects", and a
page-emitted crumb sat outside the reading column. The base button had no hover
or active state, so it read as a chip. The flat run list was served, described as
reachable from the projects page, and linked from nowhere.

**What this is not.** None of it is a claim about people. Every figure on every
screen describes an agent, and the banner saying so travels with every screen
rather than sitting on one of them.

**What is unverified here.** The in-app browser preview is not enabled on this
install, so the welcome flow, the video overlay and the layout of the new
screens were checked structurally — over HTTP, and by reading the DOM and the
computed styles — rather than by looking at them. The recording is served as
`video/webm` with the right content type and every step's offset is in the page;
nobody has watched it play.
