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
actions chosen by a model that does not know your app. Right now nothing stands
between a bad decision and a real effect: no confirmation, no deny-list, no
read-only mode, no dry run.

This is the one item I would not ship without resolving, and it is a product
decision, not an engineering one. The cheapest defences, in order: point it at a
seeded copy of the application rather than production; give the probe a goal
that is true of a fresh account; and add a deny-list of control labels the probe
may never click.

Done when: you can name what stops a run from charging a card, and you are
comfortable with it.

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

§4.3's sanctioned-friction list is per-scenario configuration. A folder-and-goal
run has nowhere to put it, so a confirmation dialog on a destructive action — a
deliberate safeguard — will be reported as an unnecessary screen. Without this,
the report tells customers their good decisions are bugs.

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
`~/.clickthrough/credentials.json`, owner-only where the platform supports it,
never rendered back, and never written into the trace store or a report — there
are tests for each of those, including one that fails if any module under
`clickthrough/report/` so much as mentions the raw field. The environment still
wins, so an export for one command behaves as it always did.

What is **not** done, and is a deliberate scope call rather than an oversight:
the file is plain text. An OS keychain (Keychain, DPAPI, libsecret) is a
platform-specific dependency this package does not take, and pretending
otherwise would be worse than saying it. If the tool is ever distributed
publicly, this is the item to revisit — a plain-text credential file is
acceptable for a tool you run yourself on your own machine and less so for one
installed by somebody who has not read the docs.

---

### 2.7 It ships as a desktop app with no installer

`npm install --prefix desktop && npm start --prefix desktop` is how it runs
today. There is no packaged build, no code-signing, no bundled Python, and no
auto-update — so "install this" currently means "clone this, install Node, then
run npm, then make sure a Python with the extras is on the machine".

That is fine while the only person running it wrote it. It is the first thing
that breaks for anybody else, and it is a distribution decision with
per-platform consequences (an Intel/ARM split on macOS, signing on Windows, and
a decision about whether Python travels inside the bundle or is expected
alongside it). Recorded here so it is a decision rather than a surprise.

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
