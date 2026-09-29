# What stands between this and shipping

Written 2026-09-29, after the folder-and-goal path was built. `for-human.md` is
the full account of what is done and what is open; this is only the part that
blocks a release, in the order I would work through it.

The short version: **the machinery is finished and the product is unmeasured.**
Nothing below is a code defect. Almost all of it is something that has to be
done against a real application with a real model, and most of it is your call
rather than mine.

---

## 1. Blockers — cannot ship without these

### 1.1 Run it once, for real

Everything works against a stub. No comprehension number in this repository has
ever been produced by a model, so **there is currently no evidence that the
product does the thing it exists to do.**

Done when: `explore` has run against an application you did not write, on a goal
whose path you know exists, and the trace shows a model finding its way — or
showing you exactly where your interface failed. Expect to rewrite the prompt
before the numbers mean anything; expect the first run to be bad.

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

### 1.3 Cost and latency are unmeasured

Every step is a model call with a screenshot in it, times N agents, times the
steps each takes. §4.5 makes cost a first-class property of this system and the
accounting is real — `explore` prints dollars at the end, `clickthrough model`
shows the configured price — but nobody has seen the number.

Done when: you know what one scenario costs and how long it takes, and have
decided N.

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

Whether a run happens in a container or a light VM is a deployment question, but
*whether to decide it* is now a ship question: the moment you point this at
anything with real data behind it, "the browser ran on your machine with your
network" stops being acceptable by default. Spec §2.3 chose containers over VMs;
that is worth revisiting rather than inheriting.

### 2.4 The app is single-user, by design — keep it that way

The review server is one person's tool on `127.0.0.1` with no authentication,
and the page that starts a run runs a shell command from a form. Both are
correct for a single-user desktop tool and both are wrong the moment it is put
somewhere shared. If a hosted version is ever wanted, the launcher is the thing
to redesign first — not the auth, the launcher, because it is the part that
executes something on the strength of what a form said.

### 2.5 Reaching a signed-in state

Most goals worth testing ("check out", "invite a teammate") require a session.
There is no credential story: `Scenario.credentials_ref` exists and is unused.
Either the application is seeded to be reachable logged-out, or you need to
decide how credentials are supplied, stored and never shown to the probe.

---

### 2.6 A key is a key

BYOK is implemented: a key is entered once, stored in
`~/.clickthrough/credentials.json`, never rendered back, and never written into
the trace store or a report — there are tests for each of those, including one
that fails if any module under `clickthrough/report/` so much as mentions the raw
field. The environment still wins, so an export for one command behaves as it
always did.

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

**Done.** `npm run dist` builds an NSIS installer on Windows (dmg/zip on macOS,
AppImage/deb on Linux) through `electron-builder`. Verified by running it: an
82 MB installer built, and the unpacked build started its own backend, loaded a
page and captured it. The engine's source travels inside the bundle; runs go to
the OS user-data directory rather than the install directory, so an upgrade
cannot wipe somebody's traces.

Three things are **not** done and are decisions rather than oversights:

- **Python is required on the machine**, with the `playwright` and `anthropic`
  extras. Bundling an interpreter plus a browser is a second, platform-specific
  download and roughly doubles the installer for an engine that is itself
  stdlib-only. `CLICKTHROUGH_PYTHON` and a `resources/python/` hook exist for
  when that changes; neither is populated.
- **Nothing is code-signed**, so Windows and macOS will warn on install. That is
  a certificate and an identity, not code.
- **The installer itself has not been run.** The unpacked build has; the NSIS
  package was produced but not installed. One manual install is the last step.

---

### 2.8 The validation study

The design is written (`STUDY.md`) and the study is not run: it needs 20–30
participants with no familiarity with the application. That is recruiting and
facilitation, not engineering, and it is the only thing that would let the
product make a claim about people rather than about agents.

---

## 3. Before a pilot, not before shipping

- **Packaging.** Stdlib plus two optional extras, installed by hand today. A
  `pyproject.toml`, a pinned SDK version, and one documented install line.
- **The report's design system.** Being applied now.
- **Retention and privacy.** The trace store keeps screenshots and video of
  someone's application. Where do they live, for how long, and who can read them.
- **A second app.** Every claim about the pipeline has been made against one
  fixture suite and one sample app. A second, structurally different application
  is the cheapest way to find out which parts were fitted to the first.
- **The interface word guard.** The report refuses to emit the word "user".
  Confirm that survives contact with real content: your application's own text
  may contain it, and the guard is on the *authored* parts of the report, not on
  what it quotes back.

---

## 4. Already good — no action

- The determinism seam, enforced as a type system (§5).
- The contamination wall, and the test that the navigating agent is told nothing
  about the application (the product's defining property).
- Infra-versus-app classification, drift detection, and severity configuration.
- The regression harness: nine planted defects, found by two substrates.
- `verify`: 15 checks, skipped rather than passed when an extra is absent.
