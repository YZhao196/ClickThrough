# What is worth measuring about an interface

Written 2026-09-30, after the tool had been pointed at real applications, and
updated 2026-11-12 when the twelfth measurement landed. This is the reasoning
for the analytics the product computes, including the ones it deliberately does
not compute and why.

The question behind all of them: **somebody has built a page, and wants to know
what is wrong with it.** They are not asking for a score. They are asking where
to look, and the answer has to be specific enough to act on — a screen, a
control, a step number.

Everything here is derived from a trace of an agent that was told the goal and
nothing about the application. Nothing here is a claim about people (§1.2), and
none of it is a substitute for the source review, which is the other half of
what the folder is for (§4.1).

---

## The ten that are computable from the trace as it stands

### 1. Reach — how many runs got to this screen at all

**What it is.** Of the runs that finished, how many passed through screen X.

**Why it matters.** A screen no agent ever reached is either unreachable or
undiscoverable, and those are different bugs. If the source says the screen is
necessary and no run arrived, the route to it is the finding.

**How.** `screen_sequence` per run, from the recorded state of each step.

### 2. Progress failure — steps that changed nothing

**What it is.** On this screen, the share of steps whose action produced no
change to the DOM and no navigation.

**Why it matters.** This is the product's central measure. An agent acting and
nothing happening means it inferred an action that the screen did not support —
a control that looked like it did something and did not, a label that promised
the wrong thing.

**How.** The recorded `dom_delta` and the state before and after each step.

### 3. Dwell — how long it took to leave

**What it is.** Consecutive steps spent on a screen before moving on.

**Why it matters.** A screen that takes one step is understood. A screen that
takes six is being read slowly, and the reason is usually that it does not say
what it is for.

**How.** Runs of consecutive steps sharing a `state_ref`.

### 4. Loops — screens a run came back to

**What it is.** A screen a run entered, left, and entered again.

**Why it matters.** Going back is often the only way to check something, so a
loop is not automatically a fault. But a loop *without* progress between the two
visits means the agent hoped the screen had changed and it had not, which is
what a confirmation that never confirmed looks like.

**How.** Repeated `state_ref` in one run's sequence, with no state change between.

### 5. Reversals — the agent undid its own step

**What it is.** An explicit back, or a step that lands on the previous state.

**Why it matters.** One reversal is normal. A cluster on one screen means the
screen invited an action and then punished it.

**How.** The `back` action, and `state_ref == prev_state_ref` of the step before.

### 6. The first wrong turn, per run

**What it is.** The first step of a run that changed nothing.

**Why it matters.** It is the earliest point at which the interface stopped
communicating, and it is usually the highest-value single line in the report.

**How.** The first step with an empty delta, per run.

### 7. Where runs stopped

**What it is.** The screen each run was on when it gave up or ran out of steps.

**Why it matters.** Abandonment is not spread evenly. If four of eight runs
stopped on the same screen, that screen is the finding regardless of anything
else measured.

**How.** The last state of each unfinished run.

### 8. The deepest screen reached

**What it is.** The furthest point on the route a run got to.

**Why it matters.** With the goal known, it says how far the interface carried
somebody before it lost them.

**How.** The last entry of each run's `screen_sequence`, ordered by the route.

### 9. Budget spent per screen

**What it is.** The share of a run's steps that went to each screen.

**Why it matters.** A screen consuming a third of the budget is where the effort
went, and it is where a person's patience would go too.

**How.** Step counts per `state_ref`, as a fraction of the run.

---

### 10. Pointer travel — how far apart the targets are

**What it is.** The straight-line distance between the points an agent acted on,
added up within each stay on a screen. The mean hop and the longest single hop
come with it, because a large total made of many small moves is a different
screen from one made of two enormous ones.

**Why it matters.** A screen whose controls are spread out makes everything on
it cost more to reach. A confirmation button in the top right and its cancel in
the bottom left is a layout fact, and this is the number that says so. It is
also the check on a grouping mistake: a screen where the agent crossed the whole
window to get back to where it started is a screen whose layout does not match
the order the task is done in.

**How.** `Action.point` per step, Euclidean distance between consecutive points
within one stay, reset whenever the screen changes.

**What it is not, and this is most of what matters about it.** It is not a mouse
path and it is not anybody's effort. The trace records where an action *landed*,
not how anything got there — a computer-use agent jumps to its target and there
is no path to measure — so this is a **lower bound** on any real traversal, and
for a person it would be a very low one: no approach, no overshoot, no
correction, no movement that lands nowhere. Read it as the separation of the
targets a screen presented, never as how hard the screen was to use.

**A limit on comparing it.** The figure is in the CSS pixels of the window the
run used, and the viewport is not persisted in the trace. So it is comparable
across the runs of one batch, which all ran in the same window, and not across
batches run at different sizes. Recording the viewport would fix that; it is not
recorded, and reporting a raw figure with that said is better than normalising
by a value nobody wrote down.

## The one that needed something recorded, and is now computed

### 11. Misread controls — what the agent thought it clicked

**What it is.** Every click carries a description the agent gave of what it
believed it was pressing. The substrate hit-tests the coordinate and knows what
was actually there. Where those disagree, the interface said one thing and the
agent read another.

**Why it matters.** This is the single most useful measurement this tool makes,
because it is not a proxy for anything. It is a direct record of a label failing
to communicate, on the exact control where it failed.

**Recorded, and computed.** The label actually under the point was computed,
used and discarded; `Step.hit_label` keeps it now, and `analytics.compute`
reports every disagreement it finds. Two refinements were needed before it could
be trusted. Comparing the two labels for equality flagged almost every
successful click, because an agent describing a control says more than the label
does — "Community navigation link" for a link reading "Community" is a correct
reading — so `_same_label` accepts either label containing the other. And an
absent reading is not a disagreement: a substrate that records no label is
scored as silent, not as wrong.

## The one that needed a filter, and now has one

### 12. Controls nobody touched

**What it is.** Controls present on a screen that no run clicked.

**Why it matters.** An affordance nobody used is either invisible, or not
believed to be interactive, and both are defects worth knowing about.

**How.** Item 11 supplies the hit label, and the accessibility snapshot already
lists the controls the screen rendered. The join matches those controls against
every label hit on that screen across every run and reports the ones never
pressed. `clickthrough/analytics.py:controls_never_used` is the join; the page
is rendered beside the other measurements.

**What keeps it from being noise.** Only interactive roles are included, and
the list is capped per screen and in total. The fold filter this note originally
asked for is **not** applied, because the accessibility snapshot carries no y
coordinate; the page says so rather than implying the list is exhaustive. A
control below the fold is included, and a reader deciding what to fix should
scroll before concluding a control is invisible.

---

## Where these appear

The ten above, item 11, and the controls-nobody-touched list are rendered in the
**Where to look** section of a run's page — `clickthrough/report/html.py:_analytics_html`,
computed by `clickthrough/report/data.py:_analytics`. Every rate is shown beside
the count it was taken over, and a screen with fewer than `MIN_STEPS_TO_RANK`
steps is reported in the same table and marked unranked rather than given a
position.

`SCREENS.md` §5 is what that section is for, and where the rest of these should
go.

---

## Two deliberate omissions

**A single score.** Every one of these is per screen and per run. Averaging them
into one number per application would produce something that is easy to put in a
table and impossible to act on.

**Anything about people.** §1.2 holds before and after any of this. The agent has
no assistive needs, no screen reader and no motor or cognitive constraints, and
a figure about an agent is not a figure about a person. The validation study in
`STUDY.md` is the only thing that would change that, and it has not been run.
