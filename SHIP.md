# What stands between this and shipping

Written 2026-09-29, after the folder-and-goal path was built, and updated
2026-11-12 when the adversarial run type, target credentials, retention, and the
remaining analytics landed. This is only the part that blocks a release, in the
order I would work through it; the modules' own docstrings are the full account
of what each does and does not claim.

## 0. Release status

**The code and the package are release-ready as of 2026-11-13.** The evidence,
all reproducible from this checkout:

| Gate | Result |
|---|---|
| Unit and end-to-end suite, both extras installed | **745 passed, 0 skipped** |
| `verify` | **16/16 checks passed, 9/9 defects found** |
| Adversarial pair | vulnerable twin: 1 validated finding; hardened twin: 0; out-of-scope click blocked; unattested refused — on the page model and through Chromium |
| **Live model, local Ollama `qwen2.5vl:7b`, no key** | capability check passed; **adversarial fixture: objective achieved in 1 step, finding replayed and validated**; **comprehension fixture: goal reached in 2 steps, efficiency 1.00, no findings on the clean baseline** |
| Live pixel-only `explore` against `fixtures/demo_app` | reached the workspace in 2 steps, then did not declare completion and exhausted 40 steps — recorded as a timeout, not a success |
| Clean-venv `pip install --no-deps .` (no extras) | installs; `verify --fast` reports 15/15, 9/9 |
| Wheel contents | includes `adversarial.py`, `scope.py`, `retention.py`, `runner/scoped.py`, the adversarial fixtures |
| Provider compatibility | 14 providers across two protocols; the OpenAI-compatible path passes its tests in a clean venv **without the Anthropic extra** |
| Desktop installer | built at 132 MB; silent-installed to a temp directory; the installed app started its **own bundled interpreter**, loaded the page, and captured a 71 KB screenshot; uninstalled cleanly |
| Desktop smoke from a checkout | passed after the launcher was fixed to probe interpreter candidates, so a stale `.venv` cannot block startup |

**A live model has now been run, with no API key**: a local Ollama server and
`qwen2.5vl:7b`, selected through the same provider setting a customer would use.
It is one model, on one machine, one run per path; it proves the live path end to
end — capability check, real Chromium, trace, replay validation, report — and it
does not establish a comprehension rate. The pixel-only `explore` run is the
honest limit of a 7B model: it found the workspace and then repeated a click
because it did not know it had finished, which the pipeline recorded as a
timeout rather than dressing up as success.

The one remaining acceptance item is **not a software gate**:

- **The participant study** is research. §1.2 already forbids every
  user-behaviour claim until it runs, so shipping does not depend on it; it is
  what would let a *later* version make a stronger claim.

Everything below is now either a deployment decision (isolation, signing,
retention defaults) or the design's post-release validation work. None of it is
missing code.

The short version: **the machinery is finished, including the adversarial run
type, and the product has done the comprehension thing it exists to do on two
fixtures and a live production site.** Every comprehension path has been a clean
one, and the site's owner knew the answer the model had to find, so nothing is
known yet about a hard goal on an interface nobody involved has seen. The attack
run type is verified against a purpose-built vulnerable application and its
hardened twin in both substrates, and has now been run by a real model — a local
one, against the fixture, not against a customer application. Nothing below is a
code defect; almost all of it is evidence that has to be gathered against a real
application, and most of it is your call.

| Designed | Code | Verified |
|---|---|---|
| Comprehension run type | yes | fixtures, one live production site (§1.1) |
| Adversarial run type | yes | opposite twin fixtures, page model and Chromium (§2.9) |
| Scope + attestation enforcement | yes | fault-injected in the suite (§2.9) |
| Target credentials (grey-box) | yes | storage tested; no live login tested (§2.5) |
| Retention and media deletion | yes | unit-tested (§2.10) |
| Controls-nobody-touched metric | yes | unit-tested (`ANALYTICS.md` §12) |
| Container isolation | seam only | refuses rather than pretending (§2.3) |
| Validation study | protocol + analysis | no participants (§2.8) |

---

## 1. Blockers — cannot ship without these

### 1.1 Run it once, for real

**Done, with one caveat worth keeping.** On 2026-09-29 a vision-capable model
reached the goal on `fixtures/demo_app` (7 steps), on `fixtures/spa_app` (8),
and on **`https://www.buildnexus.diy` in 3 steps** — a live production
application, not written by the same hand as the tool, and one whose source the
tool was never given. Every action was a coordinate click decided from the
screenshot; the prompt names no control, and `Get started`, `Select Pro`,
`Confirm upgrade` and `Community` were each found in the pixels rather than
supplied.

So the product demonstrably does the thing it exists to do, on an application
nobody here wrote.

**A hard goal then ran to completion, and found something.** Asked "find out
how much shipping costs" on the same site, the agent spent all 40 steps of its
budget without finding it — cycling through Support eight times, BuildKits
five, BuildBox, Community, the footer and a hamburger menu. The site says
nothing about shipping anywhere, so a customer asking that question has
nowhere to go. That is the product producing an answer, not a demonstration
that it runs.

**The caveat:** the owner of that site knew the answers, even though the model
did not, so "an interface nobody involved has seen" is still untested — and it
is the case a customer actually presents. Five runs is not a study, and every
goal so far has been one this repository chose. One further limit: the
`--folder` given for the live runs was the design system rather than that
site's source, so `review` cannot be trusted for them — on a real engagement,
pass the application's own folder.

One thing that came out of these runs is worth knowing before you try:
**the endpoint must be vision-capable**, and a gateway can accept an image
block and drop it. That failure is invisible in the reply — the model answers
as confidently as one that can see — and it cost a completed run that recorded
`abandoned` for an app that navigates perfectly. `clickthrough model --check`
now asks both questions before a run starts, and `explore` refuses if either
is missing.

### 1.2 It clicks things in someone's real application

A goal like "check out" or "delete the workspace" is a sequence of irreversible
actions chosen by a model that does not know your app. This was the one item I
would not ship without resolving.

**Addressed, and scoped honestly.** `clickthrough/safety.py` refuses a click
whose control reads as consequential, judged from the label *actually under the
point*, read from the live page before the click — not from the model's
description of what it thinks it is clicking. `--deny` adds labels, `--allow`
permits one the goal genuinely needs, and `--dry-run` clicks nothing at all and
records what the probe would have done. A refusal is its own kind of event, never
an application error and never a finding: the analyzer is told, so the guard
cannot manufacture evidence out of its own defence, and there is a test whose
whole job is that.

**What it is not:** it is a deny-list, not a proof. It cannot know that a control
labelled "Continue" deletes an account, and it does not claim to. The only mode
that is genuinely safe on an application with real consequences is `--dry-run`
against a seeded copy, and that is the mode to use until the guard has been
tuned against your own control vocabulary.

**`--dry-run` is now verified against a live one.** Run at
`https://www.buildnexus.diy`, it recorded the action the probe intended,
recorded that it was refused, and took nothing — the site was left exactly as it
was found. It also stopped after two steps rather than forty: a dry run clicks
nothing, so the screen cannot change, and the probe was otherwise repeating one
decision at the cost of forty model calls each carrying a screenshot. A run that
can only repeat itself now says so and stops, at four calls instead of forty-two.
A real run is unaffected — a repeated action there is evidence, and the
analyzer's `repeated_action` fact is built on it.

### 1.3 Cost and latency are unmeasured

**Call count is now measured; dollars and time are not.** The two real runs took
9 model calls for a 7-step traversal and 10 for an 8-step one — the steps, plus
the two capability checks. A clean path on a small app is therefore ~10 calls per
agent, and the budget `explore` prints (`agents × 40 steps`) is a ceiling neither
run came close to.

**The dollars are unknown for the model used, and the report now says so.** The
model has no entry in the price table, so it accumulated zero dollars — printed
as `$0.0000`, which reads as free. It is not free; it is unpriced, and the
useful answer was unavailable. `explore` and `analyze` now print "cost unknown —
no price for <model>" in that case, because §4.5 is about being able to say what
a run cost *and* being able to say that you cannot. Latency was not timed.

Done when: you know what one scenario costs and how long it takes, on a priced
model, and have decided N.

### 1.4 The reviewer's correctness key is a heuristic

`review` reads your source and says what the run should have done. It finds
source by matching recorded URL paths to file names, which is honest for a small
app and will mis-retrieve on a real one: framework routing, dynamic segments,
a monorepo, or a client-side router with no file per route.

Done when: it has been run against two or three real applications and the
findings are trustworthy — **and specifically, that it does not invent defects.**
A false positive here is worse than a miss: §4.3 warns that reporting a good
safeguard as a bug is what makes an engineering reader dismiss the whole report.

### 1.5 Repeated runs are only useful if they differ

§8.4's recurrence view needs five or more lanes that are not identical, and §3
wants N independent draws. The coordinate probe deliberately does not perturb
the model, because manufacturing variation would fabricate the recurrence the
view exists to reveal. So: **if the model turns out to be deterministic here, the
recurrence view is empty and N=8 buys nothing but cost.**

Done when: you have run one scenario eight times and looked at whether the lanes
differ. If they do not, the answer is a sampling control or a different model,
and that is a decision about the product's cost.

---

## 2. Decisions only you can make

### 2.1 Which comprehension metric the product claims

There are two. The deterministic proxy ("the agent acted and nothing changed")
works with nothing installed. The probe-reported abstention rate *is* §3's
question and only exists when a model ran. The report shows both, adjacent,
never averaged. Whichever you ship is the claim the product makes.

### 2.2 How a customer declares intentional friction

**Addressed.** §4.3's list was per-scenario configuration and a folder-and-goal
run had nowhere to put it, so a confirmation dialog on a destructive action came
back as an unnecessary screen. `explore --sanctioned "/verify: confirming the
email is deliberate"` declares it, the reasoning travels with the declaration,
and the reviewer classifies that screen as intentional-but-costly rather than a
defect — which it already knew how to do and had no way to be told.

The launcher page offers it too — a free-text field, one `/path: reason` per
line — because a guard or a feature reachable only from a terminal is one most
people will never use.

### 2.3 Isolation

**Stated rather than assumed.** `isolation.py` detects a container runtime and
describes the mode; `--require-isolation` refuses to run rather than proceed
un-isolated, and says why this build cannot honour it. The desktop application
runs the browser as a local process, which is the correct mode for a
single-user tool on one person's computer and is not isolation.

Whether a run happens in a container or a light VM remains a deployment
decision, but *whether to decide it* is a ship question: the moment you point
this at anything with real data behind it, "the browser ran on your machine with
your network" stops being acceptable by default. Spec §2.3 chose containers over
VMs; that is worth revisiting rather than inheriting. The seam exists so a
deployment that requires isolation cannot silently proceed without it.

### 2.4 The app is single-user, by design — keep it that way

The review server is one person's tool on `127.0.0.1` with no authentication,
and the page that starts a run runs a shell command from a form. Both are
correct for a single-user desktop tool and both are wrong the moment it is put
somewhere shared. If a hosted version is ever wanted, the launcher is the thing
to redesign first — not the auth, the launcher, because it is the part that
executes something on the strength of what a form said.

### 2.5 Reaching a signed-in state

**Addressed for grey-box attack runs; still a comprehension question.** A
comprehension run remains black-box always, because handing it credentials would
change what it measures — the app must be seeded to be reachable logged-out, or
the goal cannot be tested that way.

For an adversarial run in grey mode, `--credentials-ref` names a stored target
credential. `python -m clickthrough app-credentials --set staging` reads the
password without echoing it, stores it under the same platform protection as the
model key (separate file, separate keychain entries), and never renders it back.
The policy receives it only when the run's knowledge mode is grey, and the run
records that mode.

**What is not tested:** there is no generic login automation. A model given a
username and password still has to find the sign-in form on the screen, which is
the intended behaviour — but no live application login has been exercised yet.
The honest next step is one grey-box run against a seeded staging app.

---

### 2.6 A key is a key

BYOK is implemented: a key is entered once, stored in
`~/.clickthrough/credentials.json`, never rendered back, and never written into
the trace store or a report — there are tests for each of those, including one
that fails if any module under `clickthrough/report/` so much as mentions the raw
field. The environment still wins, so an export for one command behaves as it
always did.

**One key per provider.** The file holds a map of provider → key, so switching
from OpenAI to Anthropic and back does not require retyping either. The active
provider's key is still written to the legacy `api_key` field, so a file from
before providers existed loads and a reader written against the old shape still
finds it. The settings page shows the provider, the fingerprint, and the source
— never a key — and switching provider deliberately drops the previous
provider's model and base URL rather than sending a Claude model name to
OpenAI.

**At rest it is protected wherever the platform offers a store this package can
reach without a dependency**, and the module names which one is in force rather
than implying one:

| Platform | Store | Reachable through |
|---|---|---|
| Windows | DPAPI encryption, tied to your account | `CryptProtectData` via `ctypes` |
| macOS | Login keychain | the `security` command |
| Linux | Keyring | `secret-tool`, from libsecret |
| Anywhere the tool is missing | plain text, and the file says `none` | — |

On Windows the DPAPI blob is written into the file; on macOS and Linux the file
holds a *reference* — the account name — and the value never leaves the keychain.
Either way a test reads the file back and asserts the key is not in it. The
settings page and `clickthrough model` both print the description from the
module itself, so it cannot drift from what the file actually holds. `clear()`
removes the keychain entry too, since unlinking the file alone would leave a key
somebody asked to be gone.

**The honest half:** the macOS and Linux paths are exercised against a stub
executable, because this machine has neither `security` nor `secret-tool`. That
proves this module's half — the argv shape, the output parsing, not-found versus
failure, the plain-text fallback, the quoting — and it cannot prove the platform
tools behave as stubbed. So the gap is now the platform's contract rather than
missing code: **neither path has ever run against a real keychain.** That is one
integration test on one Mac and one Linux box, and it is the first thing to do
with the next build for either.

---

### 2.7 Packaging

**Done, and installed.** `npm run dist` builds an NSIS installer on Windows
(dmg/zip on macOS, AppImage/deb on Linux) through `electron-builder`. It is
132 MB, and it carries **its own interpreter**: `bundle:python` stages an
embeddable CPython plus pinned `playwright` and `anthropic` into
`resources/python/`, so the machine needs no Python, no pip and no network
install. The engine's source travels inside the bundle; runs go to the OS
user-data directory rather than the install directory, so an upgrade cannot wipe
somebody's traces.

Verified by installing it, not by building it. A silent install to a temporary
directory, run from the installed copy, reported `ok: true`, started its own
backend, loaded a page — and named `resources\python\python.exe` as the
interpreter that did it, which is the bundled one and not the machine's. Then
uninstalled cleanly. Re-verified on 2026-11-12 with the adversarial build: the
installed copy captured a 71 KB screenshot, and the smoke run now fails rather
than reporting success when the window did not paint.

Two things are outside the installer and are decisions rather than oversights:

- **Chromium.** Playwright keeps it in a per-user directory that survives
  reinstalls, so carrying it would add ~150 MB to every install to save one
  download. When it is missing the app says so in a window, with the single
  command that fetches it through its own bundled interpreter.
- **Nothing is code-signed**, so Windows and macOS will warn on install. That is
  a certificate and an identity, not code — and that claim has now been
  *checked* rather than asserted. Building with a throwaway self-signed
  certificate in `CSC_LINK` made `signtool.exe` sign the whole bundle, the
  bundled `python.exe` included, and `Get-AuthenticodeSignature` reported a
  signature from that certificate on both the app and the installer. The
  `UnknownError` status it reports is only "self-signed, not a trusted root";
  a real certificate is what turns that into `Valid`. So the machinery is wired
  and the build signs automatically the moment `CSC_LINK` and
  `CSC_KEY_PASSWORD` are set — no code to write, which is what makes this a
  purchase rather than a task.

**One packaging fault was found and fixed, and it is worth knowing about.**
`electron-builder` 25.1.8 ships an NSIS template whose per-user install path
reads a `SHGetKnownFolderPath` result into a fixed-size buffer; the overread
crashes the installer with `0xc0000005` in `System.dll` before it extracts
anything. It fires for an assisted installer with a per-user default
(`oneClick: false`, `perMachine: false`) — precisely this one — on Windows 11
24H2 and later. The symptom is an installer that installs nothing and says
nothing. 26.17.0 replaces the read with a bounded `lstrcpynW`. The first
install attempt here crashed; the same command after the upgrade exited 0.

---

### 2.8 The validation study

The design is written (`STUDY.md`) and the study is not run: it needs 20–30
participants with no familiarity with the application. That is recruiting and
facilitation, not engineering, and it is the only thing that would let the
product make a claim about people rather than about agents.

### 2.9 The adversarial run type

**Built, and verified in the narrow sense that matters first.** An attack run
requires an attestation and a non-empty scope; the orchestrator refuses an
unattested one before a browser starts. `scope.py` classifies every action
against allowed hosts, forbidden labels, and a rate limit, and records the
decision on the step. The Playwright substrate additionally has a request
interceptor hook; the simulated substrate resolves destinations from the page
model. `adversarial.py` groups steps into attempts, computes coverage and
control-hold from the trace, and surfaces a finding only when its repro steps
replay in a fresh substrate. `verify` asserts the pair on the page model and
again through real Chromium: the vulnerable twin yields one validated
access-control finding, the hardened twin yields none, an out-of-scope click is
blocked, and an unattested scenario is refused.

**What is not tested:** a real model attacking a real application. The scripted
adversary follows labels; it proves the harness, not an attacker. The design's
own limit applies: a clean run says only that these agents, in this scope and on
this budget, found nothing. Every adversarial screen carries that caveat.

**Still a decision, not code:** how an attestation is verified (domain proof,
signed statement, staging-only enforcement), the frozen attack taxonomy's
initial contents beyond the ten classes shipped, and whether adversarial
severity adopts an existing scheme.

### 2.10 Retention and privacy

**Built.** `retention.py` states age, count, and media policy; `clickthrough
retention` reports what would go and only deletes with `--apply`. It can remove
screenshots and video from kept runs without deleting the trace, clearing the
pointers so a report does not render a broken image. The index and history
snapshots are pruned with the run.

**Still a decision:** what the default policy should be for a real customer,
whether trace text (DOM and AX snapshots) is also in scope, and whether the
desktop app should apply a policy on startup rather than only when asked. The
code makes the answer enforceable; it does not choose it.

---

## 3. Before a pilot, not before shipping

- **Packaging.** Answered, twice over. §2.7 covers the installer, which carries
  its own interpreter and pinned extras, so an end user installs nothing. The
  engine is now *a package* as well: `pyproject.toml` declares no required
  dependencies, the two extras as `browser` and `model`, a `clickthrough`
  console script, and the version read from `clickthrough.__version__`. The
  extras pin the same playwright and anthropic as
  `desktop/scripts/bundle-python.mjs`, and `tests/test_packaging.py` fails if the
  two lists drift — they were two lists that had to match and were never
  compared. Verified in a throwaway virtualenv with neither extra installed:
  `pip install --no-deps .` resolves as `clickthrough-0.1.0`, `clickthrough demo`
  runs the whole deterministic suite (`15/15` checks with `--fast`, `9/9`
  comprehension defects, plus the adversarial pair), and the two absent extras
  are *skipped* by name rather than failed. That is the README's "stdlib only"
  claim, tested rather than asserted.
  **What is still declared rather than tested:** `requires-python = ">=3.11"` is
  what the code and its tests are written to, and only 3.14.6 has ever been run.
- **The report's design system.** Applied: its tokens are vendored, both themes
  work, IBM Plex is served, and the interaction and motion tokens are used.
- **Retention and privacy.** Built (§2.10): age, count, and media policy, and a
  command that applies it. The remaining decision is the default a customer gets.
- **A second app.** Built: `fixtures/spa_app`, the opposite shape to
  `fixtures/demo_app` — one URL, every view rendered in the browser, so the
  served document is a shell with an empty container. It settled the thing the
  first app could not: a screen for an unmodelled application is named by its
  URL path, which here never moves, so the whole traversal is one screen. State
  is *not* keyed on that name — the fingerprint comes from the rendered text —
  and without this fixture nobody would have known whether that was true, since
  a misfire would look exactly like an agent that could not navigate anything.
  See `tests/test_second_app.py`. **Still outstanding:** the half that needs a
  model. No navigation has been measured against either app.
- **The interface word guard.** Checked against real content, and it holds. The
  report refuses to say one of four words in its own copy, and a goal or a
  folder path containing one renders fine because both are quoted back inside
  `data-quoted`, which the guard exempts. The path is the case that would have
  bitten first and hardest: every Windows home directory contains one of the
  four. See `test_the_word_survives_contact_with_real_content`.

---

## 4. Already good — no action

- The determinism seam, enforced as a type system (§5).
- The contamination wall, and the test that the navigating agent is told nothing
  about the application (the product's defining property).
- Infra-versus-app classification, drift detection, and severity configuration.
- The regression harness: eight comprehension defects plus the clean negative
  control, found by two substrates; and the adversarial vulnerable/hardened
  pair found and silent respectively.
- `verify`: 16 checks with the browser extra, 15 with `--fast`; skipped rather
  than passed when an extra is absent.
