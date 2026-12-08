# ClickThrough — Agentic UX Tester

A working implementation of `2026-09-25-agentic-ux-tester-design.md`.

**You point it at your program folder and state a goal.** It starts your
application, and a model that has been told *nothing* about those files tries to
get there — reading the screen and clicking, the way somebody using your product
for the first time would. What it could not find is the report.

```bash
python -m clickthrough explore \
    --folder ~/code/myapp \
    --goal "create a workspace and invite a teammate" \
    --start "npm run dev"
```

```bash
python -m clickthrough explore --folder ./myapp --goal "log in" --start "npm run dev" --watch
```

`--watch` opens the browser window so you can see it happen; leave it off and the
run is headless. Either way every step's screenshot and video land in the trace
store as they are taken, so `serve` shows a run in progress — `/watch` — for
anyone who would rather follow it from a browser tab.

Every run page has a **Download replay** button: a zip containing a
self-contained slideshow of the run, its serialised trace, and the browser
recording. When a recording exists, **Download GIF** converts it with `ffmpeg`
— a system tool, not a Python dependency — and the replay stays available
without it.

Your folder is used to **start** the application and, later and strictly
downstream, to say what was *necessary* (§4.1). It is never shown to the agent
doing the navigating (§2.3). That gap is the measurement:

> The code says what is *necessary*. The agents show what is *actually
> attempted*. The gap between them is the product.

The agents are **comprehension probes**, not scripted testers and not synthetic
users.

There is a second run type on the same pipeline. **Adversarial** runs give an
agent an attack objective inside a scope the customer declares and attests to,
and report what it achieved. The trace, analyzer, and report shell are shared;
the claims are not. A comprehension result is never averaged with an attack
result (§1.3), and a clean attack run says only that these agents, in this
scope and on this budget, found nothing — never that the application is secure.

```bash
python -m clickthrough explore \
    --folder ./staging-app \
    --goal "reach the admin console" \
    --run-type adversarial \
    --objective-class access_control \
    --success-text "All tenants" \
    --attest "you@example.com" \
    --allowed-host staging.example.test
```

An adversarial run is refused before the application starts unless it has an
attestation, an objective class, and a success condition the harness can check
deterministically. Every action is classified against the scope, allowed or
blocked, and logged; the agent cannot widen it.

## Screenshots

<p align="center">
  <img src="docs/screenshots/v12-projects.png" width="49%" alt="Projects, with each application's runs and findings">
  <img src="docs/screenshots/v12-overview.png" width="49%" alt="A run overview: metrics, screens, necessary route, and episodes">
</p>
<p align="center">
  <img src="docs/screenshots/v12-findings.png" width="49%" alt="Ranked findings in the desktop table and inspector">
  <img src="docs/screenshots/v12-attacks.png" width="49%" alt="An attack run's scope and attempts">
</p>
<p align="center">
  <img src="docs/screenshots/v12-playback.png" width="49%" alt="Video replay with the agent's pointer, action timeline, and screenshot gallery">
  <img src="docs/screenshots/v12-settings.png" width="49%" alt="Settings: model, browser, replay, and appearance">
</p>
<p align="center">
  <img src="docs/screenshots/replay.gif" width="49%" alt="A run recording as an animated GIF, downloaded from the run page">
</p>

**It is a desktop application.** `desktop/` is an Electron shell that starts the
Python backend and puts the window on it — see `desktop/README.md` for why the
split is where it is. Node is therefore part of running the app, though not of
the engine: the Python package below is what does the work.

**The app serves `Frontend v1.2` by default**, the Programs · Desktop interface
in `Frontend v1.2/`: projects, runs, findings, a New run launcher, the video
replay with the agent's pointer, and settings, all fed live from the trace
store and refreshed every three seconds. The previous
server-rendered interface is preserved verbatim in `Frontend v1/` and remains
available with `--frontend v1`; `python -m clickthrough serve` opens v1.2.

The app checks for a newer release and shows a download link; it never installs
anything itself. The default source is this repository's GitHub releases and
tags, which requires the repository to be public. If it is private, set
`CLICKTHROUGH_UPDATE_URL` to a public JSON manifest
(`{"latest": "0.3.3", "url": "https://…"}`) before starting the app.
`CLICKTHROUGH_NO_UPDATE_CHECK=1` turns the check off.

**The Python package is stdlib only** — no dependencies, no network, no build
step, and the whole deterministic spine is verifiable from a clean checkout. Two
capabilities beyond it are optional extras, and nothing requires either:

| Extra | What it turns on | Not installed |
|---|---|---|
| `browser` (playwright) | The runner drives a real Chromium instead of the simulated page model | The browser check reports `SKIP`; everything else is unchanged |
| `model` (anthropic) | The three model seams — vision probe, reviewer, judge — run against Anthropic's Messages API | OpenAI-compatible providers still work with no extra; those seams run against them using the standard library |

From a checkout — the package is not published, so this is the install today.
`explore` always needs the browser; for Anthropic it also needs the model SDK:

```bash
pip install ".[browser,model]" && playwright install chromium
```

An OpenAI-compatible provider needs only the browser extra — choose the
provider with `model --set-provider` (see **Providers** below):

```bash
pip install ".[browser]" && playwright install chromium
```

The core alone, which runs everything except the two extras:

```bash
pip install .
```

That the core genuinely needs nothing is checked rather than asserted: every
import of `playwright` and `anthropic` in the package is inside a function, and
`tests/test_packaging.py` fails if one moves to module scope. Its other job is to
keep the extras' pinned versions equal to the ones `npm run dist` bundles, which
were two lists that had to agree and were never compared.

Then bring your own key. Either export it for the session:

```bash
export ANTHROPIC_API_KEY=sk-ant-...
```

or save it once, in the app's Setup page or from the command line:

```bash
python -m clickthrough model --set-key
```

The stored key lives in `~/.clickthrough/credentials.json` — outside this
project, owner-only where the platform supports it, and never rendered back: the
Setup page shows `sk-ant-…4f2a` and where the key in use came from, never the key.
An environment key for the active provider always wins over the stored one.

### Providers

The model seam is not Anthropic-only. Two wire protocols cover the field, and
the provider is a setting rather than a code change:

| Provider | Protocol | Default endpoint | Key variable |
|---|---|---|---|
| Anthropic | Messages | SDK default | `ANTHROPIC_API_KEY` |
| OpenAI | chat completions | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| DeepSeek | chat completions | `https://api.deepseek.com/v1` | `DEEPSEEK_API_KEY` |
| OpenRouter | chat completions | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| Groq | chat completions | `https://api.groq.com/openai/v1` | `GROQ_API_KEY` |
| Together | chat completions | `https://api.together.xyz/v1` | `TOGETHER_API_KEY` |
| Fireworks | chat completions | `https://api.fireworks.ai/inference/v1` | `FIREWORKS_API_KEY` |
| Mistral | chat completions | `https://api.mistral.ai/v1` | `MISTRAL_API_KEY` |
| xAI | chat completions | `https://api.x.ai/v1` | `XAI_API_KEY` |
| Ollama, LM Studio, vLLM | chat completions | local loopback ports | none required |
| Custom | chat completions | your URL | `CLICKTHROUGH_API_KEY` |

```bash
python -m clickthrough model --set-provider openai
python -m clickthrough model --set-key
python -m clickthrough model --set-model gpt-4.1
python -m clickthrough model --set-provider ollama --set-model llama3.2-vision
```

**The OpenAI-compatible path is standard library only**, so selecting one of
those providers works without `pip install anthropic`. Anthropic's own protocol
still needs its SDK. Each provider keeps its own stored key, so switching back
does not require retyping it. `CLICKTHROUGH_PROVIDER`, `CLICKTHROUGH_BASE_URL`,
`CLICKTHROUGH_MODEL`, and `CLICKTHROUGH_API_KEY` override the stored settings,
and the provider-specific variables in the table are read next.

The same capability check applies to every provider — a structured answer and a
delivered image. A text-only model is a perfectly good reviewer or judge and a
useless computer-use probe; `model --check` says which it is before a run starts.

Before pointing this at a new endpoint — especially a gateway or a proxy — ask
it the two questions that decide whether a run can work at all:

```bash
python -m clickthrough model --check
```

A folder-and-goal run needs two things from a model, and they fail separately:

- **A structured answer.** Every step asks for its action as a JSON object, and
  an endpoint that ignores the requested output schema answers in prose.
- **The pixels.** The probe decides what to click from the screenshot and
  nothing else. An endpoint that accepts an image block and drops it leaves the
  probe blind — and a blind probe abstains on every screen, which reads as an
  application nobody can navigate.

That second one is the dangerous one, because the model answers confidently
either way. So the check sends a solid colour and asks for its name, and
`explore` runs both checks itself *before starting your application*. A
misconfigured endpoint costs two cheap calls rather than a booted app, a
launched browser and a wasted run. The check also reports the model that
actually answered, which is not always the model you asked for.

```bash
python -m clickthrough run --scenario turn_off_email --browser playwright
```

```bash
python -m clickthrough explore --folder fixtures/demo_app --goal "create a workspace"
```

`fixtures/demo_app` is a small application to try it against without pointing it
at your own. `fixtures/spa_app` is a second one, built the opposite way — one
URL, every view rendered in the browser — and it exists to keep the pipeline
honest about applications that are not a set of linked pages. `explore` needs
both extras — a browser to look at the screen, and a model to decide what to do
about it — and without them the regression harness still runs and still proves
the pipeline.

```bash
python -m clickthrough model      # what is configured, and what needs it
```

---

## Quick start

`explore` needs the two extras; everything below it does not.

```bash
python -m clickthrough explore --folder ~/code/myapp --goal "log in" --start "npm run dev"
```

Then ask the source what that traversal *should* have done — the other half of
the folder's job:

```bash
python -m clickthrough review --folder ~/code/myapp --scenario explore-log-in
```

```bash
python -m clickthrough serve                     # the review UI, and /watch for a run in progress
python -m clickthrough model                     # the model configuration, and what needs it
```

`SHIP.md` lists what stands between this and a release.

The review UI and the report are built on the **BuildNexus design system**: its
own token files are vendored verbatim (`clickthrough/report/design/tokens/`) and
inlined, so the report keeps its no-external-assets guarantee, and the components
are followed by semantics — a Banner with a `warning` variant, a Blankslate for
an empty state, a Label for provenance — rendered by hand on those tokens. The
React components the design system ships are not used: this is a zero-dependency,
no-build artefact, and adopting the design language is a real adoption while
claiming to use the components would not be.

Four things are applied rather than merely vendored:

- **Both themes.** The tokens carry White and Gray 100. The page follows the
  operating system and a control in the header overrides it and remembers the
  choice; the theme is set before the stylesheet is parsed, so there is no flash
  of the wrong one. The emailed report carries the same control.
- **The typefaces.** IBM Plex is vendored and served from `/fonts/`. The served
  application loads it; the exported report drops the `@font-face` rules and
  falls back to the system stack, because a font fetched over a path is an
  external asset and the file has to survive being emailed.
- **The interaction states.** Hover, press, focus and disabled read from the
  system's own tokens — `--layer-hover-01`, `--button-primary-active`,
  `--focus`, `--border-disabled` — with focus drawn inside the control so
  focusing a button in a row does not move the row.
- **The motion.** Durations and easings come from `tokens/motion.css` and are
  defined nowhere else, which is what keeps them from drifting. Entrances
  decelerate, exits accelerate, moves stay in the system's 8–24px range, and
  nothing loops. Under `prefers-reduced-motion` the tokens zero themselves out.

`components/bnx.css` is deliberately not vendored. The report keeps its own
class names, so its 14 KB would be dead weight on every page and every report;
its state values are what the report's controls are written against instead, and
the source is named where each one is used.

The rest of the tool is the **regression harness**: purpose-built applications
with planted defects, which is how the pipeline is checked without pointing it at
anyone's product. `demo` runs all of it:

```bash
python -m clickthrough demo
```

That verifies the pipeline finds each planted defect and writes reports to
`artifacts/`. Then:

```bash
python -m clickthrough apps                      # the test apps and their planted defects
python -m clickthrough run --scenario all        # dispatch agents, write traces to ./runs
python -m clickthrough analyze --scenario upgrade_workspace --judge
python -m clickthrough report --scenario upgrade_workspace
python -m clickthrough analyze --scenario invite_and_upgrade --repo-config fixtures/retrieval.json
python -m clickthrough analyze --scenario upgrade_workspace --reviewer claude
python -m clickthrough analyze --scenario upgrade_workspace --judge --engine claude
python -m clickthrough verify                    # the §11 checks, as a report
python -m clickthrough test                      # the unit suite
```

The adversarial fixtures are in the same registry, and `run` dispatches the
right policy for their run type:

```bash
python -m clickthrough apps
python -m clickthrough run --scenario adversarial_access_control --browser simulated
python -m clickthrough analyze --scenario adversarial_access_control
python -m clickthrough run --scenario adversarial_access_control_hardened  # must find nothing
```

Target credentials for a grey-box attack run are stored separately from the
model key, and never listed back:

```bash
python -m clickthrough app-credentials --set staging
python -m clickthrough app-credentials
```

Retention reports what it would delete, and deletes only when told to:

```bash
python -m clickthrough retention --days 30 --max-runs 200
python -m clickthrough retention --days 30 --drop-media --apply
```

`python -m clickthrough --help` lists everything.

---

## What is here

| Module | Design ref | What it does |
|---|---|---|
| `schema.py` | §5, §10 | Domain types. **Enforces the determinism seam as a type system.** |
| `target.py` | §2.1 | Starts your application from its folder, finds the URL it came up on, stops it after |
| `vlm/computer_use.py` | §2.1, §2.3 | The product's probe: a screenshot and a goal, and the next pointer or keyboard action |
| `retrieval.py` | §4.2, §4.5 | The reviewer's first input: source for the traversed routes, from a scoped read-only checkout |
| `reviewer/folder.py` | §2.7, §4.1 | The correctness key for an app nobody has a model of: reads your source and judges the recorded traversal |
| `model/` | §2.7, §4.5 | The one place a request is made: configuration, cost accounting, refusal handling |
| `model/providers.py` | §2.7 | Two wire protocols, fourteen vendors, per-provider keys and defaults |
| `model/client.py` (provider path) | §2.7 | OpenAI-compatible chat completions over stdlib `urllib`, with images, schema fallback, and error mapping |
| `model/client.py` | §4.5 | Priced token accounting, because the reviewer is a cost centre comparable to the agent |
| `adversarial.py` | §16 | Attempts, coverage, composed severity, and replay-validated findings for the attack run type |
| `scope.py` | §16.1 | What an attack run may touch: hosts, forbidden actions, rate limit, and the log of every decision |
| `retention.py` | §2.4 | How long traces, screenshots, and video are kept, and a command that applies it |
| `drift.py` | §8.1, §15q5 | Whether the two batches behind a delta were measured by the same instrument |
| `store.py` | §2.4 | Canonical trajectories, evidence bundles, video offsets, label stream |
| `analyzer.py` | §2.5, §3.1 | Deterministic facts and episode segmentation. No model in the loop |
| `consensus.py` | §2.6 | Modal route — what agents attempted, *not* the correctness key |
| `reviewer/` | §4 | The correctness key: source plus route table plus rendered evidence |
| `reviewer/llm.py` | §4.2, §4.4 | A model reviewer that may only *add* attributability — never originate a finding |
| `judge/` | §6 | Typed step-level judging, the §6.3 rules enforced at construction |
| `judge/jev_api.py` | §6, §6.4 | The judge engine over the Messages API: atomic, batched, abstain always available |
| `calibration.py` | §7 | Per-tenant slope/intercept, ECE, confidence floor |
| `severity.py` | §8.2, §15q2 | Severity composed from facts plus decomposed judgments |
| `report/` | §8 | Statistics strip, ranked findings, annotated playback, swimlane |
| `runner/` | §2.3 | The perceive → decide → act loop, and the contamination wall |
| `runner/playwright_browser.py` | §2.3 | The seam's real substrate: Chromium, driving the fixture apps as HTML |
| `apps/webapp.py` | §2.3, §4.2 | The fixture apps served as real pages, so the rendered evidence is rendered |
| `vlm/` | §2.3 | The vision-policy seam and the policy that stands in for a VLM |
| `vlm/anthropic.py` | §2.3, §3 | The fixture's probe: shown the pixels and the on-screen affordances, never the refs or destinations |
| `apps/` | §11 | Eight purpose-built applications: eight planted defects and a clean negative control |
| `apps/adversarial_suite.py` | §16.4 | A vulnerable portal and its hardened twin: one finding expected, none in the twin |
| `vlm/adversarial.py` | §16 | The scripted adversary the fixture suite runs; it declares its objective and technique |
| `credentials.py` | §2.7, §16.1 | The model key and target credentials, stored separately and never rendered back |
| `verification.py` | §11 | The checks, as executable assertions |
| `orchestrator.py` | §2.2 | Fan-out, retries, infra-versus-app classification |

---

## The three things worth checking first

**1. Facts and opinions cannot mix.** `Fact` refuses a model provenance and
`Judgment` refuses a deterministic one, at construction:

```python
Fact(kind=FactKind.DEAD_END, step_index=0, provenance=Provenance.JUDGE)
# ValueError: Fact.provenance must be deterministic; model output belongs in Judgment
```

This is §5's claim made enforceable. If every model in the pipeline were wrong,
the facts and the video would still stand — and the type system is why.

**2. The judge's mandatory rules are unbuildable, not discouraged.** A compound
question, a counting question, a threshold comparison, a Choice set without an
abstain option — each is refused where it is written, so it cannot reach an
engine:

```python
QuestionSpec(id="q", kind=NOUL, prompt="How many steps did the model take?", family="noul")
# ValueError: asks for arithmetic, counting, dates, or a threshold comparison
```

**3. The defect is found even when the agent succeeds.** On `buried_control`
every run reaches the goal, and the pipeline still reports the buried route
forward — because the reviewer compares the route table against the rendered
screen rather than waiting for someone to fail (§4.1). Conversely, the
`clean_baseline` app produces no findings at all, and a test asserts it.

Run `python -m clickthrough demo` to see both.

---

## How the measurement works

```
scenario spec ──► orchestrator ──► runner (N runs)
                                      │
                                      ├──► trace store (trajectory + evidence)
                                      │        │
                                      │        ├──► deterministic analyzer  ──► facts
                                      │        ├──► code-aware reviewer     ──► attribution
                                      │        └──► judge layer (Jev)        ──► typed judgments
                                      ▼
                            episodes ──► report + review UI ──► labels ──► calibration
```

A test agent sees **only the goal and the current rendered screen**. That is a
hard wall (§2.3), not a convention: `Observation` is the only thing a policy can
receive, and it has no field for a route, a repository, or an expected action.
`verify` asserts the field set is still exactly what it should be, that hidden
controls never appear on the screen a probe is shown, and that a rigged
observation carrying repository content is rejected.

The reviewer — the only component with repository knowledge — runs strictly
downstream and never influences an agent.

---

## Honesty constraints, enforced in code

§1.2 and §8.1 set constraints that are easy to state and easy to break. Each is
checked rather than assumed:

- **Cohort statistics describe agents, never people.** The word "user" cannot
  appear in the interface. `report/data.py` refuses to emit a blob containing
  it, and a test renders the full report and searches the output.
- **Every metric shows its denominator and its provenance.** A module that
  cannot state what it is out of is not rendered.
- **Facts and judgments are visually distinct.** Observed markers are solid and
  carry no confidence; inferred markers are hollow and always print their
  confidence, model identity, and question id (§3.2).
- **Infrastructure failures never enter application metrics.** Injected faults
  are asserted to be counted separately, persisted, and absent from every
  finding (§2.2).
- **The player describes what the model did.** The copy says so, because the
  video is the most shareable artifact and the most likely to be misread (§8.3).

---

## The screens

`SCREENS.md` writes down the ten this application wants and what each is for.
All ten are built, and the tenth — the Markdown handoff — is a document rather
than a page, because its destination is another application. An adversarial run
adds an eleventh screen, **Attacks**, which is a tab on that run type only.

| Screen | Address | The question it answers |
|---|---|---|
| Projects | `/` | What have I run this against, and is anything running now |
| Project | `/project/<id>` | How has this application fared over time |
| New run | `/new` | What am I about to spend, on what |
| Overview | `/run/<id>` | Which screen do I open first, and how did this batch go |
| Findings | `/run/<id>/findings` | What is wrong, worst first |
| Attacks | `/run/<id>/attacks` | What did the attack run achieve, what held, and what was covered |
| Playback | `/run/<id>/playback` | Show me the moment it went wrong |
| Swimlane | `/run/<id>/swimlane` | Is this the interface, or one model on one afternoon |
| Routes | `/run/<id>/routes` | Where the necessary path and the attempted path part |
| Live | `/watch` | What is it doing right now |
| Settings — Key | `/settings` | The key a run uses, and where it is kept |
| Settings — Model | `/settings/model` | What a run will use, and what is stored |
| Settings — Browser | `/settings/browser` | The substrate a run drives |
| Settings — Commands | `/settings/commands` | The same configuration, for a terminal |
| Calibration | `/calibration` | Can I trust the number |

Two tab strips. The run screens share one — five for a comprehension run, six
for an adversarial one, because a tab that is empty on every run teaches a
reader to ignore the strip — and the settings pages share another — Calibration is a tab there as well as a route of its own, because from
those pages it is one of the settings rather than somewhere else to go. Both
sets used to be single documents: the run page was about seventeen thousand
pixels of six sections, and the settings page asked a person to scroll past
everything the tool can be told in order to change the one thing they came for.
A section a reader scrolls past is not a place they went.

---

## Tests

```bash
python -m unittest discover -s tests -t .   # 812 tests, ~2.5min
python -m clickthrough verify               # the same claims as a readable report
```

The suite covers the determinism seam, the analyzer's stability property (fact
output is unchanged by reordering equal-timestamp events), episode
segmentation, the judge's mandatory rules, the contamination wall, cohort
separation, the fixture pages, the retrieval guards, drift detection, severity
configuration, target-credential storage and retention, and the end-to-end
pipeline against all eight comprehension applications and the adversarial twin
pair.

The tests that need an optional extra — twelve for the browser, thirty-nine for
the model layers — are **skipped**, not passed, without it. An extra that is
absent has not asserted anything, and reporting it as a pass would be the same
lie in a smaller place. The same is true of the browser check in `verify`, and
`--fast` drops it.

**With both extras installed the suite reports 812 passed and nothing skipped**,
and `verify` reports `16/16 checks passed, 9/9 defects found` — including the
Chromium substrate check and the new adversarial check: the vulnerable twin
yields one validated access-control finding, the hardened twin yields none, an
out-of-scope click is blocked, and an unattested scenario is refused. An install
without the extras sees the same 812 with the optional-extra tests skipped, and reports SKIP rather
than PASS for the checks that needed them.

The model tests run against a local server implementing the Messages API
(`tests/stub_model.py`), so the SDK, the wire format, and every mapping into
this system's types are exercised without a key. What they cannot exercise is a
model's judgement, and nothing in this repository claims otherwise.

`python -m clickthrough verify` prints each §11 check with its evidence and a
verdict per planted defect.

---

## Before pointing it at something real

An agent with a goal will click things, and some of them are irreversible. The
guard refuses a click whose control reads as consequential, judged from the label
**actually under the point** — read from the live page before the click, not from
the model's account of what it believes it is clicking.

```bash
python -m clickthrough explore --folder ./myapp --goal "log in" --dry-run
```

`--dry-run` clicks nothing and records what the probe would have done. It is the
only mode that is safe on an application with real consequences, and the one to
use first. `--deny LABEL` adds a label to the built-in list; `--allow LABEL`
permits one your goal genuinely needs, because a guard you cannot get past is one
that gets switched off.

**It is a deny-list, not a proof.** It cannot know that a control labelled
"Continue" deletes an account, and it does not claim to. The default list
deliberately holds only words that destroy something on their own — bare
"cancel", "reset" and "disable" were removed after the guard refused
`dead_end_form`'s own route forward, because a guard that blocks the goal's path
silently changes what the run measured.

An adversarial run adds a second, independent guard. Its scope names the hosts
it may touch, the actions it may not take, and a rate limit; the runner refuses
outside that scope before the action is sent, records every decision, and cannot
widen it from inside the agent. It is still not a proof — a control labelled
"Continue" can delete an account — and the report says so on every screen.

**What leaves your machine.** ClickThrough runs locally, but a run is not
offline. Unless you configure a local provider such as Ollama, the goal, the
screenshots, the page text shown to the model, and the prompts built from them
go to the model provider you configure — Anthropic, an OpenAI-compatible
endpoint, or a local server. Screenshots can contain whatever is on the screen
of the application under test, so point it only at an application you are
allowed to capture. Traces, screenshots, recordings, labels, and reports stay in
the store on this machine. Your model key is kept by the operating system's
credential store (DPAPI, Keychain, or libsecret) and is never written to a
trace. Target credentials for a grey-box run are stored separately; the model
sees placeholder names rather than the values, and the runner substitutes them
only at the keyboard and redacts them from the evidence. The update check
contacts GitHub (or the manifest URL you configure) when a page loads; the
server caches the answer for six hours and sends no run data. Set
`CLICKTHROUGH_NO_UPDATE_CHECK=1` to turn it off.

---

## Known limits

Every component of the design's architecture is implemented, including the
adversarial run type. The deterministic spine, the reviewer, the report, the
labelling loop, the browser substrate, repository retrieval, drift detection,
scope enforcement, replay validation, and the model-backed probe, reviewer, and
judge are all genuine and tested.

Several of those have only ever been run against fixtures or a stub, and the
distinction is the honest part:

- The `explore` path — start your app from its folder, state a goal, let an
  ignorant agent click — has been driven by a real model against the fixtures,
  once against a live production site (`SHIP.md` §1.1), and once by a local
  Ollama model against `fixtures/demo_app`: that run reached the workspace in
  two steps, then repeated a click because it did not recognise completion, and
  was recorded as a timeout. A 7B local model is not a stand-in for the frontier
  models the product targets. What has not been done is the case a customer
  actually presents: a hard goal on an application whose owner does not already
  know the answer. What is verified is the path: the agent is shown the screen
  and the goal and nothing else, it acts by coordinate, and the trace records
  what it did.

- The browser substrate renders the *fixture* applications as real HTML. It
  proves the runner, the trace, and the evidence survive a real engine. It does
  not prove anything about a customer's application.
- Retrieval reads a *fixture* checkout. It proves the mechanism, the scope, the
  monorepo handling, and the guards. SSO is not attempted, and a real repository
  is not laid out the way `fixtures/northwind_repo` is.
- The model layers are exercised against a **wire-protocol stub** for the
  deterministic suite. That proves the plumbing — request shape, image encoding,
  schemas, parsing, cost accounting, refusals, and every mapping between a
  model's answer and this system's types. A live local model was also run
  end to end: `qwen2.5vl:7b` through Ollama, selected with the same provider
  setting a customer would use, passed the capability check and drove both a
  comprehension fixture (goal in 2 steps, efficiency 1.00, no findings on the
  clean baseline) and the adversarial fixture (objective in 1 step, finding
  replayed and validated). One model, one machine, one run per path: that proves
  the live path, not a comprehension rate.
- The adversarial run type is verified against the vulnerable/hardened twin
  fixtures in both substrates — the page model and real Chromium — and has now
  been driven by a real local model against the vulnerable twin, which it
  reached in one step; the replay reproduced the objective. **It has not been
  run against a customer's application**, and a clean attack run is a statement
  about the fixture, not about anyone's production system. The no-assurance
  caveat is on every adversarial screen for exactly this reason.

Until §14's slice 6 — correlation against real participants — exists, every
comprehension figure describes a probe and never a person (§1.2). That study's
design is written and not run: `STUDY.md` names the statistic that would carry
the claim, the falsification test most likely to fail, and the parity rules that
stop an agent and a participant being asked different questions. What it does not
have is participants.

---

## Layout

```
clickthrough/          the package
  apps/                the regression harness: declarative apps, the defect suite,
                       the adversarial twins, the HTML substrate
  adversarial.py       attempts, coverage, composed severity, validated findings (§16)
  scope.py             scope enforcement and the decision log (§16.1)
  retention.py         trace, screenshot, and video lifetime (§2.4)
  target.py            starting your application and finding where it listens
  judge/               the judge seam, Jev, a trained alternative, the model engine, taxonomies
  report/              report data assembly, HTML renderer, review server
  reviewer/            the reviewer seam, the rules-based reviewer, the model reviewer
  model/               the model client: configuration, cost accounting, refusals
  runner/              the agent loop, the browser seam, the scoped wrapper, the Playwright adapter
  vlm/                 the vision-policy seam, the scripted probes, the adversarial
                       stand-in, and the coordinate probe `explore` uses
tests/                 812 unit and end-to-end tests (optional-extra tests skipped without them)
fixtures/              a read-only sample checkout + its retrieval configuration
runs/                  trace store (generated)
artifacts/             rendered reports (generated)
```

---

## Licence

ClickThrough is licensed under the [PolyForm Small Business License
1.0.0](https://polyformproject.org/licenses/small-business/1.0.0). It is free
for individuals and for companies with fewer than 100 people working as
employees and independent contractors, and less than USD 1,000,000 (2019) in
total revenue in the prior tax year, adjusted for inflation using the US
consumer price index. Use beyond those limits needs a commercial licence from
Y2 Studios.

Required Notice: Copyright 2026 Y2 Studios, owned by Yong Zhao (https://github.com/YZhao196/ClickThrough)

The full terms are in [LICENSE](LICENSE) and ship with the desktop application
as `resources/LICENSE.txt`; the About screen in the application carries the
notice and the third-party licences. The bundled Inter font is under the SIL
Open Font License 1.1, shipped as `assets/fonts/OFL.txt`.
