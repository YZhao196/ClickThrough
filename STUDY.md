# The validation study

Design §14 slice 6, §15 q6. **This is a protocol, not a result.** The study has
not been run and cannot be from here — it needs people. What follows turns "not
started" into "one recruiting round away", which is the most this repository can
do about it.

Everything the product claims is gated on this (§1.2). Until it exists the system
reports that *a comprehension probe did X*, and it is structurally prevented from
saying anything about a person. This study is how that changes.

---

## 1. The claim, stated so it can fail

> An agent that cannot infer a productive action from a screen is evidence that
> a person will struggle on that screen.

That is the hypothesis. It is **not** the claim "people will struggle here" — it
is the weaker, testable one that the two are correlated, and the study's job is
to try to falsify it. If it fails, the product is a usability *observation* tool
and not a predictor, and §1.2 stays enforced permanently rather than until the
study runs.

## 2. Design

**Paired, per screen, within participant.** Each participant attempts the same
scenarios the agents attempted, on the same application, from the same start
state, given the same goal sentence and nothing else. Every screen a participant
faces is a screen an agent faced.

**Unit of analysis: the screen**, not the participant and not the run. The
primary metric is already per-screen (§1.1), and pairing at that level is what
gives the sample enough observations to say anything with a dozen people.

Per screen, two rates:

| | Definition |
|---|---|
| `agent_failure(screen)` | fraction of agent runs that visited the screen and produced no state change there (§1.1's comprehension failure rate) |
| `participant_failure(screen)` | fraction of participants who, on reaching that screen, failed to take a productive action — stalled, backtracked, or asked for help |

**Statistic: Spearman's rank correlation over screens, with a pre-registered
direction (`rho > 0`) and a pre-registered minimum effect.** Rank rather than
Pearson because neither rate is normally distributed and the relationship is not
assumed linear; the product's whole use is ordering screens by difficulty, which
is exactly what a rank statistic tests. **This choice is the one a statistician
should review before the study runs** — it is the number the product's claim
rests on, and it is stated here so it can be argued with rather than discovered
afterwards.

Repeated screens across scenarios are pooled only after checking the two
scenarios agree in direction; a single pooled figure over inconsistent
per-scenario directions is an average of two different things.

## 3. Sample

- **Participants:** 20–30, recruited as a convenience sample, screened for *no
  familiarity with the application*. Domain familiarity is the confound that
  most easily fakes a result: an expert finding a screen easy says nothing about
  whether the interface communicated.
- **Scenarios:** 3, chosen to span the range — one the agents find easy, one
  hard, one where the agents are known to have *failed* and source says the
  screen was fine (the mislabelled-control shape, §4.1).
- **Screens:** the interest is the ~15–25 screens those scenarios traverse.
  Below about a dozen screens the correlation is noise; if the traversals
  collapse to fewer, the study is underpowered and that should be reported
  rather than analysed.
- **Cost:** roughly 30–45 minutes per participant, one session, remote or in
  person. Twenty-five participants × 40 minutes is about three days of
  researcher time plus recruiting.

## 4. Task parity

The part that is easy to get wrong, and the part that invalidates the study
silently if it is wrong:

| Agent has | Participant must have |
|---|---|
| the goal sentence, verbatim | the same sentence, verbatim — not a task card with steps |
| a fresh account in a known start state | the same start state, seeded identically |
| no instructions, no path | no instructions, no path |
| a step budget, then abandonment | a time budget, then told to stop |
| a screen with no human to ask | a facilitator who records a help request and does not answer it |

The last line is the honest difference and must be recorded as data: a
participant who asks a question has failed to infer from the screen, which is
precisely the measured event. Answering the question destroys the observation.

## 5. Instrumentation

Participants need no instrumentation — the application already records the
screens they traverse. What is added:

- A per-screen event log from the application itself (the same signal the
  analyzer uses for agents: an action that produced no state change).
- A facilitator sheet recording, per screen: stalled, backtracked, asked for
  help, abandoned, or proceeded. Two raters on a subset, to check the sheet is
  not measuring the rater.
- A short post-session recall: "which screen was hardest, and why" — free text,
  used to sanity-check the ordering, never as a metric.

## 6. Analysis, pre-registered

1. Per-screen `participant_failure` with its denominator.
2. Spearman `rho` between the two rates, over screens, with a bootstrap CI.
3. **The falsification test:** the same correlation computed on the clean
   baseline application. If agents report difficulty there and participants do
   not, the correlation is being carried by agent noise and the headline metric
   is the wrong one. This is the check most likely to fail and the most
   informative when it does.
4. Per-scenario direction, reported separately even when pooled.

**This is implemented, and it was implemented before any data exists** — which
is the whole of what pre-registration buys. The code is `clickthrough/study.py`,
run with:

```bash
python -m clickthrough study --results <your collected screens> --baseline clean
```

It takes either the facilitator's sheet directly, or a JSON array of per-screen
rates. **The sheet is the one to use.** §5 has a person recording what happened,
per participant, per screen — one file, two kinds of row, told apart by the
`record` column:

```
record,scenario,screen,who,outcome
agent,checkout,/,run-00,changed
agent,checkout,/,run-01,no_state_change
participant,checkout,/,p01,proceeded
participant,checkout,/,p02,stalled
```

Agent outcomes are `changed` or `no_state_change`; participant outcomes are
`proceeded`, `stalled`, `backtracked`, `asked_for_help` or `abandoned`. The
rates are computed from those rows here rather than by hand, because arithmetic
between the sheet and the analysis is where a study quietly stops being
pre-registered — the numbers are then whatever the spreadsheet did, and nothing
in the record would show it. A row whose outcome the analyst does not recognise
stops the run rather than leaving the denominator, and a screen nobody reached
on one side is dropped rather than scored zero: no denominator is not the same
as nobody failing.

`fixtures/study_sheet_example.csv` shows the shape; **its rows are invented** and
are there only to be copied from. The implementation deliberately applies no
significance threshold (see the paragraph above), reports the falsification
comparison in the same block as the headline so the two cannot be read apart,
and refuses to produce a figure at all below three screens — where a correlation
is undefined rather than weak. A clean baseline, where nothing failed for either
side, is reported as the falsification test *passing* rather than as a
correlation it could not compute.

## 7. What the result would and would not buy

**A strong positive result buys:** the ability to say "agents struggled here,
and so did people" — a predictive claim, which is what the product is worth
(§1.2).

**It does not buy:** anything about accessibility. The agents have no assistive
needs, no screen reader, no motor or cognitive constraints, and a handful of
participants is not a panel. §1.2 keeps that prohibition permanently, before and
after this study.

**A null result is a real outcome** and the reason to run it: it would say the
comprehension probe measures something about interfaces that does not transfer
to people, and the product should then be sold as what it demonstrably is — an
observation tool that finds interface defects, with no claim about anyone.

## 8. Open questions this protocol does not settle

- **Recruiting** — where the 25 people come from, and what biases that sample
  brings. Convenience samples of colleagues are the usual answer and the usual
  weakness.
- **Time budget parity** — an agent gets 40 steps; what is the equivalent for a
  person, and does the choice of budget change the result. Worth a pilot.
- **Multiple comparisons** — screens are correlated within a scenario, so the
  effective sample is smaller than the screen count. A statistician should set
  the significance threshold; this document deliberately does not.
- **The false-positive mode of §9** — an agent failing because it lacks a
  convention a person knows (a hamburger hiding navigation). The study measures
  this as agreement, which is right, but a systematic convention gap would show
  up as *disagreement* and should be looked for in the items that drive the
  correlation.
