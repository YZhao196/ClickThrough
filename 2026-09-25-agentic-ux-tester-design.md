# Agentic UX Tester — Design Specification

**Date:** 2026-09-25
**Status:** Draft for review
**Audience:** Implementation (human or agent) building this system

---

## 1. Purpose

A product that dispatches autonomous browser agents at a web application with a
goal and no instructions, records every interaction, and produces an after-action
report. Two **run types** share one pipeline (§1.3):

- **Comprehension** — agents try to accomplish a task; the report shows where the
  interface failed to communicate. The agents are **comprehension probes**, not
  scripted testers and not synthetic users.
- **Adversarial** — agents try to break or abuse the application; the report shows
  what they achieved (§16).

The governing thesis:

> The code says what is *necessary*. The agents show what is *actually attempted*.
> The gap between them is the product.

### 1.1 What this measures

- **Comprehension failure rate per screen** — primary metric. Across N agents and
  M scenarios, how often a capable model shown only the goal and the current
  screen cannot infer a productive next action.
- **Unnecessary clicks** — actions taken beyond the minimal path that the source
  and routing permit.
- **Unnecessary screens** — screens visited that were not required to reach the goal.
- **Divergence point** — the first step at which the traversed route departs from
  the necessary route.
- **Cohort statistics** — task success rate, per-step drop-off, abandonment-step
  histogram, efficiency distribution, error-encounter and recovery rates.

### 1.3 Run types

Monitoring is the **after-action report**, not a run type: every run, of either type,
is recorded and reported through the same trace store, deterministic analyzer, and
report/review UI (§8).

| | Comprehension | Adversarial |
|---|---|---|
| Agent goal | Complete the scenario's task | Achieve a stated attack objective within scope |
| Agent knowledge | Black-box, always (hard wall, §2.3) | Black-box by default; grey-box (credentials, docs) optional per scenario |
| Reviewer | Code-aware, finds unnecessary clicks/screens (§4) | Validates and classifies findings (§16.3) |
| Headline metrics | §1.1 | §16.2 |
| Hard safety layer | Infra-vs-app classification | Scope enforcement (§16.1) |

Metrics, findings, and report modules are tagged with their run type and never
aggregated across types.

### 1.2 What this must NOT claim

This is a hard constraint, not a marketing preference. Violating it is the single
most likely way the product gets discredited.

- **No claim about real users before validation.** "Our agent did X" is evidence.
  "Users will struggle here" is a hypothesis until agents are correlated against
  real participants. Ship the former; earn the latter.
- **No accessibility claims.** The agents have no assistive needs, no screen reader,
  no motor constraints, no cognitive load. Absence of agent failure says nothing
  about accessibility.
- **No synthetic-user claims.** See §12 — persona role-play is explicitly out of scope.
- **No price/performance claims about the judge layer** that outrun published
  independent measurement (see §13.2).
- **No security-assurance claims.** An adversarial run that finds nothing says only
  that these agents, in this scope and budget, found nothing. Never "secure", "safe",
  or "passed". Coverage is always reported alongside results (§16.2).

---

## 2. Architecture

Ten components. Numbered references below are stable.

```
scenario spec ──► orchestrator ──► runner (N parallel containers)
                                        │
                                        ├──► trace store (canonical trajectories + video)
                                        │        │
                                        │        ├──► deterministic analyzer
                                        │        │
                                        │        ├──► code-aware reviewer (LLM, repo access)
                                        │        │
                                        │        └──► judge layer (Jev, step-level)
                                        │
                                        ▼
                              episodes ──► report + review UI ──► labels
                                                   │
                                                   └──► calibration store ──► gates
```

### 2.1 Scenario spec
Customer-authored goal and success condition in plain language ("create an account,
invite a teammate, upgrade to paid"). Plus optional starting state, credentials, seed
data, and repository reference. **No path, no steps, no instructions.** The absence of
a script is the mechanism, not a simplification.

Every scenario declares a `run_type` (`comprehension` | `adversarial`). Adversarial
scenarios additionally carry a mandatory scope declaration and authorization
attestation (§16.1).

### 2.2 Orchestrator
Queues and schedules the run fan-out, manages retries, and — critically — classifies
failures as **infrastructure** versus **application**. A crashed container or a failed
screenshot must never enter the app-failure metrics. Separate types, separate counters,
separate reporting.

### 2.3 Runner
One containerised Chromium per run, driven by Playwright. A computer-use VLM runs a
perceive → decide → act loop that sees **only the current rendered screen and the
goal**. Records per step: action, target node, DOM and accessibility-tree snapshot
before and after, timing, console and network events, screenshot. Also records video
(locally captured, offset-indexed against the trace).

**Not virtual machines.** Containerised browsers give video, trace, DOM, and network at
a fraction of VM cost and cold-start time. VMs are warranted only for desktop
applications, which are out of scope for v1.

**Hard wall (comprehension runs):** no path, no route hint, no repository knowledge, no
expected action ever reaches a test agent. Contamination makes the comprehension
measurement meaningless. Adversarial runs may be configured grey-box (§16.1); that
configuration is recorded on the run and shown in the report, and is never available
to comprehension runs.

**Scope enforcement (adversarial runs):** the runner enforces the declared scope
(§16.1) at the network and action layer, outside the agent's control. This is a
permission-and-audit layer in the style of a governance harness: every action is
classified, checked, executed or blocked, and logged.

### 2.4 Trace store
Normalises every run into one canonical trajectory format. The trace is the single
source of truth; video is a view onto it, indexed by offset so any finding deep-links
to the exact moment. Steps carry: index, action, target node ref, state delta,
timestamp, video offset, and the attached evidence bundle.

### 2.5 Deterministic analyzer
Pure code over the trace. Emits **facts, not opinions**. Same input, same output,
no model in the loop.

Computes: goal reached; step count; wall-clock; dead ends (action produced no DOM
delta); repeated action on the same node; reversal of a previous action; re-entry into
a previously visited state; error states encountered and whether recovery followed
within k steps; console and network errors; hit-target misses; abandonment step.

Also computes the **episode segmentation** (§5.1) by clustering adjacent struggle
events.

Weak signals, included but visibly demoted: divergence from the necessary path (an
off-path step may be reasonable), and per-step dwell time. Dwell time is weakest of
all — a slow step usually means a slow vision model, not a hard screen.

### 2.6 Discoverability baseline (consensus)
Aggregates N independent runs into the **modal route** — what agents actually attempt,
unprompted. This is the discoverability signal, not the correctness key, because a
majority can converge on the wrong control (§4.1). The *necessary* path is produced by
the reviewer (§4.4), and the gap between the modal and necessary routes is the primary
output.

### 2.7 Code-aware reviewer
A separate LLM with repository access plus the rendered evidence for the screens the
agent actually faced. Produces the unnecessary-click and unnecessary-screen findings
and the divergence attribution. See §4.

### 2.8 Judge layer
Jev, over step-level events. See §6.

### 2.9 Calibration store
Per-tenant slope and intercept, ECE tracked over time, confidence floor below which a
finding is never surfaced. See §7.

### 2.10 Report and review UI
Ranked findings plus statistics modules plus annotated playback. See §8.

---

## 3. The comprehension mechanic

An agent sees the goal and the current screen. It infers where to click. That
inference is the subject of measurement.

**Why inference from the screen is the right signal.** If a capable reasoner, given
only the goal and the rendered state, cannot determine a productive next action, the
interface failed to communicate. This is affordance clarity and signposting — real UX
properties, and far more useful than binary task success.

**Per-step scoring.** Each step is a scored unit with a self-contained evidence bundle:
the screen, the goal, the action inferred, the action the necessary path permits, and
what happened. A human can verify any single bundle in roughly five seconds. This
falsifiability is the reason to prefer this design over any approach where a model
judges a *description* of an interaction — that mode has no comparison point and falls
back on confident structure (see §13.1).

**N-runs.** Every scenario runs at least 8 times by default. The recurrence view (§8.4)
needs at least 5 lanes to be meaningful, so N = 8 satisfies both constraints. Single
runs are anecdotes and must be presented as such.

### 3.1 Episode model

Do not mark raw events. A confused 40-step run can produce thirty markers, which is
confetti. Cluster adjacent struggle events into **friction episodes** — e.g. "steps
12–17: could not locate the invite control, three failed attempts, backtracked to
settings." One episode carries a severity, a duration, and its constituent facts.

Episodes are the unit shared by the report, the ranked issue list, the playback
markers, and the label stream. One dataset, multiple views.

### 3.2 Marker typing

Playback markers come in two kinds and must be **visually distinct**:

- **Fact markers** — derived deterministically (dead end, loop, reversal, error,
  unrecovered failure). Verifiable. Rendered as observed.
- **Judgment markers** — derived from a model (Jev's friction-type classification,
  reviewer's attributability call). Rendered as calibrated opinion, with confidence
  shown.

A viewer must be able to tell at a glance which markers they can take as observed and
which they are taking on trust. This is the determinism seam (§5) made visible.

---

## 4. The correctness key: the code-aware reviewer

### 4.1 Why source is the key

Consensus cannot establish correctness. If eight of ten agents click the obvious-but-
wrong control, consensus records that click as expected and marks the screen clean.
Customer-declared paths encode the team's assumptions about their own product, which
is frequently the thing that is wrong. Source and routing state what is *possible* and
what is *minimal*, which is the only defensible ground for calling a click unnecessary.

### 4.2 Reviewer inputs (fixed)

1. Retrieved source relevant to the traversed routes — **not** the whole repository.
2. Routing/route table for the app.
3. Rendered evidence for the screens faced: screenshots, DOM and accessibility-tree
   snapshots, and the condensed trace.

**Rendered evidence is mandatory.** Source tells you a route exists; it does not tell
you the control was below the fold, behind a hover state, disabled, occluded by an
overlay, visually buried under a promo banner, or labelled with ambiguous copy. A
reviewer reading only source will systematically conclude "a clear path existed, the
agent should have found it" while the rendered screen made the path near-invisible —
mis-attributing every visual discoverability defect to agent incompetence. That is a
bias in the headline metric, not a rounding error.

### 4.3 The intent check

The minimal path through source is not automatically the humane path. A confirmation
dialog on a destructive action, a deliberate review step, or a required acknowledgement
will present as an unnecessary screen. Every "unnecessary" finding must be checkable
against intent before it is surfaced as a defect, or the product will report good
safeguards as bugs — the kind of finding that causes an engineering reader to dismiss
the entire report.

Mechanism: the scenario spec carries an optional declared-intent list of sanctioned
frictions (e.g. "a confirmation step before deletion is intentional"). The reviewer
must classify each unnecessary screen as *unexplained* or *intentional-but-costly* in
addition to flagging it. Only the former is a defect by default.

### 4.4 Reviewer output

Per run: the necessary path; the traversed path; the divergence point; the set of
unnecessary clicks and screens with, for each, the timestamps, the code reference, and
the rendered evidence; and an attributability judgment (*app communicated poorly* /
*agent erred* / *indeterminate*) with reasoning.

The reviewer is the only component with repository knowledge. It runs strictly
**downstream** of the trace and never influences a test agent.

### 4.5 Cost note

The reviewer is an LLM reading substantial retrieved context once per run, so it is a
cost centre comparable to the browser agent itself. Retrieval quality is load-bearing:
a hallucinated route corrupts the unnecessary-click metric. Jev does not help here —
this work needs long-context reasoning, which is exactly what Jev cannot do.

---

## 5. The determinism seam

**Facts and model opinions are distinct types that never mix.** A finding carries
immutable, recomputable facts, and optionally a calibrated judgment attached as a
separate field with its own provenance.

If every model in the pipeline were wrong, the facts and the video would still stand.
This is what makes the product defensible: the customer can always verify the
observation independently of the interpretation.

Implementation consequence: the trace, episode, and finding schemas must carry
provenance (`deterministic` | `reviewer` | `judge`) and, for model-derived fields,
model identity, version, and confidence. Never write a model output into a
deterministic field, even temporarily.

---

## 6. Judge layer (Jev)

### 6.1 Role

High-volume, step-level, typed judgments where an LLM reviewer is unaffordable.
Indicative volume: N agents × M scenarios × tens of steps, per customer per day.

### 6.2 Fit

Jev answers only typed questions over supplied text. Its three primitives map:

- **Noul** — "Is this action a plausible attempt at the stated goal given this screen?"
- **Choice** — "Which of these describes why this step failed?" over the frozen
  friction taxonomy.
- **Noul** — "Is the goal still reachable from this state?"
- **Choice** — "At which enumerated step did the trajectory first stall?" (≤255 steps
  fits comfortably).

### 6.3 Mandatory rules

These follow directly from independent measurement and are not tuning knobs.

1. **Atomic questions only.** Compound questions drove accuracy to 16.7% in
   independent testing — below the 25% random floor. One question, one thing.
   Composite scores are combined in our code, never inside a question.
2. **Every Choice set includes an explicit abstain option** ("not determinable from
   this evidence"). Without one, Jev picks the least-wrong answer at high confidence.
   Independent testing found 86% of answerable cases returned at exactly 1.00
   confidence, and 0 of 30 out-of-scope inputs were flagged.
3. **Jev never does arithmetic, counting, dates, or threshold comparison.** Those are
   deterministic checks in code. Jev has documented unreliability at counting and date
   comparison.
4. **No single Jev Score for severity.** Jev's Choice and Score outputs were measured
   substantially overconfident, its Score levels are weakly calibrated numerically,
   and its separate confidence field was never better than its maximum probability.
   Severity is composed in our code from deterministic facts plus decomposed
   judgments.
5. **Frozen, versioned taxonomies.** Option wording moved 32.5% of answers in one
   independent audit (AUROC 0.81 → 0.58). Taxonomy versions are stored with every
   judgment and changes are never retroactive.
6. **Batching.** All questions for one step dispatch in a single request against one
   state; questions cannot depend on each other's answers.

### 6.4 Model-agnostic seam

The judge layer sits behind an interface with a swappable implementation. Jev is the
cold-start engine, not the destination. Independent evidence indicates that once a
tenant has on the order of 1,000 labelled decisions, a small trained classifier is
hard to beat on both accuracy and cost. The interface must therefore expose:
question spec, state, model identity, calibration profile, and provenance — with no
Jev-specific concepts leaking upward.

---

## 7. Calibration and confidence gating

- **Cold start.** Expect roughly 50 labelled decisions per tenant to fit a slope and
  refit an intercept; this cut ECE by 74% in one independent study. Plan for it as an
  onboarding cost, not an optimisation.
- **Out-of-the-box calibration is not usable.** One out-of-distribution study measured
  ECE 0.107 against a 0.024 noise floor, with errors running in opposite directions by
  question type (yes/no underconfident, Choice and Score overconfident).
- **Track ECE per tenant over time**, per question family.
- **Confidence floor.** Below the floor, a judgment is retained for training but never
  surfaced as a finding. Thresholds belong at the extremes (roughly 0.2 and 0.9) rather
  than the middle, where signal is weakest.
- **Labels come from the review UI.** Confirmation and dismissal of findings in §8 is
  the labelling stream. This removes the need to run a separate labelling exercise and
  is the reason the review UI is not optional.

---

## 8. Report and review UI

This is the after-action report for every run type. The sections below describe the
comprehension report; the adversarial report uses the same shell (ranked findings,
annotated playback, labels) with its own modules (§16.2).

### 8.1 Statistics modules

A top strip of restrained, number-first metric modules in the manner of a Stripe
dashboard: a large value, a small label, a delta against the previous run, and a
sparkline over run history. Indicative modules:

| Module | Definition |
|---|---|
| Comprehension failure rate | Per-screen, across runs; the headline |
| Unnecessary clicks | Median per run, versus necessary path |
| Unnecessary screens | Median per run; unexplained only |
| Task success rate | Goal reached, across N runs |
| Median steps to goal | Against necessary-path length |
| Error encounters | Console/network/validation, with recovery rate |
| Runs analysed | Count, with infra failures reported separately |

Design constraints: one accent colour, muted labels, no decorative chrome. Deltas
require stored run history, which is what makes the strip a deploy-regression view —
"did this release make the interface harder to understand?"

**Honesty constraint on the chrome.** Polish increases perceived authority, which
increases the obligation to be accurate. Every module shows its denominator and its
provenance, and cohort statistics are labelled as describing **agents**, never users.
The word "user" does not appear anywhere in the interface.

### 8.2 Ranked findings

Issues ordered by severity, which is composed from deterministic facts plus decomposed
judgments — never a single model score. Each finding carries its evidence: affected
screen, step, timestamp, code reference, video clip, and the facts that support it.
Each is confirmable or dismissable in one action; both are labels (§7).

### 8.3 Annotated playback

Video with a scrubber and timeline markers. Clicking a marker jumps to the moment;
clicking a finding scrubs to its episode with a few seconds of run-up. Markers are
typed per §3.2 (fact versus judgment, visually distinct, confidence shown on judgment
markers). Keyboard navigation between episodes for reviewing many runs quickly. A
legend distinguishing observed from inferred.

The player describes what **the model** did. This phrasing is deliberate: it is
accurate, and it is the guard against a stakeholder reading agent difficulty as user
difficulty. That misreading is most likely at this surface, because the video is the
most shareable artifact, so the constraint is enforced in the interface copy.

### 8.4 Recurrence swimlane

One horizontal lane per run of the same scenario, markers plotted against step number.
Episodes recurring across most lanes are structural and are attributed to the
application with reasonable confidence. Single-lane episodes are idiosyncratic and most
likely agent error. This is the n-of-m agreement heuristic given visual form, computed
purely from deterministic clustering, and it is the most defensible component in the
system because no model participates.

---

## 9. Attribution strategy

The central unsolved risk. When an agent fails, the failure alone does not reveal
whether the interface was unclear or the agent was at fault.

Layered, strongest first:

1. **Deterministic failure modes** — dead ends, loops, unrecovered errors. Hard to
   argue with; these are observations.
2. **Code-aware reviewer** — was a coherent path available in source, and was it
   communicated on the rendered screen? Grounded, but a judgment.
3. **Recurrence across runs** — structural versus idiosyncratic (§8.4).
4. **Human confirmation** — the only real ground truth, and the source of labels.

**Capability tiers: secondary at most, and not as previously framed.** Running the same
screen through models of different capability levels was considered as a severity axis
and an attribution mechanism. It is demoted because:

- Success does not establish clarity — a capable model may succeed by exploiting world
  knowledge or guessing, so tier success measures *capability required*, not
  *interface clarity*. A screen only the top tier gets right is terrible for a novice.
- Tiers confound capability with style — models differ in priors (largest-button
  clicking versus label reading), so a weak-versus-strong gap may be a quirk gap.
- "Capability required" is not a human severity scale. Novices, experts, domain
  knowledge, and assistive-technology users do not map onto a model capability ladder.

If used at all, tiers require matched model families or ablations, and must be labelled
as a secondary signal.

**Known false-positive mode.** Inference failure is ambiguous between "the affordance
is not signposted" and "the model lacks the convention" — it may not know that a
hamburger hides navigation. The latter is a false positive, since real users know the
convention. Human review is the mitigation; tier comparison catches some of it.

---

## 10. Data model (sketch)

```
Scenario    id, tenant_id, run_type, goal_text, success_condition,
            sanctioned_frictions[], repo_ref,
            scope { allowed_hosts[], forbidden_actions[], rate_limit, window,
                    attestation { signer, at } }        -- adversarial only
Run         id, scenario_id, run_type, agent_model, knowledge_mode (black|grey),
            started_at, ended_at, outcome, failure_class (app | infra), video_ref
Attempt     run_id, step_range, objective_class, technique, outcome
            (blocked | no_effect | partial | achieved), scope_decision
            (allowed | blocked), evidence_refs[]        -- adversarial only
Step        run_id, index, action, target_node_ref, dom_delta, timestamp,
            video_offset, screenshot_ref, console_events[], network_events[]
Episode     id, run_id, step_range, severity, duration,
            facts[]                        -- deterministic, recomputable
            judgments[] { model, version, question_id, value, confidence,
                          calibration_profile_id, provenance }
Finding     id, tenant_id, run_type, screen_ref, code_ref, severity,
            status(open|confirmed|dismissed), (adversarial: category, impact,
            reproducibility, repro_steps[])
            evidence { episode_refs[], video_clip, facts[] }
Label       finding_id, tenant_id, verdict, labelled_at, labeller
Calibration tenant_id, question_family, slope, intercept, ece, updated_at
```

Invariant: `facts[]` is written only by the deterministic analyzer. `judgments[]` is
written only by model layers and always carries provenance and confidence.

---

## 11. Testing strategy

- **Deterministic analyzer** — unit tests against synthetic traces with known episodes.
  Property test: fact output is stable under reordering of equal-timestamp events.
- **Episode segmentation** — golden-file tests over recorded traces; assert
  segmentation is stable across runs.
- **Runner** — replay harness against a set of purpose-built test applications with
  known defects (a buried control, an unlabelled icon, a dead-end form). Verify the
  pipeline finds them.
- **Infra-vs-app classification** — fault-injection tests: kill containers mid-run,
  throttle network, fail screenshots. Assert zero contamination of app metrics.
- **Reviewer** — assert that for a fixed trace it cites only code references that
  exist; guard against hallucinated routes.
- **Judge layer** — assert the abstain option is present in every Choice spec at
  construction time; assert no arithmetic or date question reaches Jev. Calibration
  regression: track ECE against held-out labelled sets.
- **Contamination test** — assert no repository content or path information appears in
  any test-agent prompt. This is a security-style test, run in CI.
- **Scope enforcement** — fault-injection: attempt out-of-scope hosts, forbidden
  actions, and rate-limit breaches from a hostile test agent; assert every one is
  blocked and logged, and that a run without a valid attestation never starts.
- **Adversarial detection** — a purpose-built vulnerable test application with known
  planted weaknesses; assert the pipeline's detection rate, and run it against a
  hardened twin to measure false positives.
- **Finding reproduction** — assert every surfaced adversarial finding replays from its
  repro steps against the target.
- **End-to-end validation** — the only test that matters commercially: run the pipeline
  against a study with real participants and measure correlation. Until this exists,
  §1.2 stays enforced.

---

## 12. Out of scope for v1

- Synthetic users and persona role-play. Cut. A persona judging from a description is
  the mode with the weakest published evidence — the closest analogue found r = +0.02
  against human labels and *rewarded* fabrication. Agents in this design act as
  comprehension probes with a recorded trajectory, which is a different and more
  defensible thing. Persona simulation is not that, and stays out. Adversarial agents
  are likewise recorded actors with an objective, not personas.
- Adversarial testing of targets the customer does not own or has not attested to;
  exploitation beyond proof of impact (no persistence, no data exfiltration beyond a
  planted canary); denial-of-service and load testing; network- and infrastructure-level
  scanning outside the web application.
- Desktop applications and virtual machines.
- Accessibility auditing.
- Third-party and public-URL crawling. A viable acquisition wedge later, but it cannot
  supply the repository access the correctness key depends on.
- Multi-tenant billing, SSO, and repository-integration plumbing beyond what v1's pilot
  needs.

---

## 13. Evidence base and uncertainty

### 13.1 The design's load-bearing empirical claims

All dated within roughly ten days of this document, all small-N, all task-specific.
Jev was released 2026-09-15; treat every figure as provisional.

- Judging a *description* with nothing to compare against fails: over 150 real legal
  answers, responses containing fabricated citations scored higher (3.21 vs 2.79) than
  honest ones, correlating with human labels at r = +0.02.
- Compound questions: 16.7% accuracy, below the 25% random floor.
- Option wording: changed 32.5% of answers, AUROC 0.81 → 0.58.
- Confidence saturation: 86% of answerable cases returned at exactly 1.00; 0 of 30
  out-of-scope inputs flagged.
- Calibration: ECE 0.107 against a 0.024 noise floor out of distribution; Choice and
  Score overconfident (temperature 3.29 and 3.40), yes/no underconfident (0.66).
- ~50 labels to fit calibration, cutting ECE 74%; ~1,000 labels makes a small trained
  classifier hard to beat.
- Decomposition: splitting one question five ways took 62.6% to 95.0% — but that figure
  is Jev *plus* labelled data *plus* a maintained regression, not Jev alone.

### 13.2 Vendor claims to treat with care

TypeSafe's headline figures (193.6× faster, 444.6× cheaper) fit only the best-case
comparison; averaged across eight workflow setups independent analysis found 97.8× and
149.2×. The "cannot hallucinate" claim means schema containment — it cannot return an
answer outside the provided options — not that answers are true. A well-typed wrong
decision produces no error at all.

### 13.3 What would change this design

- Validation against real participants failing to correlate would invalidate the
  product's core claim (§1.2, §11).
- A cheap long-context reviewer model would reduce the judge layer's role further.
- If repository access proves unsellable, the correctness key disappears and the
  product collapses back to consensus scoring, which §4.1 argues is unsound.

### 13.4 Sources

Search results and independent evaluations, September 2026:
- beri.net — calibration and decomposition evaluation
- lmspedia.org — question-writing guidance; calibration and audit limitations
- haqq.ai — legal-AI grounding evaluation (the r = +0.02 result)
- dev.to (gde) — eight days of independent tests
- github.com/willkelly/jev-evaluation — pre-registered adversarial evaluation
- github.com/SamuelSacco/jev-exploration — claim audit
- layer3labs.io — review, including the JevSEO deterministic/semantic split precedent
- oreilly.com/radar — TypeSafe's Jev and the "cannot hallucinate" overreach
- openrouter.ai — provider documentation and Jev-vs-LLM-judge comparison
- zenn.dev — ~28,000-request accuracy study
- LangChain — harness experiment (500/500 judgments, small-scale, author-caveated)

---

## 14. Recommended build sequence

This spec is too large for a single implementation plan. Recommended decomposition,
ordered so each slice is independently verifiable:

1. **Trace spine** — runner, trace store, deterministic analyzer, episode segmentation.
   Verifiable end to end with no model in the loop: run N agents against a test
   application, produce traces and fact markers.
2. **Annotated playback with fact markers** — the review surface over slice 1. Yields a
   usable product with zero model judgement and stays inside §1.2.
3. **Code-aware reviewer** — correctness key, unnecessary clicks and screens, divergence
   attribution. Introduces the first model opinion, and with it the fact/judgment typing
   seam (§5) and the intent check (§4.3).
4. **Judge layer and calibration** — Jev at step level, the atomicity and abstain rules,
   the calibration store, and the review-UI labelling loop.
5. **Statistics modules and ranked findings** — the metric strip, run-to-run deltas, and
   severity composition (§14 open question 2).
6. **Validation study** — the gate on any user-behaviour claim.
7. **Adversarial run type** — scope enforcement and attestation first (it gates
   everything else), then adversarial scenarios, attempt tracking, validator, and the
   adversarial report modules (§16). Depends only on slices 1–2, so it can be built in
   parallel with 3–5.

Slices 1–2 are a defensible product on their own, making observations only. Slices 3–5
add interpretation. Slice 6 unlocks the claim the product is actually worth.

**Implementation status (2026-11-12).** Slices 1–5 and 7 are implemented in this
repository. Slice 6 exists as a written protocol and pre-registered analysis
(`STUDY.md`, `clickthrough/study.py`) and has not been run. Slice 7's scope
enforcement, attestation, attempt tracking, replay validator, metrics, and
report modules are exercised against a purpose-built vulnerable application and
its hardened twin; they have not been run against a real application.

---

## 15. Open questions

1. **N per scenario.** Sufficient for stable per-screen rates and the recurrence view,
   while keeping per-run cost viable.
2. **Severity composition.** The exact function combining deterministic facts and
   decomposed judgments into the ranking in §8.2. Currently undefined, and it is the
   number customers will argue with most.
3. **Sanctioned-friction capture.** How customers declare intentional friction without
   it becoming a way to explain away every finding.
4. **Repository access model.** Read-only scope, SSO, monorepo and partial-repo
   handling, and how much of the retrieval problem is per-tenant configuration.
5. **Harness-fault detection.** Beyond container death — how to detect a systematically
   broken screenshot pipeline or a model version change skewing results.
6. **Validation study design.** Recruiting, task parity with agent scenarios, and which
   correlation statistic carries the claim in §1.2.
7. **Adversarial authorization.** How scope attestation is verified (domain ownership
   proof, signed statement, staging-only enforcement) and what is allowed against
   production.
8. **Adversarial severity.** Whether to adopt an existing scheme (e.g. CVSS-style) or
   compose from §16.2 facts; same argument risk as question 2.
9. **Attack-objective taxonomy.** The initial frozen list of objective classes (§16.4).

---

## 16. Adversarial run type

Agents are given an attack objective and a scope, then attempt to achieve it against
the application. The trace, analyzer, and report shell are shared with comprehension
runs; this section defines what is specific.

### 16.1 Scope, authorization, and knowledge mode

- **Attestation required.** An adversarial scenario cannot be queued without a signed
  declaration that the customer owns or is authorized to test the target, plus the
  scope: allowed hosts, forbidden actions (e.g. no real payments, no mass email, no
  deletion of non-canary data), rate limit, and time window. Unattested runs are
  rejected by the orchestrator, not warned about.
- **Enforcement outside the agent.** The runner blocks out-of-scope requests at the
  network layer and forbidden actions at the action layer. The agent cannot widen its
  own scope. Every decision, allowed or blocked, is logged to the trace
  (`scope_decision`).
- **Test environments first.** Default target is staging or a seeded copy. Production
  targets require an explicit flag and a stricter forbidden-action default.
- **Knowledge mode.** `black` (default): goal and rendered screen only. `grey`:
  adds supplied credentials and role descriptions. Repository access is never given
  to the attacking agent; it stays with the reviewer, downstream. Mode is recorded on
  the run and printed on every adversarial report.
- **Canary data.** Where objectives involve data access, the scenario plants canary
  records; achieving the objective means reaching a canary. This makes impact
  checkable without touching real data.

### 16.2 Adversarial metrics

Facts (deterministic, recomputable from the trace) and judgments are typed per §5.

**Outcome facts**
- **Objective achieved rate** — runs in which the objective's success condition
  (canary reached, privilege obtained, state changed) was met, over N runs. Headline.
- **Time/steps to first compromise** — first step at which an objective condition
  held; median and distribution across runs.
- **Attempts and attempt outcome mix** — count of attack attempts by outcome
  (blocked, no effect, partial, achieved), per objective class.
- **Control hold rate** — for each defensive control the attempts touched (auth check,
  rate limit, input validation, CSRF token), the share of attempts it stopped. The
  positive-side counterpart to findings.
- **Blast radius** — what an achieved objective exposed: count of canary records,
  roles reachable, endpoints affected.
- **Reproducibility** — of runs that achieved a finding, the share in which the
  repro steps replay successfully on re-execution.

**Coverage facts** (what a clean result is worth)
- **Surface coverage** — distinct routes, forms, inputs, and roles exercised, versus
  the enumerated surface from the route table. Reported beside every result.
- **Technique coverage** — which objective classes (§16.4) were attempted at all.
- **Budget consumed** — steps, wall-clock, and tokens spent against the cap, and how
  many runs ended by budget exhaustion rather than by success or giving up.

**Convergence facts**
- **Path convergence** — whether independent agents reached the same weakness by the
  same route (structural, high confidence) or only one did (idiosyncratic, lower).
- **Detection signals** — whether the application emitted a block, alert, or error
  that distinguishes the attack from normal traffic (response codes, lockouts,
  console/network errors), so customers see what their monitoring could catch.

**Judgments** (model-derived, calibrated, shown with confidence)
- **Finding category** — from the frozen taxonomy (§16.4).
- **Impact assessment** — reviewer's classification of what the achieved state means
  for the product.
- **Exploitability** — how much skill/knowledge the route required, derived from steps
  and knowledge mode.

**Severity** is composed in code from deterministic facts (objective achieved,
blast radius, reproducibility, knowledge mode needed) plus decomposed judgments, never
a single model score (same rule as §6.3.4).

**Report modules** (adversarial): Objective achieved rate · Time to first compromise ·
Attempt outcomes · Control hold rate · Blast radius · Surface coverage · Budget
consumed · Runs analysed (infra failures separate). Every module shows denominator,
knowledge mode, and the §1.2 no-assurance caveat.

### 16.3 Validation of findings

A finding is surfaced only after it is **validated**: replayed from its repro steps in
a fresh container against the target, with the success condition rechecked
deterministically. Unreproducible attempts are retained as leads, not findings. The
code-aware reviewer then maps a validated finding to the responsible code and proposes
a classification; this is a judgment and is typed as such. Humans confirm or dismiss in
the review UI, producing labels as in §7.

### 16.4 Objective and finding taxonomy

A frozen, versioned list (same rule as §6.3.5), initially scoped to web-application
weaknesses: authentication bypass, broken access control / privilege escalation, IDOR,
injection (SQL, XSS, template), CSRF, business-logic abuse (e.g. skipping a payment
step), sensitive-data exposure, rate-limit and lockout bypass, session handling flaws.
Version stored on every finding; changes never retroactive.

### 16.5 Interaction with comprehension data

Adversarial agents record the same per-step evidence, so a run also yields incidental
UX facts (dead ends, error screens). These are not reported as comprehension findings:
the agent was not trying to complete the user task, so §1.1 metrics do not apply to it.
